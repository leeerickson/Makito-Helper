"""Shared look-and-feel pieces for Makito Helper.

- dark_titlebar(): dark Windows title bar (Windows 10 / 11, no extra packages)
- Icons: Lucide icons bundled as PNGs (assets/icons)
- ThemedDialog + `dialogs`: dark pop-ups that replace the white Windows message boxes
- Tooltip: hover help for any widget (or rows of a list)
- Toast: small notice in the corner that fades away by itself
"""
import os
import sys
import tkinter as tk

import customtkinter as ctk
from PIL import Image

THEME = {}          # filled in by makito_helper (same dict object as its THEME)
if sys.platform == "darwin":
    FONT, MONO = "Helvetica Neue", "Menlo"
elif sys.platform.startswith("win"):
    FONT, MONO = "Segoe UI", "Consolas"
else:
    FONT, MONO = "DejaVu Sans", "DejaVu Sans Mono"
_base_dir = os.path.dirname(os.path.abspath(__file__))


def resource_path(rel):
    base = getattr(sys, "_MEIPASS", _base_dir)
    return os.path.join(base, rel)


# ---- window chrome ---------------------------------------------------------
def load_fonts():
    """Make the bundled Inter fonts available to this process (Windows, private)."""
    folder = resource_path(os.path.join("assets", "fonts"))
    if not os.path.isdir(folder):
        return False
    files = [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(".ttf")]
    if sys.platform.startswith("win"):
        try:
            import ctypes
            FR_PRIVATE = 0x10
            for f in files:
                ctypes.windll.gdi32.AddFontResourceExW(f, FR_PRIVATE, 0)
            return True
        except Exception:
            return False
    return False


def dark_titlebar(window, caption=None):
    """Ask Windows to draw this window's title bar dark (and in our colour on Win 11)."""
    if not sys.platform.startswith("win"):
        return
    if getattr(window, "_hold_titlebar", False):
        # The main window is still hidden behind the startup splash: the withdraw /
        # deiconify below would show it half-built, so try again once it's shown.
        window.after(150, lambda: dark_titlebar(window, caption))
        return
    try:
        import ctypes
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        on = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (newer / older Windows 10)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on), 4) == 0:
                break
        caption = caption or THEME.get("bg", "#23213d")
        r, g, b = (int(caption[i:i + 2], 16) for i in (1, 3, 5))
        color = ctypes.c_int(r | (g << 8) | (b << 16))  # COLORREF 0x00BBGGRR
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(color), 4)  # Win 11
        # nudge Windows to repaint the frame
        window.withdraw()
        window.deiconify()
    except Exception:
        pass


_app_icon_img = None


def set_app_icon(window):
    """Window / taskbar icon (CustomTkinter would otherwise show its own)."""
    try:
        if sys.platform.startswith("win"):
            window.iconbitmap(resource_path(os.path.join("assets", "app_icon.ico")))
        else:
            # Load once and register as the default for every window: creating and
            # registering a new image for each popup leaked ~300 KB per window.
            global _app_icon_img
            if _app_icon_img is None:
                _app_icon_img = tk.PhotoImage(
                    file=resource_path(os.path.join("assets", "app_icon.png")))
                window.iconphoto(True, _app_icon_img)
    except Exception:
        pass


def style_window(window):
    """App icon + dark title bar for a CTk / CTkToplevel window."""
    set_app_icon(window)
    window.after(260, lambda: set_app_icon(window))  # CTkToplevel resets it at ~200 ms
    window.after(10, lambda: dark_titlebar(window))


# ---- icons -------------------------------------------------------------------
_icon_cache = {}


THEMED_ICON = {"accent": "accent", "navy": "accent_text"}   # follow the current theme


def _icon_image(name, color):
    """PIL image of a bundled icon. 'accent' / 'navy' (and any '#rrggbb') are tinted from
    the white icon at run time so they match whichever theme is active."""
    hexcol = THEME.get(THEMED_ICON[color]) if color in THEMED_ICON else None
    if color.startswith("#"):
        hexcol = color
    if hexcol:
        white = Image.open(resource_path(os.path.join("assets", "icons", f"{name}_white.png")))
        white = white.convert("RGBA")
        rgb = tuple(int(hexcol[i:i + 2], 16) for i in (1, 3, 5))
        img = Image.new("RGBA", white.size, rgb + (0,))
        img.putalpha(white.getchannel("A"))
        return img
    return Image.open(resource_path(os.path.join("assets", "icons", f"{name}_{color}.png")))


