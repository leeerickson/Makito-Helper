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

import win_extras
from makito_ssh import (MakitoError, MakitoSession, device_info_lines, is_ip, port_open, resolve_ip, reverse_dns,
                        run_commands, unreachable_message, wait_for_port,
                        wait_for_port_closed)

APP_NAME = "Makito Helper"
MAX_RECENT = 10

DEFAULT_CONFIG = {
    "recent_ips": [],  # most recent first, max MAX_RECENT
    "users": {},       # IP -> username last used with it
    "names": {},       # IP -> DNS name (shown in the list)
    "nicknames": {},   # IP -> name the tech typed, e.g. "Studio B encoder"
    "remember_password": True,  # passwords go to Windows Credential Manager
    # Read-only command run after login to show model / firmware / serial.
    "info_command": "haiversion",
    "device_info": {},    # IP -> {"lines": [...], "time": "..."} from the last connect
    "show_info": True,    # Device Info section expanded
    "show_log": False,    # Activity Log section expanded
    "username": "admin",
    "auto_off": "30 min",
    "ssh_port": 22,
    # CLI commands sent after login. Edit makito_helper.json to change them
    # if your firmware uses different syntax.
    "http_on_commands": ["service http start"],
    "http_off_commands": ["service http stop"],
    "web_url": "http://{ip}/",
}

AUTO_OFF_CHOICES = {"Off": 0, "15 min": 15, "30 min": 30, "1 hour": 60, "2 hours": 120}


def app_dir():
    """Folder of the exe (or this script) - settings and logs live here."""
    return os.path.dirname(sys.executable if getattr(sys, "frozen", False)
                           else os.path.abspath(__file__))


def _config_path():
    return os.path.join(app_dir(), "makito_helper.json")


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
    for old in ("use_https", "https_on_commands", "https_off_commands", "https_url"):
        cfg.pop(old, None)  # HTTPS support was removed
    cfg["recent_ips"] = list(cfg["recent_ips"])[:MAX_RECENT]
    cfg["users"] = dict(cfg.get("users") or {})
    cfg["names"] = dict(cfg.get("names") or {})
    cfg["nicknames"] = dict(cfg.get("nicknames") or {})
    cfg["device_info"] = dict(cfg.get("device_info") or {})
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


