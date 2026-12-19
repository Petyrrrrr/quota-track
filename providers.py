"""Quota fetchers for each coding agent.

Each provider returns a dict mapping a window name ("five_hour", "weekly") to
{"remaining": percent 0-100, "reset": unix timestamp or None}, or raises
RuntimeError with a short, user-facing message.
"""
import concurrent.futures
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000
SUBPROCESS_OPTIONS = {"creationflags": CREATE_NO_WINDOW} if sys.platform == "win32" else {}
USER_AGENT = "agent-usage/1.0"

# (provider, window, long label) in display order. A provider may omit windows
# its plan doesn't have (Kimi plans have a weekly or a monthly limit).
QUOTAS = [
    ("codex", "weekly", "Codex Weekly"),
    ("antigravity", "five_hour", "Antigravity 5 Hours"),
    ("antigravity", "weekly", "Antigravity Weekly"),
    ("kimi", "five_hour", "Kimi 5 Hours"),
    ("kimi", "weekly", "Kimi Weekly"),
    ("kimi", "monthly", "Kimi Monthly"),
]
PROVIDER_NAMES = {"codex": "Codex", "antigravity": "Antigravity", "kimi": "Kimi"}


def clamp_percent(value):
    return max(0.0, min(100.0, float(value)))


def parse_reset(value):
    if not value:
        return None
    text = value.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        # Python 3.9 only accepts 3 or 6 fractional digits; drop them.
        if "." in text:
            head, _, tail = text.partition(".")
            offset = next((tail[i:] for i, ch in enumerate(tail) if ch in "+-"), "")
            return datetime.fromisoformat(head + offset).timestamp()
        raise


# --- Codex -------------------------------------------------------------------

