"""
silicense_ctk.py — the registration window for customtkinter apps. Needs silicense.py beside it.
(PySide6 apps use silicense_qt.py instead.)

At startup, after the CTk root exists:

    root = ctk.CTk()
    root.withdraw()
    if enforce(LIC, APP_NAME, root, theme=THEME) is None:   # trial over and the user chose Quit
        root.destroy(); sys.exit(0)
    root.deiconify()

For a "Register…" button:

    LicenseDialog(LIC, APP_NAME, root, theme=THEME).show()

`theme` is optional: a dict with any of bg, card, input, border, text, muted, accent, accent_hover.
`messagebox` is optional: any object with showinfo / showwarning / askyesno(title, message, parent=...)
(defaults to tkinter.messagebox).
Set `silicense_ctk.WINDOW_HOOK = fn` to run fn(window) on every new window (e.g. dark title bar, app icon).
"""

from __future__ import annotations

import sys
import tkinter as tk
import tkinter.messagebox as _tkmb
import webbrowser

import customtkinter as ctk

from silicense import LicenseManager, LicenseStatus

DEFAULT_THEME = {
    "bg": "#16161e", "card": "#1f1f2b", "input": "#101018", "border": "#34344a",
    "text": "#ffffff", "muted": "#9a9ab0", "accent": "#3b82f6", "accent_hover": "#2f6ad0",
}
if sys.platform == "darwin":
    _FONT, _MONO = "Helvetica Neue", "Menlo"
elif sys.platform.startswith("win"):
    _FONT, _MONO = "Segoe UI", "Consolas"
else:
    _FONT, _MONO = "DejaVu Sans", "DejaVu Sans Mono"

WINDOW_HOOK = None   # optional fn(window), called for each window this module opens


def _busy(win, on):
    try:
        win.configure(cursor="watch" if on else "")
        win.update_idletasks()
    except tk.TclError:
        pass


class _Base:
    def __init__(self, parent, title, theme, messagebox):
        self.T = dict(DEFAULT_THEME, **(theme or {}))
        self.mb = messagebox or _tkmb
        root = parent.winfo_toplevel() if parent else tk._default_root
        self.win = ctk.CTkToplevel(root)
        self.win.withdraw()
        self.win.title(title)
        self.win.configure(fg_color=self.T["bg"])
        self.win.resizable(False, False)
        if root is not None and root.winfo_viewable():
            self.win.transient(root)
        self.win.protocol("WM_DELETE_WINDOW", self._cancel)
        self.result = False
        if WINDOW_HOOK:
            try:
                WINDOW_HOOK(self.win)
            except Exception:
                pass

    def _button(self, parent, text, cmd, primary=False, width=0):
        T = self.T
        kw = dict(fg_color=T["accent"], hover_color=T["accent_hover"], text_color="#ffffff") if primary else \
            dict(fg_color=T["card"], hover_color=T["border"], text_color=T["text"],
                 border_width=1, border_color=T["border"])
        return ctk.CTkButton(parent, text=text, command=cmd, height=32, corner_radius=4,
                             font=(_FONT, 12, "bold" if primary else "normal"),
                             **({"width": width} if width else {}), **kw)

    def _entry(self, parent, value="", placeholder=""):
        T = self.T
        e = ctk.CTkEntry(parent, height=32, corner_radius=4, font=(_FONT, 12), fg_color=T["input"],
                         border_color=T["border"], text_color=T["text"], placeholder_text=placeholder)
        if value:
            e.insert(0, value)
        return e

    def _textbox(self, parent, height=70):
        T = self.T
        return ctk.CTkTextbox(parent, height=height, corner_radius=4, font=(_MONO, 12), fg_color=T["input"],
                              border_color=T["border"], border_width=2, text_color=T["text"], wrap="char")

    def _label(self, parent, text, muted=False, size=12, bold=False, wrap=0):
        return ctk.CTkLabel(parent, text=text, text_color=self.T["muted" if muted else "text"],
                            font=(_FONT, size, "bold" if bold else "normal"), justify="left", anchor="w",
                            **({"wraplength": wrap} if wrap else {}))

    def _cancel(self):
        self.result = False
        self.win.destroy()

    def show(self) -> bool:
        w = self.win
        w.update_idletasks()
        parent = w.master
        try:
            if parent is not None and parent.winfo_viewable():
                x = parent.winfo_rootx() + (parent.winfo_width() - w.winfo_reqwidth()) // 2
                y = parent.winfo_rooty() + (parent.winfo_height() - w.winfo_reqheight()) // 3
            else:
                x = (w.winfo_screenwidth() - w.winfo_reqwidth()) // 2
                y = (w.winfo_screenheight() - w.winfo_reqheight()) // 3
            w.geometry(f"+{max(0, x)}+{max(0, y)}")
        except tk.TclError:
            pass
        w.deiconify()
        w.lift()
        w.focus_force()
        try:
            w.grab_set()
        except tk.TclError:
            pass
        w.wait_window()
        return self.result


