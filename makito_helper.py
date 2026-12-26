"""Makito Helper - turn the HTTP web UI of a Haivision Makito on and off over SSH."""
import csv
import json
import re
import os
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from collections import deque
from tkinter import ttk
import webbrowser

import customtkinter as ctk
from PIL import Image

import fleet
import monitor
import ops
import splash
import ui_widgets as uw
import win_extras
from fleet import FleetMixin
from monitor import MonitorMixin
from ops import OpsMixin, load_policy
from version import __version__
from makito_ssh import (STREAM_COMMAND, VIDENC_COMMAND, VIDDEC_COMMAND, parse_decoders,
                        parse_encoders, parse_streams, stream_summary,
                        HostKeyChanged, HostKeyStore, MakitoError, MakitoSession,
                        cert_info, describe_cert, device_info_lines, ping_stats, is_ip, port_open, resolve_ip, reverse_dns,
                        run_commands, unreachable_message, wait_for_port,
                        wait_for_port_closed)

APP_NAME = "SI Makito Helper"
APP_TITLE = f"{APP_NAME} v{__version__}"
messagebox = uw.Dialogs(APP_NAME)   # dark, themed replacements for tkinter.messagebox
MAX_RECENT = 10

DEFAULT_CONFIG = {
    "recent_ips": [],  # most recent first, max MAX_RECENT (picks the startup device)
    "devices": [],     # every saved device (added, connected or imported) until removed
    "types": {},       # IP -> "Encoder" / "Decoder" (from an imported CSV)
    "users": {},       # IP -> username last used with it
    "names": {},       # IP -> DNS name (shown in the list)
    "nicknames": {},   # IP -> name the tech typed, e.g. "Studio B encoder"
    "remember_password": True,  # passwords go to Windows Credential Manager
    # Read-only command run after login to show model / firmware / serial.
    "info_command": "haiversion",
    "device_info": {},    # IP -> {"lines": [...], "time": "..."} from the last connect
    "net_info": {},       # IP -> {"lines": [...], "time": "..."} from the last Check Status
    "streams": {},        # IP -> {"list": [...], "time": "..."} from `stream all get all`
    "check_streams": True,  # Check All also reads streams (devices with a saved password)
    "groups": {},         # group name -> [IP, ...]
    "cert_warn_days": 30,  # warn when the HTTPS certificate expires within this many days
    "max_parallel": 8,     # devices switched on at the same time (the rest wait in a queue)
    "sort": ["name", False],  # device list sort column and descending flag
    "check_parallel": 32,  # devices checked at the same time by Check All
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
    "favorites": [],          # devices pinned to the top of the list
    "viddec_command": "viddec all get all",   # decoder health (read-only)
    "reboot_command": "reboot",               # sent by Reboot (the unit asks y/N; answered)
    "reboot_wait_s": 420,      # how long to wait for a rebooted unit to answer SSH again
    "ask_reason": True,        # ask for an optional reason on Stop stream / Reboot (logged)
    "read_only": False,        # block stream stop/start and reboot (policy.json can force it)
    "auto_check_minutes": 0,   # background checks every N minutes (0 = off)
    "auto_check_scope": "all", # "all" | "favorites"
    "notify_problems": True,   # Windows notification when a background check finds a new problem
    "history_days": 14,        # stream history kept for the charts
    "shared_list": "",         # path of a shared device list (CSV or JSON on a network share)
    "backup_commands": ["haiversion", "stream all get all", "videnc all get all",
                        "audenc all get all", "viddec all get all", "auddec all get all"],
}

def natural_key(text):
    """Sort "unit 2" before "unit 10"."""
    import re
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", text.lower())]


AUTO_OFF_CHOICES = {"Off": 0, "15 min": 15, "30 min": 30, "1 hour": 60, "2 hours": 120}


def app_dir():
    """Folder of the exe (or this script) - settings and logs live here."""
    return os.path.dirname(sys.executable if getattr(sys, "frozen", False)
                           else os.path.abspath(__file__))


_data_dir = None


def data_dir():
    """Where settings, logs and saved host keys go.

    Windows: next to the exe when that folder is writable (portable use); otherwise
    %APPDATA%\\MakitoHelper (e.g. when installed under Program Files).
    macOS app: ~/Library/Application Support/MakitoHelper (never inside the signed
    .app bundle - writing there would break its code signature).
    """
    global _data_dir
    if _data_dir is None and sys.platform == "darwin" and getattr(sys, "frozen", False):
        _data_dir = os.path.expanduser("~/Library/Application Support/MakitoHelper")
        os.makedirs(_data_dir, exist_ok=True)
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
    cfg["devices"] = list(dict.fromkeys(list(cfg.get("devices") or []) + cfg["recent_ips"]))
    cfg["types"] = dict(cfg.get("types") or {})
    cfg["favorites"] = list(cfg.get("favorites") or [])
    cfg["backup_commands"] = list(cfg.get("backup_commands") or [])
    cfg["users"] = dict(cfg.get("users") or {})
    cfg["names"] = dict(cfg.get("names") or {})
    cfg["nicknames"] = dict(cfg.get("nicknames") or {})
    cfg["device_info"] = dict(cfg.get("device_info") or {})
    cfg["net_info"] = dict(cfg.get("net_info") or {})
    cfg["streams"] = dict(cfg.get("streams") or {})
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
THEMES = {}
THEMES["streaming_idiot"] = {
    # Streaming Idiot plugin family (style guide v1, Dec 2026)
    "bg": "#23213d",          # plugin-ground: window background
    "header": "#1c1a33",      # header band (ground, a touch deeper)
    "display": "#16152a",     # plugin-display: inside the glass display panels
    "bezel": "#4a4672",       # plugin-bezel: display frame, dropdown borders
    "control": "#2b2848",     # plugin-control: buttons, inputs, toggle tracks
    "card": "#2b2848",        # raised panels (same as control)
    "input": "#16152a",       # input fill
    "border": "#4a4672",      # input / outline borders (bezel)
    "divider": "#3b3f60",     # navy-700 hairlines
    "lavender": "#4a4572",    # open dropdown / menu panel
    "current": "#3d6680",     # teal-blue "current item" fill (preset menu)
    "text": "#FFFFFF",        # plugin-label
    "muted": "#a9a5c4",       # plugin-value: readouts, labels
    "body": "#d4d1e6",        # ink-body: running text (log)
    "faint": "#8d89ae",       # disabled text, hints (4.6:1 on the background)
    "accent": "#ffd23f",      # accent-makito: this tool's one signal (golden yellow)
    "accent_hover": "#f0bf1f",
    "accent_text": "#14183c", # navy text on the accent / pill
    "pill": "#f8b97a",        # gradient-action-pill (peach -> gold), the one loud moment
    "pill_hover": "#f3a964",
    "ok": "#5ee08a",          # status: HTTP on
    "busy": "#6fe3ff",        # status: switching (knob-ring cyan)
    "error": "#ff5c6c",       # status: problem
    "idle": "#6b6890",        # status: idle
    # literals that used to be hard-coded
    "hover": "#38345c",       # hover on secondary buttons / segments
    "disabled_on_accent": "#5a5470",
    "disabled_on_pill": "#7a6a5a",
    "knob": "#d9d6ea",        # switch knob
    "warn": "#ffb020",        # amber text (connecting streams)
    "pill_bad_bg": "#45202c", "pill_ok_bg": "#1f3b33", "pill_info_bg": "#1d3a4a",
    "side": "#23213d",        # left pane background
    "danger_hover": "#e0485a",
    "accent_fill": "#ffd23f", "accent_fill_hover": "#f0bf1f",   # filled primary buttons
    "radius": 6,              # button corner radius
}
THEMES["haivision"] = {
    # Haivision Makito X4 web UI: neutral charcoal ground, lighter grey cards, slate-blue
    # navigation, teal for whatever is active, green for healthy, blue for "running".
    "bg": "#222327",          # page background
    "header": "#1e1f23",      # top bar
    "display": "#2c2d32",     # lists and tables (inner stat boxes)
    "bezel": "#3a3b41",       # card frames
    "control": "#34353b",     # buttons / cards
    "card": "#34353b",
    "input": "#2a2b30",       # dropdowns and text boxes
    "border": "#5a5c63",
    "divider": "#2f3035",
    "lavender": "#34353b",    # menus
    "current": "#2a5560",     # selected row (teal-tinted)
    "text": "#FFFFFF",
    "muted": "#a3a5ac",
    "body": "#d8d9de",
    "faint": "#93969e",       # hints (4.6:1 on lists, 5:1 on the page)
    "accent": "#2ec5cc",      # Makito teal: active tab, chips, links
    "accent_hover": "#27b0b6",
    "accent_text": "#0f2327", # dark text on teal (7.7:1; white would be 2.1:1)
    "accent_fill": "#2ec5cc", "accent_fill_hover": "#27b0b6",
    "pill": "#2ec5cc",        # main action: teal button
    "pill_hover": "#27b0b6",
    "ok": "#5ad97a",          # memory-ring green
    "busy": "#4d8fe8",        # running-card blue
    "error": "#ff6b6b",
    "idle": "#6b6d74",
    "hover": "#404148",
    "disabled_on_accent": "#3d6b6e",
    "disabled_on_pill": "#3d6b6e",
    "knob": "#e3e5e9",
    "warn": "#f2b705",
    "pill_bad_bg": "#4a2629", "pill_ok_bg": "#1f3d2a", "pill_info_bg": "#1f3a4f",
    "side": "#1f2c39",        # slate-blue navigation pane
    "danger_hover": "#e85a5a",
    "radius": 4,
}
THEME_NAMES = {"streaming_idiot": "Streaming Idiot", "haivision": "Haivision"}
DEFAULT_THEME = "streaming_idiot"   # the shared Broadcast Tools look; Haivision stays as an option
THEME = dict(THEMES[DEFAULT_THEME])
if sys.platform == "darwin":
    FONT, MONO = "Helvetica Neue", "Menlo"
elif sys.platform.startswith("win"):
    FONT, MONO = "Segoe UI", "Consolas"
else:
    FONT, MONO = "DejaVu Sans", "DejaVu Sans Mono"
FONT_SEMI = FONT_XB = FONT   # Inter SemiBold / ExtraBold once the bundled fonts load
FONT_BRAND = None            # Bai Jamjuree SemiBold: the SI wordmark face shared by every tool


def xb(size):
    """Heavy heading font: Inter ExtraBold, or the regular face in bold as a fallback."""
    return (FONT_XB, size) if FONT_XB != FONT else (FONT, size, "bold")


def brand(size):
    """The SI wordmark face (Bai Jamjuree SemiBold, as in the SI plugins), else the heading font."""
    if not FONT_BRAND:
        return xb(size)
    # Windows lists the SemiBold file as its own family; elsewhere ask the family for bold
    return (FONT_BRAND, size) if FONT_BRAND.endswith("SemiBold") else (FONT_BRAND, size, "bold")
uw.THEME = THEME


class ErrText(str):
    """An error message that also carries the exception (for host-key prompts)."""

    def __new__(cls, text, exc=None):
        obj = super().__new__(cls, text)
        obj.exc = exc
        return obj


class GroupEditor:
    """Window to create, change or delete a named group (fast with hundreds of devices)."""

    def __init__(self, app, new=False, preticked=None):
        self.app, T = app, THEME
        self.win = ctk.CTkToplevel(app.root)
        uw.style_window(self.win)
        self.win.title(f"{APP_NAME} - {'New group' if new else 'Edit group'}")
        self.win.geometry("620x620")
        self.win.configure(fg_color=T["bg"])
        self.win.transient(app.root)
        self.win.after(100, self.win.grab_set)  # modal

        frm = ctk.CTkFrame(self.win, fg_color="transparent")
        frm.pack(fill="both", expand=True, padx=18, pady=16)
        ctk.CTkLabel(frm, text="Group name", text_color=T["muted"],
                     font=(FONT, 12)).pack(anchor="w")
        editing = (not new and app.sel[0] == "group" and app.group.get() in app.cfg["groups"])
        self.name = tk.StringVar(value=app.group.get() if editing else "")
        self.name_box = ctk.CTkComboBox(
            frm, values=sorted(app.cfg["groups"]), variable=self.name, height=36,
            corner_radius=3, border_width=1, fg_color=T["input"], border_color=T["border"],
            button_color=T["border"], button_hover_color=T["accent"],
            dropdown_fg_color=T["lavender"], dropdown_hover_color=T["current"],
            dropdown_text_color=T["text"], text_color=T["text"], font=(FONT, 14),
            command=lambda _: self.load())
        self.name_box.pack(fill="x", pady=(2, 10))

        bar = ctk.CTkFrame(frm, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 6))
        self.filter = ctk.CTkEntry(bar, height=30, corner_radius=3, border_width=1,
                                   fg_color=T["input"], border_color=T["border"],
                                   text_color=T["text"], font=(FONT, 12),
                                   placeholder_text="Filter devices (name, IP, ENC/DEC)")
        self.filter.pack(side="left", fill="x", expand=True)
        self.filter.bind("<KeyRelease>", lambda e: self.fill())
        ctk.CTkButton(bar, text="Tick all shown", width=110, height=30, font=(FONT, 12),
                      command=lambda: self.tick_shown(True), **app.secondary
                      ).pack(side="left", padx=(8, 0))
        ctk.CTkButton(bar, text="Untick all shown", width=120, height=30, font=(FONT, 12),
                      command=lambda: self.tick_shown(False), **app.secondary
                      ).pack(side="left", padx=(8, 0))
        self.count = ctk.CTkLabel(frm, text="", text_color=T["muted"], font=(FONT, 11),
                                  anchor="w")
        self.count.pack(anchor="w")
        lf = ctk.CTkFrame(frm, fg_color="transparent")
        lf.pack(fill="both", expand=True, pady=(2, 10))
        self.tree, sb = app.make_tree(lf, ("ip", "type"), ("Device  (click to tick)", "IP", "Type"),
                                      (300, 130, 70), select="none")
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Button-1>", self.on_click)
        self.devices = app.known_devices()
        self.ticked = set()
        self.preticked = set(preticked or [])

        btns = ctk.CTkFrame(frm, fg_color="transparent")
        btns.pack(fill="x")
        ctk.CTkButton(btns, text="Save Group", height=36, font=(FONT, 13, "bold"),
                      command=self.save, **app.primary).pack(side="left")
        ctk.CTkButton(btns, text="Delete Group", height=36, font=(FONT, 13),
                      command=self.delete, **app.secondary).pack(side="left", padx=8)
        ctk.CTkButton(btns, text="Close", height=36, font=(FONT, 13),
                      command=self.win.destroy, **app.secondary).pack(side="right")
        self.load()

    def shown(self):
        q = self.filter.get().strip().lower()
        out = []
        for ip in self.devices:
            kind = {"Encoder": "enc encoder", "Decoder": "dec decoder"}.get(
                self.app.device_type(ip), "")
            hay = f"{ip} {self.app.device_name(ip)} {self.app.cfg['names'].get(ip, '')} {kind}"
            if not q or q in hay.lower():
                out.append(ip)
        return sorted(out, key=lambda i: natural_key(self.app.device_name(i)))

    def fill(self):
        t = self.tree
        t.delete(*t.get_children())
        for ip in self.shown():
            mark = "\u2611" if ip in self.ticked else "\u2610"
            t.insert("", "end", iid=ip, text=f" {mark}  {self.app.device_name(ip)}",
                     values=(ip, self.app.device_type(ip)))
        self.count.configure(text=f"{len(self.ticked)} ticked of {len(self.devices)} devices")

    def on_click(self, event):
        ip = self.tree.identify_row(event.y)
        if not ip:
            return
        self.ticked.symmetric_difference_update({ip})
        mark = "\u2611" if ip in self.ticked else "\u2610"
        self.tree.item(ip, text=f" {mark}  {self.app.device_name(ip)}")
        self.count.configure(text=f"{len(self.ticked)} ticked of {len(self.devices)} devices")
        return "break"

    def tick_shown(self, on):
        ips = set(self.shown())
        self.ticked = (self.ticked | ips) if on else (self.ticked - ips)
        self.fill()

    def load(self):
        self.ticked = set(self.app.cfg["groups"].get(self.name.get().strip(), []))
        if getattr(self, "preticked", None):
            self.ticked |= self.preticked
            self.preticked = None
        self.fill()

    # kept for compatibility with older code/tests
    @property
    def checks(self):
        class _Var:
            def __init__(s2, ip): s2.ip = ip
            def get(s2): return s2.ip in self.ticked
            def set(s2, v):
                (self.ticked.add if v else self.ticked.discard)(s2.ip)
        return {ip: _Var(ip) for ip in self.devices}

    def save(self):
        name = self.name.get().strip()
        if not name or name in self.app.AUTO_GROUPS:
            messagebox.showwarning(APP_NAME, "Please type a group name.", parent=self.win)
            return
        members = [ip for ip in self.devices if ip in self.ticked]
        if not members:
            messagebox.showwarning(APP_NAME, "Tick at least one device.", parent=self.win)
            return
        self.app.cfg["groups"][name] = members
        save_config(self.app.cfg)
        self.app.select_group(name)
        self.name_box.configure(values=sorted(self.app.cfg["groups"]))
        self.app.log(f'Saved group "{name}" ({len(members)} devices)')
        self.app.toast.show(f'Group "{name}" saved', f"{len(members)} devices")

    def delete(self):
        name = self.name.get().strip()
        if name in self.app.cfg["groups"] and messagebox.askyesno(
                APP_NAME, f'Delete the group "{name}"?\n(The devices are not affected.)',
                parent=self.win):
            del self.app.cfg["groups"][name]
            save_config(self.app.cfg)
            if self.app.sel == ("group", name):
                self.app.go_home()
            self.app.refresh_group_menu()
            self.name.set("")
            self.name_box.configure(values=sorted(self.app.cfg["groups"]))
            self.load()


