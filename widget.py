import argparse
import concurrent.futures
import json
import math
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime

REFRESH_MS = 5 * 60 * 1000
CREATE_NO_WINDOW = 0x08000000
WIDGET_WIDTH = 128
WIDGET_HEIGHT = 83
CORNER_RADIUS = 12
CHROMA_KEY = "#010203"

SURFACE = "#151b26"
SURFACE_HOVER = "#18202d"
BORDER = "#2c384b"
BORDER_HOVER = "#435570"
TOP_HIGHLIGHT = "#293548"
DIVIDER = "#253042"
TEXT = "#f4f7fb"
MUTED = "#c8d3e0"
TRACK = "#242e3f"
GREEN = "#4ee094"
AMBER = "#f7c454"
RED = "#ff707c"
ACCENT_SYNC = "#56b6f7"


def run_codex_request():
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
        creationflags=CREATE_NO_WINDOW,
    )
    replies = queue.Queue()

    def read_replies():
        for line in process.stdout:
            replies.put(line)

    reader = threading.Thread(target=read_replies, daemon=True)
    reader.start()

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
                "name": "agent_quota_widget",
                "title": "Agent Quota Widget",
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
    return {
        "remaining": max(0.0, min(100.0, 100.0 - float(weekly["usedPercent"]))),
        "reset": float(weekly["resetsAt"]) if weekly.get("resetsAt") else None,
    }


def parse_reset(value):
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def run_antigravity_request():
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
        creationflags=CREATE_NO_WINDOW,
        env=env,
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
            "remaining": max(0.0, min(100.0, float(bucket["remaining_fraction"]) * 100.0)),
            "reset": parse_reset(bucket.get("reset_time")),
        }
    return result


def fetch_quotas():
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        codex_future = executor.submit(run_codex_request)
        agy_future = executor.submit(run_antigravity_request)
        codex_error = None
        agy_error = None
        try:
            codex = codex_future.result()
        except Exception as error:
            codex = None
            codex_error = str(error)
        try:
            antigravity = agy_future.result()
        except Exception as error:
            antigravity = None
            agy_error = str(error)
    return {
        "codex": codex,
        "antigravity": antigravity,
        "errors": [error for error in (codex_error, agy_error) if error],
        "fetched_at": time.time(),
    }


def reset_label(name, reset_at, now=None):
    if not reset_at:
        return f"{name} reset unavailable"
    now = time.time() if now is None else now
    seconds = max(0, int(reset_at - now))
    return f"{name} reset in {seconds // 86400} days {(seconds % 86400) // 3600} hrs"


def percentage_color(remaining):
    if remaining is None:
        return MUTED
    if remaining < 20:
        return RED
    if remaining < 50:
        return AMBER
    return GREEN


