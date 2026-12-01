"""Makito Helper - turn the HTTP web UI of a Haivision Makito on and off over SSH."""
import json
import os
import sys
import threading
import tkinter as tk
import webbrowser
from tkinter import messagebox

import customtkinter as ctk
from PIL import Image

from makito_ssh import MakitoError, run_commands, wait_for_port

APP_NAME = "Makito Helper"

DEFAULT_CONFIG = {
    "last_ip": "",
    "username": "admin",
    "ssh_port": 22,
    # CLI commands sent after login. Edit makito_helper.json to change them
    # if your firmware uses different syntax.
    "http_on_commands": ["service http start"],
    "http_off_commands": ["service http stop"],
    "web_url": "http://{ip}/",
}


def _config_path():
    base = os.path.dirname(sys.executable if getattr(sys, "frozen", False)
                           else os.path.abspath(__file__))
    return os.path.join(base, "makito_helper.json")


def resource_path(rel):
    """Path to a bundled file, both from source and inside the PyInstaller exe."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(_config_path(), encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    try:
        with open(_config_path(), "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except OSError:
        pass  # e.g. running from a read-only folder; not fatal


# ---- Colors -------------------------------------------------------------
# Change these to match your brand. Every color in the window comes from here.
THEME = {
    # Sampled from haivision.com
    "bg": "#0B1218",          # window background (site hero)
    "header": "#101920",      # top bar (site nav)
    "card": "#16222C",        # panel behind the inputs
    "input": "#0B1218",       # input box fill
    "border": "#2C3A46",      # input/outline borders
    "divider": "#4D585A",     # thin line under the header (site nav divider)
    "text": "#FFFFFF",        # main text
    "muted": "#8FA0AD",       # labels, hints
    "accent": "#00A2E0",      # primary button / logo blue
    "accent_hover": "#0087BC",
    "ok": "#22C55E",          # status dot: HTTP on
    "busy": "#F59E0B",        # status dot: working
    "error": "#EF4444",       # status dot: error
    "idle": "#64748B",        # status dot: idle
}
FONT = "Segoe UI"
MONO = "Consolas"


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.http_on_ip = None  # IP where we turned HTTP on this session
        self.busy = False
        T = THEME

        root.title(APP_NAME)
        root.geometry("560x600")
        root.minsize(500, 540)
        root.configure(fg_color=T["bg"])
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        # Header bar
        header = ctk.CTkFrame(root, fg_color=T["header"], corner_radius=0, height=72)
        header.pack(fill="x")
        header.pack_propagate(False)
        try:
            logo = Image.open(resource_path(os.path.join("assets", "haivision_logo.png")))
            h = 24
            self.logo_img = ctk.CTkImage(logo, size=(round(logo.width * h / logo.height), h))
            ctk.CTkLabel(header, image=self.logo_img, text="").pack(
                side="left", padx=(20, 16))
            tk.Frame(header, bg=T["divider"], width=1).pack(
                side="left", fill="y", pady=18)
        except Exception:
            pass  # logo missing - header still works without it
        htxt = ctk.CTkFrame(header, fg_color="transparent")
        htxt.pack(side="left", padx=16, pady=12)
        ctk.CTkLabel(htxt, text="MAKITO HELPER", text_color=T["text"],
                     font=(FONT, 16, "bold")).pack(anchor="w")
        ctk.CTkLabel(htxt, text="Enable the Makito web interface over SSH",
                     text_color=T["muted"], font=(FONT, 12)).pack(anchor="w")
        ctk.CTkFrame(root, fg_color=T["divider"], height=1, corner_radius=0
                     ).pack(fill="x")

        body = ctk.CTkFrame(root, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=20, pady=18)

        # Connection card
        card = ctk.CTkFrame(body, fg_color=T["card"], corner_radius=6)
        card.pack(fill="x")
        card.columnconfigure(0, weight=1)
        card.columnconfigure(1, weight=1)

        def field(label, row, col, colspan=1, **kw):
            ctk.CTkLabel(card, text=label, text_color=T["muted"],
                         font=(FONT, 12)).grid(row=row, column=col, columnspan=colspan,
                                               sticky="w", padx=16, pady=(14 if row == 0 else 6, 2))
            e = ctk.CTkEntry(card, height=38, corner_radius=3, border_width=1,
                             fg_color=T["input"], border_color=T["border"],
                             text_color=T["text"], font=(FONT, 14), **kw)
            e.grid(row=row + 1, column=col, columnspan=colspan, sticky="ew", padx=16)
            return e

        self.ip = tk.StringVar(value=self.cfg.get("last_ip", ""))
        self.user = tk.StringVar(value=self.cfg.get("username", "admin"))
        self.pw = tk.StringVar()
        ip_entry = field("Makito IP address", 0, 0, colspan=2, textvariable=self.ip,
                         placeholder_text="e.g. 192.168.1.50")
        field("Username", 2, 0, textvariable=self.user)
        self.pw_entry = field("Password", 2, 1, textvariable=self.pw, show="\u2022")
        self.show_pw = tk.BooleanVar()
        ctk.CTkCheckBox(card, text="Show password", variable=self.show_pw,
                        font=(FONT, 12), text_color=T["muted"],
                        checkbox_width=18, checkbox_height=18, corner_radius=4,
                        border_width=1, border_color=T["border"],
                        fg_color=T["accent"], hover_color=T["accent_hover"],
                        command=lambda: self.pw_entry.configure(
                            show="" if self.show_pw.get() else "\u2022")
                        ).grid(row=4, column=1, sticky="w", padx=16, pady=(8, 16))

        # Buttons
        btns = ctk.CTkFrame(body, fg_color="transparent")
        btns.pack(fill="x", pady=(16, 0))
        btns.columnconfigure(0, weight=3)
        btns.columnconfigure(1, weight=1)
        self.open_btn = ctk.CTkButton(
            btns, text="Enable HTTP & Open Web UI", height=44, corner_radius=2,
            font=(FONT, 14, "bold"), fg_color=T["accent"], hover_color=T["accent_hover"],
            text_color="#FFFFFF", text_color_disabled="#D9D9D9", command=self.on_open)
        self.open_btn.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.exit_btn = ctk.CTkButton(
            btns, text="Exit", height=44, corner_radius=2, font=(FONT, 14),
            fg_color="transparent", border_width=1, border_color=T["border"],
            hover_color=T["card"], text_color=T["text"], command=self.on_exit)
        self.exit_btn.grid(row=0, column=1, sticky="ew")

        # Status line with colored dot
        st = ctk.CTkFrame(body, fg_color="transparent")
        st.pack(fill="x", pady=(16, 6))
        self.dot = ctk.CTkLabel(st, text="\u25CF", font=(FONT, 16),
                                text_color=T["idle"], width=18)
        self.dot.pack(side="left")
        self.status = tk.StringVar(value="Ready. Enter the IP address and password.")
        ctk.CTkLabel(st, textvariable=self.status, text_color=T["text"],
                     font=(FONT, 13)).pack(side="left", padx=(6, 0))

        # Log
        ctk.CTkLabel(body, text="ACTIVITY LOG", text_color=T["muted"],
                     font=(FONT, 11, "bold")).pack(anchor="w", pady=(6, 4))
        self.log_box = ctk.CTkTextbox(body, corner_radius=4, border_width=1,
                                      border_color=T["border"], fg_color=T["header"],
                                      text_color="#B8C4D6", font=(MONO, 12),
                                      state="disabled", wrap="word")
        self.log_box.pack(fill="both", expand=True)

        root.bind("<Return>", lambda e: self.on_open())
        (self.pw_entry if self.ip.get() else ip_entry).focus_set()

    # ---- helpers -------------------------------------------------------
    def log(self, msg):
        def append():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", msg + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        self.root.after(0, append)

    def set_status(self, msg, kind="busy"):
        """kind: idle | busy | ok | error - sets the dot color."""
        def apply():
            self.status.set(msg)
            self.dot.configure(text_color=THEME[kind])
        self.root.after(0, apply)

    def set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.open_btn.configure(state=state)
        self.exit_btn.configure(state=state)
        self.root.configure(cursor="watch" if busy else "")

    def inputs(self):
        ip = self.ip.get().strip()
        if not ip:
            messagebox.showwarning(APP_NAME, "Please enter the Makito IP address.")
            return None
        if not self.pw.get():
            messagebox.showwarning(APP_NAME, "Please enter the password.")
            return None
        return ip, self.user.get().strip() or "admin", self.pw.get()

    def run_in_background(self, work, done):
        self.set_busy(True)

        def target():
            try:
                result, err = work(), None
            except MakitoError as exc:
                result, err = None, str(exc)
            except Exception as exc:  # unexpected - still report it
                result, err = None, f"Unexpected error: {exc}"
            self.root.after(0, lambda: (self.set_busy(False), done(result, err)))

        threading.Thread(target=target, daemon=True).start()

    # ---- actions -------------------------------------------------------
    def on_open(self):
        if self.busy:
            return
        vals = self.inputs()
        if not vals:
            return
        ip, user, pw = vals
        self.cfg["last_ip"], self.cfg["username"] = ip, user
        save_config(self.cfg)
        url = self.cfg["web_url"].format(ip=ip)

        def work():
            self.set_status(f"Turning HTTP on at {ip} ...")
            run_commands(ip, user, pw, self.cfg["http_on_commands"],
                         port=int(self.cfg["ssh_port"]), log=self.log)
            self.http_on_ip = ip
            self.set_status("Waiting for the web server to come up ...")
            if not wait_for_port(ip, 80, timeout=20):
                self.log("Port 80 did not respond yet; opening the browser anyway.")

        def done(_, err):
            if err:
                self.set_status("Failed. See the log for details.", "error")
                self.log("ERROR: " + err)
                messagebox.showerror(APP_NAME, err)
                return
            self.log(f"Opening {url}")
            webbrowser.open(url)
            self.set_status("HTTP is ON. Click Exit when you are done.", "ok")

        self.run_in_background(work, done)

    def turn_off_then_quit(self):
        ip = self.http_on_ip or self.ip.get().strip()
        vals = self.inputs()
        if not vals:
            return
        _, user, pw = vals

        def work():
            self.set_status(f"Turning HTTP off at {ip} ...")
            run_commands(ip, user, pw, self.cfg["http_off_commands"],
                         port=int(self.cfg["ssh_port"]), log=self.log)

        def done(_, err):
            if err:
                self.set_status("Could not turn HTTP off.", "error")
                self.log("ERROR: " + err)
                if messagebox.askyesno(
                        APP_NAME,
                        f"{err}\n\nHTTP may still be ON. Quit anyway?"):
                    self.root.destroy()
                return
            self.http_on_ip = None
            self.log("HTTP is OFF.")
            self.root.destroy()

        self.run_in_background(work, done)

    def on_exit(self):
        if self.busy:
            return
        self.turn_off_then_quit()

    def on_close(self):
        """Window X button: offer to turn HTTP off if we turned it on."""
        if self.busy:
            return
        if self.http_on_ip is None:
            self.root.destroy()
            return
        ans = messagebox.askyesnocancel(
            APP_NAME, f"Turn HTTP off on {self.http_on_ip} before closing?")
        if ans is None:
            return
        if ans:
            self.turn_off_then_quit()
        else:
            self.root.destroy()


def main():
    try:
        from ctypes import windll  # crisp text on high-DPI Windows screens
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    ctk.set_appearance_mode("dark")
    root = ctk.CTk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