for _mod in (fleet, monitor, ops):
    _mod.bind(sys.modules[__name__])   # the mixins use this module's THEME, dialogs, settings


class App(FleetMixin, MonitorMixin, OpsMixin):
    """Two-pane window: device & group list on the left, the selection on the right."""

    def __init__(self, root, progress=None):
        self.root = root
        step = progress or (lambda text, frac: None)   # startup splash (see splash.py)
        step("Reading settings", 0.12)
        self.cfg = load_config()
        # Devices with HTTP on (or being switched), by IP. Each has its own SSH
        # session, auto-off deadline and state: "starting" | "on" | "stopping".
        # Passwords stay in memory only.
        self.active = {}
        self.busy = False         # only the status checks block their buttons
        self.closing = False      # turning everything off before closing
        self.log_lock = threading.Lock()
        self.log_entries = []     # (ip or None, "HH:MM:SS  text")
        self.sel = ("new", None)  # ("device", host) | ("group", name) | ("new", None)
        self.queue = deque()      # IPs waiting to be switched on (state "queued")
        self.batch = None         # group operation in progress: summary at the end
        self._refresh_job = None  # coalesces sidebar refreshes
        self._save_job = None     # coalesces settings saves
        self._selecting = False   # ignore tree events we caused ourselves
        self.multi = set()        # devices selected together in the list (Ctrl/Shift-click)
        self.lookup_job = None
        THEME.update(THEMES.get(self.cfg.get("theme"), THEMES[DEFAULT_THEME]))
        T = THEME

        root.title(APP_TITLE)
        uw.style_window(root)     # app icon + dark title bar
        root.geometry("1220x780")
        root.minsize(1060, 640)
        root.configure(fg_color=T["bg"])
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        # ---- shared state (the rest of the code reads these) ----
        recent = self.cfg["recent_ips"]
        self.ip = tk.StringVar()          # selected device: IP or DNS name
        self.nick = tk.StringVar()
        self.user = tk.StringVar(value=self.cfg.get("username", "admin"))
        self.pw = tk.StringVar()
        self.group = tk.StringVar()
        self.remember_pw = tk.BooleanVar(value=bool(self.cfg.get("remember_password", True)))
        self.show_pw = tk.BooleanVar()
        self.auto_off = tk.StringVar(value=self.cfg["auto_off"])
        self.status = tk.StringVar(value="Ready.")
        self.policy = load_policy()

        self.build_ui(step)
        step("Opening the log and saved SSH host keys", 0.62)
        self.logfile = win_extras.LogFile(data_dir())
        self.logfile.write(f"===== {APP_TITLE} started by {win_extras.who()} =====")
        self.host_keys = HostKeyStore(os.path.join(data_dir(), "known_hosts.json"))
        self.ip.trace_add("write", lambda *a: self.on_ip_changed())
        step("Connecting to the Windows password store" if sys.platform.startswith("win")
             else "Connecting to the password store", 0.72)
        try:
            win_extras._kr()   # load the keyring backend now rather than on first use
        except Exception:
            pass

        n = len(self.cfg["devices"])
        step(f"Loading {n} saved device{'s' if n != 1 else ''}", 0.84)
        self.go_home()
        self.refresh_sidebar(now=True)
        step("Restoring the last device", 0.95)
        self.update_active_title()
        self.tick()
        self.start_monitor()
        self.root.after(1500, lambda: self.sync_shared_list(quiet=True))

    # ---- building the window -------------------------------------------
    def build_ui(self, step=lambda text, frac: None):
        """Every widget in the window. Also run again to switch themes without a restart."""
        T, root = THEME, self.root
        self.secondary = dict(corner_radius=T["radius"], fg_color=T["control"], border_width=1,
                              border_color=T["bezel"], hover_color=T["hover"],
                              text_color=T["text"], text_color_disabled=THEME["faint"])
        self.primary = dict(corner_radius=T["radius"], fg_color=T["accent_fill"],
                            hover_color=T["accent_fill_hover"], text_color=T["accent_text"],
                            text_color_disabled=T["disabled_on_accent"])
        step("Building the window", 0.25)
        self.setup_tree_style()
        self.build_header()
        self.build_statusbar()
        body = ctk.CTkFrame(root, fg_color="transparent")
        body.pack(fill="both", expand=True)
        body.columnconfigure(2, weight=1)
        body.rowconfigure(0, weight=1)
        step("Building the device list", 0.38)
        self.build_sidebar(body)
        tk.Frame(body, bg=THEME["display"], width=1).grid(row=0, column=1, sticky="ns")
        step("Building the device panels", 0.5)
        self.build_detail(body)
        self.toast = uw.Toast(root)
        self.build_context_menu()
        self.bind_shortcuts()
        self.add_tooltips()

    def rebuild_ui(self):
        """Apply a new theme in place: rebuild the widgets, keep devices, sessions and log."""
        sel, tab, filt = self.sel, getattr(self, "tab", "Overview"), self.filter.get()
        search = self.search_text()
        for w in list(self.root.winfo_children()):
            try:
                w.destroy()
            except Exception:
                pass
        self._refresh_job = None
        self.root.configure(fg_color=THEME["bg"])
        uw.dark_titlebar(self.root)
        self.build_ui()
        self.filter.set(filt)
        if search:
            self.search_entry.insert(0, search)
        self.refresh_sidebar(now=True)
        if sel[0] == "device" and sel[1]:
            self.select_device(sel[1])
            self.show_tab(tab)
        elif sel[0] == "group":
            self.select_group(sel[1])
        else:
            self.go_home()
        self.render_log()
        self.refresh_buttons()
        self.update_active_title()
    def build_header(self):
        T, root = THEME, self.root
        header = ctk.CTkFrame(root, fg_color=T["header"], corner_radius=0, height=70)
        header.pack(fill="x")
        header.pack_propagate(False)
        self.build_theme_picker(header)
        self.build_tools_button(header)
        if (self.cfg.get("theme") or DEFAULT_THEME) == "haivision":
            self.build_header_haivision(header)
        else:
            self.build_header_si(header)
        ctk.CTkFrame(root, fg_color=T["divider"], height=1, corner_radius=0).pack(fill="x")

    def build_header_haivision(self, header):
        """Makito web UI lockup: white HAIVISION wordmark, product name, teal role line."""
        T = THEME
        lock = ctk.CTkFrame(header, fg_color="transparent")
        lock.pack(side="left", padx=(22, 0), pady=(8, 6))
        self.logo_img = uw.wordmark("haivision_logo.png", 11, "#FFFFFF")
        if self.logo_img:
            ctk.CTkLabel(lock, image=self.logo_img, text="", height=11).pack(anchor="w")
        else:
            ctk.CTkLabel(lock, text="HAIVISION", font=(FONT, 10, "bold"), text_color=T["text"],
                         height=11).pack(anchor="w")
        line = ctk.CTkFrame(lock, fg_color="transparent")
        line.pack(anchor="w")
        ctk.CTkLabel(line, text="Makito Helper", font=(FONT, 22), text_color=T["text"],
                     height=28).pack(side="left")
        ctk.CTkLabel(line, text=f"  v{__version__}", font=(FONT, 10), text_color=T["muted"],
                     height=28, anchor="s").pack(side="left", anchor="s", pady=(0, 4))
        ctk.CTkLabel(lock, text="FLEET CONTROL", font=(FONT_SEMI, 11, "bold"),
                     text_color=T["accent"], height=14).pack(anchor="w")
        ctk.CTkLabel(header, text="Makito web UI on when you need it, off when you don't.",
                     font=(FONT, 11), text_color=T["faint"]).pack(side="right", padx=20)

    def build_theme_picker(self, header):
        T = THEME
        names = list(THEME_NAMES.values())
        self.theme_var = tk.StringVar(
            value=THEME_NAMES.get(self.cfg.get("theme"), THEME_NAMES[DEFAULT_THEME]))
        box = ctk.CTkFrame(header, fg_color="transparent")
        box.pack(side="right", padx=(0, 16))
        ctk.CTkLabel(box, text="Theme", text_color=T["muted"], font=(FONT, 11)).pack(
            side="left", padx=(0, 6))
        ctk.CTkOptionMenu(box, values=names, variable=self.theme_var, width=140, height=26,
                          corner_radius=3, font=(FONT, 12), fg_color=T["input"],
                          button_color=T["border"], button_hover_color=T["accent"],
                          text_color=T["text"], dropdown_fg_color=T["lavender"],
                          dropdown_hover_color=T["current"], dropdown_text_color=T["text"],
                          command=self.on_theme_changed).pack(side="left")

    def on_theme_changed(self, label):
        key = next(k for k, v in THEME_NAMES.items() if v == label)
        if key == (self.cfg.get("theme") or DEFAULT_THEME):
            return
        self.cfg["theme"] = key
        self._save_now()
        THEME.update(THEMES[key])
        try:
            self.rebuild_ui()
        except Exception as exc:   # never leave a half-built window: fall back to a restart
            self.logfile.write(f"Theme rebuild failed: {exc!r}")
            if not self.active:
                self.restart_app()

    def restart_app(self):
        """Start a fresh copy of the app and close this one (used to apply a new theme)."""
        import subprocess
        if getattr(sys, "frozen", False):
            args = [sys.executable] + sys.argv[1:]
        else:
            args = [sys.executable, os.path.abspath(sys.argv[0])] + sys.argv[1:]
        env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")  # new onefile extraction
        try:
            subprocess.Popen(args, env=env, close_fds=True)
        except Exception as exc:
            messagebox.showinfo(APP_NAME, f"Restart the app to use the new theme.\n\n({exc})")
            return
        self.root.destroy()

    def build_header_si(self, header):
        """SI lockup: the emblem (its speed streaks are part of the icon), SI + NAME in the accent,
        version, byline. The same lockup every Broadcast Tools app uses."""
        T = THEME
        try:
            img = Image.open(resource_path(os.path.join("assets", "app_icon.png")))
            self.logo_img = ctk.CTkImage(img, size=(52, 52))
            ctk.CTkLabel(header, image=self.logo_img, text="").pack(side="left", padx=(12, 6))
        except Exception:
            pass  # icon missing - lockup still works without it
        lock = ctk.CTkFrame(header, fg_color="transparent")
        lock.pack(side="left", pady=(10, 8))
        line = ctk.CTkFrame(lock, fg_color="transparent")
        line.pack(anchor="w")
        ctk.CTkLabel(line, text="SI", font=brand(23), text_color=T["text"], height=26).pack(side="left")
        ctk.CTkLabel(line, text=" MAKITO HELPER", font=brand(23), text_color=T["accent"],
                     height=26).pack(side="left")
        ctk.CTkLabel(line, text=f" v{__version__}", font=(FONT_SEMI, 10), text_color=T["muted"],
                     height=26, anchor="n").pack(side="left", anchor="n", pady=(2, 0))
        ctk.CTkLabel(lock, text="B Y   S T R E A M I N G   I D I O T", font=(FONT, 8, "bold"),
                     text_color=T["muted"], height=12).pack(anchor="w")
        ctk.CTkLabel(header, text="Makito web UI on when you need it, off when you don't.",
                     font=(FONT, 11), text_color=T["faint"]).pack(side="right", padx=20)

    def build_statusbar(self):
        T = THEME
        bar = ctk.CTkFrame(self.root, fg_color=T["header"], corner_radius=0, height=38)
        bar.pack(side="bottom", fill="x")
        bar.pack_propagate(False)
        self.dot = ctk.CTkLabel(bar, text="\u25cf", font=(FONT, 14), text_color=T["idle"], width=16)
        self.dot.pack(side="left", padx=(16, 6))
        self.status_lbl = ctk.CTkLabel(bar, textvariable=self.status, text_color=T["text"],
                                       font=(FONT, 12), anchor="w")
        self.status_lbl.pack(side="left")
        self.progress = ctk.CTkProgressBar(bar, width=160, height=6, corner_radius=3,
                                           fg_color=THEME["display"], progress_color=T["accent"])
        self.progress.set(0)
        tk.Frame(bar, bg=T["header"]).pack(side="left", fill="x", expand=True)
        self.all_off_btn = ctk.CTkButton(bar, text="Disable All", width=100, height=26,
                                         font=(FONT, 12), command=self.on_disable_all,
                                         image=uw.icon("power-off", "white", 14),
                                         **self.secondary)
        self.all_off_btn.pack(side="right", padx=(8, 14))
        ctk.CTkOptionMenu(bar, values=list(AUTO_OFF_CHOICES), variable=self.auto_off,
                          width=92, height=26, corner_radius=3, font=(FONT, 12),
                          fg_color=T["input"], button_color=T["border"],
                          button_hover_color=T["accent"], text_color=T["text"],
                          dropdown_fg_color=T["lavender"], dropdown_hover_color=T["current"],
                          dropdown_text_color=T["text"],
                          command=lambda _: self.on_options_changed()).pack(side="right")
        ctk.CTkLabel(bar, text="Auto-off", text_color=T["muted"],
                     font=(FONT, 12)).pack(side="right", padx=(14, 6))
        self.active_lbl = ctk.CTkLabel(bar, text="", text_color=T["muted"], font=(FONT, 12))
        self.active_lbl.pack(side="right")

    def setup_tree_style(self):
        """Dark ttk.Treeview: a native list that stays fast with thousands of rows."""
        T = THEME
        style = ttk.Style(self.root)
        style.theme_use("clam")
        font = tkfont.Font(family=FONT, size=10)
        style.configure("Makito.Treeview", font=(FONT, 10))
        self.row_h = font.metrics("linespace") + 12
        style.configure("Makito.Treeview", background=T["display"], fieldbackground=T["display"],
                        foreground=T["text"], rowheight=self.row_h, borderwidth=0,
                        relief="flat", font=(FONT, 10))
        style.map("Makito.Treeview", background=[("selected", THEME["current"])],
                  foreground=[("selected", T["text"])])
        style.configure("Makito.Treeview.Heading", background=T["display"], foreground=T["muted"],
                        relief="flat", borderwidth=0, font=(FONT, 9, "bold"))
        style.map("Makito.Treeview.Heading", background=[("active", T["control"])])
        style.layout("Makito.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        self.dot_imgs = {}
        for key in ("ok", "busy", "error", "idle"):
            self.dot_imgs[THEME[key]] = self.make_dot(THEME[key])
        self.dot_imgs["queued"] = self.make_dot(THEME["busy"], hollow=True)

    def make_dot(self, color, size=12, hollow=False):
        img = tk.PhotoImage(width=size, height=size)
        r = size / 2 - 1
        for y in range(size):
            for x in range(size):
                d = ((x - size / 2 + .5) ** 2 + (y - size / 2 + .5) ** 2) ** .5
                if d <= r and not (hollow and d < r - 2):
                    img.put(color, (x, y))
        return img

    def display_panel(self, parent):
        """Bevelled frame around near-black glass (the plugins' display panel)."""
        outer = ctk.CTkFrame(parent, fg_color=THEME["display"], corner_radius=10, border_width=2,
                             border_color=THEME["bezel"])
        inner = ctk.CTkFrame(outer, fg_color=THEME["display"], corner_radius=0)
        inner.pack(fill="both", expand=True, padx=6, pady=6)
        outer.inner = inner
        outer.pack_inner = True
        return outer

    def ui_scale(self):
        """Screen scaling (1.0 at 96 dpi, 1.5 at 150 %). Treeview widths are raw pixels while
        fonts are in points, so column widths must be multiplied by this."""
        if not hasattr(self, "_ui_scale"):
            try:
                self._ui_scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
            except Exception:
                self._ui_scale = 1.0
        return self._ui_scale

    def make_tree(self, parent, columns, headings, widths, height=None, select="browse",
                  show="tree headings", stretch=("#0",)):
        parent = getattr(parent, "inner", parent)
        tree = ttk.Treeview(parent, columns=columns, show=show,
                            style="Makito.Treeview", selectmode=select,
                            height=height or 10)
        k = self.ui_scale()
        head_font = tkfont.Font(family=FONT, size=9, weight="bold")
        for col, text, width in zip(("#0",) + tuple(columns), headings, widths):
            tree.heading(col, text=text, anchor="w")
            need = head_font.measure(text + " \u25b4") + 12   # never cut a heading off
            w = max(int(width * k), need)
            tree.column(col, width=w, minwidth=need if col not in stretch else int(60 * k),
                        stretch=col in stretch, anchor="w")
        bar = ctk.CTkScrollbar(parent, command=tree.yview, width=12, height=40,
                               fg_color=THEME["display"], button_color=THEME["bezel"],
                               button_hover_color=THEME["muted"])
        tree.configure(yscrollcommand=bar.set)
        return tree, bar

    def build_sidebar(self, body):
        T = THEME
        side = ctk.CTkFrame(body, fg_color=T["side"], width=560)
        side.grid(row=0, column=0, sticky="nsew")
        side.grid_propagate(False)
        side.pack_propagate(False)
        sbox = ctk.CTkFrame(side, fg_color=T["input"], corner_radius=3, border_width=1,
                            border_color=T["border"], height=34)
        sbox.pack(fill="x", padx=14, pady=(14, 8))
        ctk.CTkLabel(sbox, text="", image=uw.icon("search", "muted", 15), width=20).pack(
            side="left", padx=(8, 0))
        ctk.CTkLabel(sbox, text="Ctrl+F", text_color=THEME["faint"], font=(FONT, 11)).pack(
            side="right", padx=(0, 10))
        se = self.search_entry = ctk.CTkEntry(sbox, height=30, corner_radius=0,
                          border_width=0, fg_color=T["input"],
                          text_color=T["text"], font=(FONT, 13),
                          placeholder_text="Search, or type an IP / DNS name + Enter")
        se.pack(side="left", fill="x", expand=True, padx=(2, 4), pady=1)
        se.bind("<Return>", lambda e: self.on_search_enter())
        se.bind("<KeyRelease>", lambda e: e.keysym != "Return" and self.refresh_sidebar())
        self.filter = tk.StringVar(value="All")
        self.filter_btn = ctk.CTkSegmentedButton(
            side, values=["All", "Encoders", "Decoders", "Problems"], variable=self.filter,
            command=lambda _: self.refresh_sidebar(now=True), height=28, font=(FONT, 12),
            fg_color=T["control"], selected_color=T["bezel"], selected_hover_color=T["bezel"],
            unselected_color=T["control"], unselected_hover_color=T["hover"],
            text_color=T["text"], corner_radius=8)
        self.filter_btn.pack(fill="x", padx=14)

        bottom = ctk.CTkFrame(side, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=14, pady=(8, 14))
        bottom.columnconfigure((0, 1), weight=1, uniform="sb")
        self.add_btn = ctk.CTkButton(bottom, text="Add device", height=30, font=(FONT, 12),
                                     image=uw.icon("plus", "white", 15), command=self.add_new,
                                     **self.secondary)
        self.add_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.all_btn = ctk.CTkButton(bottom, text="Check All", height=30, font=(FONT, 12),
                                     image=uw.icon("activity", "white", 15),
                                     command=self.on_check_all, **self.secondary)
        self.all_btn.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        self.import_btn = ctk.CTkButton(bottom, text="Import CSV\u2026", height=28,
                                        font=(FONT, 12), image=uw.icon("upload", "white", 14),
                                        command=self.on_import_csv, **self.secondary)
        self.import_btn.grid(row=1, column=0, sticky="ew", padx=(0, 4), pady=(6, 0))
        self.export_btn = ctk.CTkButton(bottom, text="Export CSV\u2026", height=28,
                                        font=(FONT, 12), image=uw.icon("download", "white", 14),
                                        command=self.on_export_csv, **self.secondary)
        self.export_btn.grid(row=1, column=1, sticky="ew", padx=(4, 0), pady=(6, 0))

        # Groups (fixed height, below the devices)
        gbox = ctk.CTkFrame(side, fg_color="transparent")
        gbox.pack(side="bottom", fill="x", padx=14)
        ghead = ctk.CTkFrame(gbox, fg_color="transparent")
        ghead.pack(fill="x", pady=(8, 2))
        ctk.CTkLabel(ghead, text="GROUPS", font=(FONT, 10, "bold"), text_color=T["muted"],
                     anchor="w").pack(side="left")
        self.newgroup_btn = ctk.CTkButton(ghead, text="New group\u2026", width=110, height=22,
                      fg_color="transparent", hover_color=T["card"], text_color=T["accent"],
                      image=uw.icon("plus", "accent", 13), font=(FONT, 12),
                      command=lambda: self.open_group_editor(new=True))
        self.newgroup_btn.pack(side="right")
        gf = self.display_panel(gbox)
        gf.pack(fill="x")
        self.group_tree, gbar = self.make_tree(gf, ("count",), ("", ""), (230, 110), height=4,
                                               show="tree")
        self.group_tree.pack(side="left", fill="both", expand=True)
        gbar.pack(side="right", fill="y")
        self.group_tree.bind("<<TreeviewSelect>>", self.on_group_pick)

        # Selection bar (shown when several devices are selected)
        self.selbar = ctk.CTkFrame(side, fg_color=THEME["control"], corner_radius=8, border_width=1,
                                   border_color=T["accent"], height=36)
        ctk.CTkLabel(self.selbar, text="", image=uw.icon("check", "accent", 15), width=18).pack(
            side="left", padx=(8, 2))
        self.sel_lbl = ctk.CTkLabel(self.selbar, text="", font=(FONT, 12, "bold"),
                                    text_color=T["text"])
        self.sel_lbl.pack(side="left", padx=(2, 6))
        small = dict(height=24, font=(FONT, 11), corner_radius=3)
        self.sel_check = ctk.CTkButton(self.selbar, text="Check", width=70,
                                       image=uw.icon("activity", "white", 13),
                                       command=self.check_selected, **small, **{
                                           k: v for k, v in self.secondary.items()
                                           if k != "corner_radius"})
        self.sel_check.pack(side="right", padx=(4, 6), pady=5)
        self.sel_off = ctk.CTkButton(self.selbar, text="Disable", width=78,
                                     image=uw.icon("power-off", "white", 13),
                                     command=self.disable_selected, **small, **{
                                         k: v for k, v in self.secondary.items()
                                         if k != "corner_radius"})
        self.sel_off.pack(side="right", padx=4, pady=5)
        self.sel_on = ctk.CTkButton(self.selbar, text="Enable", width=76,
                                    image=uw.icon("power", "navy", 13),
                                    command=self.enable_selected, **small, **{
                                        k: v for k, v in self.primary.items()
                                        if k != "corner_radius"})
        self.sel_on.pack(side="right", padx=4, pady=5)

        # Devices (fills the rest)
        dhead = ctk.CTkFrame(side, fg_color="transparent")
        dhead.pack(fill="x", padx=14, pady=(10, 2))
        self.dev_count = ctk.CTkLabel(dhead, text="DEVICES", font=(FONT, 10, "bold"),
                                      text_color=T["muted"], anchor="w")
        self.dev_count.pack(side="left")
        df = self.display_panel(side)
        df.pack(fill="both", expand=True, padx=(14, 14))
        self.dev_tree, dbar = self.make_tree(
            df, ("ip", "type", "streams", "cert", "state"),
            ("Device", "IP", "Type", "Streams", "Cert", "State"),
            (130, 92, 44, 112, 56, 54), select="extended")
        self.dev_cols = {"#0": "name", "ip": "ip", "type": "type", "streams": "streams",
                         "cert": "cert", "state": "state"}
        for col, key in self.dev_cols.items():
            self.dev_tree.heading(col, command=lambda k=key: self.sort_by(k))
        self.dev_tree.tag_configure("bad", foreground=T["error"])
        self.dev_tree.tag_configure("warn", foreground=T["busy"])
        self.dev_tree.pack(side="left", fill="both", expand=True)
        dbar.pack(side="right", fill="y")
        self.dev_tree.bind("<<TreeviewSelect>>", self.on_device_pick)
        self.dev_empty = ctk.CTkLabel(df.inner, text="", text_color=T["muted"], font=(FONT, 12),
                                      fg_color=T["display"])

    def build_detail(self, body):
        T = THEME
        self.detail = ctk.CTkFrame(body, fg_color="transparent")
        self.detail.grid(row=0, column=2, sticky="nsew", padx=22, pady=16)

        # -- device view --
        dv = self.dev_view = ctk.CTkFrame(self.detail, fg_color="transparent")
        top = ctk.CTkFrame(dv, fg_color="transparent")
        top.pack(fill="x")
        top.columnconfigure(0, weight=1)
        self.d_title = ctk.CTkLabel(top, text="", font=xb(20),
                                    text_color=T["text"], anchor="w")
        self.d_title.grid(row=0, column=0, sticky="w")
        self.d_sub = ctk.CTkLabel(top, text="", font=(FONT, 12), text_color=T["muted"],
                                  anchor="w")
        self.d_sub.grid(row=1, column=0, sticky="w")
        self.d_pill = ctk.CTkLabel(top, text="", font=(FONT, 12, "bold"), corner_radius=12,
                                   height=26, fg_color=T["card"], text_color=T["muted"])
        self.d_pill.grid(row=0, column=1, rowspan=2, sticky="e")
        acts = ctk.CTkFrame(dv, fg_color="transparent")
        acts.pack(fill="x", pady=(14, 0))
        self.b_primary = ctk.CTkButton(acts, text="", height=38, width=230, corner_radius=19,
                                       font=xb(12), command=self.on_primary,
                                       fg_color=T["pill"], hover_color=T["pill_hover"],
                                       text_color=T["accent_text"], text_color_disabled=T["disabled_on_pill"],
                                       image=uw.icon("power", "navy", 16))
        self.b_primary.pack(side="left")
        self.b_disable = ctk.CTkButton(acts, text="Disable HTTP", height=36, width=130,
                                       font=(FONT, 13), command=self.on_disable,
                                       image=uw.icon("power-off", "white", 16), **self.secondary)
        self.b_disable.pack(side="left", padx=(8, 0))
        self.status_btn = ctk.CTkButton(acts, text="Check Status", height=36, width=130,
                                        font=(FONT, 13), command=self.on_check_status,
                                        image=uw.icon("activity", "white", 16), **self.secondary)
        self.status_btn.pack(side="left", padx=(8, 0))
        tabs = ctk.CTkFrame(dv, fg_color="transparent")
        tabs.pack(fill="x", pady=(16, 0))
        self.tab_btns = {}
        for name, ic in (("Overview", "server"), ("Login", "key-round"), ("Log", "activity")):
            b = ctk.CTkButton(tabs, text=name, width=104, height=30, corner_radius=0,
                              fg_color="transparent", hover_color=T["card"],
                              image=uw.icon(ic, "muted", 14), font=(FONT, 12),
                              command=lambda n=name: self.show_tab(n))
            b.pack(side="left")
            self.tab_btns[name] = b
        tk.Frame(dv, bg=T["border"], height=1).pack(fill="x")
        self.tab_area = ctk.CTkFrame(dv, fg_color="transparent")
        self.tab_area.pack(fill="both", expand=True, pady=(12, 0))
        self.tabs = {"Overview": self.build_overview(), "Login": self.build_login(),
                     "Log": self.build_log()}
        self.tab = "Overview"

        # -- group view --
        gv = self.group_view = ctk.CTkFrame(self.detail, fg_color="transparent")
        self.g_title = ctk.CTkLabel(gv, text="", font=xb(20), text_color=T["text"],
                                    anchor="w")
        self.g_title.pack(anchor="w")
        self.g_sub = ctk.CTkLabel(gv, text="", font=(FONT, 12), text_color=T["muted"], anchor="w")
        self.g_sub.pack(anchor="w")
        gacts = ctk.CTkFrame(gv, fg_color="transparent")
        gacts.pack(fill="x", pady=(14, 12))
        ctk.CTkButton(gacts, text="Enable Group", height=36, width=150, font=(FONT, 13, "bold"),
                      image=uw.icon("power", "navy", 16),
                      command=self.on_enable_group, **self.primary).pack(side="left")
        ctk.CTkButton(gacts, text="Disable Group", height=36, width=140, font=(FONT, 13),
                      image=uw.icon("power-off", "white", 16),
                      command=self.on_disable_group, **self.secondary).pack(side="left", padx=8)
        self.g_edit = ctk.CTkButton(gacts, text="Edit Group\u2026", height=36, width=130,
                                    font=(FONT, 13), command=self.open_group_editor,
                                    image=uw.icon("users", "white", 16), **self.secondary)
        self.g_edit.pack(side="left")
        ctk.CTkLabel(gv, text="Double-click a device to open it.", text_color=T["muted"],
                     font=(FONT, 11), anchor="w").pack(anchor="w", pady=(0, 4))
        gm = self.display_panel(gv)
        gm.pack(fill="both", expand=True)
        self.g_members, gmbar = self.make_tree(gm, ("ip", "type", "state"),
                                               ("Device", "IP", "Type", "State"),
                                               (300, 130, 80, 140))
        self.g_members.pack(side="left", fill="both", expand=True)
        gmbar.pack(side="right", fill="y")
        self.g_members.bind("<Double-1>", lambda e: self.g_members.focus()
                            and self.select_device(self.g_members.focus()))

    def card(self, parent, title):
        T = THEME
        c = ctk.CTkFrame(parent, fg_color=T["display"], corner_radius=10, border_width=2,
                         border_color=T["bezel"])
        ctk.CTkLabel(c, text=title, font=(FONT, 10, "bold"), text_color=T["muted"],
                     anchor="w").pack(anchor="w", padx=14, pady=(10, 4))
        body = ctk.CTkFrame(c, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        body.columnconfigure(1, weight=1)
        return c, body

    def build_overview(self):
        f = ctk.CTkFrame(self.tab_area, fg_color="transparent")
        f.columnconfigure((0, 1), weight=1, uniform="ov")
        c1, self.ov_dev = self.card(f, "DEVICE")
        c1.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        c2, self.ov_net = self.card(f, "NETWORK & CERTIFICATE")
        c2.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        sp = self.display_panel(f)
        sp.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(12, 0))
        f.rowconfigure(1, weight=1)
        head = ctk.CTkFrame(sp.inner, fg_color=THEME["display"])
        head.pack(fill="x", padx=6, pady=(4, 2))
        ctk.CTkLabel(head, text="STREAMS & ENCODERS", font=(FONT, 10, "bold"),
                     text_color=THEME["muted"]).pack(side="left")
        self.b_stream_stop = ctk.CTkButton(
            head, text="Stop", width=74, height=26, font=(FONT, 12), state="disabled",
            image=uw.icon("square", "red", 13), command=lambda: self.on_stream_action("stop"),
            **self.secondary)
        self.b_stream_stop.pack(side="right", padx=(6, 0))
        self.b_stream_start = ctk.CTkButton(
            head, text="Start", width=74, height=26, font=(FONT, 12), state="disabled",
            image=uw.icon("play", "green", 13), command=lambda: self.on_stream_action("start"),
            **self.secondary)
        self.b_stream_start.pack(side="right", padx=(6, 0))
        self.ov_streams_note = ctk.CTkLabel(head, text="", font=(FONT, 11),
                                            text_color=THEME["faint"])
        self.ov_streams_note.pack(side="right", padx=(0, 10))
        tf = ctk.CTkFrame(sp.inner, fg_color=THEME["display"])
        tf.pack(fill="both", expand=True)
        self.ov_streams, sbar = self.make_tree(
            tf, ("dest", "type", "state", "rate", "rtt", "lost", "err"),
            ("Stream", "Destination", "Type", "State", "Bitrate", "RTT", "Drops", "Last error"),
            (170, 150, 96, 96, 74, 60, 56, 220), height=5, select="browse",
            stretch=("err",))
        xbar = ctk.CTkScrollbar(tf, orientation="horizontal", command=self.ov_streams.xview,
                                height=12, fg_color=THEME["display"],
                                button_color=THEME["bezel"], button_hover_color=THEME["muted"])
        self.ov_streams.configure(xscrollcommand=xbar.set)
        xbar.pack(side="bottom", fill="x")
        self.ov_streams.pack(side="left", fill="both", expand=True)
        sbar.pack(side="right", fill="y")
        self.ov_streams.tag_configure("bad", foreground=THEME["error"])
        self.ov_streams.tag_configure("warn", foreground=THEME["warn"])
        self.ov_streams.tag_configure("ok", foreground=THEME["ok"])
        self.ov_streams.tag_configure("idle", foreground=THEME["muted"])
        uw.Tooltip(self.ov_streams, self.stream_tip, delay=500)
        self.ov_streams.bind("<<TreeviewSelect>>", lambda e: self.update_stream_buttons())
        self.ov_streams.bind("<Button-3>", self.on_stream_menu)
        self.ov_streams.bind("<Button-2>" if sys.platform == "darwin" else "<Control-Button-1>",
                             self.on_stream_menu)
        return f

    def build_login(self):
        T = THEME
        f = ctk.CTkFrame(self.tab_area, fg_color=T["control"], corner_radius=10, border_width=1,
                         border_color=T["bezel"])
        f.columnconfigure((0, 1), weight=1, uniform="lg")

        def label(text, row, col, colspan=1):
            ctk.CTkLabel(f, text=text, text_color=T["muted"], font=(FONT, 12)).grid(
                row=row, column=col, columnspan=colspan, sticky="w", padx=16, pady=(10, 2))

        def entry(row, col, colspan=1, **kw):
            e = ctk.CTkEntry(f, height=34, corner_radius=3, border_width=1,
                             fg_color=T["input"], border_color=T["border"],
                             text_color=T["text"], font=(FONT, 13), **kw)
            e.grid(row=row, column=col, columnspan=colspan, sticky="ew", padx=16)
            return e

        label("IP address or DNS name", 0, 0)
        label("Nickname (optional)", 0, 1)
        self.ip_entry = entry(1, 0, textvariable=self.ip, placeholder_text="e.g. 10.10.20.11")
        self.ip_entry.bind("<Return>", lambda e: self.on_open())
        nick = entry(1, 1, textvariable=self.nick,
                     placeholder_text='e.g. "Studio B encoder" or "Truck 3"')
        nick.bind("<FocusOut>", lambda e: self.save_nickname())
        nick.bind("<Return>", lambda e: self.save_nickname())
        self.dns_hint = ctk.CTkLabel(f, text="", text_color=T["accent"], font=(FONT, 11),
                                     height=16, anchor="w")
        self.dns_hint.grid(row=2, column=0, columnspan=2, sticky="w", padx=16, pady=(3, 0))
        label("Username", 3, 0)
        label("Password", 3, 1)
        entry(4, 0, textvariable=self.user)
        self.pw_entry = entry(4, 1, textvariable=self.pw, show="\u2022")
        self.pw_entry.bind("<Return>", lambda e: self.on_open())
        opts = ctk.CTkFrame(f, fg_color="transparent")
        opts.grid(row=5, column=0, columnspan=2, sticky="ew", padx=16, pady=(12, 14))
        sw = dict(font=(FONT, 12), text_color=T["text"], fg_color=T["display"],
                  progress_color=T["accent"], button_color=T["knob"], button_hover_color="#ffffff",
                  switch_width=38, switch_height=20)
        ctk.CTkSwitch(opts, text="Show password", variable=self.show_pw, onvalue=True, offvalue=False,
                      command=lambda: self.pw_entry.configure(
                          show="" if self.show_pw.get() else "\u2022"), **sw).pack(side="left")
        ctk.CTkSwitch(opts, text="Remember password", variable=self.remember_pw, onvalue=True,
                      offvalue=False, command=self.on_remember_pw_changed,
                      **sw).pack(side="left", padx=(18, 0))
        self.remove_btn = ctk.CTkButton(opts, text="Remove from list", width=140, height=28,
                                        font=(FONT, 12), command=self.on_remove_ip,
                                        image=uw.icon("trash-2", "red", 14), **self.secondary)
        self.remove_btn.pack(side="right")
        self.change_ip_btn = ctk.CTkButton(
            opts, text="Change IP\u2026", width=110, height=28, font=(FONT, 12),
            image=uw.icon("refresh-cw", "white", 14), **self.secondary,
            command=lambda: self.sel_ip() in self.known_devices() and self.change_ip(self.sel_ip()))
        self.change_ip_btn.pack(side="right", padx=(0, 8))
        return f

    def build_log(self):
        T = THEME
        f = ctk.CTkFrame(self.tab_area, fg_color="transparent")
        top = ctk.CTkFrame(f, fg_color="transparent")
        top.pack(fill="x", pady=(0, 6))
        self.log_all = tk.BooleanVar(value=False)
        ctk.CTkSwitch(top, text="Show all devices", variable=self.log_all, onvalue=True,
                      offvalue=False, command=self.render_log, font=(FONT, 12),
                      text_color=T["text"], fg_color=T["display"], progress_color=T["accent"],
                      button_color=T["knob"], button_hover_color="#ffffff", switch_width=38,
                      switch_height=20).pack(side="left")
        ctk.CTkButton(top, text="Open log folder", width=130, height=26, font=(FONT, 12),
                      image=uw.icon("folder-open", "white", 14),
                      command=self.open_log_folder, **self.secondary).pack(side="right")
        self.log_box = ctk.CTkTextbox(f, corner_radius=10, border_width=2,
                                      border_color=T["bezel"], fg_color=T["display"],
                                      text_color=THEME["body"], font=(MONO, 12), state="disabled",
                                      wrap="word")
        self.log_box.pack(fill="both", expand=True)
        return f

    # ---- helpers -------------------------------------------------------
    def short_name(self, ip):
        """Nickname, else DNS name, else IP - used to prefix log lines."""
        return self.cfg["nicknames"].get(ip) or self.cfg["names"].get(ip) or ip

    def log(self, msg, ip=None):
        tagged = f"[{self.short_name(ip)}] {msg}" if ip else msg
        with self.log_lock:
            self.logfile.write(tagged)  # dated file in logs/ next to the exe
        line = time.strftime("%H:%M:%S  ") + (tagged if self.log_all_on() else msg)

        def append():
            entry = (ip, time.strftime("%H:%M:%S  "), msg, tagged)
            self.log_entries.append(entry)
            del self.log_entries[:-2000]
            if self.log_matches(entry):
                self.log_box.configure(state="normal")
                self.log_box.insert("end", self.log_text(entry) + "\n")
                self.log_box.see("end")
                self.log_box.configure(state="disabled")
        self.root.after(0, append)

    def log_all_on(self):
        try:
            return self.log_all.get()
        except Exception:
            return True

    def sel_ip(self):
        """IP of the selected device (resolved through the active list / DNS names)."""
        if self.sel[0] != "device":
            return None
        host = self.sel[1]
        d = self.find_active(host)
        if d:
            return d["ip"]
        if host in self.cfg["recent_ips"] or is_ip(host):
            return host
        return next((k for k, v in self.cfg["names"].items() if v == host), host)

    def log_matches(self, entry):
        if self.log_all.get():
            return True
        ip = self.sel_ip()
        return entry[0] is None or entry[0] == ip

    def log_text(self, entry):
        ip, ts, msg, tagged = entry
        return ts + (tagged if self.log_all.get() else msg)

    def render_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        for e in self.log_entries:
            if self.log_matches(e):
                self.log_box.insert("end", self.log_text(e) + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def open_log_folder(self):
        folder = os.path.join(data_dir(), "logs")
        os.makedirs(folder, exist_ok=True)
        try:
            if sys.platform == "darwin":
                import subprocess
                subprocess.Popen(["open", folder])  # Finder
            else:
                os.startfile(folder)  # Windows Explorer
        except Exception:
            messagebox.showinfo(APP_NAME, f"Logs are saved in:\n{folder}")

    def dev_log(self, ip):
        """A log function for one device (passed to the SSH code)."""
        return lambda m: self.log(m, ip)

    def fit_height(self):
        pass  # fixed-size two-pane window

    def show_log(self):
        """Show the Log tab (used when something goes wrong)."""
        if self.sel[0] == "device":
            self.show_tab("Log")

    def show_device_info(self, ip):
        if self.sel[0] in ("device", "new"):
            self.render_overview()
            self.render_device_header()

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
        if hasattr(self, "b_stream_start"):
            self.update_stream_buttons()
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
        """Dropdown entries: "IP \u2014 nickname \u2014 dns-name" so techs recognise the device."""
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
            save_config(self.cfg)
            self.refresh_sidebar()
            self.render_device_header()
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

    def save_soon(self):
        """Save settings shortly (many devices finishing at once -> one write)."""
        if not self._save_job:
            self._save_job = self.root.after(800, self._save_now)

    def _save_now(self):
        self._save_job = None
        save_config(self.cfg)

    def remember(self, ip, user, dns=None, pw=None, nick=None, save_now=True):
        """Save a device after a successful login: list order, names, user, password."""
        recent = [ip] + [x for x in self.cfg["recent_ips"] if x != ip]
        if ip not in self.cfg["devices"]:
            self.cfg["devices"].append(ip)
        dropped = []  # saved devices are kept until removed
        self.cfg["recent_ips"] = recent[:MAX_RECENT]
        self.cfg["users"][ip] = user
        if dns:
            self.cfg["names"][ip] = dns
        else:
            self.cfg["names"].pop(ip, None)
        if nick and nick.strip():  # never wipe a nickname with an empty one
            self.set_nickname(ip, nick)
        for old in dropped:  # forget details of devices that dropped off
            win_extras.delete_password(old, self.cfg["users"].get(old, "admin"))
        keep = set(self.cfg["devices"]) | set(self.cfg["recent_ips"]) | set(self.active)
        for key in ("users", "names", "nicknames", "device_info", "net_info", "streams"):
            self.cfg[key] = {k: v for k, v in self.cfg[key].items() if k in keep}
        self.cfg["username"] = user
        if pw and self.remember_pw.get():
            if not win_extras.save_password(ip, user, pw):
                self.log("(could not save the password to Windows Credential Manager)", ip)
        self.refresh_sidebar()
        if save_now:
            save_config(self.cfg)
        else:
            self.save_soon()

    def on_remove_ip(self):
        ips = self.selected_ips()
        if not ips:
            host = self.host()
            ips = [k for k, v in self.cfg["names"].items() if v == host] or []
        saved = set(self.cfg["devices"]) | set(self.cfg["recent_ips"])
        ips = [ip for ip in ips if ip in saved]
        if not ips:
            return
        what = self.label_for(ips[0]) if len(ips) == 1 else f"{len(ips)} devices"
        if not messagebox.askyesno(APP_NAME, f"Remove {what} from the list?\n\n"
                                             "Saved passwords and group memberships are removed "
                                             "too. The devices themselves are not changed.",
                                   yes="Remove", no="Cancel", danger=True):
            return
        for ip in ips:
            win_extras.delete_password(ip, self.cfg["users"].get(ip, "admin"))
            for key in ("recent_ips", "devices", "favorites"):
                if ip in self.cfg.get(key, []):
                    self.cfg[key].remove(ip)
            for members in self.cfg["groups"].values():
                if ip in members:
                    members.remove(ip)
            if ip not in self.active:
                for key in ("users", "names", "nicknames", "device_info", "net_info", "types", "streams"):
                    self.cfg[key].pop(ip, None)
            self.log("Removed from the list (and its saved password).", ip)
        save_config(self.cfg)
        self.multi = set()
        self.update_selbar()
        self.go_home()
        if len(ips) > 1:
            self.toast.show(f"Removed {len(ips)} devices", "Passwords and group memberships too")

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

    def inputs(self, need_pw=True):
        ip = self.host()
        if not ip:
            self.show_tab("Login")
            self.ip_entry.focus_set()
            self.set_status("Type the device's IP address or DNS name.", "error")
            return None
        if need_pw and not self.pw.get():
            self.show_tab("Login")
            self.pw_entry.focus_set()
            self.set_status("Enter the password on the Login tab.", "error")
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
    # ---- progress, context menu, shortcuts, tooltips ---------------------
    def show_progress(self, frac):
        """Progress bar in the bottom bar; None hides it."""
        if frac is None:
            self.progress.pack_forget()
            return
        self.progress.set(max(0.0, min(1.0, frac)))
        if not self.progress.winfo_ismapped():
            self.progress.pack(side="left", padx=(10, 0), after=self.status_lbl)

    def build_context_menu(self):
        T = THEME
        opts = dict(tearoff=0, bg=T["lavender"], fg=T["text"], activebackground=THEME["current"],
                    activeforeground=T["text"], bd=1, relief="flat", font=(FONT, 10),
                    disabledforeground=THEME["faint"])
        self.ctx = tk.Menu(self.root, **opts)
        self.ctx_groups = tk.Menu(self.ctx, **opts)
        self.ctx_opts = opts

        def item(menu, label, icon, cmd, accel=None, color="white"):
            menu.add_command(label="  " + label, image=uw.tk_icon(icon, color, 16),
                             compound="left", command=cmd, accelerator=accel or "")
        self.ctx_item = item
        self.dev_tree.bind("<Button-3>", self.on_context_menu)
        self.dev_tree.bind("<Button-2>", self.on_context_menu)  # macOS right-click / trackpads
        self.dev_tree.bind("<Control-Button-1>" if sys.platform == "darwin" else "<Button-3>",
                           self.on_context_menu)                # Mac: Ctrl-click
        self.g_members.bind("<Button-3>", self.on_member_menu)

    def on_member_menu(self, event):
        ip = self.g_members.identify_row(event.y)
        if ip:
            self.select_device(ip)
            self.root.after(10, lambda: self.on_context_menu(None, at=(event.x_root, event.y_root)))

    def on_context_menu(self, event, at=None):
        t = self.dev_tree
        if event is not None:
            row = t.identify_row(event.y)
            if not row:
                return
            if row not in t.selection():
                t.selection_set(row)
                t.focus(row)
                self.on_device_pick()
            at = (event.x_root, event.y_root)
        ips = self.selected_ips()
        if not ips:
            return
        m = self.ctx
        m.delete(0, "end")
        item = self.ctx_item
        if len(ips) == 1:
            ip = ips[0]
            d = self.active.get(ip)
            on = bool(d and d["state"] == "on")
            item(m, "Enable HTTP & Open", "power", self.on_primary, "Enter")
            item(m, "Open web page", "globe", lambda: self.open_browser(ip))
            m.entryconfigure(m.index("end"), state="normal" if on else "disabled")
            item(m, "Disable HTTP", "power-off", self.on_disable)
            item(m, "Check status", "activity", self.on_check_status, "F5")
            m.add_separator()
            item(m, "Copy IP address", "copy", lambda: self.copy_text(ip))
        else:
            n = len(ips)
            item(m, f"Enable {n} devices", "power", self.enable_selected, "Enter")
            item(m, f"Disable {n} devices", "power-off", self.disable_selected)
            item(m, f"Check {n} devices", "activity", self.check_selected, "F5")
            m.add_separator()
            item(m, f"Copy {n} IP addresses", "copy", lambda: self.copy_text("\n".join(ips)))
        fav = self.cfg.get("favorites", [])
        pinned = all(ip in fav for ip in ips)
        item(m, ("Unpin from top" if pinned else "Pin to top"), "star",
             lambda: self.toggle_favorite(ips), color="amber")
        self.add_ops_menu(m, ips)
        g = self.ctx_groups
        g.delete(0, "end")
        for name in sorted(self.cfg["groups"], key=natural_key):
            g.add_command(label="  " + name, command=lambda n=name: self.add_to_group(n, ips))
        if self.cfg["groups"]:
            g.add_separator()
        g.add_command(label="  New group with " + ("this device\u2026" if len(ips) == 1
                                                   else f"these {len(ips)}\u2026"),
                      command=lambda: GroupEditor(self, new=True, preticked=ips))
        m.add_cascade(label="  Add to group", image=uw.tk_icon("users", "white", 16),
                      compound="left", menu=g)
        m.add_separator()
        item(m, "Remove from list" if len(ips) == 1 else f"Remove {len(ips)} from list",
             "trash-2", self.on_remove_ip, "Del", color="red")
        m.entryconfigure(m.index("end"), foreground=THEME["error"],
                         activeforeground=THEME["error"])
        try:
            m.tk_popup(*at)
        finally:
            m.grab_release()

    def copy_text(self, text):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        n = len(text.splitlines())
        self.toast.show("Copied" if n == 1 else f"Copied {n} IP addresses", text if n == 1 else "",
                        kind="info", seconds=3)

    def add_to_group(self, name, ips):
        members = self.cfg["groups"].setdefault(name, [])
        added = [ip for ip in ips if ip not in members]
        members.extend(added)
        save_config(self.cfg)
        self.refresh_sidebar()
        self.log(f'Added {len(added)} device(s) to group "{name}"')
        self.toast.show(f'Added to "{name}"', f"{len(added)} device(s)"
                        + (f", {len(ips) - len(added)} already in it" if len(ips) > len(added) else ""))

    def bind_shortcuts(self):
        def typing():
            w = self.root.focus_get()
            return isinstance(w, (tk.Entry, ctk.CTkEntry)) or (
                w is not None and w.winfo_class() in ("Entry", "TEntry", "Text"))

        def search(e=None):
            self.search_entry.focus_set()
            self.search_entry.select_range(0, "end")
            return "break"

        def enter(e=None):
            if self.root.focus_get() in (self.dev_tree,):
                self.enable_selected()
                return "break"

        def f5(e=None):
            if self.sel[0] == "group":
                self.check_many(self.group_members(self.sel[1]), f'group "{self.sel[1]}"')
            else:
                self.check_selected()
            return "break"

        def delete(e=None):
            if not typing() and self.sel[0] == "device":
                self.on_remove_ip()
                return "break"

        def escape(e=None):
            if self.search_text():
                self.clear_search()
                self.refresh_sidebar(now=True)

        mod = "Command" if sys.platform == "darwin" else "Control"   # Cmd on a Mac
        select_all = lambda e: (self.dev_tree.selection_set(self.dev_tree.get_children()),
                                self.on_device_pick(), "break")[-1]
        self.root.bind(f"<{mod}-f>", search)
        self.root.bind(f"<{mod}-F>", search)
        self.root.bind("<F5>", f5)
        self.root.bind(f"<{mod}-r>", f5)
        self.root.bind("<Delete>", delete)
        self.root.bind("<BackSpace>", delete)  # the Mac "delete" key
        self.root.bind("<Escape>", escape)
        self.root.bind(f"<{mod}-g>", lambda e: (self.open_find_feed(), "break")[-1])
        self.dev_tree.bind("<Return>", enter)
        self.dev_tree.bind(f"<{mod}-a>", select_all)

    def add_tooltips(self):
        tips = {
            self.b_disable: "Turn HTTP off on this device (uses its open SSH session).",
            self.status_btn: "Ports, ping, hop count and HTTPS certificate expiry.  (F5)",
            self.all_btn: "Check every saved device at once: HTTP left on, ping, certificates.",
            self.import_btn: "Add devices from a CSV (ip, nickname, username, groups, type).",
            self.export_btn: "Save the device list as CSV to share with other techs (no passwords).",
            self.add_btn: "Add a device by IP address or DNS name.",
            self.all_off_btn: "Turn HTTP off on every device this app turned on.",
            self.newgroup_btn: "Create a group of encoders / decoders to switch together.",
            self.sel_on: "Turn HTTP on for the selected devices (queued, 8 at a time).",
            self.sel_off: "Turn HTTP off on the selected devices.",
            self.sel_check: "Check ping, ports and certificates of the selected devices.",
            self.remove_btn: "Remove from the list (the device itself is not changed).  (Del)",
        }
        for w, t in tips.items():
            uw.Tooltip(w, t)
        limit = lambda: int(self.cfg.get("max_parallel", 8))

        def tree_tip(event):
            t = self.dev_tree
            row, col = t.identify_row(event.y), t.identify_column(event.x)
            if not row:
                return None
            key = self.dev_cols.get(col if col != "#0" else "#0")
            d = self.active.get(row)
            if key == "state" and d:
                return {"queued": f"Queued: waits for a free slot. {limit()} devices switch on at "
                                  "a time - the rest start automatically.",
                        "starting": "Logging in and starting the web server\u2026",
                        "stopping": "Turning the web server off\u2026"}.get(
                    d["state"], "HTTP is on. Time left until auto-off." if d["deadline"] else
                    "HTTP is on.")
            if key == "cert":
                days = self.cert_days(row)
                if days is None:
                    return "Certificate not checked yet - use Check Status (F5)."
                line = next((l for l in self.cfg["net_info"].get(row, {}).get("lines", [])
                             if "certificate" in l.lower()), "")
                return line.split(": ", 1)[-1] if line else None
            if key == "#0" or key == "name":
                return self.label_for(row) + "\nRight-click for more.  Ctrl/Shift-click to select several."
            return None
        uw.Tooltip(self.dev_tree, tree_tip, delay=600)

    # ---- selection -----------------------------------------------------
    def select_device(self, host, keep_multi=False):
        self._selecting = True
        self.group_tree.selection_remove(*self.group_tree.selection())
        self._selecting = False
        self._scroll_to_sel = True
        if not keep_multi:
            self.multi = {host}
            self.update_selbar()
        self.sel = ("device", host)
        t = self.dev_tree
        if t.exists(host) and host not in t.selection() or t.focus() != host:
            # Make the tree agree now: the list refresh below is coalesced, and a
            # <<TreeviewSelect>> arriving before it would read the old row and jump back.
            self._selecting = True
            if t.exists(host):
                t.selection_set([ip for ip in self.multi | {host} if t.exists(ip)])
                t.focus(host)
            self.root.after_idle(self._end_selecting)
        self.ip_entry.configure(state="disabled")
        if self.ip.get() != host:
            self.ip.set(host)      # fills username, nickname, saved password
        else:
            self.on_ip_changed()
        self.remove_btn.configure(state="normal")
        self.group_view.pack_forget()
        self.dev_view.pack(fill="both", expand=True)
        self.show_tab(self.tab if self.tab != "Login" or self.pw.get() else "Login")
        self.render_device_header()
        self.render_overview()
        self.render_log()
        self.refresh_sidebar()

    def go_home(self):
        """Select the most recent device, or the Add form if there are none."""
        saved = self.cfg["recent_ips"] or self.filtered_devices() or self.cfg["devices"]
        if saved:
            self.select_device(saved[0])
        else:
            self.add_new()

    def add_new(self, host=""):
        """Right pane becomes an empty Login form for a new device."""
        self.sel = ("new", None)
        self.ip_entry.configure(state="normal")
        self.ip.set(host)
        self.nick.set("")
        self.pw.set("")
        self.user.set(self.cfg.get("username", "admin"))
        self.remove_btn.configure(state="disabled")
        self.group_view.pack_forget()
        self.dev_view.pack(fill="both", expand=True)
        self.show_tab("Login")
        self.render_device_header()
        self.render_overview()
        self.render_log()
        self.refresh_sidebar()
        self.ip_entry.focus_set() if not host else self.pw_entry.focus_set()

    def select_group(self, name):
        self._selecting = True
        self.dev_tree.selection_remove(*self.dev_tree.selection())
        self._selecting = False
        self.multi = set()
        self.update_selbar()
        self.sel = ("group", name)
        self.group.set(name)
        self.dev_view.pack_forget()
        self.group_view.pack(fill="both", expand=True)
        self.render_group()
        self.refresh_sidebar()

    def search_text(self):
        return self.search_entry.get().strip()

    def clear_search(self):
        self.search_entry.delete(0, "end")
        self.root.focus_set()  # brings the placeholder back

    def on_search_enter(self):
        text = self.search_text()
        if not text:
            return
        matches = self.filtered_devices()
        if len(matches) == 1:
            self.clear_search()
            self.select_device(matches[0])
        elif not matches:
            self.clear_search()
            self.add_new(text)

    def show_tab(self, name):
        T = THEME
        self.tab = name
        for n, f in self.tabs.items():
            f.pack_forget()
        self.tabs[name].pack(fill="both", expand=True)
        tab_icons = {"Overview": "server", "Login": "key-round", "Log": "activity"}
        for n, b in self.tab_btns.items():
            on = n == name
            b.configure(text_color=T["accent"] if on else T["muted"],
                        image=uw.icon(tab_icons[n], "accent" if on else "muted", 14),
                        border_width=0, fg_color=T["control"] if on else "transparent")
        if name == "Log":
            self.render_log()

    # ---- sidebar -------------------------------------------------------
    def filtered_devices(self):
        q = self.search_text().lower()
        f = self.filter.get()
        kind = {"Encoders": "Encoder", "Decoders": "Decoder"}.get(f)
        out = []
        for ip in self.known_devices():
            if kind and self.device_type(ip) != kind:
                continue
            if f == "Problems" and not self.device_problems(ip):
                continue
            hay = " ".join([ip, self.cfg["names"].get(ip, ""),
                            self.cfg["nicknames"].get(ip, "")]).lower()
            if q and q not in hay:
                continue
            out.append(ip)
        col, desc = self.cfg.get("sort", ["name", False])
        out = sorted(out, key=self.sort_key(col), reverse=bool(desc))
        fav = set(self.cfg.get("favorites", []))
        return [ip for ip in out if ip in fav] + [ip for ip in out if ip not in fav]  # pinned first

    def device_problems(self, ip):
        """Short reasons this device needs a look (empty list = fine). Drives the Problems
        filter and the fleet report."""
        out = []
        d = self.active.get(ip)
        if d and d.get("error"):
            out.append("HTTP switch failed")
        text, level = self.stream_health(ip)
        if level in ("bad", "warn"):
            out.append("streams: " + text)
        days = self.cert_days(ip)
        if days is not None and days <= int(self.cfg.get("cert_warn_days", 30)):
            out.append("certificate expired" if days < 0 else f"certificate {days} d")
        net = self.cfg["net_info"].get(ip, {}).get("lines", [])
        if net and net[0].startswith("HTTP ON") and not d:
            out.append("HTTP left on")
        return out

    def toggle_favorite(self, ips):
        fav = self.cfg.setdefault("favorites", [])
        pin = any(ip not in fav for ip in ips)
        for ip in ips:
            if pin and ip not in fav:
                fav.append(ip)
            elif not pin and ip in fav:
                fav.remove(ip)
        self.save_soon()
        self.refresh_sidebar(now=True)

    def device_dot(self, ip):
        T = THEME
        if ip in getattr(self, "rebooting", {}):
            return T["busy"]
        d = self.active.get(ip)
        if d:
            if d["state"] in ("starting", "stopping", "queued"):
                return T["busy"]
            return T["error"] if d.get("error") else T["ok"]
        net = self.cfg["net_info"].get(ip, {}).get("lines", [])
        if any("EXPIRED" in l for l in net):
            return T["error"]
        return T["idle"]

    def device_right(self, ip):
        d = self.active.get(ip)
        if d:
            if d["state"] == "queued":
                return "queued"
            if d["state"] == "starting":
                return "turning on\u2026"
            if d["state"] == "stopping":
                return "turning off\u2026"
            if d["deadline"]:
                left = max(0, int(d["deadline"] - time.time()))
                return f"{left // 60}:{left % 60:02d}"
            return "ON"
        net = " ".join(self.cfg["net_info"].get(ip, {}).get("lines", []))
        if "EXPIRED" in net:
            return "cert expired"
        m = __import__("re").search(r"\((\d+) days", net)
        if m and int(m.group(1)) <= int(self.cfg.get("cert_warn_days", 30)):
            return f"cert {m.group(1)} d"
        return ""

    def refresh_sidebar(self, now=False):
        """Rebuild the device and group lists (coalesced: many calls -> one redraw)."""
        if not hasattr(self, "dev_tree"):
            return
        if now:
            if self._refresh_job:
                self.root.after_cancel(self._refresh_job)
            self._refresh_job = None
            self._do_refresh_sidebar()
        elif not self._refresh_job:
            self._refresh_job = self.root.after(40, self._do_refresh_sidebar)

    def firmware(self, ip):
        for l in self.cfg["device_info"].get(ip, {}).get("lines", []):
            k, _, v = l.partition(":")
            if "firmware" in k.lower() and "date" not in k.lower() and v.strip():
                return v.strip().split()[0]
        return ""

    def cert_days(self, ip):
        """Days until the HTTPS certificate expires (negative = expired), or None."""
        text = " ".join(self.cfg["net_info"].get(ip, {}).get("lines", []))
        if "EXPIRED" in text:
            return -1
        m = re.search(r"\((-?\d+) days", text)
        return int(m.group(1)) if m else None

    def cert_text(self, ip):
        d = self.cert_days(ip)
        if d is None:
            return ""
        if d < 0:
            return "\u2716 expired"
        warn = d <= int(self.cfg.get("cert_warn_days", 30))
        return ("\u26a0 " if warn else "") + f"{d} d"

    def device_state_text(self, ip):
        if ip in getattr(self, "rebooting", {}):
            return "rebooting\u2026"
        d = self.active.get(ip)
        if not d:
            return "off"
        return {"queued": "queued", "starting": "turning on\u2026",
                "stopping": "turning off\u2026"}.get(d["state"]) or (
            f"{max(0, int(d['deadline'] - time.time())) // 60}:"
            f"{max(0, int(d['deadline'] - time.time())) % 60:02d}" if d["deadline"] else "ON")

    def device_values(self, ip):
        kind = {"Encoder": "ENC", "Decoder": "DEC"}.get(self.device_type(ip), "")
        return (ip, kind, self.streams_text(ip), self.cert_text(ip), self.device_state_text(ip))

    def device_streams(self, ip):
        return self.cfg["streams"].get(ip, {}).get("list", [])

    def stream_health(self, ip):
        """(text, level) for the list: stream summary, overridden by a dead encoder input."""
        text, level = stream_summary(self.device_streams(ip))
        data = self.cfg["streams"].get(ip, {})
        bad = [e for e in data.get("encoders", []) if e["health"] in ("no_input", "error")]
        if bad:
            return ("no input" if bad[0]["health"] == "no_input" else "encoder error"), "bad"
        bad = [d for d in data.get("decoders", []) if d["health"] in ("no_input", "error")]
        if bad:
            return ("no signal" if bad[0]["health"] == "no_input" else "decoder error"), "bad"
        return text, level

    def streams_text(self, ip):
        text, level = self.stream_health(ip)
        mark = {"bad": "\u2716 ", "warn": "\u26a0 "}.get(level, "")
        return mark + text

    def device_tags(self, ip):
        return ()  # colours come from the status dot and the cert marker, not whole rows

    def sort_by(self, key):
        col, desc = self.cfg.get("sort", ["name", False])
        self.cfg["sort"] = [key, (not desc) if col == key else False]
        self.save_soon()
        self.refresh_sidebar(now=True)

    def sort_key(self, key):
        def ip_key(ip):
            try:
                return [int(x) for x in ip.split(".")]
            except ValueError:
                return [999, ip]
        state_rank = {"on": 0, "starting": 1, "stopping": 1, "queued": 2}
        return {
            "name": lambda ip: natural_key(self.device_name(ip)),
            "ip": ip_key,
            "type": lambda ip: (self.device_type(ip) or "~", natural_key(self.device_name(ip))),
            "fw": lambda ip: (natural_key(self.firmware(ip)) if self.firmware(ip) else [chr(0x10FFFF)]),
            "streams": lambda ip: ({"bad": 0, "warn": 1, "ok": 2, "idle": 3, "none": 4}[
                self.stream_health(ip)[1]], natural_key(self.device_name(ip))),
            "cert": lambda ip: (self.cert_days(ip) if self.cert_days(ip) is not None else 10 ** 6),
            "state": lambda ip: (state_rank.get(self.active.get(ip, {}).get("state"), 3),
                                 natural_key(self.device_name(ip))),
        }.get(key, lambda ip: natural_key(self.device_name(ip)))

    def device_image(self, ip):
        d = self.active.get(ip)
        if d and d["state"] == "queued":
            return self.dot_imgs["queued"]
        return self.dot_imgs.get(self.device_dot(ip), self.dot_imgs[THEME["idle"]])

    def device_name(self, ip):
        return self.cfg["nicknames"].get(ip) or self.cfg["names"].get(ip) or ip

    def _do_refresh_sidebar(self):
        self._refresh_job = None
        devs = self.known_devices()
        enc = sum(1 for ip in devs if self.device_type(ip) == "Encoder")
        dec = sum(1 for ip in devs if self.device_type(ip) == "Decoder")
        btns = self.filter_btn._buttons_dict
        btns["All"].configure(text=f"All {len(devs)}")
        btns["Encoders"].configure(text=f"Encoders {enc}")
        btns["Decoders"].configure(text=f"Decoders {dec}")
        nprob = sum(1 for ip in devs if self.device_problems(ip))
        btns["Problems"].configure(text=f"Problems {nprob}",
                                   text_color=THEME["error"] if nprob else THEME["text"])

        shown = self.filtered_devices()
        t = self.dev_tree
        col, desc = self.cfg.get("sort", ["name", False])
        names = {"name": "Device", "ip": "IP", "type": "Type", "streams": "Streams", "cert": "Cert",
                 "state": "State"}
        for c, key in self.dev_cols.items():
            t.heading(c, text=names[key] + ((" \u25BE" if desc else " \u25B4") if key == col else ""))
        top = t.yview()[0]
        self._selecting = True
        try:
            t.delete(*t.get_children())
            fav = set(self.cfg.get("favorites", []))
            for ip in shown:
                t.insert("", "end", iid=ip, text=("  \u2605 " if ip in fav else "  ")
                         + self.device_name(ip),
                         image=self.device_image(ip), values=self.device_values(ip),
                         tags=self.device_tags(ip))
            t.yview_moveto(top)  # keep the scroll position
            sel = self.sel_ip()
            keep = [ip for ip in (self.multi | ({sel} if sel else set())) if t.exists(ip)]
            if keep:
                t.selection_set(keep)
            if sel and t.exists(sel):
                t.focus(sel)   # a stale focus row would win in on_device_pick
                if getattr(self, "_scroll_to_sel", False):
                    t.see(sel)
            self._scroll_to_sel = False
        finally:
            # Tk queues <<TreeviewSelect>> for the selection_set above and delivers it on the
            # next pass of the event loop, so keep ignoring picks until that has happened.
            self.root.after_idle(self._end_selecting)
        on = sum(1 for d in self.active.values() if d["state"] == "on")
        self.dev_count.configure(text=f"DEVICES  ({len(shown)} shown" +
                                 (f", {on} on)" if on else ")"))
        if not shown:
            self.dev_empty.configure(text="No devices yet - click \uff0b Add device or "
                                          "Import CSV\u2026" if not devs else
                                          "No problems found in the last checks." if
                                          self.filter.get() == "Problems" and not
                                          self.search_text() else "No matches.")
            self.dev_empty.place(relx=0.5, rely=0.3, anchor="center")
        else:
            self.dev_empty.place_forget()

        g = self.group_tree
        groups = sorted(self.cfg["groups"], key=natural_key) + [
            n for n in self.AUTO_GROUPS if self.group_members(n)]
        self._selecting = True
        try:
            g.delete(*g.get_children())
            for name in groups:
                members = self.group_members(name)
                n_on = sum(1 for ip in members if self.active.get(ip, {}).get("state") == "on")
                g.insert("", "end", iid="g:" + name, text="  \u25b8  " + name,
                         values=(f"{n_on} of {len(members)} on",))
            if self.sel[0] == "group" and g.exists("g:" + self.sel[1]):
                g.selection_set("g:" + self.sel[1])
        finally:
            self._selecting = False
        if self.sel[0] == "group":
            self.render_group()

    def _end_selecting(self):
        self._selecting = False

    def on_device_pick(self, _event=None):
        if self._selecting:
            return
        sel = self.dev_tree.selection()
        self.multi = set(sel)
        self.update_selbar()
        if not sel:
            return
        focus = self.dev_tree.focus() if self.dev_tree.focus() in sel else sel[-1]
        if focus != self.sel_ip():
            self.select_device(focus, keep_multi=True)

    def update_selbar(self):
        n = len(self.multi)
        if n > 1:
            self.sel_lbl.configure(text=f"{n} selected")
            if not self.selbar.winfo_ismapped():
                self.selbar.pack(fill="x", padx=14, pady=(8, 0), after=self.filter_btn)
        elif self.selbar.winfo_ismapped():
            self.selbar.pack_forget()

    def selected_ips(self):
        """The devices the tech has selected in the list (or the one shown on the right)."""
        if len(self.multi) > 1:
            return sorted(self.multi, key=lambda i: natural_key(self.device_name(i)))
        ip = self.sel_ip()
        return [ip] if ip else []

    def on_group_pick(self, _event=None):
        if self._selecting:
            return
        sel = self.group_tree.selection()
        if sel and self.sel != ("group", sel[0][2:]):
            self.select_group(sel[0][2:])

    # ---- right pane ----------------------------------------------------
    def render_device_header(self):
        T = THEME
        if self.sel[0] == "new":
            self.d_title.configure(text="Add a device")
            self.d_sub.configure(text="Type its IP address or DNS name, the login, and click "
                                      "Enable HTTP & Open.")
            self.d_pill.configure(text="", fg_color="transparent")
            self.b_primary.configure(text="ENABLE HTTP & OPEN", state="normal",
                                     image=uw.icon("power", "navy", 16))
            self.b_disable.configure(state="normal")
            return
        ip = self.sel_ip()
        nick, dns = self.cfg["nicknames"].get(ip), self.cfg["names"].get(ip)
        kind = next((l.split(":", 1)[1].strip() for l in
                     self.cfg["device_info"].get(ip, {}).get("lines", [])
                     if l.lower().startswith("card type")), "")
        self.d_title.configure(text=nick or dns or ip)
        self.d_sub.configure(text="  \xb7  ".join(x for x in (dns, ip, kind) if x))
        d = self.active.get(ip)
        state = d["state"] if d else None
        if state == "on":
            left = ""
            if d["deadline"]:
                n = max(0, int(d["deadline"] - time.time()))
                left = f"  \xb7  auto-off {n // 60}:{n % 60:02d}"
            bad = d.get("error")
            self.d_pill.configure(text=f"  \u25cf  HTTP ON{left}  ",
                                  fg_color=THEME["pill_bad_bg"] if bad else THEME["pill_ok_bg"],
                                  text_color=T["error"] if bad else T["ok"])
            self.b_primary.configure(text="OPEN WEB PAGE", state="normal",
                                     image=uw.icon("globe", "navy", 16))
            self.b_disable.configure(state="normal")
        elif state in ("starting", "stopping", "queued"):
            word = {"starting": "Turning on\u2026", "stopping": "Turning off\u2026",
                    "queued": "Queued\u2026"}[state]
            self.d_pill.configure(text=f"  \u25cf  {word}  ", fg_color=THEME["pill_info_bg"],
                                  text_color=T["busy"])
            self.b_primary.configure(text=word.upper(), state="disabled")
            self.b_disable.configure(state="disabled")
        else:
            self.d_pill.configure(text="  \u25cb  Not enabled  ", fg_color=T["card"],
                                  text_color=T["muted"])
            self.b_primary.configure(text="ENABLE HTTP & OPEN", state="normal",
                                     image=uw.icon("power", "navy", 16))
            self.b_disable.configure(state="normal")

    def on_primary(self):
        ip = self.sel_ip()
        d = self.active.get(ip) if ip else None
        if d and d["state"] == "on":
            self.open_browser(ip)
        else:
            self.on_open()

    def kv(self, body, rows, empty):
        T = THEME
        for w in body.winfo_children():
            w.destroy()
        if not rows:
            ctk.CTkLabel(body, text=empty, text_color=T["muted"], font=(FONT, 12),
                         justify="left", wraplength=280, anchor="w").grid(
                row=0, column=0, columnspan=2, sticky="w")
            return
        for r, (k, v, color) in enumerate(rows):
            ctk.CTkLabel(body, text=k, text_color=T["muted"], font=(FONT, 12),
                         anchor="nw").grid(row=r, column=0, sticky="nw", padx=(0, 12), pady=1)
            ctk.CTkLabel(body, text=v, text_color=color or T["text"], font=(FONT, 12),
                         anchor="w", justify="left", wraplength=230).grid(
                row=r, column=1, sticky="w", pady=1)

    def render_overview(self):
        T = THEME
        ip = self.sel_ip() if self.sel[0] == "device" else None
        info = self.cfg["device_info"].get(ip, {}) if ip else {}
        rows = []
        for l in info.get("lines", []):
            k, _, v = l.partition(":")
            rows.append((k.strip(), v.strip() or "-", None) if v else ("", l, None))
        if info:
            rows.append(("Read", info["time"], T["muted"]))
        self.kv(self.ov_dev, rows, "Model, serial number and firmware are read the first "
                                   "time you enable HTTP on this device.")
        net = self.cfg["net_info"].get(ip, {}) if ip else {}
        rows = []
        lines = net.get("lines", [])
        if lines:
            rows.append(("Ports", lines[0].replace("   ", "  \xb7  "), None))
            for l in lines[1:]:
                k, _, v = l.partition(": ")
                k = "Certificate" if k.startswith("HTTPS certificate") else k
                color = (T["error"] if "EXPIRED" in v or "not valid" in v else
                         T["busy"] if "RENEW SOON" in v else None)
                rows.append((k, v.replace("  - RENEW SOON", "  - renew soon"), color))
            rows.append(("Checked", net["time"], T["muted"]))
        self.kv(self.ov_net, rows, "Click Check Status for ports, ping, hop count and the "
                                   "HTTPS certificate expiry.")
        self.render_streams(ip)

    def stream_tip(self, event):
        """Full details of the stream / encoder row under the mouse (columns get cut off)."""
        row = self.ov_streams.identify_row(event.y)
        ip = self.sel_ip()
        data = self.cfg["streams"].get(ip) if ip and row else None
        if not data:
            return None
        kind, _, rid = row.partition(":")
        pool = {"s": data.get("list", []), "e": data.get("encoders", []),
                "d": data.get("decoders", [])}.get(kind, [])
        x = next((i for i in pool if i["id"] == rid), None)
        if not x:
            return None
        rate = x.get("bitrate_kbps")
        rate = None if rate is None else (f"{rate / 1000:.2f} Mb/s" if rate >= 1000
                                          else f"{rate:.0f} kb/s")
        if kind == "s":
            lines = [f"Stream {x['id']}  {x.get('name', '')}",
                     f"State: {(x.get('state') or '?').title()}" +
                     (f"  \u00b7  up {x['uptime']}" if x.get("uptime") else "")]
            if x.get("address"):
                lines.append(f"Destination: {x['address']}:{x.get('port', '')}")
            lines.append("  \u00b7  ".join(v for v in (
                x.get("encapsulation"), x.get("mode") and x["mode"].title(),
                x.get("latency") and f"latency {x['latency']}",
                x.get("aes") and f"AES {x['aes']}") if v))
            if rate and x["health"] != "stopped":
                lines.append(f"Bitrate: {rate}")
            if x.get("rtt_ms") is not None and x["health"] != "stopped":
                lines.append(f"RTT: {x['rtt_ms']:.0f} ms")
            nums = [f"{lbl} {x[k]:.0f}" for k, lbl in (("srt_lost", "lost"), ("srt_dropped",
                    "dropped"), ("lost", "lost"), ("reconnections", "reconnects"))
                    if x.get(k) is not None and not (k == "lost" and x.get("srt_lost") is not None)]
            if nums:
                lines.append("Counters: " + ", ".join(nums))
            if x.get("last_error"):
                lines.append(f"Last error: {x['last_error']}" +
                             (f"  ({x['error_when']})" if x.get("error_when") else ""))
            lines.append("Right-click: start / stop / history")
        else:
            lines = [f"Video {'encoder' if kind == 'e' else 'decoder'} {x['id']}  {x.get('name', '')}",
                     f"State: {(x.get('state') or '?').title()}"]
            for k, lbl in (("input", "Input"), ("input_format", "Input format"),
                           ("format", "Format"), ("resolution", "Resolution"),
                           ("uptime", "Up time"), ("cc", "Captions"), ("buffer", "Buffer")):
                if x.get(k):
                    lines.append(f"{lbl}: {x[k]}")
            if rate:
                lines.append(f"Bitrate: {rate}")
            for k, lbl in (("fps", "Frame rate"), ("load", "Load %"), ("dropped", "Dropped frames"),
                           ("resets", "Resets")):
                if x.get(k) is not None:
                    lines.append(f"{lbl}: {x[k]:g}")
        return "\n".join(l for l in lines if l)

    def render_streams(self, ip):
        t = self.ov_streams
        keep = t.selection()
        t.delete(*t.get_children())
        self.root.after_idle(lambda: t.winfo_exists() and t is self.ov_streams and (
            t.selection_set([i for i in keep if t.exists(i)]), self.update_stream_buttons()))
        data = self.cfg["streams"].get(ip) if ip else None
        if not data:
            self.ov_streams_note.configure(
                text="Read on Enable or Check Status (needs the password)" if ip else "")
            return
        self.ov_streams_note.configure(text=f"read {data['time']}  \u00b7  {STREAM_COMMAND}")
        level = {"live": "ok", "connecting": "warn", "error": "bad", "stopped": "idle"}
        elevel = {"ok": "ok", "no_input": "bad", "error": "bad", "stopped": "idle"}
        for e in data.get("encoders", []):
            src = " \u2192 ".join(x for x in (e.get("input"), e.get("input_format")) if x)
            state = "No input" if e["health"] == "no_input" else (e.get("state") or "").title()
            r = e.get("bitrate_kbps")
            r = "" if r is None or e["health"] != "ok" else (
                f"{r / 1000:.1f} Mb/s" if r >= 1000 else f"{r:.0f} kb/s")
            bits = []
            if e.get("load") is not None:
                bits.append(f"load {e['load']:.0f}%")
            if e.get("fps"):
                bits.append(f"{e['fps']:g} fps")
            if e.get("uptime"):
                bits.append(f"up {e['uptime']}")
            t.insert("", "end", iid=f"e:{e['id']}", text=f"  \u25b6 Video enc {e['id']}", values=(
                src, "H.264 enc", state, r, "",
                "" if e.get("dropped") is None else f"{e['dropped']:.0f}",
                "  \u00b7  ".join(bits)), tags=(elevel.get(e["health"], "idle"),))
        for d in data.get("decoders", []):
            r = d.get("bitrate_kbps")
            r = "" if r is None or d["health"] != "ok" else (
                f"{r / 1000:.1f} Mb/s" if r >= 1000 else f"{r:.0f} kb/s")
            bits = [x for x in (d.get("resolution"), f"{d['fps']:g} fps" if d.get("fps") else "",
                                f"up {d['uptime']}" if d.get("uptime") else "") if x]
            state = "No signal" if d["health"] == "no_input" else (d.get("state") or "").title()
            t.insert("", "end", iid=f"d:{d['id']}", text=f"  \u25c0 Video dec {d['id']}", values=(
                d.get("input") or "", d.get("format") or "decoder", state, r, "",
                "" if d.get("dropped") is None else f"{d['dropped']:.0f}",
                "  \u00b7  ".join(bits)), tags=(elevel.get(d["health"], "idle"),))
        for st in data["list"]:
            dest = f"{st['address']} : {st['port']}" if st.get("address") else ""
            kind = " ".join(x for x in (st.get("encapsulation", "").replace("TS-", ""),
                                        st.get("mode", "").lower()) if x)
            rate = st.get("bitrate_kbps")
            rate = "" if rate is None else (f"{rate / 1000:.1f} Mb/s" if rate >= 1000
                                            else f"{rate:.0f} kb/s")
            rtt = "" if st.get("rtt_ms") is None else f"{st['rtt_ms']:.0f} ms"
            lost = st.get("srt_lost") if st.get("srt_lost") is not None else st.get("lost")
            lost = "" if lost is None else f"{lost:.0f}"
            err = st.get("last_error", "")
            if err and st.get("error_when"):
                err += f"  ({st['error_when']})"
            if st["health"] == "stopped":
                err, rate, rtt = "", "", ""   # counters on a stopped stream are stale
            t.insert("", "end", iid=f"s:{st['id']}", text=f"  {st['id']}  {st.get('name', '')}",
                     values=(dest, kind, st.get("state", "").title(), rate, rtt, lost, err),
                     tags=(level.get(st["health"], "idle"),))

    def render_group(self):
        name = self.sel[1]
        members = self.group_members(name)
        on = sum(1 for ip in members if self.active.get(ip, {}).get("state") == "on")
        busy = sum(1 for ip in members
                   if self.active.get(ip, {}).get("state") in ("queued", "starting", "stopping"))
        auto = name in self.AUTO_GROUPS
        self.g_title.configure(text=name)
        self.g_sub.configure(text=f"{len(members)} devices  \xb7  {on} with HTTP on"
                                  + (f"  \xb7  {busy} in progress" if busy else "")
                                  + ("  \xb7  built automatically from card type" if auto else ""))
        self.g_edit.configure(state="disabled" if auto else "normal")
        t = self.g_members
        t.delete(*t.get_children())
        for ip in sorted(members, key=lambda i: natural_key(self.device_name(i))):
            v = self.device_values(ip)
            t.insert("", "end", iid=ip, text="  " + self.device_name(ip),
                     image=self.device_image(ip),
                     values=(v[0], self.device_type(ip), v[4]))

    # ---- live updates (called when device states change) ----------------
    def update_active_title(self):
        n = len(self.active)
        on = [self.short_name(ip) for ip, d in self.active.items() if d["state"] == "on"]
        waiting = sum(1 for d in self.active.values() if d["state"] == "queued")
        text = "No devices active"
        if n:
            text = f"{len(on)} on"
            if len(on) <= 3 and on:
                text += f" ({', '.join(on)})"
            if waiting:
                text += f"  \xb7  {waiting} queued"
            busy = n - len(on) - waiting
            if busy:
                text += f"  \xb7  {busy} switching"
        self.active_lbl.configure(text=text)
        self.refresh_buttons()
        self.refresh_sidebar()
        if self.sel[0] in ("device", "new"):
            self.render_device_header()

    def add_row(self, ip):
        self.update_active_title()

    def remove_row(self, ip):
        self.active.pop(ip, None)
        self.update_active_title()

    def update_row(self, ip):
        """Light refresh of one device: dot, countdown and the selected header."""
        for tree in (self.dev_tree, self.g_members):
            if tree.exists(ip):
                v = self.device_values(ip)
                if tree is self.g_members:
                    tree.item(ip, image=self.device_image(ip),
                              values=(v[0], self.device_type(ip), v[4]))
                else:
                    tree.item(ip, image=self.device_image(ip), values=v,
                              tags=self.device_tags(ip))
        if self.sel_ip() == ip:
            self.render_device_header()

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
            elif self.dev_tree.exists(ip) or self.sel_ip() == ip:
                self.update_row(ip)
        self.root.after(1000, self.tick)

    # ---- enable --------------------------------------------------------
    def on_open(self):
        if not self.guard("http"):
            return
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
                               "ssh_lost": False, "deadline": None, "state": "queued",
                               "nick": nick, "open_page": open_page}
            self.queue.append(ip)
            self.add_row(ip)
            self.pump_queue()

        self.in_thread(resolve, resolved)

    def pump_queue(self):
        """Start queued devices, at most max_parallel switching on at once."""
        limit = max(1, int(self.cfg.get("max_parallel", 8)))
        while self.queue:
            running = sum(1 for d in self.active.values() if d["state"] == "starting")
            if running >= limit:
                break
            ip = self.queue.popleft()
            d = self.active.get(ip)
            if not d or d["state"] != "queued":
                continue
            d["state"] = "starting"
            self.update_row(ip)
            self.enable_device(ip, d["dns"], d["user"], d["pw"], d["nick"], d["open_page"])
        self.update_active_title()

    def batch_done(self, ip, ok, why=""):
        """Record a group-operation result; one summary when all are finished."""
        b = self.batch
        if not b or ip not in b["pending"]:
            return
        b["pending"].discard(ip)
        (b["ok"] if ok else b["fail"]).append(f"{self.label_for(ip)}" + (f": {why}" if why else ""))
        done = len(b["ok"]) + len(b["fail"])
        self.set_status(f"{b['action'].replace('Enable', 'Enabling')} {b['name']} \u2026 "
                        f"{done} of {b['total']}"
                        + (f", {len(b['fail'])} failed" if b["fail"] else ""),
                        "error" if b["fail"] else "busy")
        self.show_progress(done / max(1, b["total"]))
        if not b["pending"]:
            self.batch = None
            self.show_progress(None)
            msg = f"{b['action']} {b['name']}: {len(b['ok'])} of {b['total']} succeeded."
            if b["fail"]:
                msg += f"\n\nFailed ({len(b['fail'])}):\n" + "\n".join(b["fail"][:25])
                if len(b["fail"]) > 25:
                    msg += f"\n...and {len(b['fail']) - 25} more (see the Log tab)"
            self.log(msg.replace("\n\n", " - ").replace("\n", "; "))
            self.set_status(msg.splitlines()[0], "error" if b["fail"] else "ok")
            if b["fail"]:
                messagebox.showwarning(APP_NAME, msg)
            else:
                self.toast.show(f"{b['name'][0].upper() + b['name'][1:]} enabled",
                                f"{len(b['ok'])} of {b['total']} devices on")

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
            lines, streams = [], None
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
                try:
                    streams = self.read_streams(ip, None, session=ssh)
                    txt, _ = stream_summary(streams[0])
                    log(f"Streams: {len(streams[0])} configured" + (f", {txt}" if txt else ""))
                except Exception as exc:
                    streams = None
                    log(f"(could not read streams: {exc})")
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
            return up, ssh, lines, streams

        def done(res, err):
            in_batch = bool(self.batch and ip in self.batch["pending"])
            if err:
                self.remove_row(ip)
                self.pump_queue()
                trusted = self.host_key_prompt(err)
                if trusted:
                    self.enable_host(ip, user, pw, nick, open_page)
                elif trusted is None:
                    if in_batch:
                        log("ERROR: " + err)
                        self.batch_done(ip, False, str(err).splitlines()[0])
                    else:
                        self.fail(err, ip)
                else:
                    self.batch_done(ip, False, "host key changed")
                return
            self.pump_queue()
            up, ssh, lines, streams = res
            if streams is not None:
                self.store_streams(ip, streams)
            if lines:
                self.cfg["device_info"][ip] = {"lines": lines,
                                               "time": time.strftime("%Y-%m-%d %H:%M")}
            self.remember(ip, user, dns, pw, nick if self.host() in (ip, dns) else None,
                          save_now=not in_batch)
            if self.host() in (ip, dns) and not in_batch and len(self.multi) <= 1:
                self.select_device(ip)  # a single enable: show it (keeps multi-selections intact)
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
            if up:
                if in_batch:
                    self.batch_done(ip, True)
                    return
                self.set_status(f"{name} is ON at {self.label_for(ip, dns)}.", "ok")
                if open_page:
                    self.open_browser(ip)
                return
            d["error"] = True
            self.update_row(ip)
            if in_batch:
                self.batch_done(ip, False, f"started, but port {port} not answering")
                return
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
        ok = bool(messagebox.custom(
            parent=self.root, title="Host key changed", subtitle=self.label_for(exc.host),
            kind="danger", mono=[("Saved", exc.old_fp), ("Now", exc.new_fp)],
            message="This happens if the unit was replaced, factory reset or re-imaged - or if "
                    "something is intercepting the connection. Only continue if you know the "
                    "unit was replaced or reset.",
            buttons=(("Cancel", False, "secondary"), ("Trust new key", True, "danger")),
            default=False, cancel_value=False))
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
        """Disable HTTP on the selected device."""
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

    def cancel_queued(self, ips=None):
        """Drop devices still waiting in the queue (they were never switched on)."""
        for ip, d in list(self.active.items()):
            if d["state"] == "queued" and (ips is None or ip in ips):
                self.active.pop(ip, None)
                self.batch_done(ip, False, "cancelled")
        self.queue = deque(ip for ip in self.queue if ip in self.active)
        self.update_active_title()

    def on_disable_all(self):
        self.cancel_queued()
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
        """ "Encoder" / "Decoder" from the haiversion card type (or an imported CSV)."""
        text = " ".join(self.cfg["device_info"].get(ip, {}).get("lines", [])).lower()
        if "decoder" in text:
            return "Decoder"
        if "encoder" in text:
            return "Encoder"
        return self.cfg["types"].get(ip, "")

    def known_devices(self):
        return list(dict.fromkeys(self.cfg["devices"] + self.cfg["recent_ips"] + list(self.active)
                                  + [ip for g in self.cfg["groups"].values() for ip in g]))

    def group_members(self, name):
        if name in self.AUTO_GROUPS:
            kind = self.AUTO_GROUPS[name]
            return [ip for ip in self.known_devices() if self.device_type(ip) == kind]
        return list(self.cfg["groups"].get(name, []))

    def refresh_group_menu(self):
        self.refresh_sidebar()

    def creds_for(self, ip):
        """Username and password for a device: saved password, the form, or ask."""
        user = self.cfg["users"].get(ip) or self.user.get().strip() or "admin"
        pw = win_extras.get_password(ip, user)
        if not pw and self.host() == ip:
            pw = self.pw.get()
        if not pw:
            pw = messagebox.askpassword(APP_NAME, f"Password for {self.label_for(ip)}\n\n"
                                                  f"Username: {user}", parent=self.root)
        return user, pw

    def on_enable_group(self):
        name = self.group.get()
        members = self.group_members(name)
        if not members:
            messagebox.showinfo(APP_NAME, "This group has no devices. Click Edit Group to add some.")
            return
        self.enable_many(members, f'group "{name}"')

    def enable_selected(self):
        ips = self.selected_ips()
        if len(ips) == 1:
            self.on_primary()
        elif ips:
            self.enable_many(ips, f"{len(ips)} selected devices")

    def disable_selected(self):
        ips = self.selected_ips()
        if len(ips) == 1 and not self.active.get(ips[0]):
            self.on_disable()
        elif ips:
            self.disable_many(ips, f"{len(ips)} selected devices")

    def check_selected(self):
        ips = self.selected_ips()
        if len(ips) == 1:
            self.on_check_status()
        elif ips:
            self.check_many(ips, f"{len(ips)} selected devices")

    def enable_many(self, members, name):
        """Switch HTTP on for many devices: queued, one password prompt, one summary."""
        if not self.guard("http"):
            return
        todo = [ip for ip in members if ip not in self.active]
        if not todo:
            self.set_status(f"All {name} are already on or in progress.", "idle")
            return
        # Passwords: saved ones are used; ask ONCE for everything that has none.
        creds, missing = {}, []
        for ip in todo:
            user = self.cfg["users"].get(ip) or self.cfg.get("username", "admin")
            pw = win_extras.get_password(ip, user)
            if pw:
                creds[ip] = (user, pw)
            else:
                missing.append(ip)
        if missing:
            pw = messagebox.askpassword(
                APP_NAME, f"Password needed\n\n{len(missing)} of {len(todo)} devices ({name}) "
                          "have no saved password. Enter the password to use for them - it is "
                          "saved for each device that accepts it.", parent=self.root)
            if pw:
                for ip in missing:
                    creds[ip] = (self.cfg["users"].get(ip) or self.cfg.get("username", "admin"), pw)
            else:
                for ip in missing:
                    self.log("Skipped - no password.", ip)
        if not creds:
            return
        if len(creds) > 1:
            self.show_progress(0)
            self.batch = {"name": name, "action": "Enable", "total": len(creds),
                          "pending": set(creds), "ok": [], "fail": []}
        limit = int(self.cfg.get("max_parallel", 8))
        self.log(f"Enabling {name} ({len(creds)} devices, {limit} at a time)")
        for ip, (user, pw) in creds.items():
            self.enable_host(ip, user, pw, open_page=False)

    def on_disable_group(self):
        name = self.group.get()
        members = self.group_members(name)
        if members:
            self.disable_many(members, f'group "{name}"')

    def disable_many(self, members, name):
        """Turn HTTP off on many devices (only logs in where the web server answers)."""
        self.cancel_queued(set(members))
        self.log(f"Disabling {name} ({len(members)} devices)")
        on_here = [ip for ip in members if self.active.get(ip, {}).get("state") == "on"]
        for ip in on_here:
            self.disable_device(ip)
        others = [ip for ip in members if ip not in self.active]
        if not others:
            return
        # Not on from this app: check which web servers answer, then log in to those.
        workers = max(1, int(self.cfg.get("check_parallel", 32)))

        def check():
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=min(workers, len(others))) as pool:
                return [ip for ip, up in zip(others, pool.map(lambda i: port_open(i, 80), others))
                        if up]

        def checked(up_list, err):
            if err or not up_list:
                self.log(f"{len(others)} other device(s) in {name} already have HTTP off.")
                return
            missing = []
            for ip in up_list:
                user = self.cfg["users"].get(ip) or self.cfg.get("username", "admin")
                pw = win_extras.get_password(ip, user)
                if pw:
                    self.disable_device(ip, user=user, pw=pw)
                else:
                    missing.append((ip, user))
            if missing:
                pw = messagebox.askpassword(
                    APP_NAME, f"Password needed\n\n{len(missing)} device(s) in {name} have HTTP "
                              "on but no saved password. Password to use for them:",
                    parent=self.root)
                for ip, user in missing:
                    if pw:
                        self.disable_device(ip, user=user, pw=pw)
                    else:
                        self.log("Skipped - no password.", ip)

        self.in_thread(check, checked)

    def open_group_editor(self, new=False):
        GroupEditor(self, new)

    # ---- CSV import / export -------------------------------------------
    CSV_COLUMNS = ["ip", "nickname", "username", "groups", "type"]
    CSV_ALIASES = {"ip": ("ip", "ip address", "address", "host", "hostname", "dns", "dns name"),
                   "nickname": ("nickname", "name", "label", "description"),
                   "username": ("username", "user", "login"),
                   "groups": ("groups", "group"),
                   "type": ("type", "kind", "device type")}

    def read_csv(self, path):
        """Rows as dicts with our column names. Raises MakitoError on a bad file."""
        try:
            with open(path, newline="", encoding="utf-8-sig") as f:
                sample = f.read(4096)
                f.seek(0)
                try:
                    dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
                except csv.Error:
                    dialect = csv.excel
                reader = csv.DictReader(f, dialect=dialect)
                cols = {}
                for h in reader.fieldnames or []:
                    key = (h or "").strip().lower()
                    for ours, names in self.CSV_ALIASES.items():
                        if key in names and ours not in cols:
                            cols[ours] = h
                if "ip" not in cols:
                    raise MakitoError("The CSV needs a header row with an \"ip\" column.\n\n"
                                      "Expected columns: " + ", ".join(self.CSV_COLUMNS))
                rows = []
                for n, r in enumerate(reader, start=2):
                    row = {k: (r.get(h) or "").strip() for k, h in cols.items()}
                    if row.get("ip"):
                        row["line"] = n
                        rows.append(row)
                return rows
        except OSError as exc:
            raise MakitoError(f"Could not read {path}: {exc}") from exc
        except UnicodeDecodeError as exc:
            raise MakitoError("The file isn't a text CSV (save it from Excel as "
                              "\"CSV UTF-8\").") from exc

    def on_import_csv(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            parent=self.root, title="Import devices from CSV",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
        if path:
            self.import_csv(path)

    def import_csv(self, path):
        try:
            rows = self.read_csv(path)
        except MakitoError as exc:
            messagebox.showerror(APP_NAME, str(exc))
            return
        if not rows:
            messagebox.showinfo(APP_NAME, "No devices found in that file.")
            return

        def work():
            self.set_status(f"Importing {len(rows)} devices (looking up DNS names) ...")
            from concurrent.futures import ThreadPoolExecutor

            def resolve(row):
                host = row["ip"]
                try:
                    ip = resolve_ip(host)
                except MakitoError:
                    return row, None, None
                return row, ip, (host if host != ip else reverse_dns(ip, timeout=2.0))

            out, n = [], 0
            with ThreadPoolExecutor(max_workers=min(32, len(rows))) as pool:
                for r in pool.map(resolve, rows):
                    out.append(r)
                    n += 1
                    if n % 10 == 0:
                        self.set_status(f"Importing \u2026 looked up {n} of {len(rows)}")
                        self.root.after(0, lambda f=n / len(rows): self.show_progress(f))
            return out

        def done(results, err):
            self.show_progress(None)
            if err:
                self.fail(err)
                return
            added, updated, skipped, new_groups = 0, 0, [], set()
            for row, ip, dns in results:
                if not ip:
                    skipped.append(f"line {row['line']}: \"{row['ip']}\" not found in DNS")
                    continue
                if ip in self.cfg["devices"]:
                    updated += 1
                else:
                    self.cfg["devices"].append(ip)
                    added += 1
                if dns:
                    self.cfg["names"][ip] = dns
                if row.get("nickname"):
                    self.cfg["nicknames"][ip] = row["nickname"]
                if row.get("username"):
                    self.cfg["users"][ip] = row["username"]
                kind = row.get("type", "").lower()
                if kind.startswith("enc"):
                    self.cfg["types"][ip] = "Encoder"
                elif kind.startswith("dec"):
                    self.cfg["types"][ip] = "Decoder"
                for g in [x.strip() for x in row.get("groups", "").replace("|", ";").split(";")]:
                    if not g or g in self.AUTO_GROUPS:
                        continue
                    if g not in self.cfg["groups"]:
                        self.cfg["groups"][g] = []
                        new_groups.add(g)
                    if ip not in self.cfg["groups"][g]:
                        self.cfg["groups"][g].append(ip)
            save_config(self.cfg)
            self.refresh_sidebar()
            if self.sel[0] == "new" and self.cfg["devices"]:
                self.go_home()
            msg = f"Imported from {os.path.basename(path)}:\n\n{added} new device(s), {updated} updated"
            if new_groups:
                msg += f"\n{len(new_groups)} new group(s): " + ", ".join(sorted(new_groups))
            if skipped:
                msg += f"\n\nSkipped {len(skipped)}:\n" + "\n".join(skipped[:15])
            msg += ("\n\nPasswords are not imported - you'll be asked once per device, "
                    "then they're saved in Windows Credential Manager.")
            self.log(msg.replace("\n\n", " - ").replace("\n", "; "))
            self.set_status(f"Imported {added} new and {updated} updated device(s).",
                            "error" if skipped else "idle")
            if skipped:
                messagebox.showwarning(APP_NAME, msg)
            else:
                self.toast.show(f"Imported {added + updated} devices",
                                f"{added} new, {updated} updated"
                                + (f", {len(new_groups)} new groups" if new_groups else "")
                                + ". Passwords are asked once per device.", seconds=8)

        self.run_in_background(work, done)

    def on_export_csv(self):
        from tkinter import filedialog
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Export devices to CSV", defaultextension=".csv",
            initialfile="makito_devices.csv", filetypes=[("CSV files", "*.csv")])
        if path:
            self.export_csv(path)

    def export_csv(self, path):
        devices = self.known_devices()
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(self.CSV_COLUMNS)
                for ip in devices:
                    groups = [g for g, m in sorted(self.cfg["groups"].items()) if ip in m]
                    w.writerow([ip, self.cfg["nicknames"].get(ip, ""),
                                self.cfg["users"].get(ip, ""), ";".join(groups),
                                self.device_type(ip)])
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"Could not write {path}: {exc}")
            return
        self.log(f"Exported {len(devices)} devices to {path}")
        self.set_status(f"Exported {len(devices)} devices (no passwords).", "idle")
        self.toast.show(f"Exported {len(devices)} devices", os.path.basename(path) +
                        " (no passwords)")

    # ---- checks --------------------------------------------------------
    def stream_creds(self, ip):
        """(user, password) for a read-only stream check, without prompting; None if unknown."""
        d = self.active.get(ip)
        if d and d.get("pw"):
            return d["user"], d["pw"]
        user = self.cfg["users"].get(ip) or self.cfg.get("username", "admin")
        pw = win_extras.get_password(ip, user)
        if not pw and self.host() == ip and self.pw.get():
            pw = self.pw.get()
        return (user, pw) if pw else None

    def read_streams(self, ip, creds, session=None):
        """Run `stream all get all` (read-only) and parse it. Runs in a worker thread."""
        log = self.dev_log(ip)
        if session is None:
            d = self.active.get(ip)
            if d and d.get("ssh") and d["ssh"].alive():
                session = d["ssh"]
        def read(sess):
            extra = {}
            info_cmd = (self.cfg.get("info_command") or "").strip()
            if info_cmd:   # model / firmware / card type, so Check Status fills the Device card
                try:
                    lines = device_info_lines(sess.run([info_cmd], check_errors=False, show=False))
                    if lines and not any("not found" in l.lower() for l in lines):
                        extra["info"] = lines
                except Exception:
                    pass
            text = " ".join(extra.get("info", [])).lower()
            kind = ("Decoder" if "decoder" in text else "Encoder" if "encoder" in text
                    else self.cfg["types"].get(ip, ""))
            out = sess.run([STREAM_COMMAND], check_errors=False, show=False)
            enc = dec = ""
            if kind != "Decoder":   # decoders have no videnc
                enc = sess.run([VIDENC_COMMAND], check_errors=False, show=False)
            if kind != "Encoder" and self.cfg.get("viddec_command", VIDDEC_COMMAND):
                dec = sess.run([self.cfg.get("viddec_command", VIDDEC_COMMAND)],
                               check_errors=False, show=False)
            extra["decoders"] = parse_decoders(dec)
            return out, enc, extra

        if session is not None:
            out, enc, extra = read(session)
        else:
            user, pw = creds
            ssh = MakitoSession(ip, user, pw, port=int(self.cfg["ssh_port"]), log=lambda m: None,
                                host_keys=self.host_keys)
            try:
                out, enc, extra = read(ssh)
            finally:
                ssh.close(quiet=True)
        streams = parse_streams(out)
        if not streams and "not found" in out.lower():
            raise MakitoError("This unit has no `stream` command.")
        return streams, parse_encoders(enc), extra

    def store_streams(self, ip, result):
        streams, encoders = result[:2]
        extra = result[2] if len(result) > 2 else {}
        if extra.get("info"):
            self.cfg["device_info"][ip] = {"lines": extra["info"],
                                           "time": time.strftime("%Y-%m-%d %H:%M")}
        dkeep = ("id", "name", "input", "state", "format", "resolution", "fps", "bitrate_kbps",
                 "dropped", "uptime", "buffer", "health")
        keep = ("id", "name", "address", "port", "encapsulation", "mode", "aes", "latency",
                "state", "output", "uptime", "bitrate_kbps", "lost", "srt_lost", "srt_dropped",
                "rtt_ms", "reconnections", "last_error", "error_when", "health")
        ekeep = ("id", "name", "input", "input_present", "input_format", "resolution", "state",
                 "uptime", "fps", "bitrate_kbps", "dropped", "resets", "load", "cc", "health")
        self.cfg["streams"][ip] = {"list": [{k: st.get(k) for k in keep} for st in streams],
                                   "encoders": [{k: e.get(k) for k in ekeep} for e in encoders],
                                   "decoders": [{k: d.get(k) for k in dkeep}
                                                for d in extra.get("decoders", [])],
                                   "time": time.strftime("%Y-%m-%d %H:%M")}
        self.record_history(ip)

    # ---- start / stop a stream -------------------------------------------------
    def selected_stream(self):
        sel = self.ov_streams.selection()
        ip = self.sel_ip()
        if not sel or not sel[0].startswith("s:") or not ip:
            return None
        sid = sel[0][2:]
        return next((st for st in self.device_streams(ip) if st["id"] == sid), None)

    def update_stream_buttons(self):
        st = self.selected_stream()
        idle = st is not None and not self.busy
        self.b_stream_start.configure(
            state="normal" if idle and st["health"] == "stopped" else "disabled")
        self.b_stream_stop.configure(
            state="normal" if idle and st["health"] != "stopped" else "disabled")

    def on_stream_menu(self, event):
        row = self.ov_streams.identify_row(event.y)
        if row and row[:2] in ("e:", "d:"):
            m = tk.Menu(self.root, **self.ctx_opts)
            m.add_command(label="  History\u2026", image=uw.tk_icon("chart-line", "white", 14),
                          compound="left", command=lambda: self.open_history(self.sel_ip(), row))
            m.tk_popup(event.x_root, event.y_root)
            return
        if not row or not row.startswith("s:"):
            return
        self.ov_streams.selection_set(row)
        self.ov_streams.focus(row)
        st = self.selected_stream()
        if not st:
            return
        m = tk.Menu(self.root, **self.ctx_opts)
        stopped = st["health"] == "stopped"
        m.add_command(label=f"  Start stream {st['id']}", image=uw.tk_icon("play", "green", 14),
                      compound="left", command=lambda: self.on_stream_action("start"),
                      state="normal" if stopped else "disabled")
        m.add_command(label=f"  Stop stream {st['id']}", image=uw.tk_icon("square", "red", 14),
                      compound="left", command=lambda: self.on_stream_action("stop"),
                      state="disabled" if stopped else "normal")
        m.add_separator()
        m.add_command(label=f"  History of stream {st['id']}\u2026",
                      image=uw.tk_icon("chart-line", "white", 14), compound="left",
                      command=lambda: self.open_history(self.sel_ip(), f"s:{st['id']}"))
        m.add_command(label="  Refresh streams", image=uw.tk_icon("refresh-cw", "white", 14),
                      compound="left", command=self.on_check_status)
        m.tk_popup(event.x_root, event.y_root)

    def on_stream_action(self, action):
        """Start or stop the selected stream (`stream <id> start|stop`), then re-read."""
        ip, st = self.sel_ip(), self.selected_stream()
        if not st or self.busy:
            return
        if not self.guard("starting and stopping streams"):
            return
        label = self.label_for(ip)
        what = f'stream {st["id"]} "{st.get("name", "")}"'
        if action == "stop":
            carrying = ""
            if st["health"] == "live" and st.get("bitrate_kbps"):
                carrying = f", carrying {st['bitrate_kbps'] / 1000:.1f} Mb/s"
            dest = f" to {st['address']}:{st['port']}" if st.get("address") else ""
            ok, reason = self.confirm_with_reason(
                f"Stop {what} on {label}?\n\nIt is {st.get('state', '').lower()}"
                f"{carrying}{dest}. Whoever receives it loses the feed until it is started "
                "again.", "Stop stream", danger=True)
        else:
            ok = messagebox.askyesno(APP_NAME, f"Start {what} on {label}?",
                                     yes="Start stream", no="Cancel")
            reason = ""
        if not ok:
            return
        creds = self.stream_creds(ip)
        if creds is None:
            user = self.cfg["users"].get(ip) or self.cfg.get("username", "admin")
            pw = messagebox.askpassword(APP_NAME, f"Password for {user}@{ip}:")
            if not pw:
                return
            creds = (user, pw)
        cmd = f"stream {st['id']} {action}"
        self.log(f"{action.upper()} {what} requested by {win_extras.who()}"
                 + (f' - reason: "{reason}"' if reason else ""), ip)
        self.set_status(f"{'Stopping' if action == 'stop' else 'Starting'} {what} on {label} ...",
                        "busy")

        def work():
            d = self.active.get(ip)
            sess = d["ssh"] if d and d.get("ssh") and d["ssh"].alive() else None
            own = sess is None
            if own:
                sess = MakitoSession(ip, creds[0], creds[1], port=int(self.cfg["ssh_port"]),
                                     log=lambda m: None, host_keys=self.host_keys)
            try:
                out = sess.run([cmd], check_errors=True, show=False)
                return out, self.read_streams(ip, None, session=sess)
            finally:
                if own:
                    sess.close(quiet=True)

        def done(res, err):
            if err:
                self.log(f"{cmd} failed: {err}", ip)
                self.set_status(f"Could not {action} {what}.", "error")
                messagebox.showerror(APP_NAME, f"Could not {action} {what} on {label}:\n\n{err}")
                return
            out, result = res
            self.store_streams(ip, result)
            new = next((x for x in result[0] if x["id"] == st["id"]), None)
            state = new.get("state", "?").title() if new else "?"
            self.log(f"{what} {'STOPPED' if action == 'stop' else 'STARTED'} by "
                     f"{win_extras.who()} - now {state}", ip)
            self.set_status(f"{what} on {label}: {state}.", "idle")
            self.save_soon()
            self.update_row(ip)
            if self.sel_ip() == ip:
                self.render_streams(ip)
            self.toast.show(f"Stream {st['id']} {'stopped' if action == 'stop' else 'started'}",
                            f"{label}: now {state}")

        self.run_in_background(work, done)

    def stream_problems(self, ip):
        out = []
        for e in self.cfg["streams"].get(ip, {}).get("encoders", []):
            if e["health"] == "no_input":
                out.append(f"video encoder {e['id']} ({e.get('input') or '?'}): no input signal")
            elif e["health"] == "error":
                out.append(f"video encoder {e['id']}: {e.get('state', '').title()}")
        for d in self.cfg["streams"].get(ip, {}).get("decoders", []):
            if d["health"] in ("no_input", "error"):
                out.append(f"video decoder {d['id']}: {(d.get('state') or '?').title()}")
        for st in self.device_streams(ip):
            if st["health"] in ("connecting", "error"):
                why = st.get("state", "").title()
                if st.get("last_error"):
                    why += f" \u00b7 {st['last_error']}"
                out.append(f"stream {st['id']} \"{st.get('name', '')}\": {why}")
        return out

    def probe(self, ip, quick=False, creds=None):
        """Network checks for one device (runs in a worker thread). Changes nothing.

        quick=True (bulk checks) pings twice with shorter timeouts.
        """
        ssh_port = int(self.cfg["ssh_port"])
        t = 1.0 if quick else 2.0
        res = {"ssh": port_open(ip, ssh_port, t), "http": port_open(ip, 80, t),
               "https": port_open(ip, 443, t)}
        res["ping"] = ping_stats(ip, count=2, timeout_ms=700) if quick else ping_stats(ip)
        res["cert"] = cert_info(ip) if res["https"] else None
        if creds and res["ssh"]:
            try:
                res["streams"] = self.read_streams(ip, creds)
            except Exception as exc:  # stream read is a bonus; never fail the check
                res["streams_error"] = str(exc).splitlines()[0]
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

        creds = self.stream_creds(host) if is_ip(host) else None

        def work():
            nonlocal ip, creds
            ip = resolve_ip(host)
            if creds is None:
                creds = self.stream_creds(ip)
            self.set_status(f"Checking {ip} (ping, ports, certificate, streams) ...")
            return self.probe(ip, creds=creds)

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
            if "streams" in res:
                self.store_streams(ip, res["streams"])
                txt, _ = stream_summary(res["streams"][0])
                self.log(f"Streams: {len(res['streams'][0])} configured" + (f", {txt}" if txt else ""), ip)
                for p in self.stream_problems(ip):
                    self.log("  " + p, ip)
            elif res.get("streams_error"):
                self.log(f"(streams not read: {res['streams_error']})", ip)
            self.update_row(ip)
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
        ips = self.known_devices()
        if not ips:
            messagebox.showinfo(APP_NAME, "No saved devices yet.")
            return
        self.check_many(ips, f"all {len(ips)} saved devices")

    def check_many(self, ips, label, quiet=False):
        """Check many devices at once. quiet=True (background checks): no pop-ups; new problems
        are reported by background_done()."""
        if self.busy:
            return
        self.show_progress(0)
        creds = {ip: self.stream_creds(ip) for ip in ips} if self.cfg.get("check_streams", True) \
            else {}

        def work():
            from concurrent.futures import ThreadPoolExecutor, as_completed
            workers = max(1, min(int(self.cfg.get("check_parallel", 32)), len(ips)))
            if any(creds.values()):
                workers = min(workers, 16)  # these log in over SSH too: be gentle
            results, done_n = {}, 0
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {pool.submit(self.probe, ip, len(ips) > 20, creds.get(ip)): ip for ip in ips}
                for f in as_completed(futs):
                    results[futs[f]] = f.result()
                    done_n += 1
                    if done_n % 5 == 0 or done_n == len(ips):
                        self.set_status(f"Checking {label} \u2026 {done_n} of {len(ips)}")
                        frac = done_n / len(ips)
                        self.root.after(0, lambda f=frac: self.show_progress(f))
                # unit not answering but its DNS name now points elsewhere: it was re-addressed
                # (SSH, not ping: another device may have taken over the old address)
                lost = [ip for ip, r in results.items()
                        if self.cfg["names"].get(ip) and not r["ssh"]]

                def where(ip):
                    try:
                        return ip, resolve_ip(self.cfg["names"][ip])
                    except Exception:
                        return ip, None
                for ip, new in pool.map(where, lost):
                    if new and new != ip:
                        results[ip]["moved_to"] = new
            return [(ip, results[ip]) for ip in ips]

        def done(results, err):
            self.show_progress(None)
            if err:
                self.set_status("Check failed.", "error")
                self.log("ERROR: " + err)
                self.show_log()
                return
            now = time.strftime("%Y-%m-%d %H:%M")
            warn_days = int(self.cfg.get("cert_warn_days", 30))
            self.log(f"Status of {label}:")
            left_on, certs, unreachable, stream_issues, moved = [], [], [], [], []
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
                if "streams" in res:
                    self.store_streams(ip, res["streams"])
                    for p in self.stream_problems(ip):
                        stream_issues.append(f"{self.label_for(ip)}: {p}")
                if not reachable:
                    unreachable.append(ip)
                if res.get("moved_to"):
                    moved.append(f"{self.label_for(ip)} \u2192 DNS now says {res['moved_to']}")
                    self.log(f"Not answering, and {self.cfg['names'][ip]} now resolves to "
                             f"{res['moved_to']} - right-click > Change IP address", ip)
                if res["http"] and ip not in self.active:
                    left_on.append(self.label_for(ip))
                if level in ("bad", "warn"):
                    certs.append(f"{self.label_for(ip)}: {cert_line.split(': ', 1)[1]}")
            save_config(self.cfg)
            self.show_device_info(self.host())
            if quiet:
                self.background_done(left_on, certs, stream_issues, unreachable)
                self.refresh_sidebar()
                return
            warn = []
            def capped(items):
                more = f"\n...and {len(items) - 20} more (see the Log tab)" if len(items) > 20 else ""
                return "\n".join(items[:20]) + more
            if left_on:
                warn.append(f"HTTP is ON (not turned on by this app) on {len(left_on)}:\n"
                            + capped(left_on))
            if certs:
                warn.append(f"Certificates expired or expiring soon ({len(certs)}):\n"
                            + capped(certs))
            if stream_issues:
                warn.append(f"Streams not delivering ({len(stream_issues)}):\n"
                            + capped(stream_issues))
            if moved:
                warn.append(f"Not answering - probably a new IP address ({len(moved)}). "
                            "Right-click > Change IP address:\n" + capped(moved))
            if warn:
                self.set_status(f"{len(left_on)} left on, {len(certs)} certificate problem(s), "
                                f"{len(stream_issues)} stream problem(s).", "error")
                messagebox.showwarning(APP_NAME, "\n\n".join(warn))
            else:
                extra = f" ({len(unreachable)} not reachable)" if unreachable else ""
                self.set_status(f"All clear: nothing left on, certificates and streams OK{extra}.",
                                "idle")
                self.toast.show("All clear", f"Checked {len(results)} devices: nothing left on, "
                                             f"certificates and streams OK{extra}.")
            self.refresh_sidebar()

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
        self.cancel_queued()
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