class RequestDialog(_Base):
    """Ask the website for a registration code."""

    def __init__(self, lic: LicenseManager, app_name: str, parent=None, theme=None, messagebox=None, email=""):
        super().__init__(parent, f"{app_name} - Request a registration code", theme, messagebox)
        self.lic = lic
        body = ctk.CTkFrame(self.win, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=18)
        self._label(body, "Your code will be emailed to you and only works with this email address.",
                    muted=True, wrap=420).pack(anchor="w", pady=(0, 10))
        self._label(body, "Name").pack(anchor="w")
        self.name = self._entry(body)
        self.name.pack(fill="x", pady=(2, 8))
        self._label(body, "Email").pack(anchor="w")
        self.email = self._entry(body, email)
        self.email.pack(fill="x", pady=(2, 8))
        self._label(body, "Message (optional)").pack(anchor="w")
        self.msg = self._textbox(body, 64)
        self.msg.configure(font=(_FONT, 12), wrap="word")
        self.msg.pack(fill="x", pady=(2, 12))
        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x")
        self._button(row, "Cancel", self._cancel, width=90).pack(side="right")
        self._button(row, "Send request", self._send, primary=True, width=130).pack(side="right", padx=(0, 8))
        self.win.geometry("470x360")

    def _send(self):
        name, email = self.name.get().strip(), self.email.get().strip()
        if not name or "@" not in email:
            self.mb.showwarning(self.win.title(), "Please enter your name and a valid email address.", parent=self.win)
            return
        _busy(self.win, True)
        ok, msg = self.lic.request_license(name, email, self.msg.get("1.0", "end").strip())
        _busy(self.win, False)
        (self.mb.showinfo if ok else self.mb.showwarning)(self.win.title(), msg, parent=self.win)
        if ok:
            self.result = True
            self.win.destroy()


class LicenseDialog(_Base):
    def __init__(self, lic: LicenseManager, app_name: str, parent=None, theme=None, messagebox=None,
                 quit_label: str | None = None):
        super().__init__(parent, f"Register {app_name}", theme, messagebox)
        self.lic, self.app_name, self.theme = lic, app_name, theme
        st = lic.status()
        T = self.T

        body = ctk.CTkFrame(self.win, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=(18, 16))
        self._label(body, app_name, size=18, bold=True).pack(anchor="w")
        self._label(body, st.message, muted=not st.licensed, wrap=480).pack(anchor="w", pady=(2, 12))

        card = ctk.CTkFrame(body, fg_color=T["card"], corner_radius=6)
        card.pack(fill="x")
        self._label(card, "Email").grid(row=0, column=0, sticky="w", padx=(14, 10), pady=(14, 6))
        self.email = self._entry(card, st.email, "The email address your code was sent to")
        self.email.grid(row=0, column=1, sticky="ew", padx=(0, 14), pady=(14, 6))
        self._label(card, "Code").grid(row=1, column=0, sticky="nw", padx=(14, 10), pady=(6, 14))
        self.code = self._textbox(card, 66)
        self.code.grid(row=1, column=1, sticky="ew", padx=(0, 14), pady=(6, 14))
        card.grid_columnconfigure(1, weight=1)

        links = ctk.CTkFrame(body, fg_color="transparent")
        links.pack(fill="x", pady=(12, 0))
        if lic.buy_url:
            self._button(links, lic.buy_label, lambda: webbrowser.open(lic.buy_url)).pack(side="left", padx=(0, 6))
        if lic.server_url:
            self._button(links, "Request a code…", self._request).pack(side="left", padx=(0, 6))
            self._button(links, "Lost your code?", self._lost).pack(side="left", padx=(0, 6))
        self._button(links, "Paste", self._paste, width=70).pack(side="left")

        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", pady=(14, 0))
        if quit_label is None:
            quit_label = {"trial": f"Continue trial ({st.days_left} day{'s' if st.days_left != 1 else ''} left)",
                          "licensed": "Close"}.get(st.state, "Quit")
        self._button(row, quit_label, self._cancel).pack(side="right")
        self._button(row, "Register", self._register, primary=True, width=110).pack(side="right", padx=(0, 8))
        if st.licensed:
            self._button(row, "Remove registration", self._unregister).pack(side="left")
        self.win.bind("<Return>", lambda e: self._register() if e.widget is not self.code._textbox else None)

    def _paste(self):
        try:
            text = self.win.clipboard_get().strip()
        except tk.TclError:
            return
        self.code.delete("1.0", "end")
        self.code.insert("1.0", text)

    def _register(self):
        _busy(self.win, True)
        ok, msg = self.lic.activate(self.email.get(), self.code.get("1.0", "end"))
        _busy(self.win, False)
        if ok:
            self.mb.showinfo(self.win.title(), f"{msg}\n\n{self.lic.status().message}", parent=self.win)
            self.result = True
            self.win.destroy()
        else:
            self.mb.showwarning(self.win.title(), msg, parent=self.win)

    def _unregister(self):
        if self.mb.askyesno(self.win.title(), "Remove the registration from this computer?", parent=self.win):
            self.lic.deactivate()
            self._cancel()

    def _request(self):
        self.win.grab_release()
        RequestDialog(self.lic, self.app_name, self.win, self.theme, self.mb, self.email.get().strip()).show()
        try:
            self.win.grab_set()
        except tk.TclError:
            pass

    def _lost(self):
        email = self.email.get().strip()
        if "@" not in email:
            self.mb.showinfo(self.win.title(), "Type your email address in the Email box first.", parent=self.win)
            return
        _busy(self.win, True)
        ok, msg = self.lic.resend_codes(email)
        _busy(self.win, False)
        (self.mb.showinfo if ok else self.mb.showwarning)(self.win.title(), msg, parent=self.win)


def enforce(lic: LicenseManager, app_name: str, root, theme=None, messagebox=None,
            nag_during_trial: bool = True) -> LicenseStatus | None:
    """Call once at startup. Returns the status the app should run with, or None if it should exit."""
    lic.recheck_in_background()
    st = lic.status()
    if st.licensed:
        return st
    if st.state == "trial":
        if nag_during_trial:
            LicenseDialog(lic, app_name, root, theme, messagebox).show()
        return lic.status()
    while True:   # trial over, or a timed license ran out: registering is the only way on
        if not LicenseDialog(lic, app_name, root, theme, messagebox).show():
            return None
        st = lic.status()
        if st.allowed:
            return st