class Collapsible:
    """A section with a clickable "▸ TITLE" header that shows/hides its content."""

    def __init__(self, parent, title, is_open, on_toggle):
        self.title, self.is_open, self.on_toggle = title, is_open, on_toggle
        self.frame = ctk.CTkFrame(parent, fg_color="transparent")
        self.frame.pack(fill="both", expand=is_open, pady=(6, 0))
        self.header = ctk.CTkButton(
            self.frame, text="", anchor="w", height=26, corner_radius=2,
            fg_color="transparent", hover_color=THEME["card"],
            text_color=THEME["muted"], font=(FONT, 11, "bold"), command=self.toggle)
        self.header.pack(fill="x")
        self.content = ctk.CTkFrame(self.frame, fg_color="transparent")
        if is_open:
            self.content.pack(fill="both", expand=True, pady=(2, 0))
        self._draw()

    def _draw(self):
        arrow = "\u25BE" if self.is_open else "\u25B8"
        self.header.configure(text=f"{arrow}  {self.title}")

    def set_title(self, title):
        self.title = title
        self._draw()

    def toggle(self):
        self.is_open = not self.is_open
        if self.is_open:
            self.content.pack(fill="both", expand=True, pady=(2, 0))
        else:
            self.content.pack_forget()
        self.frame.pack_configure(expand=self.is_open)
        self._draw()
        self.on_toggle(self.is_open)


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        # Set while the web UI is on: {"ip", "dns", "user", "pw"}.
        # The password is kept in memory only, so the auto-off timer can log in.
        self.session = None
        self.deadline = None      # time.time() when auto-off fires
        self.busy = False
        T = THEME

        root.title(APP_NAME)
        root.geometry("620x700")
        root.minsize(580, 560)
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

        def entry(row, col, colspan=1, **kw):
            e = ctk.CTkEntry(card, height=38, corner_radius=3, border_width=1,
                             fg_color=T["input"], border_color=T["border"],
                             text_color=T["text"], font=(FONT, 14), **kw)
            e.grid(row=row, column=col, columnspan=colspan, sticky="ew", padx=16)
            return e

        # IP: type a new one (or a DNS name) or pick a recent device. "x" removes it.
        recent = self.cfg["recent_ips"]
        self.ip = tk.StringVar(value=recent[0] if recent else "")
        label(f"Makito IP address or DNS name  (last {MAX_RECENT} devices remembered)",
              0, 0, 2, top=14)
        ipf = ctk.CTkFrame(card, fg_color="transparent")
        ipf.grid(row=1, column=0, columnspan=2, sticky="ew", padx=16)
        ipf.columnconfigure(0, weight=1)
        self.ip_box = ctk.CTkComboBox(
            ipf, values=self.recent_display(), variable=self.ip, height=38, corner_radius=3,
            command=self.on_pick_recent,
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
        # Shows the DNS name of the IP (or the IP of a typed name).
        self.dns_hint = ctk.CTkLabel(card, text="", text_color=T["accent"],
                                     font=(FONT, 12), anchor="w", height=18)
        self.dns_hint.grid(row=2, column=0, columnspan=2, sticky="w", padx=16, pady=(4, 0))
        self.lookup_job = None

        # Nickname: what the tech calls this unit, e.g. "Studio B encoder".
        self.nick = tk.StringVar()
        label("Nickname (optional)", 3, 0, 2, top=2)
        nick_entry = entry(4, 0, colspan=2, textvariable=self.nick,
                           placeholder_text='e.g. "Studio B encoder" or "Truck 3"')
        nick_entry.bind("<FocusOut>", lambda e: self.save_nickname())

        users = self.cfg["users"]
        self.user = tk.StringVar(value=users.get(self.ip.get(), self.cfg.get("username", "admin")))
        self.pw = tk.StringVar()
        label("Username", 5, 0)
        label("Password", 5, 1)
        entry(6, 0, textvariable=self.user)
        self.pw_entry = entry(6, 1, textvariable=self.pw, show="\u2022")
        # When the IP matches a remembered one, fill in its username.
        self.ip.trace_add("write", lambda *a: self.on_ip_changed())

        # Options row
        opts = ctk.CTkFrame(card, fg_color="transparent")
        opts.grid(row=7, column=0, columnspan=2, sticky="ew", padx=16, pady=(12, 16))
        cb = dict(font=(FONT, 12), text_color=T["muted"], checkbox_width=18,
                  checkbox_height=18, corner_radius=3, border_width=1,
                  border_color=T["border"], fg_color=T["accent"],
                  hover_color=T["accent_hover"])
        self.show_pw = tk.BooleanVar()
        ctk.CTkCheckBox(opts, text="Show password", variable=self.show_pw,
                        command=lambda: self.pw_entry.configure(
                            show="" if self.show_pw.get() else "•"), **cb
                        ).pack(side="left")
        self.remember_pw = tk.BooleanVar(value=bool(self.cfg.get("remember_password", True)))
        ctk.CTkCheckBox(opts, text="Remember password", variable=self.remember_pw,
                        command=self.on_remember_pw_changed, **cb
                        ).pack(side="left", padx=(18, 0))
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
        row2 = ctk.CTkFrame(btns, fg_color="transparent")
        row2.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        for c in range(3):
            row2.columnconfigure(c, weight=1, uniform="r2")
        self.status_btn = ctk.CTkButton(
            row2, text="Check Status", height=34, font=(FONT, 13),
            command=self.on_check_status, **secondary)
        self.status_btn.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.all_btn = ctk.CTkButton(
            row2, text="Check All Devices", height=34, font=(FONT, 13),
            command=self.on_check_all, **secondary)
        self.all_btn.grid(row=0, column=1, sticky="ew", padx=6)
        self.reopen_btn = ctk.CTkButton(
            row2, text="Reopen Web Page", height=34, font=(FONT, 13),
            command=self.on_reopen, **secondary)
        self.reopen_btn.grid(row=0, column=2, sticky="ew", padx=(6, 0))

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

        # ---- Collapsible sections: Device Info and Activity Log ----
        box = dict(corner_radius=4, border_width=1, border_color=T["border"],
                   fg_color=T["header"], text_color="#B8C4D6", font=(MONO, 12),
                   state="disabled", wrap="word")
        self.info_sec = Collapsible(body, "DEVICE INFO", self.cfg["show_info"],
                                    lambda open_: self.on_section_toggled("show_info", open_))
        self.info_box = ctk.CTkTextbox(self.info_sec.content, height=130, **box)
        self.info_box.pack(fill="both", expand=True)
        self.log_sec = Collapsible(body, "ACTIVITY LOG", self.cfg["show_log"],
                                   lambda open_: self.on_section_toggled("show_log", open_))
        self.log_box = ctk.CTkTextbox(self.log_sec.content, height=220, **box)
        self.log_box.pack(fill="both", expand=True)

        self.logfile = win_extras.LogFile(app_dir())
        self.logfile.write(f"===== {APP_NAME} started by {win_extras.who()} =====")
        root.bind("<Return>", lambda e: self.on_open())
        (self.pw_entry if self.ip.get() else self.ip_box).focus_set()
        self.refresh_buttons()
        self.on_ip_changed()
        self.root.after(50, self.fit_height)
        self.tick()

    # ---- helpers -------------------------------------------------------
    def log(self, msg):
        self.logfile.write(msg)  # dated file in logs/ next to the exe

        def append():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", time.strftime("%H:%M:%S  ") + msg + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        self.root.after(0, append)

    def on_section_toggled(self, key, is_open):
        self.cfg[key] = is_open
        save_config(self.cfg)
        self.fit_height()

    def fit_height(self):
        """Grow/shrink the window to fit the open sections."""
        self.root.update_idletasks()
        h = self.root.winfo_reqheight()
        try:
            h = self.root._reverse_window_scaling(h)  # CustomTkinter DPI scaling
        except Exception:
            pass
        w = self.root.winfo_width()
        try:
            w = self.root._reverse_window_scaling(w)
        except Exception:
            pass
        self.root.geometry(f"{int(w)}x{int(h)}")

    def show_log(self):
        """Open the Activity Log (used when something goes wrong)."""
        if not self.log_sec.is_open:
            self.log_sec.toggle()

    def show_device_info(self, ip):
        info = self.cfg["device_info"].get(ip)
        if info:
            text = "\n".join(info["lines"]) + f"\n\n(read {info['time']})"
            title = f"DEVICE INFO  \u2014  {self.label_for(ip)}"
        elif ip:
            text = "No device info yet - it is read when you click Enable HTTP."
            title = "DEVICE INFO"
        else:
            text, title = "", "DEVICE INFO"
        self.info_sec.set_title(title)
        self.info_box.configure(state="normal")
        self.info_box.delete("1.0", "end")
        self.info_box.insert("end", text)
        self.info_box.configure(state="disabled")

    def set_status(self, msg, kind="busy"):
        """kind: idle | busy | ok | error - sets the dot color."""
        def apply():
            self.status.set(msg)
            self.dot.configure(text_color=THEME[kind])
        self.root.after(0, apply)

    def refresh_buttons(self):
        normal = "disabled" if self.busy else "normal"
        for b in (self.open_btn, self.off_btn, self.status_btn, self.all_btn,
                  self.remove_btn):
            b.configure(state=normal)
        self.reopen_btn.configure(
            state="normal" if (self.session and not self.busy) else "disabled")

    def set_busy(self, busy):
        self.busy = busy
        self.refresh_buttons()
        self.root.configure(cursor="watch" if busy else "")

    def host(self):
        """What the tech typed or picked: an IP or a DNS name (first word only)."""
        parts = self.ip.get().split()
        return parts[0] if parts else ""

    def recent_display(self):
        """Dropdown entries: "IP — nickname — dns-name" so techs recognise the device."""
        out = []
        for ip in self.cfg["recent_ips"]:
            parts = [ip] + [x for x in (self.cfg["nicknames"].get(ip),
                                        self.cfg["names"].get(ip)) if x]
            out.append("   \u2014   ".join(parts))
        return out

    def on_pick_recent(self, choice):
        self.ip.set(choice.split()[0] if choice.split() else "")

    def on_ip_changed(self):
        host = self.host()
        if host in self.cfg["users"]:
            self.user.set(self.cfg["users"][host])
        self.nick.set(self.cfg["nicknames"].get(host, ""))
        self.show_device_info(host)
        if self.remember_pw.get() and is_ip(host):
            saved = win_extras.get_password(host, self.user.get().strip() or "admin")
            if saved:
                self.pw.set(saved)
        # Look the DNS name up shortly after typing stops.
        if self.lookup_job:
            self.root.after_cancel(self.lookup_job)
        self.lookup_job = None
        if not host:
            self.dns_hint.configure(text="")
            return
        known = self.cfg["names"].get(host)
        self.dns_hint.configure(text=f"DNS name: {known}" if known else "Looking up DNS name ...")
        self.lookup_job = self.root.after(600, lambda: self.lookup_hint(host))

    def lookup_hint(self, host):
        def work():
            if is_ip(host):
                name = reverse_dns(host)
                return f"DNS name: {name}" if name else "No DNS name found"
            try:
                return f"IP address: {resolve_ip(host)}"
            except MakitoError:
                return f'"{host}" was not found in DNS'

        def show(text):
            if self.host() == host:  # ignore results for text that has since changed
                self.dns_hint.configure(text=text)

        threading.Thread(target=lambda: (lambda t: self.root.after(0, lambda: show(t)))(work()),
                         daemon=True).start()

    def save_nickname(self):
        """Save the nickname as soon as the tech leaves the field (known devices)."""
        ip = self.host()
        if ip in self.cfg["recent_ips"]:
            self.set_nickname(ip, self.nick.get())
            self.ip_box.configure(values=self.recent_display())
            save_config(self.cfg)

    def set_nickname(self, ip, nick):
        nick = nick.strip()
        if nick:
            self.cfg["nicknames"][ip] = nick
        else:
            self.cfg["nicknames"].pop(ip, None)

    def on_remember_pw_changed(self):
        self.cfg["remember_password"] = self.remember_pw.get()
        save_config(self.cfg)
        if not self.remember_pw.get():
            for ip in self.cfg["recent_ips"]:  # forget every saved password
                win_extras.delete_password(ip, self.cfg["users"].get(ip, "admin"))
            self.log("Saved passwords removed from Windows Credential Manager.")

    def on_options_changed(self):
        self.cfg["auto_off"] = self.auto_off.get()
        save_config(self.cfg)
        if self.session:  # restart the countdown with the new setting
            self.start_timer()

    def remember(self, ip, user, dns=None, pw=None, nick=None):
        """Save a device after a successful login: list order, names, user, password."""
        recent = [ip] + [x for x in self.cfg["recent_ips"] if x != ip]
        dropped = recent[MAX_RECENT:]
        self.cfg["recent_ips"] = recent[:MAX_RECENT]
        self.cfg["users"][ip] = user
        if dns:
            self.cfg["names"][ip] = dns
        else:
            self.cfg["names"].pop(ip, None)
        if nick is not None:
            self.set_nickname(ip, nick)
        for old in dropped:  # forget details of devices that dropped off
            win_extras.delete_password(old, self.cfg["users"].get(old, "admin"))
        keep = self.cfg["recent_ips"]
        for key in ("users", "names", "nicknames", "device_info"):
            self.cfg[key] = {k: v for k, v in self.cfg[key].items() if k in keep}
        self.cfg["username"] = user
        if pw and self.remember_pw.get():
            if not win_extras.save_password(ip, user, pw):
                self.log("(could not save the password to Windows Credential Manager)")
        self.ip_box.configure(values=self.recent_display())
        save_config(self.cfg)

    def on_remove_ip(self):
        host = self.host()
        ip = host if host in self.cfg["recent_ips"] else next(
            (k for k, v in self.cfg["names"].items() if v == host), None)
        if not ip:
            return
        win_extras.delete_password(ip, self.cfg["users"].get(ip, "admin"))
        self.cfg["recent_ips"].remove(ip)
        for key in ("users", "names", "nicknames", "device_info"):
            self.cfg[key].pop(ip, None)
        save_config(self.cfg)
        self.ip_box.configure(values=self.recent_display())
        self.ip.set(self.cfg["recent_ips"][0] if self.cfg["recent_ips"] else "")
        self.log(f"Removed {ip} from the recent list (and its saved password).")

    def label_for(self, ip, dns=None):
        """e.g. "Studio B encoder - cpenc5.example.com (10.1.2.3)"."""
        dns = dns if dns is not None else self.cfg["names"].get(ip)
        nick = self.cfg["nicknames"].get(ip, "")
        if not nick and threading.current_thread() is threading.main_thread():
            nick = self.nick.get().strip() if self.host() == ip else ""
        name = " \u2014 ".join(x for x in (nick, dns) if x)
        return f"{name} ({ip})" if name else ip

    def mode(self):
        """Commands, URL template, port and label for the web service."""
        c = self.cfg
        return c["http_on_commands"], c["http_off_commands"], c["web_url"], 80, "HTTP"

    def inputs(self):
        ip = self.host()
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
        name = self.mode()[4]
        msg = f"{name} is ON at {self.label_for(s['ip'], s['dns'])}."
        if self.deadline:
            left = max(0, int(self.deadline - time.time()))
            msg += f"  Auto-off in {left // 60}:{left % 60:02d}"
        self.set_status(msg, "ok")

    def tick(self):
        """Runs every second: updates the countdown and fires auto-off."""
        if self.session and not self.busy:
            ssh = self.session.get("ssh")
            if ssh and not self.session["ssh_lost"] and not ssh.alive():
                self.session["ssh_lost"] = True
                self.log("WARNING: the SSH session to the Makito closed. The web page "
                         "may stop working. Disconnect will log in again to turn HTTP off.")
            if self.deadline and time.time() >= self.deadline:
                self.deadline = None
                self.log("Auto-off timer reached - turning the web interface off.")
                self.disable(use_session=True, auto=True)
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
        host, user, pw = vals
        if self.session and host not in (self.session["ip"], self.session["dns"]):
            messagebox.showinfo(
                APP_NAME, "The web interface is still ON at "
                          f"{self.label_for(self.session['ip'], self.session['dns'])}.\n\n"
                          "Click Disconnect & Disable HTTP for that unit first.")
            self.ip.set(self.session["ip"])
            return
        on_cmds, _, _, port, name = self.mode()
        nick = self.nick.get()

        def work():
            ip = resolve_ip(host)
            dns = host if host != ip else reverse_dns(ip)
            self.log(f"DNS name for {ip}: {dns}" if dns else f"No DNS name for {ip}.")
            self.set_status(f"Turning {name} on at {self.label_for(ip, dns)} ...")
            # Stay logged in while HTTP is on: the Makito web server can stop
            # when the SSH session that started it closes (PuTTY left open works).
            ssh = MakitoSession(ip, user, pw, port=int(self.cfg["ssh_port"]), log=self.log)
            lines = []
            try:
                info_cmd = (self.cfg.get("info_command") or "").strip()
                if info_cmd:  # read-only: show model / firmware / serial
                    try:
                        info = ssh.run([info_cmd], check_errors=False, show=False)
                        lines = device_info_lines(info)
                        if lines:
                            self.log("Device info:\n    " + "\n    ".join(lines))
                    except Exception as exc:
                        self.log(f"(could not read device info: {exc})")
                ssh.run(on_cmds)
                self.set_status(f"Waiting for the web server (port {port}) - up to 60 s ...")
                t0 = time.time()
                up = wait_for_port(ip, port, timeout=60)
            except Exception:
                ssh.close()
                raise
            if up:
                self.log(f"Port {port} answered after {time.time() - t0:.0f} s. "
                         "Staying logged in until you disconnect.")
            else:
                self.log(f"Port {port} did not answer within 60 s.")
            return ip, dns, up, ssh, lines

        def done(res, err):
            if err:
                self.set_status("Failed. See the log for details.", "error")
                self.log("ERROR: " + err)
                self.show_log()
                messagebox.showerror(APP_NAME, err)
                return
            ip, dns, up, ssh, lines = res
            if lines:
                self.cfg["device_info"][ip] = {"lines": lines,
                                               "time": time.strftime("%Y-%m-%d %H:%M")}
            self.remember(ip, user, dns, pw, nick)
            self.show_device_info(ip)
            self.log(f"{name} ENABLED on {self.label_for(ip, dns)} by {win_extras.who()}")
            self.ip.set(ip)
            # The device said it started, so track it (Disconnect / auto-off work).
            self.session = {"ip": ip, "dns": dns, "user": user, "pw": pw,
                            "ssh": ssh, "ssh_lost": False}
            self.start_timer()
            self.refresh_buttons()
            if up:
                self.open_browser()
                return
            self.set_status(f"{name} started but the web page is not answering.", "error")
            messagebox.showwarning(
                APP_NAME, "The Makito reported that HTTP started, but nothing answered on "
                          f"port {port} within 60 seconds.\n\nTry Reopen Web Page in a "
                          "minute. If it still fails, send the activity log to whoever "
                          "maintains this app.")

        self.run_in_background(work, done)

    def open_browser(self):
        """Open the web UI by IP address."""
        ip = self.session["ip"]
        url = self.mode()[2].format(ip=ip)
        self.log(f"Opening {url}")
        webbrowser.open(url)

    def disable(self, use_session=False, quit_after=False, auto=False):
        if use_session and self.session:
            s = self.session
            ip, user, pw = s["ip"], s["user"], s["pw"]
        else:
            vals = self.inputs()
            if not vals:
                return
            ip, user, pw = vals  # may be a DNS name; resolved below
            # If we turned it on this session, turn off the same device/mode.
            if self.session:
                ip = self.session["ip"]
        _, off_cmds, _, port, name = self.mode()

        held = self.session.get("ssh") if self.session else None

        def work():
            nonlocal ip
            ip = resolve_ip(ip)
            self.set_status(f"Turning {name} off at {ip} ...")
            if held and held.alive():
                self.log("Using the open SSH session.")
                try:
                    held.run(off_cmds)
                finally:
                    held.close()
            else:
                if held:
                    held.close(quiet=True)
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
                self.show_log()
                if quit_after:
                    if messagebox.askyesno(
                            APP_NAME, f"{err}\n\n{name} may still be ON. Close anyway?"):
                        self.root.destroy()
                elif auto:
                    self.deadline = time.time() + 60  # auto-off: retry in a minute
                    self.log("Auto-off will try again in 1 minute.")
                    win_extras.notify(APP_NAME, f"Auto-off could NOT turn {name} off on "
                                                f"{self.label_for(ip)}. Retrying in 1 minute.")
                else:
                    messagebox.showerror(APP_NAME, err)
                return
            self.session = None
            self.deadline = None
            self.remember(ip, user, self.cfg["names"].get(ip), pw)
            where = self.label_for(ip)
            self.log(f"{name} is OFF at {where} (port {port} closed). Disconnected.")
            self.log(f"{name} DISABLED on {where} "
                     f"{'by auto-off timer' if auto else 'by ' + win_extras.who()}")
            if auto:
                win_extras.notify(APP_NAME, f"Auto-off turned {name} off on {where}. "
                                            "The web page will no longer load.")
            self.set_status(f"{name} is OFF at {where}. Disconnected.", "idle")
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
        host = self.host()
        if not host:
            messagebox.showwarning(APP_NAME, "Please enter the Makito IP address.")
            return
        ssh_port = int(self.cfg["ssh_port"])
        ip = host

        def work():
            nonlocal ip
            ip = resolve_ip(host)
            self.set_status(f"Checking {ip} ...")
            dns = host if host != ip else reverse_dns(ip)
            self.log(f"Status {ip}: DNS name {dns}" if dns else f"Status {ip}: no DNS name")
            return {p: port_open(ip, p) for p in (ssh_port, 80)}

        def done(res, err):
            if err:
                self.set_status("Status check failed.", "error")
                self.log("ERROR: " + err)
                self.show_log()
                return
            onoff = lambda b: "ON" if b else "OFF"
            if not any(res.values()):
                msg = unreachable_message(ip, ssh_port).replace("\n", " ")
                self.log(f"Status {ip}: {msg}")
                self.set_status(f"{ip} is not reachable.", "error")
                return
            self.log(f"Status {ip}:  HTTP {onoff(res[80])}   SSH {onoff(res[ssh_port])}")
            if self.session and self.session["ip"] == ip:
                self.show_on_status()
            else:
                self.set_status(f"{ip}:  HTTP is {onoff(res[80])}",
                                "ok" if res[80] else "idle")

        self.run_in_background(work, done)

    def on_check_all(self):
        """Check HTTP on every saved device at once, to catch units left open."""
        if self.busy:
            return
        ips = list(self.cfg["recent_ips"])
        if not ips:
            messagebox.showinfo(APP_NAME, "No saved devices yet.")
            return
        ssh_port = int(self.cfg["ssh_port"])

        def work():
            from concurrent.futures import ThreadPoolExecutor
            self.set_status(f"Checking {len(ips)} devices ...")
            check = lambda ip: (ip, port_open(ip, 80), port_open(ip, ssh_port))
            with ThreadPoolExecutor(max_workers=len(ips)) as pool:
                return list(pool.map(check, ips))

        def done(res, err):
            if err:
                self.set_status("Check failed.", "error")
                self.log("ERROR: " + err)
                self.show_log()
                return
            self.log(f"Status of all {len(res)} saved devices:")
            left_on, unreachable = [], []
            for ip, http, ssh in res:
                state = "HTTP ON" if http else ("HTTP off" if ssh else "not reachable")
                self.log(f"    {state:<14} {self.label_for(ip)}")
                if http:
                    left_on.append(self.label_for(ip))
                elif not ssh:
                    unreachable.append(ip)
            if left_on:
                self.set_status(f"{len(left_on)} of {len(res)} devices have HTTP ON.", "error")
                messagebox.showwarning(APP_NAME, "HTTP is ON on:\n\n" + "\n".join(left_on))
            else:
                extra = f" ({len(unreachable)} not reachable)" if unreachable else ""
                self.set_status(f"HTTP is off on all reachable devices{extra}.", "idle")

        self.run_in_background(work, done)

    def on_reopen(self):
        if self.session:
            self.open_browser()

    def on_close(self):
        """Window X button: offer to turn the web interface off if we turned it on."""
        if self.busy:
            return
        if self.session is None:
            self.root.destroy()
            return
        name = self.mode()[4]
        ans = messagebox.askyesnocancel(
            APP_NAME, f"{name} is still ON at "
                      f"{self.label_for(self.session['ip'], self.session['dns'])}.\n\n"
                      "Turn it off before closing?\n\n(If you choose No, closing the app "
                      "logs out of SSH, which may also stop the web page.)")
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
