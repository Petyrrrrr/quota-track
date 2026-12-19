# Agent Usage

See how much of your coding-agent quota is left at a glance.

| Agent | Windows shown | Source |
| --- | --- | --- |
| **Codex** | Weekly | `codex app-server` (`account/rateLimits/read`) |
| **Antigravity** | 5 hours, weekly | `agy usage --json` |
| **Kimi Code** | 5 hours, plus weekly or monthly depending on plan | `GET https://api.kimi.com/coding/v1/usages` |

- **macOS:** a menu bar icon. The menu shows the remaining percentage and reset countdown for each window.
- **Windows:** a small floating, draggable widget. Hover it for reset times; right-click it for the menu.

Quotas refresh every 5 minutes, or on demand with **Refresh Now**.

## Requirements

Set up whichever agents you use. Any that are missing just show as unavailable.

- **Codex:** the [Codex CLI](https://github.com/openai/codex) on your `PATH`, signed in.
- **Antigravity:** the `agy` CLI on your `PATH`, signed in.
- **Kimi Code:** the Kimi Code app or CLI, signed in. Credentials are read from `~/.kimi-code` (or `$KIMI_CODE_HOME`).

## Install

### macOS

```sh
./install.sh
```

The script does three things:
- copies the app to `~/Library/Application Support/AgentUsage` and creates a virtualenv there (using `/usr/bin/python3` by default; set `PYTHON=...` to override);
- builds `~/Applications/Agent Usage.app` with py2app;
- launches it.

Re-run it after pulling changes. To start the app at login, add it under **System Settings → General → Login Items**.

Why install instead of running from the checkout? macOS blocks apps launched from Finder from reading `~/Desktop`, `~/Documents` and `~/Downloads`. A real app bundle (rather than a script that runs `python`) is also what makes macOS list the app as "Agent Usage" in **System Settings → Menu Bar**.

To run straight from a checkout instead:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python agent_usage.py
```

### Windows

Needs Python 3.9+ with tkinter (the python.org installer includes it). There are no other dependencies.

```bat
pythonw agent_usage.py
```

## Check your quotas from the terminal

```sh
python3 agent_usage.py --probe
```

Prints every provider's quota as JSON. The exit status is non-zero if any provider failed.

## Troubleshooting

**The menu bar icon doesn't appear (macOS).**
- Check that **Agent Usage** is turned on in System Settings → Menu Bar.
- On MacBooks with a notch, a crowded menu bar hides new items behind the notch. Turn off a few other menu bar items. Once the icon is visible, ⌘-drag it further right.

**The app starts but shows errors.** Run the bundle's executable from Terminal to see its output:

```sh
"$HOME/Applications/Agent Usage.app/Contents/MacOS/Agent Usage"
```

**"Kimi sign-in expired".** Open Kimi Code and sign in again.

## How Kimi Code sign-in is handled

Kimi Code's access token lasts about 15 minutes. When it has expired, Agent Usage refreshes it:
- the same way Kimi Code does, with its public OAuth client and refresh token;
- while holding Kimi Code's own refresh lock (`~/.kimi-code/oauth/kimi-code.lock`);
- then writes the new token back to `~/.kimi-code/credentials/kimi-code.json`, atomically and with mode `0600`.

Because of this, the Kimi app and this widget keep sharing one valid sign-in instead of invalidating each other's tokens.

## Notes

This is an unofficial tool. It relies on undocumented CLI and API responses that may change without notice.

## Project layout

| File | Purpose |
| --- | --- |
| `agent_usage.py` | Entry point (`--probe` for JSON output) |
| `providers.py` | Quota fetchers for Codex, Antigravity and Kimi Code |
| `menu_bar.py` | macOS menu bar app (rumps) |
| `windows_widget.py` | Windows floating widget (tkinter) |
| `setup.py`, `install.sh` | macOS app bundle build and install |
| `icon.png` | Menu bar template icon |