def selftest(report_path):
    """Start the real window, check the bundled pieces, write a JSON report, exit.

    Used by the build to prove the packaged app starts on a real Windows / Mac
    machine:  MakitoHelper --selftest report.json
    """
    import json as _json
    import traceback
    report = {"version": __version__, "platform": sys.platform, "ok": False}
    try:
        ctk.set_appearance_mode("dark")
        root = ctk.CTk()
        use_bundled_fonts(root)
        report["font"] = FONT
        app = App(root)

        def finish():
            try:
                report["icons"] = all(uw.icon(n, c) is not None for n, c in
                                      [("power", "white"), ("globe", "white"),
                                       ("triangle-alert", "red"), ("search", "muted"),
                                       ("wrench", "white"), ("chart-line", "white"),
                                       ("archive", "white"), ("star", "amber")])
                for opener in (app.open_firmware_report, app.open_find_feed,
                               app.open_cert_helper, app.open_monitor_settings):
                    opener()
                root.update()
                report["tool_windows"] = sum(1 for w in app._tool_wins.values()
                                             if w.winfo_exists())
                for w in app._tool_wins.values():
                    w.destroy()
                report["policy"] = app.policy
                report["app_icon"] = os.path.exists(resource_path(os.path.join("assets", "app_icon.png")))
                report["logo"] = hasattr(app, "logo_img")
                kr = win_extras._kr().get_keyring()
                report["keyring"] = type(kr).__module__ + "." + type(kr).__name__
                report["password_store_ok"] = "fail" not in report["keyring"].lower()
                report["data_dir"] = data_dir()
                report["window"] = f"{root.winfo_width()}x{root.winfo_height()}"
                report["ok"] = all(report[k] for k in ("icons", "app_icon", "logo",
                                                        "password_store_ok")) and \
                    report["tool_windows"] == 4
            except Exception:
                report["error"] = traceback.format_exc()
            root.destroy()
        root.after(2500, finish)
        root.mainloop()
    except Exception:
        report["error"] = traceback.format_exc()
    with open(report_path, "w", encoding="utf-8") as f:
        _json.dump(report, f, indent=2)
    sys.exit(0 if report["ok"] else 1)


