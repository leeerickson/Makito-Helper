"""Makito Helper - turn the HTTP web UI of a Haivision Makito on and off over SSH."""
import json
import os
import sys
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import messagebox

import customtkinter as ctk
from PIL import Image

from makito_ssh import (MakitoError, port_open, run_commands, unreachable_message,
                        wait_for_port, wait_for_port_closed)

APP_NAME = "Makito Helper"
MAX_RECENT = 5

DEFAULT_CONFIG = {
    "recent_ips": [],  # most recent first, max MAX_RECENT
    "users": {},       # IP -> username last used with it
    "username": "admin",
    "use_https": False,
    "auto_off": "30 min",
    "ssh_port": 22,
    # CLI commands sent after login. Edit makito_helper.json to change them
    # if your firmware uses different syntax.
    "http_on_commands": ["service http start"],
    "http_off_commands": ["service http stop"],
    "web_url": "http://{ip}/",
    # Used instead when "Use HTTPS" is ticked.
    "https_on_commands": ["service https start"],
    "https_off_commands": ["service https stop"],
    "https_url": "https://{ip}/",
}

AUTO_OFF_CHOICES = {"Off": 0, "15 min": 15, "30 min": 30, "1 hour": 60, "2 hours": 120}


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
    # Older versions stored a single "last_ip".
    if cfg.get("last_ip") and cfg["last_ip"] not in cfg["recent_ips"]:
        cfg["recent_ips"] = [cfg["last_ip"]] + list(cfg["recent_ips"])
    cfg.pop("last_ip", None)
    cfg["recent_ips"] = list(cfg["recent_ips"])[:MAX_RECENT]
    cfg["users"] = dict(cfg.get("users") or {})
    if cfg.get("auto_off") not in AUTO_OFF_CHOICES:
        cfg["auto_off"] = "30 min"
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
        # Set while the web UI is on: {"ip", "user", "pw", "https"}.
        # The password is kept in memory only, so the auto-off timer can log in.
        self.session = None
        self.deadline = None      # time.time() when auto-off fires
        self.busy = False
        T = THEME

        root.title(APP_NAME)
        root.geometry("580x720")
        root.minsize(540, 660)
        root.configure(fg_color=T["bg"])
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        # ---- Header ----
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
        body.pack(fill="both", expand=True, padx=20, pady=16)

        # ---- Connection card ----
        card = ctk.CTkFrame(body, fg_color=T["card"], corner_radius=6)
        card.pack(fill="x")
        card.columnconfigure(0, weight=1)
        card.columnconfigure(1, weight=1)

        def label(text, row, col, colspan=1, top=6):
            ctk.CTkLabel(card, text=text, text_color=T["muted"], font=(FONT, 12)).grid(
                row=row, column=col, columnspan=colspan, sticky="w", padx=16, pady=(top, 2))

        def entry(row, col, **kw):
            e = ctk.CTkEntry(card, height=38, corner_radius=3, border_width=1,
                             fg_color=T["input"], border_color=T["border"],
                             text_color=T["text"], font=(FONT, 14), **kw)
            e.grid(row=row, column=col, sticky="ew", padx=16)
            return e

        # IP: type a new one or pick one of the last five. "x" removes it from the list.
        recent = self.cfg["recent_ips"]
        self.ip = tk.StringVar(value=recent[0] if recent else "")
        label(f"Makito IP address  (last {MAX_RECENT} remembered)", 0, 0, 2, top=14)
        ipf = ctk.CTkFrame(card, fg_color="transparent")
        ipf.grid(row=1, column=0, columnspan=2, sticky="ew", padx=16)
        ipf.columnconfigure(0, weight=1)
        self.ip_box = ctk.CTkComboBox(
            ipf, values=recent, variable=self.ip, height=38, corner_radius=3,
            border_width=1, fg_color=T["input"], border_color=T["border"],
            button_color=T["border"], button_hover_color=T["accent"],
            dropdown_fg_color=T["card"], dropdown_hover_color=T["border"],
            dropdown_text_color=T["text"], text_color=T["text"],
            font=(FONT, 14), dropdown_font=(FONT, 13))
        self.ip_box.grid(row=0, column=0, sticky="ew")
        self.remove_btn = ctk.CTkButton(
            ipf, text="✕", width=38, height=38, corner_radius=3,
            fg_color="transparent", border_width=1, border_color=T["border"],
            hover_color=T["border"], text_color=T["muted"], font=(FONT, 14),
            command=self.on_remove_ip)
        self.remove_btn.grid(row=0, column=1, padx=(8, 0))

        users = self.cfg["users"]
        self.user = tk.StringVar(value=users.get(self.ip.get(), self.cfg.get("username", "admin")))
        self.pw = tk.StringVar()
        label("Username", 2, 0)
        label("Password", 2, 1)
        entry(3, 0, textvariable=self.user)
        self.pw_entry = entry(3, 1, textvariable=self.pw, show="•")
        # When the IP matches a remembered one, fill in its username.
        self.ip.trace_add("write", lambda *a: self.on_ip_changed())

        # Options row
        opts = ctk.CTkFrame(card, fg_color="transparent")
        opts.grid(row=4, column=0, columnspan=2, sticky="ew", padx=16, pady=(12, 16))
        cb = dict(font=(FONT, 12), text_color=T["muted"], checkbox_width=18,
                  checkbox_height=18, corner_radius=3, border_width=1,
                  border_color=T["border"], fg_color=T["accent"],
                  hover_color=T["accent_hover"])
        self.show_pw = tk.BooleanVar()
        ctk.CTkCheckBox(opts, text="Show password", variable=self.show_pw,
                        command=lambda: self.pw_entry.configure(
                            show="" if self.show_pw.get() else "•"), **cb
                        ).pack(side="left")
        self.https = tk.BooleanVar(value=bool(self.cfg.get("use_https")))
        ctk.CTkCheckBox(opts, text="Use HTTPS", variable=self.https,
                        command=self.on_options_changed, **cb).pack(side="left", padx=(18, 0))
        self.auto_off = tk.StringVar(value=self.cfg["auto_off"])
        ctk.CTkOptionMenu(opts, values=list(AUTO_OFF_CHOICES), variable=self.auto_off,
                          width=96, height=28, corner_radius=3, font=(FONT, 12),
                          fg_color=T["input"], button_color=T["border"],
                          button_hover_color=T["accent"], text_color=T["text"],
                          dropdown_fg_color=T["card"], dropdown_hover_color=T["border"],
                          dropdown_text_color=T["text"],
                          command=lambda _: self.on_options_changed()).pack(side="right")
        ctk.CTkLabel(opts, text="Auto-off", text_color=T["muted"],
                     font=(FONT, 12)).pack(side="right", padx=(0, 8))

        # ---- Buttons ----
        btns = ctk.CTkFrame(body, fg_color="transparent")
        btns.pack(fill="x", pady=(14, 0))
        btns.columnconfigure(0, weight=1, uniform="b")
        btns.columnconfigure(1, weight=1, uniform="b")
        secondary = dict(corner_radius=2, fg_color="transparent", border_width=1,
                         border_color=T["border"], hover_color=T["card"],
                         text_color=T["text"], text_color_disabled="#5B6873")
        self.open_btn = ctk.CTkButton(
            btns, text="Enable HTTP & Open Web UI", height=44, corner_radius=2,
            font=(FONT, 14, "bold"), fg_color=T["accent"], hover_color=T["accent_hover"],
            text_color="#FFFFFF", text_color_disabled="#D9D9D9", command=self.on_open)
        self.open_btn.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.off_btn = ctk.CTkButton(
            btns, text="Disconnect & Disable HTTP", height=44, font=(FONT, 14),
            command=self.on_disable, **secondary)
        self.off_btn.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        self.status_btn = ctk.CTkButton(
            btns, text="Check Status", height=34, font=(FONT, 13),
            command=self.on_check_status, **secondary)
        self.status_btn.grid(row=1, column=0, sticky="ew", padx=(0, 6), pady=(10, 0))
        self.reopen_btn = ctk.CTkButton(
            btns, text="Reopen Web Page", height=34, font=(FONT, 13),
            command=self.on_reopen, **secondary)
        self.reopen_btn.grid(row=1, column=1, sticky="ew", padx=(6, 0), pady=(10, 0))

        # ---- Status line ----
        st = ctk.CTkFrame(body, fg_color="transparent")
        st.pack(fill="x", pady=(14, 4))
        self.dot = ctk.CTkLabel(st, text="●", font=(FONT, 16),
                                text_color=T["idle"], width=18)
        self.dot.pack(side="left")
        self.status = tk.StringVar(value="Ready. Enter the IP address and password.")
        ctk.CTkLabel(st, textvariable=self.status, text_color=T["text"],
                     font=(FONT, 13), anchor="w", justify="left").pack(
            side="left", padx=(6, 0), fill="x", expand=True)

        # ---- Log ----
        ctk.CTkLabel(body, text="ACTIVITY LOG", text_color=T["muted"],
                     font=(FONT, 11, "bold")).pack(anchor="w", pady=(6, 4))
        self.log_box = ctk.CTkTextbox(body, corner_radius=4, border_width=1,
                                      border_color=T["border"], fg_color=T["header"],
                                      text_color="#B8C4D6", font=(MONO, 12),
                                      state="disabled", wrap="word")
        self.log_box.pack(fill="both", expand=True)

        root.bind("<Return>", lambda e: self.on_open())
        (self.pw_entry if self.ip.get() else self.ip_box).focus_set()
        self.refresh_buttons()
        self.tick()

    # ---- helpers -------------------------------------------------------
    def log(self, msg):
        def append():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", time.strftime("%H:%M:%S  ") + msg + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        self.root.after(0, append)

    def set_status(self, msg, kind="busy"):
        """kind: idle | busy | ok | error - sets the dot color."""
        def apply():
            self.status.set(msg)
            self.dot.configure(text_color=THEME[kind])
        self.root.after(0, apply)

    def refresh_buttons(self):
        normal = "disabled" if self.busy else "normal"
        for b in (self.open_btn, self.off_btn, self.status_btn, self.remove_btn):
            b.configure(state=normal)
        self.reopen_btn.configure(
            state="normal" if (self.session and not self.busy) else "disabled")

    def set_busy(self, busy):
        self.busy = busy
        self.refresh_buttons()
        self.root.configure(cursor="watch" if busy else "")

    def on_ip_changed(self):
        ip = self.ip.get().strip()
        if ip in self.cfg["users"]:
            self.user.set(self.cfg["users"][ip])

    def on_options_changed(self):
        self.cfg["use_https"] = self.https.get()
        self.cfg["auto_off"] = self.auto_off.get()
        save_config(self.cfg)
        if self.session:  # restart the countdown with the new setting
            self.start_timer()

    def remember(self, ip, user):
        recent = [ip] + [x for x in self.cfg["recent_ips"] if x != ip]
        self.cfg["recent_ips"] = recent[:MAX_RECENT]
        self.cfg["users"][ip] = user
        # forget usernames for IPs that dropped off the list
        self.cfg["users"] = {k: v for k, v in self.cfg["users"].items()
                             if k in self.cfg["recent_ips"]}
        self.cfg["username"] = user
        self.ip_box.configure(values=self.cfg["recent_ips"])
        save_config(self.cfg)

    def on_remove_ip(self):
        ip = self.ip.get().strip()
        if ip not in self.cfg["recent_ips"]:
            return
        self.cfg["recent_ips"].remove(ip)
        self.cfg["users"].pop(ip, None)
        save_config(self.cfg)
        self.ip_box.configure(values=self.cfg["recent_ips"])
        self.ip.set(self.cfg["recent_ips"][0] if self.cfg["recent_ips"] else "")
        self.log(f"Removed {ip} from the recent list.")

    def mode(self, https):
        """Commands, URL and port for HTTP or HTTPS."""
        c = self.cfg
        if https:
            return c["https_on_commands"], c["https_off_commands"], c["https_url"], 443, "HTTPS"
        return c["http_on_commands"], c["http_off_commands"], c["web_url"], 80, "HTTP"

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

    # ---- auto-off timer ------------------------------------------------
    def start_timer(self):
        minutes = AUTO_OFF_CHOICES.get(self.auto_off.get(), 0)
        self.deadline = time.time() + minutes * 60 if minutes else None
        if self.session:
            self.show_on_status()

    def show_on_status(self):
        s = self.session
        name = self.mode(s["https"])[4]
        msg = f"{name} is ON at {s['ip']}."
        if self.deadline:
            left = max(0, int(self.deadline - time.time()))
            msg += f"  Auto-off in {left // 60}:{left % 60:02d}"
        self.set_status(msg, "ok")

    def tick(self):
        """Runs every second: updates the countdown and fires auto-off."""
        if self.session and not self.busy:
            if self.deadline and time.time() >= self.deadline:
                self.deadline = None
                self.log("Auto-off timer reached - turning the web interface off.")
                self.disable(use_session=True)
            else:
                self.show_on_status()
        self.root.after(1000, self.tick)

    # ---- actions -------------------------------------------------------
    def on_open(self):
        if self.busy:
            return
        vals = self.inputs()
        if not vals:
            return
        ip, user, pw = vals
        if self.session and self.session["ip"] != ip:
            messagebox.showinfo(
                APP_NAME, f"The web interface is still ON at {self.session['ip']}.\n\n"
                          "Click Disconnect & Disable HTTP for that unit first.")
            self.ip.set(self.session["ip"])
            return
        https = self.https.get()
        on_cmds, _, url_tpl, port, name = self.mode(https)
        url = url_tpl.format(ip=ip)
        self.remember(ip, user)

        def work():
            self.set_status(f"Turning {name} on at {ip} ...")
            run_commands(ip, user, pw, on_cmds,
                         port=int(self.cfg["ssh_port"]), log=self.log)
            self.set_status("Waiting for the web server to come up ...")
            return wait_for_port(ip, port, timeout=20)

        def done(up, err):
            if err:
                self.set_status("Failed. See the log for details.", "error")
                self.log("ERROR: " + err)
                messagebox.showerror(APP_NAME, err)
                return
            if not up:
                self.log(f"Port {port} did not answer yet; opening the browser anyway.")
            self.session = {"ip": ip, "user": user, "pw": pw, "https": https}
            self.log(f"Opening {url}")
            webbrowser.open(url)
            self.start_timer()
            self.refresh_buttons()

        self.run_in_background(work, done)

    def disable(self, use_session=False, quit_after=False):
        if use_session and self.session:
            s = self.session
            ip, user, pw, https = s["ip"], s["user"], s["pw"], s["https"]
        else:
            vals = self.inputs()
            if not vals:
                return
            ip, user, pw = vals
            # If we turned it on this session, turn off the same device/mode.
            https = self.session["https"] if self.session else self.https.get()
            if self.session:
                ip = self.session["ip"]
        _, off_cmds, _, port, name = self.mode(https)

        def work():
            self.set_status(f"Turning {name} off at {ip} ...")
            run_commands(ip, user, pw, off_cmds,
                         port=int(self.cfg["ssh_port"]), log=self.log)
            self.set_status(f"Checking that {name} is off ...")
            if not wait_for_port_closed(ip, port, timeout=20):
                raise MakitoError(
                    f"The off command was sent, but {name} (port {port}) on {ip} "
                    "is still answering.\nCheck the log for what the device replied.")

        def done(_, err):
            if err:
                self.set_status(f"Could not turn {name} off. See the log.", "error")
                self.log("ERROR: " + err)
                if quit_after:
                    if messagebox.askyesno(
                            APP_NAME, f"{err}\n\n{name} may still be ON. Close anyway?"):
                        self.root.destroy()
                elif use_session:
                    self.deadline = time.time() + 60  # auto-off: retry in a minute
                    self.log("Auto-off will try again in 1 minute.")
                else:
                    messagebox.showerror(APP_NAME, err)
                return
            self.session = None
            self.deadline = None
            self.remember(ip, user)
            self.log(f"{name} is OFF at {ip} (port {port} closed). Disconnected.")
            self.set_status(f"{name} is OFF at {ip}. Disconnected.", "idle")
            self.refresh_buttons()
            if quit_after:
                self.root.destroy()

        self.run_in_background(work, done)

    def on_disable(self):
        """Disconnect & Disable HTTP button - the app stays open."""
        if not self.busy:
            self.disable()

    def on_check_status(self):
        """Checks from this PC which web ports answer. Changes nothing."""
        if self.busy:
            return
        ip = self.ip.get().strip()
        if not ip:
            messagebox.showwarning(APP_NAME, "Please enter the Makito IP address.")
            return
        ssh_port = int(self.cfg["ssh_port"])

        def work():
            self.set_status(f"Checking {ip} ...")
            return {p: port_open(ip, p) for p in (ssh_port, 80, 443)}

        def done(res, err):
            if err:
                self.set_status("Status check failed.", "error")
                self.log("ERROR: " + err)
                return
            onoff = lambda b: "ON" if b else "OFF"
            if not any(res.values()):
                msg = unreachable_message(ip, ssh_port).replace("\n", " ")
                self.log(f"Status {ip}: {msg}")
                self.set_status(f"{ip} is not reachable.", "error")
                return
            self.log(f"Status {ip}:  HTTP {onoff(res[80])}   HTTPS {onoff(res[443])}"
                     f"   SSH {onoff(res[ssh_port])}")
            if self.session and self.session["ip"] == ip:
                self.show_on_status()
            else:
                web = res[80] or res[443]
                self.set_status(
                    f"{ip}:  HTTP {onoff(res[80])},  HTTPS {onoff(res[443])}",
                    "ok" if web else "idle")

        self.run_in_background(work, done)

    def on_reopen(self):
        if self.session:
            url = self.mode(self.session["https"])[2].format(ip=self.session["ip"])
            self.log(f"Opening {url}")
            webbrowser.open(url)

    def on_close(self):
        """Window X button: offer to turn the web interface off if we turned it on."""
        if self.busy:
            return
        if self.session is None:
            self.root.destroy()
            return
        name = self.mode(self.session["https"])[4]
        ans = messagebox.askyesnocancel(
            APP_NAME, f"{name} is still ON at {self.session['ip']}.\n\n"
                      "Turn it off before closing?")
        if ans is None:
            return
        if ans:
            self.disable(use_session=True, quit_after=True)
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
