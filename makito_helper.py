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
from version import __version__
from makito_ssh import (HostKeyChanged, HostKeyStore, MakitoError, MakitoSession,
                        cert_info, describe_cert, device_info_lines, ping_stats, is_ip, port_open, resolve_ip, reverse_dns,
                        run_commands, unreachable_message, wait_for_port,
                        wait_for_port_closed)

APP_NAME = "Makito Helper"
APP_TITLE = f"{APP_NAME} v{__version__}"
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
    "net_info": {},       # IP -> {"lines": [...], "time": "..."} from the last Check Status
    "groups": {},         # group name -> [IP, ...]
    "cert_warn_days": 30,  # warn when the HTTPS certificate expires within this many days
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


_data_dir = None


def data_dir():
    """Where settings, logs and saved host keys go.

    Next to the exe when that folder is writable (portable use); otherwise
    %APPDATA%\\MakitoHelper (e.g. when installed under Program Files).
    """
    global _data_dir
    if _data_dir is None:
        base = app_dir()
        try:
            probe = os.path.join(base, ".makito_write_test")
            with open(probe, "a"):
                pass
            os.remove(probe)
            _data_dir = base
        except OSError:
            root = os.environ.get("APPDATA") or os.path.expanduser("~")
            _data_dir = os.path.join(root, "MakitoHelper")
            os.makedirs(_data_dir, exist_ok=True)
    return _data_dir


def _config_path():
    return os.path.join(data_dir(), "makito_helper.json")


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
    cfg["net_info"] = dict(cfg.get("net_info") or {})
    cfg["groups"] = {k: list(v) for k, v in (cfg.get("groups") or {}).items()}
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


class ErrText(str):
    """An error message that also carries the exception (for host-key prompts)."""

    def __new__(cls, text, exc=None):
        obj = super().__new__(cls, text)
        obj.exc = exc
        return obj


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


