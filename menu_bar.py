"""macOS menu bar app (rumps)."""
import os
import threading
import time
from datetime import datetime

import rumps
from PyObjCTools import AppHelper

from providers import QUOTAS, fetch_quotas

REFRESH_SECONDS = 5 * 60
ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.png")


def percentage_label(reading):
    if not reading:
        return "Unavailable"
    return f"{round(reading['remaining'])}% remaining"


def countdown_label(reset_at, now=None):
    if not reset_at:
        return "Reset time unavailable"
    now = time.time() if now is None else now
    seconds = max(0, int(reset_at - now))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes = seconds // 60
    if days:
        return f"Resets in {days}d {hours}h"
    if hours:
        return f"Resets in {hours}h {minutes}m"
    return f"Resets in {minutes}m"


def ensure_cli_path():
    # Apps launched from Finder get a minimal PATH; add the usual CLI install
    # locations so the codex and agy commands can be found.
    extra = [os.path.expanduser("~/.local/bin"), "/opt/homebrew/bin", "/usr/local/bin"]
    current = os.environ.get("PATH", "").split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(extra + [p for p in current if p and p not in extra])


class QuotaMenuBarApp(rumps.App):
    def __init__(self):
        # Icon only (no text title) keeps the item narrow so it is less likely
        # to be pushed behind the notch on crowded MacBook menu bars.
        super().__init__("Agent Usage", icon=ICON, template=True, quit_button="Quit")
        self._icon_nsimage.setSize_((18, 18))
        self.data = {}
        self.refreshing = False

        self.rows = {}
        menu = []
        previous_provider = None
        for provider, window, label in QUOTAS:
            if previous_provider and provider != previous_provider:
                menu.append(None)
            previous_provider = provider
            value_item = rumps.MenuItem(f"{label} — Loading…")
            reset_item = rumps.MenuItem("Reset time unavailable")
            self.rows[(provider, window)] = (label, value_item, reset_item)
            menu.extend([value_item, reset_item])

        self.status_item = rumps.MenuItem("Fetching quotas…")
        self.refresh_item = rumps.MenuItem("Refresh Now", callback=self.refresh_clicked)
        self.menu = menu + [None, self.status_item, self.refresh_item]

    def run(self, **options):
        self.refresh()
        super().run(**options)

    def refresh_clicked(self, _sender):
        self.refresh()

    @rumps.timer(REFRESH_SECONDS)
    def refresh_timer(self, _sender):
        self.refresh()

    @rumps.timer(60)
    def countdown_timer(self, _sender):
        self.update_labels()

    def refresh(self):
        if self.refreshing:
            return
        self.refreshing = True
        self.refresh_item.set_callback(None)
        self.status_item.title = "Refreshing quotas…"
        threading.Thread(target=self.refresh_worker, daemon=True).start()

    def refresh_worker(self):
        result = fetch_quotas()
        AppHelper.callAfter(self.apply_quotas, result)

    def apply_quotas(self, result):
        # Keep the last good reading for a provider if this refresh failed.
        for provider in {provider for provider, _, _ in QUOTAS}:
            if result.get(provider):
                self.data[provider] = result[provider]
        self.refreshing = False
        self.refresh_item.set_callback(self.refresh_clicked)
        self.update_labels()
        if result["errors"]:
            self.status_item.title = "Updated with errors · " + "; ".join(result["errors"])
        else:
            updated = datetime.fromtimestamp(result["fetched_at"]).strftime("%H:%M")
            self.status_item.title = f"Updated at {updated}"

    def update_labels(self):
        for (provider, window), (label, value_item, reset_item) in self.rows.items():
            provider_data = self.data.get(provider)
            reading = (provider_data or {}).get(window)
            # Hide windows the provider's plan doesn't have.
            hidden = provider_data is not None and reading is None
            value_item._menuitem.setHidden_(hidden)
            reset_item._menuitem.setHidden_(hidden)
            loading = provider_data is None and self.refreshing
            value_item.title = f"{label} — {'Loading…' if loading else percentage_label(reading)}"
            reset_item.title = countdown_label((reading or {}).get("reset"))


def run_menu_bar():
    ensure_cli_path()
    QuotaMenuBarApp().run()
