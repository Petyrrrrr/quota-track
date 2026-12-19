"""Floating desktop widget for Windows (tkinter)."""
import math
import sys
import threading
import time
import tkinter as tk

from providers import QUOTAS, fetch_quotas

REFRESH_MS = 5 * 60 * 1000
WIDGET_WIDTH = 128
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

# (provider, agent label, [(window, window label), ...]). A row shows the first
# window the provider reports, so plans with different limits share a row.
WIDGET_ROWS = [
    ("codex", "CDX", [("weekly", "WEEK")]),
    ("antigravity", "AGY", [("five_hour", "5 HRS")]),
    ("antigravity", "AGY", [("weekly", "WEEK")]),
    ("kimi", "KIMI", [("five_hour", "5 HRS")]),
    ("kimi", "KIMI", [("weekly", "WEEK"), ("monthly", "MONTH")]),
]
ROW_SPACING = 24
GROUP_SPACING = 26
LABELS = {(provider, window): label for provider, window, label in QUOTAS}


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

    def __init__(self, canvas, provider, agent, windows, text_y):
        self.canvas = canvas
        self.provider = provider
        self.windows = windows
        self.window = windows[0][0]
        self.bar_y = text_y + 9
        self.remaining = None

        canvas.create_text(
            self.BAR_LEFT, text_y, text=agent, anchor="w",
            fill=TEXT, font=("Segoe UI Bold", 8),
        )
        self.window_item = canvas.create_text(
            41, text_y, text=windows[0][1], anchor="w",
            fill=MUTED, font=("Segoe UI Semibold", 8),
        )
        self.value_item = canvas.create_text(
            self.BAR_RIGHT, text_y, text="--", anchor="e",
            fill=MUTED, font=("Segoe UI Bold", 9),
        )
        canvas.create_rectangle(
            self.BAR_LEFT, self.bar_y, self.BAR_RIGHT, self.bar_y + self.BAR_HEIGHT,
            fill=TRACK, outline="",
        )
        self.fill_item = canvas.create_rectangle(
            self.BAR_LEFT, self.bar_y, self.BAR_LEFT, self.bar_y + self.BAR_HEIGHT,
            fill=TRACK, outline="", state="hidden",
        )

    def reading(self, data):
        return ((data.get(self.provider) or {}).get(self.window))

    def update(self, data):
        provider_data = data.get(self.provider) or {}
        for window, label in self.windows:
            if window in provider_data:
                self.window = window
                self.canvas.itemconfigure(self.window_item, text=label)
                break
        reading = self.reading(data)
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
        self.data = {}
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

        # Lay out rows, with a divider between providers.
        layout = []
        dividers = []
        text_y = 14
        for index, (provider, agent, windows) in enumerate(WIDGET_ROWS):
            if index:
                new_group = provider != WIDGET_ROWS[index - 1][0]
                if new_group:
                    dividers.append(text_y + 15)
                text_y += GROUP_SPACING if new_group else ROW_SPACING
            layout.append((provider, agent, windows, text_y))
        height = text_y + 19

        self.canvas = tk.Canvas(
            self, width=WIDGET_WIDTH, height=height,
            bg=CHROMA_KEY, highlightthickness=0, bd=0,
        )
        self.canvas.pack(fill="both", expand=True)
        self.card_bg = self.canvas.create_polygon(
            rounded_rect_points(0, 0, WIDGET_WIDTH - 1, height - 1, CORNER_RADIUS),
            fill=SURFACE, outline=BORDER, width=1,
        )
        self.top_sheen = self.canvas.create_line(
            CORNER_RADIUS, 1, WIDGET_WIDTH - CORNER_RADIUS, 1,
            fill=TOP_HIGHLIGHT, width=1,
        )
        for y in dividers:
            self.canvas.create_line(11, y, WIDGET_WIDTH - 11, y, fill=DIVIDER, width=1)
        self.rows = [QuotaRow(self.canvas, *spec) for spec in layout]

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
        self.geometry(f"{WIDGET_WIDTH}x{height}+{self.winfo_screenwidth() - 152}+60")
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
            lines = []
            for row in self.rows:
                reading = row.reading(self.data) or {}
                name = LABELS.get((row.provider, row.window), row.provider)
                lines.append(reset_label(name, reading.get("reset")))
            self.tooltip_canvas.itemconfigure(self.tooltip_text, text="\n".join(lines))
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
        # Keep the last good reading for a provider if this refresh failed.
        for row in self.rows:
            if result.get(row.provider):
                self.data[row.provider] = result[row.provider]
        for row in self.rows:
            row.update(self.data)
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


def already_running():
    if sys.platform != "win32":
        return False
    import ctypes
    ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\AgentQuotaWidget")
    return ctypes.windll.kernel32.GetLastError() == 183


def run_widget():
    if already_running():
        return
    QuotaWidget().mainloop()