def wordmark(file, height, color):
    """CTkImage of a logo in assets/, recoloured (keeps its alpha), e.g. a white wordmark."""
    key = ("wordmark", file, height, color)
    if key not in _icon_cache:
        try:
            src = Image.open(resource_path(os.path.join("assets", file))).convert("RGBA")
            rgb = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
            img = Image.new("RGBA", src.size, rgb + (0,))
            img.putalpha(src.getchannel("A"))
            w = int(src.width * height / src.height)
            _icon_cache[key] = ctk.CTkImage(img, size=(w, height))
        except Exception:
            _icon_cache[key] = None
    return _icon_cache[key]


def icon(name, color="white", size=16):
    """CTkImage of a bundled Lucide icon, e.g. icon("power", "white")."""
    key = (name, color, size, THEME.get("accent"))
    if key not in _icon_cache:
        try:
            img = _icon_image(name, color)
            _icon_cache[key] = ctk.CTkImage(light_image=img, dark_image=img, size=(size, size))
        except Exception:
            _icon_cache[key] = None
    return _icon_cache[key]


def tk_icon(name, color="white", size=16):
    """Plain tk.PhotoImage (for tk.Menu items)."""
    key = ("tk", name, color, size, THEME.get("accent"))
    if key not in _icon_cache:
        try:
            from PIL import ImageTk
            img = _icon_image(name, color)
            _icon_cache[key] = ImageTk.PhotoImage(img.resize((size, size), Image.LANCZOS))
        except Exception:
            _icon_cache[key] = None
    return _icon_cache[key]


# ---- themed dialogs ----------------------------------------------------------
KIND_ICON = {"info": ("info", "accent"), "warning": ("triangle-alert", "amber"),
             "error": ("circle-x", "red"), "question": ("info", "accent"),
             "danger": ("triangle-alert", "red"), "success": ("circle-check", "green")}