def rounded_rect_points(x1, y1, x2, y2, radius, steps=10):
    r = max(0.0, min(radius, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    if r == 0:
        return [x1, y1, x2, y1, x2, y2, x1, y2]
    corners = [
        (x2 - r, y1 + r, -math.pi / 2, 0.0),
        (x2 - r, y2 - r, 0.0, math.pi / 2),
        (x1 + r, y2 - r, math.pi / 2, math.pi),
        (x1 + r, y1 + r, math.pi, 3 * math.pi / 2),
    ]
    points = []
    for cx, cy, start, end in corners:
        for i in range(steps + 1):
            angle = start + (end - start) * (i / steps)
            points.extend((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    return points


class QuotaRow:
    BAR_LEFT = 11
    BAR_RIGHT = WIDGET_WIDTH - 11
    BAR_HEIGHT = 2

    def __init__(self, canvas, agent, window, text_y, bar_y):
        self.canvas = canvas
        self.bar_y = bar_y
        self.remaining = None

        self.agent_item = canvas.create_text(
            self.BAR_LEFT, text_y, text=agent, anchor="w",
            fill=TEXT, font=("Segoe UI Bold", 8),
        )
        self.window_item = canvas.create_text(
            41, text_y, text=window, anchor="w",
            fill=MUTED, font=("Segoe UI Semibold", 8),
        )
        self.value_item = canvas.create_text(
            self.BAR_RIGHT, text_y, text="--", anchor="e",
            fill=MUTED, font=("Segoe UI Bold", 9),
        )
        self.track_item = canvas.create_rectangle(
            self.BAR_LEFT, bar_y, self.BAR_RIGHT, bar_y + self.BAR_HEIGHT,
            fill=TRACK, outline="",
        )
        self.fill_item = canvas.create_rectangle(
            self.BAR_LEFT, bar_y, self.BAR_LEFT, bar_y + self.BAR_HEIGHT,
            fill=TRACK, outline="", state="hidden",
        )

    def set_value(self, reading):
        self.remaining = reading.get("remaining") if reading else None
        color = percentage_color(self.remaining)
        self.canvas.itemconfigure(
            self.value_item,
            text="--" if self.remaining is None else f"{round(self.remaining)}%",
            fill=color,
        )
        if self.remaining is None or self.remaining <= 0:
            self.canvas.itemconfigure(self.fill_item, state="hidden")
            return
        max_width = self.BAR_RIGHT - self.BAR_LEFT
        fill_width = max(2, round(max_width * (self.remaining / 100.0)))
        self.canvas.coords(
            self.fill_item,
            self.BAR_LEFT, self.bar_y,
            self.BAR_LEFT + fill_width, self.bar_y + self.BAR_HEIGHT,
        )
        self.canvas.itemconfigure(self.fill_item, fill=color, state="normal")


class QuotaWidget(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Agent Usage")
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg=CHROMA_KEY)
        if sys.platform == "win32":
            self.attributes("-transparentcolor", CHROMA_KEY)
        self.resizable(False, False)
        self.data = {"codex": None, "antigravity": None}
        self.refreshing = False
        self.hovered = False
        self.refresh_after = None
        self.closing = False
        self.drag_origin = None
        self.tooltip = None
        self.tooltip_canvas = None
        self.tooltip_bg = None
        self.tooltip_sheen = None
        self.tooltip_text = None
        self.tooltip_after = None
        self.topmost = tk.BooleanVar(value=True)

        self.canvas = tk.Canvas(
            self, width=WIDGET_WIDTH, height=WIDGET_HEIGHT,
            bg=CHROMA_KEY, highlightthickness=0, bd=0,
        )
        self.canvas.pack(fill="both", expand=True)

        card_points = rounded_rect_points(
            0, 0, WIDGET_WIDTH - 1, WIDGET_HEIGHT - 1, CORNER_RADIUS,
        )
        self.card_bg = self.canvas.create_polygon(
            card_points, fill=SURFACE, outline=BORDER, width=1,
        )
        self.top_sheen = self.canvas.create_line(
            CORNER_RADIUS, 1, WIDGET_WIDTH - CORNER_RADIUS, 1,
            fill=TOP_HIGHLIGHT, width=1,
        )
        self.canvas.create_line(
            11, 29, WIDGET_WIDTH - 11, 29, fill=DIVIDER, width=1,
        )

        self.rows = {
            "codex": QuotaRow(self.canvas, "CDX", "WEEK", text_y=14, bar_y=23),
            "five_hour": QuotaRow(self.canvas, "AGY", "5 HRS", text_y=40, bar_y=49),
            "weekly": QuotaRow(self.canvas, "AGY", "WEEK", text_y=64, bar_y=73),
        }

        self.menu = tk.Menu(
            self, tearoff=False, bg=SURFACE, fg=TEXT,
            activebackground=BORDER, activeforeground=TEXT,
            selectcolor=GREEN, bd=0, relief="flat",
        )
        self.menu.add_command(label="Refresh now", command=self.refresh)
        self.menu.add_checkbutton(
            label="Always on top", variable=self.topmost,
            command=lambda: self.attributes("-topmost", self.topmost.get()),
        )
        self.menu.add_separator()
        self.menu.add_command(label="Exit", command=self.close)

        self.bind_controls(self)
        self.geometry(f"{WIDGET_WIDTH}x{WIDGET_HEIGHT}+{self.winfo_screenwidth() - 152}+60")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(100, self.refresh)
        self.after(60000, self.update_countdowns)

    def bind_controls(self, widget):
        widget.bind("<ButtonPress-1>", self.start_drag)
        widget.bind("<B1-Motion>", self.drag)
        widget.bind("<Button-3>", self.show_menu)
        widget.bind("<Enter>", self.enter_widget)
        widget.bind("<Leave>", self.leave_widget)
        for child in widget.winfo_children():
            self.bind_controls(child)

    def update_card_style(self):
        self.canvas.itemconfigure(
            self.card_bg,
            fill=SURFACE_HOVER if self.hovered else SURFACE,
            outline=BORDER_HOVER if self.hovered else BORDER,
        )
        self.canvas.itemconfigure(
            self.top_sheen,
            fill=ACCENT_SYNC if self.refreshing else TOP_HIGHLIGHT,
        )

    def start_drag(self, event):
        self.drag_origin = (event.x_root - self.winfo_x(), event.y_root - self.winfo_y())

    def drag(self, event):
        if self.drag_origin:
            self.geometry(f"+{event.x_root - self.drag_origin[0]}+{event.y_root - self.drag_origin[1]}")

    def show_menu(self, event):
        self.hide_tooltip()
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def enter_widget(self, _event=None):
        if not self.hovered:
            self.hovered = True
            self.update_card_style()
        self.schedule_tooltip()

    def schedule_tooltip(self, _event=None):
        self.cancel_tooltip_timer()
        self.tooltip_after = self.after(300, self.show_tooltip)

    def leave_widget(self, _event=None):
        self.after(30, self.check_pointer)

    def check_pointer(self):
        containing = self.winfo_containing(self.winfo_pointerx(), self.winfo_pointery())
        while containing:
            if containing == self:
                return
            containing = containing.master
        if self.hovered:
            self.hovered = False
            self.update_card_style()
        self.cancel_tooltip_timer()
        self.hide_tooltip()

    def cancel_tooltip_timer(self):
        if self.tooltip_after:
            self.after_cancel(self.tooltip_after)
            self.tooltip_after = None

    def show_tooltip(self):
        if self.tooltip or self.closing:
            return
        self.tooltip = tk.Toplevel(self)
        self.tooltip.overrideredirect(True)
        self.tooltip.attributes("-topmost", True)
        self.tooltip.configure(bg=CHROMA_KEY)
        if sys.platform == "win32":
            self.tooltip.attributes("-transparentcolor", CHROMA_KEY)

        self.tooltip_canvas = tk.Canvas(
            self.tooltip, bg=CHROMA_KEY, highlightthickness=0, bd=0,
        )
        self.tooltip_canvas.pack()
        self.tooltip_bg = self.tooltip_canvas.create_polygon(
            [0, 0, 1, 0, 1, 1, 0, 1], fill=SURFACE, outline=BORDER_HOVER, width=1,
        )
        self.tooltip_sheen = self.tooltip_canvas.create_line(
            10, 1, 11, 1, fill=TOP_HIGHLIGHT, width=1,
        )
        self.tooltip_text = self.tooltip_canvas.create_text(
            12, 9, anchor="nw", justify="left", fill=TEXT,
            font=("Segoe UI Semibold", 9), text="",
        )
        self.render_countdowns()
        x = self.winfo_pointerx() + 14
        y = self.winfo_pointery() + 18
        self.tooltip.update_idletasks()
        x = min(x, self.winfo_screenwidth() - self.tooltip.winfo_reqwidth() - 8)
        y = min(y, self.winfo_screenheight() - self.tooltip.winfo_reqheight() - 8)
        self.tooltip.geometry(f"+{max(0, x)}+{max(0, y)}")

    def render_countdowns(self):
        if self.tooltip and self.tooltip_canvas:
            codex = self.data.get("codex") or {}
            antigravity = (self.data.get("antigravity") or {}).get("weekly") or {}
            text = (
                f"{reset_label('Codex', codex.get('reset'))}\n"
                f"{reset_label('Antigravity', antigravity.get('reset'))}"
            )
            self.tooltip_canvas.itemconfigure(self.tooltip_text, text=text)
            x1, y1, x2, y2 = self.tooltip_canvas.bbox(self.tooltip_text)
            width = (x2 - x1) + 24
            height = (y2 - y1) + 18
            radius = 10
            self.tooltip_canvas.configure(width=width, height=height)
            self.tooltip_canvas.coords(
                self.tooltip_bg,
                *rounded_rect_points(0, 0, width - 1, height - 1, radius),
            )
            self.tooltip_canvas.coords(
                self.tooltip_sheen, radius, 1, width - radius, 1,
            )

    def update_countdowns(self):
        if not self.closing:
            self.render_countdowns()
            self.after(60000, self.update_countdowns)

    def hide_tooltip(self):
        if self.tooltip:
            self.tooltip.destroy()
            self.tooltip = None
            self.tooltip_canvas = None
            self.tooltip_bg = None
            self.tooltip_sheen = None
            self.tooltip_text = None

    def refresh(self):
        if self.refresh_after:
            self.after_cancel(self.refresh_after)
            self.refresh_after = None
        if self.refreshing or self.closing:
            return
        self.refreshing = True
        self.update_card_style()
        threading.Thread(target=self.refresh_worker, daemon=True).start()

    def refresh_worker(self):
        result = fetch_quotas()
        if not self.closing:
            self.after(0, lambda: self.apply_quotas(result))

    def apply_quotas(self, result):
        if result["codex"]:
            self.data["codex"] = result["codex"]
        if result["antigravity"]:
            self.data["antigravity"] = result["antigravity"]
        antigravity = self.data.get("antigravity") or {}
        self.rows["codex"].set_value(self.data.get("codex"))
        self.rows["five_hour"].set_value(antigravity.get("five_hour"))
        self.rows["weekly"].set_value(antigravity.get("weekly"))
        self.refreshing = False
        self.update_card_style()
        self.render_countdowns()
        self.refresh_after = self.after(REFRESH_MS, self.refresh)

    def close(self):
        self.closing = True
        if self.refresh_after:
            self.after_cancel(self.refresh_after)
        self.cancel_tooltip_timer()
        self.hide_tooltip()
        self.destroy()


def probe():
    result = fetch_quotas()
    normalized = {
        "codex_week": result["codex"],
        "antigravity_5h": result["antigravity"]["five_hour"] if result["antigravity"] else None,
        "antigravity_week": result["antigravity"]["weekly"] if result["antigravity"] else None,
        "errors": result["errors"],
    }
    print(json.dumps(normalized, indent=2))
    return 1 if result["errors"] else 0


def already_running():
    if sys.platform != "win32":
        return False
    import ctypes
    ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\AgentQuotaWidget")
    return ctypes.windll.kernel32.GetLastError() == 183


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args()
    if args.probe:
        raise SystemExit(probe())
    if already_running():
        return
    QuotaWidget().mainloop()


if __name__ == "__main__":
    main()
