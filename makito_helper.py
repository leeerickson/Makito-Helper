"""Makito Helper - turn the HTTP web UI of a Haivision Makito on and off over SSH."""
import json
import os
import sys
import threading
import tkinter as tk
import webbrowser
from tkinter import messagebox, scrolledtext, ttk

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


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.http_on_ip = None  # IP where we turned HTTP on this session
        self.busy = False

        root.title(APP_NAME)
        root.minsize(480, 380)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        frm = ttk.Frame(root, padding=12)
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(frm, text="Makito IP address:").grid(row=0, column=0, sticky="w")
        self.ip = tk.StringVar(value=self.cfg.get("last_ip", ""))
        ip_entry = ttk.Entry(frm, textvariable=self.ip)
        ip_entry.grid(row=0, column=1, sticky="ew", pady=3)

        ttk.Label(frm, text="Username:").grid(row=1, column=0, sticky="w")
        self.user = tk.StringVar(value=self.cfg.get("username", "admin"))
        ttk.Entry(frm, textvariable=self.user).grid(row=1, column=1, sticky="ew", pady=3)

        ttk.Label(frm, text="Password:").grid(row=2, column=0, sticky="w")
        self.pw = tk.StringVar()
        self.pw_entry = ttk.Entry(frm, textvariable=self.pw, show="*")
        self.pw_entry.grid(row=2, column=1, sticky="ew", pady=3)
        self.show_pw = tk.BooleanVar()
        ttk.Checkbutton(frm, text="Show", variable=self.show_pw,
                        command=lambda: self.pw_entry.config(
                            show="" if self.show_pw.get() else "*")
                        ).grid(row=2, column=2, padx=(6, 0))

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(10, 6))
        btns.columnconfigure(0, weight=1)
        btns.columnconfigure(1, weight=1)
        self.open_btn = ttk.Button(btns, text="Enable HTTP && Open Web UI",
                                   command=self.on_open)
        self.open_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.exit_btn = ttk.Button(btns, text="Exit", command=self.on_exit)
        self.exit_btn.grid(row=0, column=1, sticky="ew", padx=(4, 0))

        self.status = tk.StringVar(value="Enter the IP address and password.")
        ttk.Label(frm, textvariable=self.status).grid(
            row=4, column=0, columnspan=3, sticky="w")

        self.log_box = scrolledtext.ScrolledText(frm, height=12, state="disabled",
                                                 font=("Consolas", 9))
        self.log_box.grid(row=5, column=0, columnspan=3, sticky="nsew", pady=(6, 0))
        frm.rowconfigure(5, weight=1)

        root.bind("<Return>", lambda e: self.on_open())
        (self.pw_entry if self.ip.get() else ip_entry).focus_set()

    # ---- helpers -------------------------------------------------------
    def log(self, msg):
        def append():
            self.log_box.config(state="normal")
            self.log_box.insert("end", msg + "\n")
            self.log_box.see("end")
            self.log_box.config(state="disabled")
        self.root.after(0, append)

    def set_status(self, msg):
        self.root.after(0, lambda: self.status.set(msg))

    def set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.open_btn.config(state=state)
        self.exit_btn.config(state=state)
        self.root.config(cursor="watch" if busy else "")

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
                self.set_status("Failed.")
                self.log("ERROR: " + err)
                messagebox.showerror(APP_NAME, err)
                return
            self.log(f"Opening {url}")
            webbrowser.open(url)
            self.set_status("HTTP is ON. Click Exit when you are done.")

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
                self.set_status("Could not turn HTTP off.")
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
    root = tk.Tk()
    try:
        from ctypes import windll  # crisp text on high-DPI Windows screens
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