class ThemedDialog:
    """A dark, modal pop-up: icon, title, optional subtitle, text, monospace lines,
    optional password field and any buttons. show() returns the clicked button's value."""

    def __init__(self, parent, app_name, message, title=None, subtitle=None, kind="info",
                 buttons=(("OK", True, "primary"),), mono=None, entry=False, default=None,
                 cancel_value=None, entry_show="\u2022", entry_label=None, entry_required=False):
        T = THEME
        self.value = cancel_value
        self.cancel_value = cancel_value
        root = parent.winfo_toplevel() if parent else tk._default_root
        self.win = ctk.CTkToplevel(root)
        self.win.withdraw()
        self.win.title(app_name)
        self.win.configure(fg_color=T["bg"])
        self.win.resizable(False, False)
        self.win.transient(root)
        style_window(self.win)

        body = ctk.CTkFrame(self.win, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=(20, 14))
        ic = KIND_ICON.get(kind, KIND_ICON["info"])
        img = icon(ic[0], ic[1], 30)
        if img:
            ctk.CTkLabel(body, image=img, text="", width=34).pack(side="left", anchor="n",
                                                                  padx=(0, 14))
        txt = ctk.CTkFrame(body, fg_color="transparent")
        txt.pack(side="left", fill="both", expand=True)
        # When no explicit title: use the first line of the message as the title.
        lines = (message or "").split("\n")
        if title is None and len(lines) > 1 and len(lines[0]) <= 70 and lines[1] == "":
            title, message = lines[0], "\n".join(lines[2:])
        if title:
            ctk.CTkLabel(txt, text=title, font=(FONT, 14, "bold"), text_color=T["text"],
                         anchor="w", justify="left", wraplength=400).pack(anchor="w")
        if subtitle:
            ctk.CTkLabel(txt, text=subtitle, font=(FONT, 12), text_color=T["muted"],
                         anchor="w", justify="left", wraplength=400).pack(anchor="w")
        for label, value in (mono or []):
            row = ctk.CTkFrame(txt, fg_color="transparent")
            row.pack(anchor="w", pady=(6 if label == mono[0][0] else 0, 0))
            ctk.CTkLabel(row, text=label, font=(FONT, 12), text_color=T["text"], width=48,
                         anchor="w").pack(side="left")
            ctk.CTkLabel(row, text=value, font=(MONO, 12), text_color=T["body"]).pack(side="left")
        if message:
            ctk.CTkLabel(txt, text=message, font=(FONT, 12),
                         text_color=T["muted"] if (title or mono) else T["text"],
                         anchor="w", justify="left", wraplength=400).pack(anchor="w",
                                                                           pady=(8 if title else 0, 0))
        self.entry = None
        self.entry_required = entry_required
        if entry:
            if entry_label:
                ctk.CTkLabel(txt, text=entry_label, font=(FONT, 11), text_color=T["muted"],
                             anchor="w").pack(anchor="w", pady=(10, 0))
            self.entry_var = tk.StringVar()
            self.entry = ctk.CTkEntry(txt, textvariable=self.entry_var, show=entry_show, height=34,
                                      width=300, corner_radius=3, border_width=1,
                                      fg_color=T["input"], border_color=T["border"],
                                      text_color=T["text"], font=(FONT, 13))
            self.entry.pack(anchor="w", pady=(4 if entry_label else 10, 0))

        bar = ctk.CTkFrame(self.win, fg_color="transparent")
        bar.pack(fill="x", padx=22, pady=(0, 18))
        self.default_btn = None
        for text, value, style in reversed(list(buttons)):
            colors = {"primary": dict(fg_color=T.get("accent_fill", T["accent"]),
                                      hover_color=T.get("accent_fill_hover", T["accent_hover"]),
                                      text_color=T["accent_text"], border_width=0),
                      "danger": dict(fg_color=T["error"], hover_color=T.get("danger_hover", "#e0485a"),
                                     text_color="#FFFFFF", border_width=0)}.get(
                style, dict(fg_color=T["control"], hover_color=T.get("hover", "#38345c"), border_width=1,
                            border_color=T["bezel"], text_color=T["text"]))
            b = ctk.CTkButton(bar, text=text, height=32, corner_radius=6, font=(FONT, 12,
                              "bold" if style in ("primary", "danger") else "normal"),
                              command=lambda v=value: self.close(v), **colors)
            b.pack(side="right", padx=(8, 0))
            if value == default or (default is None and style in ("primary", "danger")):
                self.default_btn = value
        self.win.bind("<Return>", lambda e: self.close(
            self.default_btn if self.default_btn is not None else buttons[-1][1]))
        self.win.bind("<Escape>", lambda e: self.close(self.cancel_value))
        self.win.protocol("WM_DELETE_WINDOW", lambda: self.close(self.cancel_value))

    def close(self, value):
        if (value and self.entry is not None and self.entry_required
                and not self.entry_var.get().strip()):
            self.entry.configure(border_color=THEME["error"])   # a reason is required
            self.entry.focus_set()
            return
        self.value = value
        if self.entry is not None:
            self.text = self.entry_var.get() if value else None
        self.win.grab_release()
        self.win.destroy()

    def show(self):
        w = self.win
        w.update_idletasks()
        parent = w.master
        try:
            x = parent.winfo_rootx() + (parent.winfo_width() - w.winfo_reqwidth()) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - w.winfo_reqheight()) // 3
            w.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        except Exception:
            pass
        w.deiconify()
        w.lift()
        w.after(50, lambda: (w.grab_set(), (self.entry or w).focus_force()))
        w.wait_window()
        return self.value


class Dialogs:
    """Drop-in for tkinter.messagebox (showinfo, askyesno, ...) using ThemedDialog."""

    def __init__(self, app_name="Makito Helper"):
        self.app_name = app_name

    def _show(self, msg, kind, buttons, parent=None, cancel=None, **kw):
        return ThemedDialog(parent, self.app_name, msg, kind=kind, buttons=buttons,
                            cancel_value=cancel, **kw).show()

    def showinfo(self, title, msg, parent=None, **kw):
        return self._show(msg, "info", (("OK", True, "primary"),), parent, True)

    def showwarning(self, title, msg, parent=None, **kw):
        return self._show(msg, "warning", (("OK", True, "primary"),), parent, True)

    def showerror(self, title, msg, parent=None, **kw):
        return self._show(msg, "error", (("OK", True, "primary"),), parent, True)

    def askyesno(self, title, msg, parent=None, yes="Yes", no="No", danger=False, **kw):
        kind = "danger" if danger else ("warning" if kw.get("icon") == "warning" else "question")
        return bool(self._show(msg, kind, ((no, False, "secondary"),
                                           (yes, True, "danger" if danger else "primary")),
                               parent, False))

    def askyesnocancel(self, title, msg, parent=None, yes="Yes", no="No", **kw):
        return self._show(msg, "question", (("Cancel", None, "secondary"), (no, False, "secondary"),
                                            (yes, True, "primary")), parent, None)

    def askpassword(self, title, msg, parent=None, **kw):
        d = ThemedDialog(parent, self.app_name, msg, kind="question", entry=True,
                         buttons=(("Skip", False, "secondary"), ("OK", True, "primary")),
                         cancel_value=False)
        d.show()
        return getattr(d, "text", None) or None

    def custom(self, parent=None, **kw):
        return ThemedDialog(parent, self.app_name, **kw).show()