class GroupEditor:
    """Small window to create, change or delete a named group of devices."""

    def __init__(self, app):
        self.app, T = app, THEME
        self.win = ctk.CTkToplevel(app.root)
        self.win.title(f"{APP_NAME} - Groups")
        self.win.configure(fg_color=T["bg"])
        self.win.transient(app.root)
        self.win.after(100, self.win.grab_set)  # modal

        frm = ctk.CTkFrame(self.win, fg_color="transparent")
        frm.pack(fill="both", expand=True, padx=18, pady=16)
        ctk.CTkLabel(frm, text="Group name", text_color=T["muted"],
                     font=(FONT, 12)).pack(anchor="w")
        self.name = tk.StringVar(value=app.group.get() if app.group.get() in app.cfg["groups"]
                                 else "")
        self.name_box = ctk.CTkComboBox(
            frm, values=sorted(app.cfg["groups"]), variable=self.name, height=36,
            corner_radius=3, border_width=1, fg_color=T["input"], border_color=T["border"],
            button_color=T["border"], button_hover_color=T["accent"],
            dropdown_fg_color=T["card"], dropdown_hover_color=T["border"],
            dropdown_text_color=T["text"], text_color=T["text"], font=(FONT, 14),
            command=lambda _: self.load())
        self.name_box.pack(fill="x", pady=(2, 10))
        ctk.CTkLabel(frm, text='Devices in this group  (type a new name to make a new group, '
                               'e.g. "Studio B" or "Decoders")',
                     text_color=T["muted"], font=(FONT, 12)).pack(anchor="w")
        lst = ctk.CTkScrollableFrame(frm, fg_color=T["card"], corner_radius=6, height=260)
        lst.pack(fill="both", expand=True, pady=(2, 10))
        self.checks = {}
        devices = app.known_devices()
        if not devices:
            ctk.CTkLabel(lst, text="No saved devices yet - enable a device first.",
                         text_color=T["muted"], font=(FONT, 12)).pack(anchor="w", padx=10, pady=8)
        for ip in devices:
            var = tk.BooleanVar()
            kind = app.device_type(ip)
            text = app.label_for(ip) + (f"   [{kind}]" if kind else "")
            ctk.CTkCheckBox(lst, text=text, variable=var, font=(FONT, 12),
                            text_color=T["text"], checkbox_width=18, checkbox_height=18,
                            corner_radius=3, border_width=1, border_color=T["border"],
                            fg_color=T["accent"], hover_color=T["accent_hover"]
                            ).pack(anchor="w", padx=10, pady=4)
            self.checks[ip] = var
        btns = ctk.CTkFrame(frm, fg_color="transparent")
        btns.pack(fill="x")
        ctk.CTkButton(btns, text="Save Group", height=36, corner_radius=2,
                      font=(FONT, 13, "bold"), fg_color=T["accent"],
                      hover_color=T["accent_hover"], command=self.save).pack(side="left")
        ctk.CTkButton(btns, text="Delete Group", height=36, font=(FONT, 13),
                      command=self.delete, **app.secondary).pack(side="left", padx=8)
        ctk.CTkButton(btns, text="Close", height=36, font=(FONT, 13),
                      command=self.win.destroy, **app.secondary).pack(side="right")
        self.load()

    def load(self):
        members = set(self.app.cfg["groups"].get(self.name.get().strip(), []))
        for ip, var in self.checks.items():
            var.set(ip in members)

    def save(self):
        name = self.name.get().strip()
        if not name or name in self.app.AUTO_GROUPS:
            messagebox.showwarning(APP_NAME, "Please type a group name.", parent=self.win)
            return
        members = [ip for ip, var in self.checks.items() if var.get()]
        if not members:
            messagebox.showwarning(APP_NAME, "Tick at least one device.", parent=self.win)
            return
        self.app.cfg["groups"][name] = members
        save_config(self.app.cfg)
        self.app.refresh_group_menu()
        self.app.group.set(name)
        self.name_box.configure(values=sorted(self.app.cfg["groups"]))
        self.app.log(f'Saved group "{name}": ' + ", ".join(self.app.label_for(i) for i in members))

    def delete(self):
        name = self.name.get().strip()
        if name in self.app.cfg["groups"] and messagebox.askyesno(
                APP_NAME, f'Delete the group "{name}"?\n(The devices are not affected.)',
                parent=self.win):
            del self.app.cfg["groups"][name]
            save_config(self.app.cfg)
            self.app.refresh_group_menu()
            self.name.set("")
            self.name_box.configure(values=sorted(self.app.cfg["groups"]))
            self.load()


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        # Devices with HTTP on (or being switched), by IP. Each has its own SSH
        # session, auto-off deadline and row in the Active Devices list:
        # {"ip", "dns", "user", "pw", "ssh", "ssh_lost", "deadline", "state", "row"}
        # state: "starting" | "on" | "stopping". Passwords stay in memory only.
        self.active = {}
        self.busy = False         # only the status checks block the window
        self.closing = False      # turning everything off before closing
        self.log_lock = threading.Lock()
        T = THEME

        root.title(APP_TITLE)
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
        ctk.CTkLabel(htxt, text=f"Enable the Makito web interface over SSH   \u00b7   v{__version__}",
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
        self.all_off_btn = ctk.CTkButton(
            row2, text="Disable All", height=34, font=(FONT, 13),
            command=self.on_disable_all, **secondary)
        self.all_off_btn.grid(row=0, column=2, sticky="ew", padx=(6, 0))
        self.secondary = secondary

        # Groups: enable / disable several encoders and decoders together.
        grow = ctk.CTkFrame(btns, fg_color="transparent")
        grow.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        grow.columnconfigure(1, weight=1)
        ctk.CTkLabel(grow, text="Group", text_color=T["muted"],
                     font=(FONT, 12)).grid(row=0, column=0, padx=(0, 8))
        self.group = tk.StringVar()
        self.group_menu = ctk.CTkOptionMenu(
            grow, variable=self.group, values=[""], height=34, corner_radius=3,
            font=(FONT, 13), fg_color=T["input"], button_color=T["border"],
            button_hover_color=T["accent"], text_color=T["text"],
            dropdown_fg_color=T["card"], dropdown_hover_color=T["border"],
            dropdown_text_color=T["text"], dynamic_resizing=False)
        self.group_menu.grid(row=0, column=1, sticky="ew")
        ctk.CTkButton(grow, text="Enable Group", width=110, height=34, font=(FONT, 13),
                      command=self.on_enable_group, **secondary
                      ).grid(row=0, column=2, padx=(8, 0))
        ctk.CTkButton(grow, text="Disable Group", width=110, height=34, font=(FONT, 13),
                      command=self.on_disable_group, **secondary
                      ).grid(row=0, column=3, padx=(8, 0))
        ctk.CTkButton(grow, text="Edit\u2026", width=60, height=34, font=(FONT, 13),
                      command=self.open_group_editor, **secondary
                      ).grid(row=0, column=4, padx=(8, 0))
        self.refresh_group_menu()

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

        # ---- Active devices: one row per unit with HTTP on ----
        self.active_title = ctk.CTkLabel(body, text="", text_color=T["muted"],
                                         font=(FONT, 11, "bold"), anchor="w")
        self.active_title.pack(fill="x", pady=(10, 2))
        self.active_frame = ctk.CTkFrame(body, fg_color=T["card"], corner_radius=6)
        self.active_frame.pack(fill="x")
        self.active_empty = ctk.CTkLabel(self.active_frame, text="No devices have HTTP on.",
                                         text_color=T["muted"], font=(FONT, 12), anchor="w")
        self.update_active_title()

        # ---- Collapsible sections: Device Info and Activity Log ----
        box = dict(corner_radius=4, border_width=1, border_color=T["border"],
                   fg_color=T["header"], text_color="#B8C4D6", font=(MONO, 12),
                   state="disabled", wrap="word")
        self.info_sec = Collapsible(body, "DEVICE INFO", self.cfg["show_info"],
                                    lambda open_: self.on_section_toggled("show_info", open_))
        self.info_box = ctk.CTkTextbox(self.info_sec.content, height=210, **box)
        self.info_box.pack(fill="both", expand=True)
        self.log_sec = Collapsible(body, "ACTIVITY LOG", self.cfg["show_log"],
                                   lambda open_: self.on_section_toggled("show_log", open_))
        self.log_box = ctk.CTkTextbox(self.log_sec.content, height=220, **box)
        self.log_box.pack(fill="both", expand=True)

        self.logfile = win_extras.LogFile(data_dir())
        self.logfile.write(f"===== {APP_TITLE} started by {win_extras.who()} =====")
        self.host_keys = HostKeyStore(os.path.join(data_dir(), "known_hosts.json"))
        root.bind("<Return>", lambda e: self.on_open())
        (self.pw_entry if self.ip.get() else self.ip_box).focus_set()
        self.refresh_buttons()
        self.on_ip_changed()
        self.root.after(50, self.fit_height)
        self.tick()

    # ---- helpers -------------------------------------------------------
    def short_name(self, ip):
        """Nickname, else DNS name, else IP - used to prefix log lines."""
        return self.cfg["nicknames"].get(ip) or self.cfg["names"].get(ip) or ip

    def log(self, msg, ip=None):
        if ip:
            msg = f"[{self.short_name(ip)}] {msg}"
        with self.log_lock:
            self.logfile.write(msg)  # dated file in logs/ next to the exe

        def append():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", time.strftime("%H:%M:%S  ") + msg + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        self.root.after(0, append)

    def dev_log(self, ip):
        """A log function for one device (passed to the SSH code)."""
        return lambda m: self.log(m, ip)

    def on_section_toggled(self, key, is_open):
        self.cfg[key] = is_open
        save_config(self.cfg)
        self.fit_height()

    def fit_height(self):
        """Grow/shrink the window to fit its contents."""
        self.root.update_idletasks()
        h = self.root.winfo_reqheight()
        w = self.root.winfo_width()
        try:  # CustomTkinter DPI scaling
            h = self.root._reverse_window_scaling(h)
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
        net = self.cfg["net_info"].get(ip)
        parts = []
        if info:
            parts.append("\n".join(info["lines"]) + f"\n(read {info['time']})")
        elif ip:
            parts.append("No device info yet - it is read when you click Enable HTTP.")
        if net:
            parts.append("\n".join(net["lines"]) + f"\n(checked {net['time']})")
        elif ip:
            parts.append("Click Check Status for ping, hop count and certificate expiry.")
        text = "\n\n".join(parts)
        title = f"DEVICE INFO  \u2014  {self.label_for(ip)}" if (info or net) else "DEVICE INFO"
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
        checks = "disabled" if self.busy else "normal"
        for b in (self.status_btn, self.all_btn):
            b.configure(state=checks)
        any_on = any(d["state"] == "on" for d in self.active.values())
        self.all_off_btn.configure(state="normal" if any_on else "disabled")

    def set_busy(self, busy):
        self.busy = busy
        self.refresh_buttons()
        self.root.configure(cursor="watch" if busy else "")

    def host(self):
        """What the tech typed or picked: an IP or a DNS name (first word only)."""
        parts = self.ip.get().split()
        return parts[0] if parts else ""

    def find_active(self, host):
        """The active device matching an IP or DNS name, or None."""
        if host in self.active:
            return self.active[host]
        return next((d for d in self.active.values() if d["dns"] and d["dns"] == host), None)

    def recent_display(self):
        """Dropdown entries: "IP — nickname — dns-name" so techs recognise the device."""
        out = []
        for ip in self.cfg["recent_ips"]:
            parts = [ip] + [x for x in (self.cfg["nicknames"].get(ip),
                                        self.cfg["names"].get(ip)) if x]
            out.append("   —   ".join(parts))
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
            if ip in self.active:
                self.update_row(ip)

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
        for d in self.active.values():  # restart every countdown with the new setting
            if d["state"] == "on":
                d["deadline"] = self.new_deadline()

    def remember(self, ip, user, dns=None, pw=None, nick=None):
        """Save a device after a successful login: list order, names, user, password."""
        recent = [ip] + [x for x in self.cfg["recent_ips"] if x != ip]
        dropped = [x for x in recent[MAX_RECENT:] if x not in self.active]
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
        keep = set(self.cfg["recent_ips"]) | set(self.active)
        for key in ("users", "names", "nicknames", "device_info", "net_info"):
            self.cfg[key] = {k: v for k, v in self.cfg[key].items() if k in keep}
        self.cfg["username"] = user
        if pw and self.remember_pw.get():
            if not win_extras.save_password(ip, user, pw):
                self.log("(could not save the password to Windows Credential Manager)", ip)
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
        if ip not in self.active:
            for key in ("users", "names", "nicknames", "device_info", "net_info"):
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
        name = " — ".join(x for x in (nick, dns) if x)
        return f"{name} ({ip})" if name else ip

    def mode(self):
        """Commands, URL template, port and label for the web service."""
        c = self.cfg
        return c["http_on_commands"], c["http_off_commands"], c["web_url"], 80, "HTTP"

    def inputs(self, need_pw=True):
        ip = self.host()
        if not ip:
            messagebox.showwarning(APP_NAME, "Please enter the Makito IP address.")
            return None
        if need_pw and not self.pw.get():
            messagebox.showwarning(APP_NAME, "Please enter the password.")
            return None
        return ip, self.user.get().strip() or "admin", self.pw.get()

    def in_thread(self, work, done):
        """Run work() in the background, then done(result, error) in the UI thread."""
        def target():
            try:
                result, err = work(), None
            except MakitoError as exc:
                result, err = None, ErrText(str(exc), exc)
            except Exception as exc:  # unexpected - still report it
                result, err = None, ErrText(f"Unexpected error: {exc}", exc)
            self.root.after(0, lambda: done(result, err))

        threading.Thread(target=target, daemon=True).start()

    def run_in_background(self, work, done):
        """Like in_thread, but blocks the check buttons while it runs."""
        self.set_busy(True)
        self.in_thread(work, lambda r, e: (self.set_busy(False), done(r, e)))

    # ---- active devices list -------------------------------------------
    def update_active_title(self):
        self.active_title.configure(
            text=f"ACTIVE DEVICES  ({len(self.active)})" if self.active else "ACTIVE DEVICES")
        if self.active:
            self.active_empty.pack_forget()
        else:
            self.active_empty.pack(fill="x", padx=14, pady=10)

    def add_row(self, ip):
        T, d = THEME, self.active[ip]
        row = ctk.CTkFrame(self.active_frame, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=4)
        row.columnconfigure(1, weight=1)
        small = dict(self.secondary, height=26, font=(FONT, 12))
        w = {
            "frame": row,
            "dot": ctk.CTkLabel(row, text="●", font=(FONT, 15), width=16),
            "name": ctk.CTkButton(row, text="", anchor="w", height=26, corner_radius=2,
                                  fg_color="transparent", hover_color=T["border"],
                                  text_color=T["text"], font=(FONT, 12),
                                  command=lambda: self.ip.set(ip)),
            "timer": ctk.CTkLabel(row, text="", text_color=T["muted"], font=(FONT, 12),
                                  width=110, anchor="e"),
            "open": ctk.CTkButton(row, text="Open", width=60,
                                  command=lambda: self.open_browser(ip), **small),
            "off": ctk.CTkButton(row, text="Disable", width=72,
                                 command=lambda: self.disable_device(ip), **small),
        }
        w["dot"].grid(row=0, column=0)
        w["name"].grid(row=0, column=1, sticky="ew", padx=(4, 6))
        w["timer"].grid(row=0, column=2, padx=(0, 8))
        w["open"].grid(row=0, column=3, padx=(0, 6))
        w["off"].grid(row=0, column=4)
        d["row"] = w
        self.update_row(ip)
        self.update_active_title()
        self.fit_height()

    def remove_row(self, ip):
        d = self.active.pop(ip, None)
        if d and d.get("row"):
            d["row"]["frame"].destroy()
        self.update_active_title()
        self.refresh_buttons()
        self.fit_height()

    def update_row(self, ip):
        d = self.active.get(ip)
        if not d or not d.get("row"):
            return
        w, T = d["row"], THEME
        w["name"].configure(text=self.label_for(ip, d["dns"]))
        state = d["state"]
        color = {"starting": T["busy"], "stopping": T["busy"], "on": T["ok"]}[state]
        if state == "on" and d.get("error"):
            color = T["error"]
        w["dot"].configure(text_color=color)
        if state == "starting":
            timer = "turning on..."
        elif state == "stopping":
            timer = "turning off..."
        elif d["deadline"]:
            left = max(0, int(d["deadline"] - time.time()))
            timer = f"Auto-off {left // 60}:{left % 60:02d}"
        else:
            timer = "HTTP on"
        w["timer"].configure(text=timer)
        ready = "normal" if state == "on" else "disabled"
        w["open"].configure(state=ready)
        w["off"].configure(state=ready)

    # ---- auto-off timer ------------------------------------------------
    def new_deadline(self):
        minutes = AUTO_OFF_CHOICES.get(self.auto_off.get(), 0)
        return time.time() + minutes * 60 if minutes else None

    def tick(self):
        """Runs every second: countdowns, dropped sessions, auto-off."""
        for ip, d in list(self.active.items()):
            if d["state"] != "on":
                continue
            ssh = d.get("ssh")
            if ssh and not d["ssh_lost"] and not ssh.alive():
                d["ssh_lost"] = True
                self.log("WARNING: the SSH session closed. The web page may stop working. "
                         "Disable will log in again to turn HTTP off.", ip)
            if d["deadline"] and time.time() >= d["deadline"]:
                d["deadline"] = None
                self.log("Auto-off timer reached - turning the web interface off.", ip)
                self.disable_device(ip, auto=True)
            else:
                self.update_row(ip)
        self.root.after(1000, self.tick)

    # ---- enable --------------------------------------------------------
    def on_open(self):
        vals = self.inputs()
        if not vals:
            return
        host, user, pw = vals
        self.enable_host(host, user, pw, self.nick.get())

    def enable_host(self, host, user, pw, nick="", open_page=True):
        """Resolve the device, add its row and turn HTTP on (in the background)."""
        d = self.find_active(host)
        if d:  # already on (or in progress) - just reopen the page
            if d["state"] == "on":
                self.open_browser(d["ip"])
            return
        self.set_status(f"Looking up {host} ...")

        def resolve():
            ip = resolve_ip(host)
            return ip, (host if host != ip else reverse_dns(ip))

        def resolved(res, err):
            if err:
                self.fail(err)
                return
            ip, dns = res
            if ip in self.active:
                if self.active[ip]["state"] == "on":
                    self.open_browser(ip)
                return
            if nick.strip() and ip not in self.cfg["nicknames"]:
                self.set_nickname(ip, nick)
            self.active[ip] = {"ip": ip, "dns": dns, "user": user, "pw": pw, "ssh": None,
                               "ssh_lost": False, "deadline": None, "state": "starting"}
            self.add_row(ip)
            self.enable_device(ip, dns, user, pw, nick, open_page)

        self.in_thread(resolve, resolved)

    def enable_device(self, ip, dns, user, pw, nick, open_page=True):
        on_cmds, _, _, port, name = self.mode()
        log = self.dev_log(ip)

        def work():
            log(f"DNS name: {dns}" if dns else "No DNS name.")
            self.set_status(f"Turning {name} on at {self.label_for(ip, dns)} ...")
            # Stay logged in while HTTP is on: the Makito web server can stop
            # when the SSH session that started it closes (PuTTY left open works).
            ssh = MakitoSession(ip, user, pw, port=int(self.cfg["ssh_port"]), log=log,
                                host_keys=self.host_keys)
            lines = []
            try:
                info_cmd = (self.cfg.get("info_command") or "").strip()
                if info_cmd:  # read-only: show model / firmware / serial
                    try:
                        info = ssh.run([info_cmd], check_errors=False, show=False)
                        lines = device_info_lines(info)
                        if lines:
                            log("Device info:\n    " + "\n    ".join(lines))
                    except Exception as exc:
                        log(f"(could not read device info: {exc})")
                ssh.run(on_cmds)
                log(f"Waiting for the web server (port {port}) - up to 60 s ...")
                t0 = time.time()
                up = wait_for_port(ip, port, timeout=60)
            except Exception:
                ssh.close()
                raise
            if up:
                log(f"Port {port} answered after {time.time() - t0:.0f} s. "
                    "Staying logged in until you disable it.")
            else:
                log(f"Port {port} did not answer within 60 s.")
            return up, ssh, lines

        def done(res, err):
            if err:
                self.remove_row(ip)
                trusted = self.host_key_prompt(err)
                if trusted:
                    self.enable_host(ip, user, pw, nick, open_page)
                elif trusted is None:
                    self.fail(err, ip)
                return
            up, ssh, lines = res
            if lines:
                self.cfg["device_info"][ip] = {"lines": lines,
                                               "time": time.strftime("%Y-%m-%d %H:%M")}
            self.remember(ip, user, dns, pw, nick if self.host() in (ip, dns) else None)
            if self.host() in (ip, dns):
                self.ip.set(ip)
                self.show_device_info(ip)
            log(f"{name} ENABLED by {win_extras.who()}")
            d = self.active[ip]
            # The device said it started, so track it (Disable / auto-off work).
            d.update(ssh=ssh, state="on", deadline=self.new_deadline())
            if self.closing:  # window is closing - turn it straight back off
                self.disable_device(ip)
                return
            self.update_row(ip)
            self.update_active_title()
            self.refresh_buttons()
            self.refresh_group_menu()  # device type may now be known
            if up:
                self.set_status(f"{name} is ON at {self.label_for(ip, dns)}.", "ok")
                if open_page:
                    self.open_browser(ip)
                return
            d["error"] = True
            self.update_row(ip)
            self.set_status(f"{name} started on {self.label_for(ip, dns)} but the web page "
                            "is not answering.", "error")
            messagebox.showwarning(
                APP_NAME, f"{self.label_for(ip, dns)}\n\nThe Makito reported that HTTP "
                          f"started, but nothing answered on port {port} within 60 seconds."
                          "\n\nTry Open in a minute. If it still fails, send the activity "
                          "log to whoever maintains this app.")

        self.in_thread(work, done)

    def open_browser(self, ip):
        """Open the web UI by IP address."""
        url = self.mode()[2].format(ip=ip)
        self.log(f"Opening {url}", ip)
        webbrowser.open(url)

    def host_key_prompt(self, err):
        """If err is a changed host key, ask the tech; True means "trusted, retry"."""
        exc = getattr(err, "exc", None)
        if not isinstance(exc, HostKeyChanged):
            return None
        self.log("ERROR: " + str(exc).replace("\n\n", " ").replace("\n", " "), exc.host)
        self.show_log()
        ok = messagebox.askyesno(
            APP_NAME, f"{self.label_for(exc.host)}\n\n{exc}\n\nOnly continue if you know the "
                      "unit was replaced or reset. Trust the new key and continue?",
            icon="warning")
        if ok:
            self.host_keys.trust(exc.host, exc.key_type, exc.new_fp)
            self.log(f"New host key trusted by {win_extras.who()}: {exc.new_fp}", exc.host)
        return ok

    def fail(self, err, ip=None):
        self.set_status("Failed. See the log for details.", "error")
        self.log("ERROR: " + err, ip)
        self.show_log()
        where = f"{self.label_for(ip)}\n\n" if ip else ""
        messagebox.showerror(APP_NAME, where + err)

    # ---- disable -------------------------------------------------------
    def on_disable(self):
        """Disconnect & Disable HTTP for the device in the form."""
        host = self.host()
        d = self.find_active(host) if host else None
        if d:
            if d["state"] == "on":
                self.disable_device(d["ip"])
            return
        # Not enabled from this app (e.g. left on by someone else): log in fresh.
        vals = self.inputs()
        if not vals:
            return
        host, user, pw = vals

        def resolve():
            return resolve_ip(host)

        def resolved(ip, err):
            if err:
                self.fail(err)
            elif ip in self.active:
                if self.active[ip]["state"] == "on":
                    self.disable_device(ip)
            else:
                self.disable_device(ip, user=user, pw=pw)

        self.in_thread(resolve, resolved)

    def on_disable_all(self):
        for ip, d in list(self.active.items()):
            if d["state"] == "on":
                self.disable_device(ip)

    def disable_device(self, ip, auto=False, user=None, pw=None):
        """Turn HTTP off on one device, using its open SSH session if there is one."""
        _, off_cmds, _, port, name = self.mode()
        d = self.active.get(ip)
        if d:
            user, pw, held = d["user"], d["pw"], d["ssh"]
            d["state"] = "stopping"
            self.update_row(ip)
            self.refresh_buttons()
        else:
            held = None
        log = self.dev_log(ip)

        def work():
            self.set_status(f"Turning {name} off at {self.label_for(ip)} ...")
            if held and held.alive():
                log("Using the open SSH session.")
                try:
                    held.run(off_cmds)
                finally:
                    held.close()
            else:
                if held:
                    held.close(quiet=True)
                run_commands(ip, user, pw, off_cmds, port=int(self.cfg["ssh_port"]), log=log,
                             host_keys=self.host_keys)
            if not wait_for_port_closed(ip, port, timeout=20):
                raise MakitoError(
                    f"The off command was sent, but {name} (port {port}) on {ip} "
                    "is still answering.\nCheck the log for what the device replied.")

        def done(_, err):
            where = self.label_for(ip)
            if err and getattr(err, "exc", None).__class__ is HostKeyChanged:
                if ip in self.active:
                    self.active[ip].update(state="on", ssh=None)
                    self.update_row(ip)
                if self.host_key_prompt(err):
                    self.disable_device(ip, auto=auto, user=user, pw=pw)
                self.check_close_done()
                return
            if err:
                self.set_status(f"Could not turn {name} off at {where}. See the log.", "error")
                log("ERROR: " + err)
                self.show_log()
                if ip in self.active:  # still on: keep the row, mark it red
                    d = self.active[ip]
                    d.update(state="on", ssh=None, error=True)
                    if auto:
                        d["deadline"] = time.time() + 60  # retry in a minute
                        log("Auto-off will try again in 1 minute.")
                    self.update_row(ip)
                    self.refresh_buttons()
                if auto:
                    win_extras.notify(APP_NAME, f"Auto-off could NOT turn {name} off on "
                                                f"{where}. Retrying in 1 minute.")
                elif not self.closing:
                    messagebox.showerror(APP_NAME, f"{where}\n\n{err}")
                self.check_close_done()
                return
            self.remove_row(ip)
            self.remember(ip, user, self.cfg["names"].get(ip), pw)
            log(f"{name} is OFF (port {port} closed). Logged out.")
            log(f"{name} DISABLED {'by auto-off timer' if auto else 'by ' + win_extras.who()}")
            if auto:
                win_extras.notify(APP_NAME, f"Auto-off turned {name} off on {where}. "
                                            "The web page will no longer load.")
            self.set_status(f"{name} is OFF at {where}.", "idle")
            self.check_close_done()

        self.in_thread(work, done)

    # ---- groups --------------------------------------------------------
    AUTO_GROUPS = {"All encoders (auto)": "Encoder", "All decoders (auto)": "Decoder"}

    def device_type(self, ip):
        """ "Encoder" / "Decoder" from the haiversion card type, if known."""
        text = " ".join(self.cfg["device_info"].get(ip, {}).get("lines", [])).lower()
        if "decoder" in text:
            return "Decoder"
        if "encoder" in text:
            return "Encoder"
        return ""

    def known_devices(self):
        return list(dict.fromkeys(self.cfg["recent_ips"] + list(self.active)
                                  + [ip for g in self.cfg["groups"].values() for ip in g]))

    def group_members(self, name):
        if name in self.AUTO_GROUPS:
            kind = self.AUTO_GROUPS[name]
            return [ip for ip in self.known_devices() if self.device_type(ip) == kind]
        return list(self.cfg["groups"].get(name, []))

    def refresh_group_menu(self):
        names = sorted(self.cfg["groups"])
        names += [n for n in self.AUTO_GROUPS if self.group_members(n)]
        self.group_menu.configure(values=names or ["(no groups yet - click Edit)"])
        if self.group.get() not in names:
            self.group.set(names[0] if names else "(no groups yet - click Edit)")

    def creds_for(self, ip):
        """Username and password for a device: saved password, the form, or ask."""
        user = self.cfg["users"].get(ip) or self.user.get().strip() or "admin"
        pw = win_extras.get_password(ip, user)
        if not pw and self.host() == ip:
            pw = self.pw.get()
        if not pw:
            from tkinter import simpledialog
            pw = simpledialog.askstring(APP_NAME, f"Password for {self.label_for(ip)}\n"
                                                  f"(user {user}):", show="\u2022",
                                        parent=self.root)
        return user, pw

    def on_enable_group(self):
        name = self.group.get()
        members = self.group_members(name)
        if not members:
            messagebox.showinfo(APP_NAME, "This group has no devices. Click Edit to add some.")
            return
        self.log(f"Enabling group \"{name}\" ({len(members)} devices)")
        for ip in members:
            d = self.active.get(ip)
            if d:
                continue  # already on or switching
            user, pw = self.creds_for(ip)
            if not pw:
                self.log("Skipped - no password.", ip)
                continue
            self.enable_host(ip, user, pw, open_page=False)

    def on_disable_group(self):
        name = self.group.get()
        members = self.group_members(name)
        if not members:
            return
        self.log(f"Disabling group \"{name}\" ({len(members)} devices)")
        for ip in members:
            d = self.active.get(ip)
            if d:
                if d["state"] == "on":
                    self.disable_device(ip)
                continue
            # Not on from this app - only log in if its web server is answering.
            def check(ip=ip):
                return port_open(ip, 80)

            def checked(up, err, ip=ip):
                if not up:
                    self.log("HTTP already off.", ip)
                    return
                user, pw = self.creds_for(ip)
                if pw:
                    self.disable_device(ip, user=user, pw=pw)
                else:
                    self.log("Skipped - no password.", ip)

            self.in_thread(check, checked)

    def open_group_editor(self):
        GroupEditor(self)

    # ---- checks --------------------------------------------------------
    def probe(self, ip):
        """Network checks for one device (runs in a worker thread). Changes nothing."""
        ssh_port = int(self.cfg["ssh_port"])
        res = {"ssh": port_open(ip, ssh_port), "http": port_open(ip, 80),
               "https": port_open(ip, 443)}
        res["ping"] = ping_stats(ip)
        res["cert"] = cert_info(ip) if res["https"] else None
        return res

    def net_lines(self, res):
        onoff = lambda b: "ON" if b else "off"
        p = res["ping"]
        if p["avg_ms"] is not None:
            ms = "<1" if p["avg_ms"] < 1 else p["avg_ms"]
            ping = f"Ping: {ms} ms average, {p['loss_pct']:.0f}% loss"
            hops = (f"Hops: {p['hops']} (reply TTL {p['ttl']})" if p["hops"] is not None
                    else "Hops: unknown")
        else:
            ping, hops = "Ping: no reply (ICMP may be blocked)", "Hops: unknown"
        cert, level = describe_cert(res["cert"], int(self.cfg.get("cert_warn_days", 30)))
        lines = [f"HTTP {onoff(res['http'])}   HTTPS {onoff(res['https'])}   "
                 f"SSH {onoff(res['ssh'])}", ping, hops, cert]
        return lines, level

    def on_check_status(self):
        """Ports, ping, hop count and certificate for the device in the form."""
        if self.busy:
            return
        host = self.host()
        if not host:
            messagebox.showwarning(APP_NAME, "Please enter the Makito IP address.")
            return
        ip = host

        def work():
            nonlocal ip
            ip = resolve_ip(host)
            self.set_status(f"Checking {ip} (ping, ports, certificate) ...")
            return self.probe(ip)

        def done(res, err):
            if err:
                self.set_status("Status check failed.", "error")
                self.log("ERROR: " + err)
                self.show_log()
                return
            if not (res["ssh"] or res["http"] or res["https"] or res["ping"]["avg_ms"]):
                msg = unreachable_message(ip, int(self.cfg["ssh_port"])).replace("\n", " ")
                self.log(f"Status: {msg}", ip)
                self.set_status(f"{self.label_for(ip)} is not reachable.", "error")
                return
            lines, level = self.net_lines(res)
            self.log("Status:\n    " + "\n    ".join(lines), ip)
            self.cfg["net_info"][ip] = {"lines": lines, "time": time.strftime("%Y-%m-%d %H:%M")}
            if ip in self.cfg["recent_ips"] or ip in self.active:
                save_config(self.cfg)
            if self.host() in (ip, host):
                self.show_device_info(ip)
            kind = {"bad": "error", "warn": "busy"}.get(level, "ok" if res["http"] else "idle")
            summary = f"{self.label_for(ip)}:  HTTP {'ON' if res['http'] else 'off'}"
            if res["ping"]["avg_ms"] is not None:
                ms = res["ping"]["avg_ms"]
                summary += ",  <1 ms" if ms < 1 else f",  {ms} ms"
            if level == "bad":
                summary += ",  CERTIFICATE PROBLEM"
            elif level == "warn":
                summary += ",  certificate expires soon"
            self.set_status(summary, kind)
            if level in ("bad", "warn"):
                messagebox.showwarning(APP_NAME, f"{self.label_for(ip)}\n\n{lines[3]}")

        self.run_in_background(work, done)

    def on_check_all(self):
        """Check every saved device at once: HTTP left on, ping, hops, certificates."""
        if self.busy:
            return
        ips = self.known_devices()
        if not ips:
            messagebox.showinfo(APP_NAME, "No saved devices yet.")
            return

        def work():
            from concurrent.futures import ThreadPoolExecutor
            self.set_status(f"Checking {len(ips)} devices (ping, ports, certificates) ...")
            with ThreadPoolExecutor(max_workers=len(ips)) as pool:
                return list(zip(ips, pool.map(self.probe, ips)))

        def done(results, err):
            if err:
                self.set_status("Check failed.", "error")
                self.log("ERROR: " + err)
                self.show_log()
                return
            now = time.strftime("%Y-%m-%d %H:%M")
            warn_days = int(self.cfg.get("cert_warn_days", 30))
            self.log(f"Status of all {len(results)} saved devices:")
            left_on, certs, unreachable = [], [], []
            for ip, res in results:
                reachable = res["ssh"] or res["http"] or res["https"] or res["ping"]["avg_ms"]
                if res["http"]:
                    state = "HTTP ON (this app)" if ip in self.active else "HTTP ON"
                else:
                    state = "HTTP off" if reachable else "not reachable"
                p = res["ping"]
                ping = ("no ping" if p["avg_ms"] is None else
                        "<1 ms" if p["avg_ms"] < 1 else f"{p['avg_ms']} ms")
                hops = f"{p['hops']} hops" if p["hops"] is not None else "? hops"
                cert_line, level = describe_cert(res["cert"], warn_days)
                c = res["cert"]
                cert = ("cert EXPIRED" if c and c["expired"] else
                        f"cert {c['days_left']}d" if c else "no cert")
                self.log(f"    {state:<19} {ping:>9}  {hops:<7}  {cert:<12}  {self.label_for(ip)}")
                if reachable:
                    self.cfg["net_info"][ip] = {"lines": self.net_lines(res)[0], "time": now}
                else:
                    unreachable.append(ip)
                if res["http"] and ip not in self.active:
                    left_on.append(self.label_for(ip))
                if level in ("bad", "warn"):
                    certs.append(f"{self.label_for(ip)}: {cert_line.split(': ', 1)[1]}")
            save_config(self.cfg)
            self.show_device_info(self.host())
            warn = []
            if left_on:
                warn.append("HTTP is ON (not turned on by this app) on:\n" + "\n".join(left_on))
            if certs:
                warn.append("Certificates expired or expiring soon:\n" + "\n".join(certs))
            if warn:
                self.set_status(f"{len(left_on)} left on, {len(certs)} certificate problem(s).",
                                "error")
                messagebox.showwarning(APP_NAME, "\n\n".join(warn))
            else:
                extra = f" ({len(unreachable)} not reachable)" if unreachable else ""
                self.set_status(f"All clear: nothing left on, certificates OK{extra}.", "idle")

        self.run_in_background(work, done)

    # ---- closing -------------------------------------------------------
    def on_close(self):
        """Window X button: offer to turn HTTP off on every active device."""
        if self.closing:
            return
        if not self.active:
            self.root.destroy()
            return
        names = "\n".join(self.label_for(ip) for ip in self.active)
        ans = messagebox.askyesnocancel(
            APP_NAME, f"HTTP is still ON on {len(self.active)} device(s):\n\n{names}\n\n"
                      "Turn them all off before closing?\n\n(If you choose No, closing the "
                      "app logs out of SSH, which may also stop the web pages.)")
        if ans is None:
            return
        if not ans:
            self.root.destroy()
            return
        self.closing = True
        self.set_status("Turning everything off before closing ...")
        self.on_disable_all()
        self.check_close_done()

    def check_close_done(self):
        """While closing: once nothing is still switching, close (or ask)."""
        if not self.closing:
            return
        if any(d["state"] != "on" for d in self.active.values()):
            return  # still working on some
        if not self.active:
            self.root.destroy()
            return
        names = "\n".join(self.label_for(ip) for ip in self.active)
        if messagebox.askyesno(APP_NAME, f"Could not turn HTTP off on:\n\n{names}\n\n"
                                         "Close anyway?"):
            self.root.destroy()
        else:
            self.closing = False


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