def fetch_codex():
    codex = shutil.which("codex")
    if not codex:
        raise RuntimeError("Codex CLI was not found")
    process = subprocess.Popen(
        [codex, "app-server", "--stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        **SUBPROCESS_OPTIONS,
    )
    replies = queue.Queue()

    def read_replies():
        for line in process.stdout:
            replies.put(line)

    threading.Thread(target=read_replies, daemon=True).start()

    def send(message):
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()

    def wait_for(request_id):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                line = replies.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                break
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("id") == request_id:
                if "error" in message:
                    raise RuntimeError(message["error"].get("message", "Codex request failed"))
                return message.get("result", {})
        raise RuntimeError("Codex request timed out")

    try:
        send({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {
                "name": "agent_usage",
                "title": "Agent Usage",
                "version": "1.0.0",
            }},
        })
        wait_for(1)
        send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        send({"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}})
        result = wait_for(2)
    finally:
        if process.stdin:
            process.stdin.close()
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()

    limits = result.get("rateLimitsByLimitId", {}).get("codex") or result.get("rateLimits", {})
    windows = [limits.get("primary"), limits.get("secondary")]
    weekly = next(
        (window for window in windows if window and window.get("windowDurationMins") == 10080),
        None,
    )
    if not weekly or weekly.get("usedPercent") is None:
        raise RuntimeError("Codex did not report a weekly limit")
    return {"weekly": {
        "remaining": clamp_percent(100.0 - float(weekly["usedPercent"])),
        "reset": float(weekly["resetsAt"]) if weekly.get("resetsAt") else None,
    }}


# --- Antigravity -------------------------------------------------------------

def fetch_antigravity():
    agy = shutil.which("agy")
    if not agy:
        raise RuntimeError("Antigravity CLI was not found")
    env = os.environ.copy()
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    completed = subprocess.run(
        [agy, "usage", "--json"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        env=env,
        **SUBPROCESS_OPTIONS,
    )
    if completed.returncode != 0:
        raise RuntimeError("Antigravity usage request failed")
    payload = json.loads(completed.stdout)
    if payload.get("status") != "SUCCESS":
        raise RuntimeError("Antigravity usage was unavailable")
    groups = payload.get("command", {}).get("data", {}).get("groups", [])
    gemini = next((group for group in groups if group.get("name") == "Gemini Models"), None)
    if not gemini:
        raise RuntimeError("Antigravity did not report Gemini quotas")
    buckets = {bucket.get("id"): bucket for bucket in gemini.get("buckets", [])}
    result = {}
    for key, bucket_id in (("five_hour", "gemini-5h"), ("weekly", "gemini-weekly")):
        bucket = buckets.get(bucket_id)
        if not bucket or bucket.get("remaining_fraction") is None:
            raise RuntimeError(f"Antigravity did not report {bucket_id}")
        result[key] = {
            "remaining": clamp_percent(float(bucket["remaining_fraction"]) * 100.0),
            "reset": parse_reset(bucket.get("reset_time")),
        }
    return result


# --- Kimi Code ---------------------------------------------------------------
#
# Kimi Code (desktop app / CLI) keeps a short-lived OAuth token in
# ~/.kimi-code/credentials/kimi-code.json. When it has expired we refresh it the
# same way Kimi Code does, under its refresh lock, and write it back, so the
# app and this widget keep sharing one valid sign-in.

KIMI_HOME = Path(os.environ.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code")
KIMI_BASE_URL = os.environ.get("KIMI_CODE_BASE_URL", "https://api.kimi.com/coding/v1").rstrip("/")
KIMI_OAUTH_HOST = (
    os.environ.get("KIMI_CODE_OAUTH_HOST")
    or os.environ.get("KIMI_OAUTH_HOST")
    or "https://auth.kimi.com"
).rstrip("/")
KIMI_CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"  # Kimi Code's public OAuth client
KIMI_CREDENTIALS = KIMI_HOME / "credentials" / "kimi-code.json"
KIMI_LOCK_TARGET = KIMI_HOME / "oauth" / "kimi-code"
KIMI_LOCK_STALE_SECONDS = 5


def kimi_headers():
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    try:
        device_id = (KIMI_HOME / "device_id").read_text(encoding="utf-8").strip()
        if device_id:
            headers["X-Msh-Device-Id"] = device_id
    except OSError:
        pass
    return headers


def read_kimi_token():
    try:
        token = json.loads(KIMI_CREDENTIALS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RuntimeError("Kimi Code is not signed in") from None
    except (OSError, ValueError):
        raise RuntimeError("Kimi Code credentials are unreadable") from None
    if not token.get("access_token"):
        raise RuntimeError("Kimi Code is not signed in")
    return token


def kimi_token_fresh(token, margin=60):
    expires_at = token.get("expires_at") or 0
    return expires_at == 0 or expires_at - time.time() > margin


@contextmanager
def kimi_refresh_lock():
    """Hold the same lock Kimi Code uses (proper-lockfile: an mkdir'd .lock dir)."""
    if sys.platform == "win32" or os.environ.get("KIMI_DISABLE_OAUTH_LOCK") == "1":
        yield
        return
    KIMI_LOCK_TARGET.parent.mkdir(parents=True, exist_ok=True)
    open(KIMI_LOCK_TARGET, "a").close()
    lock_dir = str(KIMI_LOCK_TARGET) + ".lock"
    deadline = time.monotonic() + 30
    while True:
        try:
            os.mkdir(lock_dir)
            break
        except FileExistsError:
            try:
                if time.time() - os.stat(lock_dir).st_mtime > KIMI_LOCK_STALE_SECONDS:
                    os.rmdir(lock_dir)
                    continue
            except FileNotFoundError:
                continue
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise RuntimeError("Kimi token refresh is locked by another process")
            time.sleep(0.5)

    stop = threading.Event()

    def keep_alive():
        while not stop.wait(KIMI_LOCK_STALE_SECONDS / 2):
            try:
                os.utime(lock_dir)
            except OSError:
                return

    keeper = threading.Thread(target=keep_alive, daemon=True)
    keeper.start()
    try:
        yield
    finally:
        stop.set()
        keeper.join()
        try:
            os.rmdir(lock_dir)
        except OSError:
            pass


def save_kimi_token(token):
    tmp = KIMI_CREDENTIALS.with_name(f"{KIMI_CREDENTIALS.name}.tmp.{os.getpid()}")
    data = (json.dumps(token, indent=2) + "\n").encode("utf-8")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, KIMI_CREDENTIALS)


def refresh_kimi_token():
    with kimi_refresh_lock():
        # Another process (usually Kimi Code itself) may have refreshed while we waited.
        token = read_kimi_token()
        if kimi_token_fresh(token):
            return token
        if not token.get("refresh_token"):
            raise RuntimeError("Kimi sign-in expired; open Kimi Code to sign in")
        body = urllib.parse.urlencode({
            "client_id": KIMI_CLIENT_ID,
            "grant_type": "refresh_token",
            "refresh_token": token["refresh_token"],
        }).encode("utf-8")
        request = urllib.request.Request(
            f"{KIMI_OAUTH_HOST}/api/oauth/token",
            data=body,
            headers={**kimi_headers(), "Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            if error.code in (400, 401, 403):
                raise RuntimeError("Kimi sign-in expired; open Kimi Code to sign in") from None
            raise RuntimeError(f"Kimi token refresh failed (HTTP {error.code})") from None
        except urllib.error.URLError:
            raise RuntimeError("Kimi token refresh failed (network)") from None
        expires_in = int(payload.get("expires_in") or 0)
        if not payload.get("access_token") or not payload.get("refresh_token") or expires_in <= 0:
            raise RuntimeError("Kimi token refresh returned an invalid response")
        fresh = {
            "access_token": payload["access_token"],
            "refresh_token": payload["refresh_token"],
            "expires_at": int(time.time()) + expires_in,
            "scope": payload.get("scope") or "",
            "token_type": payload.get("token_type") or "Bearer",
            "expires_in": expires_in,
        }
        save_kimi_token(fresh)
        return fresh


def fetch_kimi():
    token = read_kimi_token()
    if not kimi_token_fresh(token):
        token = refresh_kimi_token()
    request = urllib.request.Request(
        f"{KIMI_BASE_URL}/usages",
        headers={**kimi_headers(), "Authorization": f"Bearer {token['access_token']}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise RuntimeError("Kimi sign-in expired; open Kimi Code to sign in") from None
        raise RuntimeError(f"Kimi usage request failed (HTTP {error.code})") from None
    except urllib.error.URLError:
        raise RuntimeError("Kimi usage request failed (network)") from None
    # Plans differ in which windows they have; report whichever are present.
    usages = payload.get("usages") or {}
    result = {}
    for key, field in (("five_hour", "limit_5h"), ("weekly", "limit_7d"), ("monthly", "limit_month_total")):
        entry = usages.get(field) or {}
        if entry.get("used_ratio") is not None:
            result[key] = {
                "remaining": clamp_percent((1.0 - float(entry["used_ratio"])) * 100.0),
                "reset": parse_reset(entry.get("reset_time")),
            }
    if not result:
        raise RuntimeError("Kimi did not report any usage limits")
    return result


# --- All providers -----------------------------------------------------------

FETCHERS = {"codex": fetch_codex, "antigravity": fetch_antigravity, "kimi": fetch_kimi}


def fetch_quotas():
    """Fetch every provider in parallel. Failed providers map to None."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(FETCHERS)) as executor:
        futures = {name: executor.submit(fetch) for name, fetch in FETCHERS.items()}
    result = {"errors": [], "fetched_at": time.time()}
    for name, future in futures.items():
        try:
            result[name] = future.result()
        except Exception as error:
            result[name] = None
            result["errors"].append(f"{PROVIDER_NAMES[name]}: {error}")
    return result