# ---- tooltip -----------------------------------------------------------------
class Tooltip:
    """Hover help. text may be a string or a function(event) -> str|None (for lists)."""

    def __init__(self, widget, text, delay=450):
        self.widget, self.text, self.delay = widget, text, delay
        self.tip = self.job = None
        self.last = None
        widget.bind("<Enter>", self.schedule, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")
        if callable(text):
            widget.bind("<Motion>", self.motion, add="+")

    def motion(self, event):
        t = self.text(event)
        if t != self.last:
            self.hide()
            self.last = t
            if t:
                self.schedule(event)

    def schedule(self, event=None):
        self.cancel()
        self.job = self.widget.after(self.delay, lambda: self.show(event))

    def cancel(self):
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None

    def show(self, event=None):
        text = self.text(event) if callable(self.text) else self.text
        if not text:
            return
        T = THEME
        x = self.widget.winfo_pointerx() + 14
        y = self.widget.winfo_pointery() + 18
        self.tip = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.attributes("-topmost", True)
        tw.configure(bg=T["border"])
        tk.Label(tw, text=text, justify="left", bg=T["lavender"], fg=T["text"],
                 font=(FONT, 9), padx=9, pady=6, wraplength=280).pack(padx=1, pady=1)
        tw.wm_geometry(f"+{x}+{y}")

    def hide(self, event=None):
        self.cancel()
        if self.tip:
            self.tip.destroy()
            self.tip = None
        if event is not None and event.type == tk.EventType.Leave:
            self.last = None


# ---- toast -------------------------------------------------------------------
class Toast:
    """Small notice in the bottom-right corner; disappears after a few seconds."""

    def __init__(self, root):
        self.root = root
        self.frame = None
        self.job = None

    def show(self, title, detail="", kind="success", seconds=5):
        T = THEME
        self.hide()
        accent = {"success": T["ok"], "info": T["accent"], "warning": T["busy"],
                  "error": T["error"]}.get(kind, T["ok"])
        f = self.frame = ctk.CTkFrame(self.root, fg_color=T["control"], corner_radius=10,
                                      border_width=1, border_color=T["bezel"])
        tk.Frame(f, bg=accent, width=3).pack(side="left", fill="y")
        ic = {"success": ("circle-check", "green"), "info": ("info", "accent"),
              "warning": ("triangle-alert", "amber"), "error": ("circle-x", "red")}[kind]
        img = icon(*ic, 18)
        if img:
            ctk.CTkLabel(f, image=img, text="", width=22).pack(side="left", padx=(10, 4), pady=10,
                                                               anchor="n")
        txt = ctk.CTkFrame(f, fg_color="transparent")
        txt.pack(side="left", padx=(4, 6), pady=8)
        ctk.CTkLabel(txt, text=title, font=(FONT, 12, "bold"), text_color=T["text"],
                     anchor="w", justify="left", wraplength=280).pack(anchor="w")
        if detail:
            ctk.CTkLabel(txt, text=detail, font=(FONT, 11), text_color=T["muted"], anchor="w",
                         justify="left", wraplength=280).pack(anchor="w")
        close = ctk.CTkButton(f, text="", image=icon("x", "muted", 12), width=20, height=20,
                              fg_color="transparent", hover_color=T["border"], command=self.hide)
        close.pack(side="right", padx=(0, 8), pady=8, anchor="n")
        f.place(relx=1.0, rely=1.0, x=-16, y=-52, anchor="se")
        f.lift()
        self.job = self.root.after(int(seconds * 1000), self.hide)

    def hide(self):
        if self.job:
            self.root.after_cancel(self.job)
            self.job = None
        if self.frame:
            self.frame.destroy()
            self.frame = None