def use_bundled_fonts(root):
    """Switch the UI to the bundled Inter (Streaming Idiot plugin type) when it loaded."""
    global FONT, FONT_SEMI, FONT_XB, FONT_BRAND
    fams = set(tkfont.families(root))
    for name in ("Bai Jamjuree SemiBold", "Bai Jamjuree"):
        if name in fams:
            FONT_BRAND = name
            break
    if "Inter" in fams:
        FONT = "Inter"
        FONT_SEMI = "Inter SemiBold" if "Inter SemiBold" in fams else "Inter"
        FONT_XB = "Inter ExtraBold" if "Inter ExtraBold" in fams else "Inter"
        uw.FONT = FONT


def main():
    uw.load_fonts()   # before Tk starts, so Windows lists the private fonts
    if "--selftest" in sys.argv:
        splash.close_boot_splash()
        i = sys.argv.index("--selftest")
        selftest(sys.argv[i + 1] if len(sys.argv) > i + 1 else "selftest.json")
    try:
        from ctypes import windll  # crisp text on high-DPI Windows screens
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    ctk.set_appearance_mode("dark")
    root = ctk.CTk()
    root.withdraw()                 # stays hidden behind the splash until it's built
    root._hold_titlebar = True      # see ui_widgets.dark_titlebar
    use_bundled_fonts(root)
    theme = load_config().get("theme")
    theme = theme if theme in THEMES else DEFAULT_THEME
    THEME.update(THEMES[theme])
    try:
        sp = splash.Splash(root, APP_NAME, __version__, haivision=(theme == "haivision"))
    except Exception:
        sp = None
        splash.close_boot_splash()
    try:
        App(root, progress=sp.step if sp else None)
    finally:
        if sp:
            sp.close()
        splash.close_boot_splash()
    root._hold_titlebar = False
    root.deiconify()
    root.lift()
    root.focus_force()
    root.mainloop()


if __name__ == "__main__":
    main()
