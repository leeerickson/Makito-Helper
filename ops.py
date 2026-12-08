"""Operations for Makito Helper: read-only mode / IT policy, reasons on risky actions,
start / stop streams on many devices, reboot, and configuration backups with compare.

OpsMixin is mixed into makito_helper.App; `H` is the makito_helper module (bind()).
"""
import difflib
import json
import os
import re
import subprocess
import sys
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor

import customtkinter as ctk

import ui_widgets as uw
import win_extras
from makito_ssh import ERROR_PATTERNS, config_only

H = None


def bind(module):
    global H
    H = module


def policy_paths():
    """policy.json next to the exe, and (Windows) in ProgramData - IT can lock settings there."""
    paths = [os.path.join(H.app_dir(), "policy.json")]
    if sys.platform.startswith("win") and os.environ.get("ProgramData"):
        paths.append(os.path.join(os.environ["ProgramData"], "MakitoHelper", "policy.json"))
    return paths


def load_policy():
    """Settings IT can force: read_only, require_reason, allow_http, shared_list,
    reboot_command. Missing / unreadable files are ignored."""
    out = {}
    for p in policy_paths():
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                out.update({k: v for k, v in data.items() if not k.startswith("_")})
        except (OSError, ValueError):
            pass
    return out


def backup_dir(ip):
    return os.path.join(H.data_dir(), "backups", re.sub(r"[^A-Za-z0-9._-]", "_", ip))


def list_backups(ip):
    try:
        return sorted((f for f in os.listdir(backup_dir(ip)) if f.endswith(".txt")), reverse=True)
    except OSError:
        return []


def backup_body(text):
    """The part of a backup file that is compared (without the "# ..." header)."""
    lines = text.splitlines()
    while lines and (lines[0].startswith("# ") or not lines[0].strip()):
        lines.pop(0)
    return "\n".join(lines).strip() + "\n"


def read_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


class OpsMixin:
    # ---- read-only mode, policy, reasons -----------------------------------------
    def read_only(self):
        if "read_only" in self.policy:
            return bool(self.policy["read_only"])
        return bool(self.cfg.get("read_only", False))

    def toggle_read_only(self):
        if "read_only" in self.policy:
            return
        self.cfg["read_only"] = bool(self._ro_var.get())
        H.save_config(self.cfg)
        self.log(f"Read-only mode {'ON' if self.cfg['read_only'] else 'off'} "
                 f"({win_extras.who()})")
        self.update_read_only_chip()

    def guard(self, what):
        """False (after explaining why) if read-only mode / policy blocks this action.
        what: "http" or a phrase like "stopping streams"."""
        if what == "http":
            if self.policy.get("allow_http", True) is False:
                H.messagebox.showinfo(H.APP_NAME, "Turning HTTP on is disabled by your IT "
                                                  "policy (policy.json).")
                return False
            return True
        if self.read_only():
            how = ("It is set by your IT policy file." if "read_only" in self.policy else
                   "Turn it off in Tools → Read-only mode.")
            H.messagebox.showinfo(H.APP_NAME, f"Read-only mode is on\n\n{what[0].upper()}"
                                              f"{what[1:]} is turned off. {how}")
            return False
        return True

    def confirm_with_reason(self, msg, yes, danger=True):
        """Confirm a risky action; optionally ask why (written to the log). -> (ok, reason)"""
        required = bool(self.policy.get("require_reason"))
        if not (required or self.cfg.get("ask_reason", True)):
            return H.messagebox.askyesno(H.APP_NAME, msg, yes=yes, no="Cancel",
                                         danger=danger), ""
        d = uw.ThemedDialog(None, H.APP_NAME, msg, kind="danger" if danger else "question",
                            entry=True, entry_show="", entry_required=required,
                            entry_label="Reason (written to the log)" if required else
                            "Reason (optional, written to the log)",
                            buttons=(("Cancel", False, "secondary"),
                                     (yes, True, "danger" if danger else "primary")),
                            cancel_value=False)
        ok = d.show()
        return bool(ok), (getattr(d, "text", None) or "").strip()

    def creds_for_many(self, ips, why):
        """{ip: (user, pw)} from saved passwords; asks once for the rest. Skipped ones are
        left out."""
        creds, missing = {}, []
        for ip in ips:
            c = self.stream_creds(ip)
            if c:
                creds[ip] = c
            else:
                missing.append(ip)
        if missing:
            user = self.cfg.get("username", "admin")
            names = ", ".join(self.device_name(i) for i in missing[:4]) + (
                f" and {len(missing) - 4} more" if len(missing) > 4 else "")
            pw = H.messagebox.askpassword(
                H.APP_NAME, f"Password for {why}\n\nNo saved password for {names}. Enter the "
                            f"password to use for {'it' if len(missing) == 1 else 'them'} "
                            f"(user {user}), or Skip to leave {'it' if len(missing) == 1 else 'them'} out.")
            if pw:
                for ip in missing:
                    creds[ip] = (self.cfg["users"].get(ip) or user, pw)
        return creds

    def session_for(self, ip, creds):
        """(session, own): the device's open HTTP session if any, else a new login."""
        d = self.active.get(ip)
        if d and d.get("ssh") and d["ssh"].alive():
            return d["ssh"], False
        return H.MakitoSession(ip, creds[0], creds[1], port=int(self.cfg["ssh_port"]),
                               log=lambda m: None, host_keys=self.host_keys), True

    # ---- context menu additions -----------------------------------------------------
    def add_ops_menu(self, m, ips):
        item = self.ctx_item
        n = len(ips)
        sub = getattr(self, "ctx_streams", None)
        try:
            ok = sub is not None and sub.winfo_exists()
        except tk.TclError:
            ok = False
        if not ok:
            sub = self.ctx_streams = tk.Menu(m, **self.ctx_opts)
        sub.delete(0, "end")
        sfx = "" if n == 1 else f" on {n} devices"
        item(sub, "Start stopped streams" + sfx, "play", lambda: self.group_streams(ips, "start"),
             color="green")
        item(sub, "Stop running streams" + sfx + "…", "square",
             lambda: self.group_streams(ips, "stop"), color="red")
        sub.add_separator()
        item(sub, "Stream history…", "chart-line", lambda: self.open_history(ips[0]))
        sub.entryconfigure(sub.index("end"), state="normal" if n == 1 else "disabled")
        m.add_cascade(label="  Streams", image=uw.tk_icon("play", "white", 16), compound="left",
                      menu=sub)
        item(m, "Back up configuration" + ("" if n == 1 else f" ({n})"), "archive",
             lambda: self.backup_devices(ips))
        item(m, "Reboot…" if n == 1 else f"Reboot {n} devices…", "rotate-ccw",
             lambda: self.reboot_devices(ips), color="amber")

    # ---- start / stop streams on many devices ------------------------------------------
    def group_streams(self, ips, action):
        word = "stopping streams" if action == "stop" else "starting streams"
        past = "stopped" if action == "stop" else "started"
        if not ips or not self.guard(word):
            return
        plan, unknown, live, mbps = {}, [], 0, 0.0
        for ip in ips:
            data = self.cfg["streams"].get(ip)
            if not data:
                unknown.append(ip)
                continue
            todo = [st for st in data.get("list", [])
                    if (st["health"] != "stopped") == (action == "stop")]
            if todo:
                plan[ip] = [st["id"] for st in todo]
                for st in todo:
                    if st["health"] == "live":
                        live += 1
                        mbps += (st.get("bitrate_kbps") or 0) / 1000
        n = sum(len(v) for v in plan.values())
        if not n and not unknown:
            H.messagebox.showinfo(H.APP_NAME, f"Nothing to {action}: no "
                                  f"{'running' if action == 'stop' else 'stopped'} streams on "
                                  f"{'this device' if len(ips) == 1 else 'these devices'} "
                                  "(from the last read).")
            return
        where = self.label_for(ips[0]) if len(ips) == 1 else f"{len(ips)} devices"
        msg = f"{action.title()} {n} stream{'s' if n != 1 else ''} on {where}?\n\n"
        if action == "stop":
            msg += (f"{live} of them live" + (f", carrying {mbps:.1f} Mb/s" if mbps else "") +
                    ". Whoever receives them loses the feed until they are started again.")
        else:
            msg += "Each one is started with `stream <id> start`."
        if unknown:
            msg += (f"\n\n{len(unknown)} device(s) haven't been read yet: they are read first "
                    f"and every {'running' if action == 'stop' else 'stopped'} stream on them is "
                    f"{past} too.")
        ok, reason = self.confirm_with_reason(msg, f"{action.title()} streams",
                                              danger=action == "stop")
        if not ok:
            return
        creds = self.creds_for_many(list(plan) + unknown, word)
        targets = [ip for ip in list(plan) + unknown if ip in creds]
        if not targets:
            return
        why = f' - reason: "{reason}"' if reason else ""
        for ip in targets:
            self.log(f"{action.upper()} streams {', '.join(plan.get(ip, ['(all)']))} requested "
                     f"by {win_extras.who()}{why}", ip)
        self.set_status(f"{'Stopping' if action == 'stop' else 'Starting'} streams on "
                        f"{len(targets)} device(s) …")

        def one(ip):
            sess, own = self.session_for(ip, creds[ip])
            try:
                ids = plan.get(ip)
                if ids is None:
                    first = self.read_streams(ip, None, session=sess)
                    ids = [st["id"] for st in first[0]
                           if (st["health"] != "stopped") == (action == "stop")]
                done_ids, failed = [], []
                for sid in ids:
                    try:
                        sess.run([f"stream {sid} {action}"], check_errors=True, show=False)
                        done_ids.append(sid)
                    except Exception as exc:
                        failed.append((sid, str(exc).splitlines()[0]))
                return done_ids, failed, self.read_streams(ip, None, session=sess)
            finally:
                if own:
                    sess.close(quiet=True)

        def work():
            out = {}
            with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
                futs = {ip: pool.submit(one, ip) for ip in targets}
                for ip, f in futs.items():
                    try:
                        out[ip] = f.result()
                    except Exception as exc:
                        out[ip] = exc
            return out

        def done(res, err):
            if err:
                self.fail(err)
                return
            ok_n, problems = 0, []
            for ip, r in res.items():
                if isinstance(r, Exception):
                    problems.append(f"{self.label_for(ip)}: {str(r).splitlines()[0]}")
                    self.log(f"{action} streams failed: {r}", ip)
                    continue
                done_ids, failed, result = r
                self.store_streams(ip, result)
                ok_n += len(done_ids)
                states = {st["id"]: st.get("state", "?").title() for st in result[0]}
                if done_ids:
                    self.log(f"Streams {', '.join(done_ids)} {past.upper()} by "
                             f"{win_extras.who()} - now " + ", ".join(
                                 f"{i}: {states.get(i, '?')}" for i in done_ids), ip)
                for sid, e in failed:
                    problems.append(f"{self.label_for(ip)}: stream {sid}: {e}")
                    self.log(f"stream {sid} {action} failed: {e}", ip)
                self.update_row(ip)
            H.save_config(self.cfg)
            if self.sel_ip() in res:
                self.render_streams(self.sel_ip())
            self.refresh_sidebar()
            summary = f"{ok_n} stream(s) {past} on {len(res)} device(s)"
            self.set_status(summary + (f", {len(problems)} problem(s)." if problems else "."),
                            "error" if problems else "idle")
            if problems:
                H.messagebox.showwarning(H.APP_NAME, summary + f"\n\nProblems ({len(problems)}):\n"
                                         + "\n".join(problems[:15]))
            else:
                self.toast.show(summary.capitalize())

        self.in_thread(work, done)

    # ---- reboot ----------------------------------------------------------------------------
    def reboot_devices(self, ips):
        if not ips or not self.guard("rebooting"):
            return
        busy = [ip for ip in ips if ip in getattr(self, "rebooting", {})]
        ips = [ip for ip in ips if ip not in busy]
        if not ips:
            return
        live = sum(1 for ip in ips for st in self.device_streams(ip) if st["health"] == "live")
        on = [ip for ip in ips if ip in self.active]
        where = self.label_for(ips[0]) if len(ips) == 1 else f"{len(ips)} devices"
        msg = (f"Reboot {where}?\n\nEvery stream on {'it' if len(ips) == 1 else 'them'} stops "
               f"for a few minutes while the unit restarts"
               + (f" - {live} stream(s) are live now" if live else "") + ".")
        if on:
            msg += f"\n\nHTTP is on for {len(on)} of them: the web page closes and HTTP stays off."
        ok, reason = self.confirm_with_reason(msg, "Reboot", danger=True)
        if not ok:
            return
        creds = self.creds_for_many(ips, "the reboot")
        ips = [ip for ip in ips if ip in creds]
        if not ips:
            return
        cmd = (self.policy.get("reboot_command") or self.cfg.get("reboot_command") or
               "reboot").strip()
        port = int(self.cfg["ssh_port"])
        wait_s = int(self.cfg.get("reboot_wait_s", 420))
        self.rebooting = getattr(self, "rebooting", {})
        why = f' - reason: "{reason}"' if reason else ""
        for ip in ips:
            self.rebooting[ip] = "restarting"
            self.log(f"REBOOT ({cmd}) requested by {win_extras.who()}{why}", ip)
            self.update_row(ip)
        self.set_status(f"Rebooting {where} …")

        def one(ip):
            t0 = time.time()
            sess, own = self.session_for(ip, creds[ip])
            out = ""
            try:
                out = sess.run([cmd], check_errors=False, show=False)
            except Exception:
                pass   # the unit drops the connection as it goes down
            finally:
                try:
                    sess.close(quiet=True)
                except Exception:
                    pass
            if not H.wait_for_port_closed(ip, port, timeout=120):
                if ERROR_PATTERNS.search(out or ""):
                    raise H.MakitoError(f'The device rejected "{cmd}": '
                                        f"{out.strip().splitlines()[0][:120]}")
                raise H.MakitoError("It did not go down within 2 minutes (still answering SSH).")
            self.rebooting[ip] = "waiting to come back"
            self.root.after(0, lambda: self.update_row(ip))
            self.set_status(f"{self.device_name(ip)} is restarting …")
            if not H.wait_for_port(ip, port, timeout=wait_s):
                raise H.MakitoError(f"Went down but has not answered SSH again after "
                                    f"{wait_s // 60} minutes.")
            back = time.time() - t0
            result = None
            for _ in range(6):           # SSH answers before the services are ready
                time.sleep(10)
                try:
                    result = self.read_streams(ip, creds[ip])
                    break
                except Exception:
                    continue
            return back, result

        def work():
            out = {}
            with ThreadPoolExecutor(max_workers=min(8, len(ips))) as pool:
                futs = {ip: pool.submit(one, ip) for ip in ips}
                for ip, f in futs.items():
                    try:
                        out[ip] = f.result()
                    except Exception as exc:
                        out[ip] = exc
            return out

        def done(res, err):
            for ip in ips:
                self.rebooting.pop(ip, None)
                if ip in self.active:
                    self.remove_row(ip)
                    self.log("HTTP session ended by the reboot (HTTP is off).", ip)
            if err:
                self.fail(err)
                return
            bad = []
            for ip, r in res.items():
                if isinstance(r, Exception):
                    bad.append(f"{self.label_for(ip)}: {r}")
                    self.log(f"REBOOT problem: {r}", ip)
                    continue
                back, result = r
                if result:
                    self.store_streams(ip, result)
                live = sum(1 for st in self.device_streams(ip) if st["health"] == "live")
                self.log(f"REBOOTED - back after {int(back) // 60}:{int(back) % 60:02d}"
                         + (f", {live} stream(s) live" if result else ""), ip)
            H.save_config(self.cfg)
            self.refresh_sidebar(now=True)
            if self.sel_ip() in res:
                self.show_device_info(self.sel_ip())
            n_ok = len(res) - len(bad)
            self.set_status(f"Reboot: {n_ok} back, {len(bad)} problem(s).",
                            "error" if bad else "idle")
            if bad:
                H.messagebox.showwarning(H.APP_NAME, f"Reboot: {n_ok} of {len(res)} came back."
                                         f"\n\n" + "\n".join(bad[:15]))
            else:
                self.toast.show(f"{n_ok} device{'s' if n_ok != 1 else ''} rebooted",
                                "Back online. Streams re-read.")
            win_extras.notify(H.APP_NAME, f"Reboot finished: {n_ok} back"
                              + (f", {len(bad)} problem(s)" if bad else ""))

        self.in_thread(work, done)

    # ---- configuration backups -------------------------------------------------------
    def take_backup(self, ip, creds):
        """Run the read-only `... get all` commands and save their settings (worker thread).
        Returns (path, changed): changed False when identical to the newest backup."""
        sess, own = self.session_for(ip, creds)
        parts = []
        try:
            for cmd in self.cfg.get("backup_commands") or []:
                try:
                    out = sess.run([cmd], check_errors=False, show=False)
                except Exception as exc:
                    out = f"(failed: {exc})"
                low = out.lower()
                if not out.strip() or "not found" in low or "unknown command" in low:
                    continue
                parts.append(f"=== {cmd} ===\n" + (out.strip() + "\n" if cmd.startswith("hai")
                                                   else config_only(out)))
        finally:
            if own:
                sess.close(quiet=True)
        if not parts:
            raise H.MakitoError("None of the backup commands returned anything.")
        body = "\n".join(parts)
        old = list_backups(ip)
        if old and backup_body(read_file(os.path.join(backup_dir(ip), old[0]))) == \
                backup_body(body):
            return os.path.join(backup_dir(ip), old[0]), False
        os.makedirs(backup_dir(ip), exist_ok=True)
        path = os.path.join(backup_dir(ip), time.strftime("%Y-%m-%d_%H%M%S") + ".txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"# Makito Helper configuration backup\n# Device: {self.label_for(ip)}\n"
                    f"# Taken: {time.strftime('%Y-%m-%d %H:%M:%S')} by {win_extras.who()}\n"
                    f"# Commands: {', '.join(self.cfg.get('backup_commands') or [])}\n\n{body}")
        return path, True

    def backup_devices(self, ips, then=None):
        creds = self.creds_for_many(ips, "the configuration backup")
        ips = [ip for ip in ips if ip in creds]
        if not ips:
            return
        self.set_status(f"Backing up {len(ips)} device(s) …")

        def work():
            out = {}
            with ThreadPoolExecutor(max_workers=min(8, len(ips))) as pool:
                futs = {ip: pool.submit(self.take_backup, ip, creds[ip]) for ip in ips}
                for ip, f in futs.items():
                    try:
                        out[ip] = f.result()
                    except Exception as exc:
                        out[ip] = exc
            return out

        def done(res, err):
            if err:
                self.fail(err)
                return
            new = same = 0
            bad = []
            for ip, r in res.items():
                if isinstance(r, Exception):
                    bad.append(f"{self.label_for(ip)}: {str(r).splitlines()[0]}")
                    self.log(f"Backup failed: {r}", ip)
                elif r[1]:
                    new += 1
                    self.log(f"Configuration backed up: {os.path.basename(r[0])}", ip)
                else:
                    same += 1
                    self.log("Configuration unchanged since the last backup "
                             f"({os.path.basename(r[0])}).", ip)
            msg = f"{new} new backup(s), {same} unchanged"
            self.set_status(f"Backup: {msg}" + (f", {len(bad)} failed." if bad else "."),
                            "error" if bad else "idle")
            if bad:
                H.messagebox.showwarning(H.APP_NAME, f"Backup: {msg}.\n\nFailed:\n" +
                                         "\n".join(bad[:15]))
            else:
                self.toast.show("Configuration backed up", msg)
            if then:
                then()

        self.in_thread(work, done)

    def open_backups(self, ip=None):
        devs = [i for i in self.known_devices() if list_backups(i)]
        if ip is None:
            ip = devs[0] if devs else None
        if ip is None:
            H.messagebox.showinfo(H.APP_NAME, "No configuration backups yet.\n\nRight-click a "
                                              "device → Back up configuration.")
            return
        w = self.tool_window("Configuration backups", (1000, 640), "backups")
        if not w:
            return
        T = H.THEME
        sub = self.tool_header(w, "Configuration backups")
        top = ctk.CTkFrame(w, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(0, 6))
        opt = dict(height=28, corner_radius=3, font=(H.FONT, 12), fg_color=T["input"],
                   button_color=T["border"], button_hover_color=T["accent"], text_color=T["text"],
                   dropdown_fg_color=T["lavender"], dropdown_hover_color=T["current"],
                   dropdown_text_color=T["text"])
        label = lambda i: f"{self.device_name(i)}  ({i})"
        dev_ips = list(dict.fromkeys([ip] + devs))
        dev_var = tk.StringVar(value=label(ip))
        cur = {"ip": ip}
        ctk.CTkLabel(top, text="Device", text_color=T["muted"], font=(H.FONT, 12)).pack(
            side="left", padx=(0, 6))
        ctk.CTkOptionMenu(top, values=[label(i) for i in dev_ips], variable=dev_var, width=320,
                          command=lambda v: switch(dev_ips[[label(i) for i in dev_ips].index(v)]),
                          **opt).pack(side="left")
        other_var = tk.StringVar(value="Compare with another device…")
        others = ctk.CTkOptionMenu(top, values=["-"], variable=other_var, width=260,
                                   command=lambda v: compare_other(v), **opt)
        others.pack(side="right")
        bar = self.tool_buttons(w)
        body = ctk.CTkFrame(w, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = self.display_panel(body)
        left.grid(row=0, column=0, sticky="nsw", padx=(0, 10))
        tree, tbar = self.make_tree(left, ("info",), ("Backup", ""), (170, 70), select="extended")
        tree.pack(side="left", fill="both", expand=True)
        tbar.pack(side="right", fill="y")
        txt = ctk.CTkTextbox(body, font=(H.MONO, 11), fg_color=T["display"], text_color=T["body"],
                             border_width=2, border_color=T["bezel"], wrap="none")
        txt.grid(row=0, column=1, sticky="nsew")
        tb = txt._textbox
        tb.tag_configure("add", foreground=T["ok"])
        tb.tag_configure("del", foreground=T["error"])
        tb.tag_configure("hunk", foreground=T["accent"])
        tb.tag_configure("dim", foreground=T["faint"])

        def show_text(text, diff=False):
            txt.configure(state="normal")
            txt.delete("1.0", "end")
            for line in text.splitlines():
                tag = ()
                if diff:
                    tag = ("hunk",) if line.startswith("@@") else ("dim",) if line.startswith(
                        ("---", "+++")) else ("add",) if line.startswith("+") else (
                        ("del",) if line.startswith("-") else ())
                elif line.startswith(("# ", "=== ")):
                    tag = ("hunk",) if line.startswith("===") else ("dim",)
                tb.insert("end", line + "\n", tag)
            txt.configure(state="disabled")

        def fill():
            tree.delete(*tree.get_children())
            files = list_backups(cur["ip"])
            for i, f in enumerate(files):
                size = os.path.getsize(os.path.join(backup_dir(cur["ip"]), f))
                stamp = f[:-4].replace("_", " ")
                stamp = stamp[:13] + ":" + stamp[13:15] + ":" + stamp[15:] if len(stamp) == 17 \
                    else stamp
                tree.insert("", "end", iid=f, text="  " + stamp,
                            values=("newest" if i == 0 else f"{size // 1024 or 1} KB",))
            sub.configure(text=f"{self.label_for(cur['ip'])}  ·  {len(files)} backup(s)  "
                               "·  settings only (counters are left out, so backups "
                               "compare cleanly)  ·  a backup is only saved when something "
                               "changed")
            vals = [label(i) for i in self.known_devices() if i != cur["ip"] and list_backups(i)]
            others.configure(values=vals or ["(no other device has backups)"])
            other_var.set("Compare with another device…")
            if files:
                tree.selection_set(files[0])
                tree.focus(files[0])
                view()
            else:
                show_text("No backups of this device yet - click Back up now.")

        def switch(ip2):
            cur["ip"] = ip2
            fill()

        def path(f, ip2=None):
            return os.path.join(backup_dir(ip2 or cur["ip"]), f)

        def view(_e=None):
            sel = tree.selection()
            if len(sel) == 1:
                show_text(read_file(path(sel[0])))

        def diff(a_path, b_path, a_name, b_name):
            a = backup_body(read_file(a_path)).splitlines()
            b = backup_body(read_file(b_path)).splitlines()
            d = list(difflib.unified_diff(a, b, a_name, b_name, n=2, lineterm=""))
            if not d:
                show_text(f"No differences between\n  {a_name}\n  {b_name}")
                return
            plus = sum(1 for l in d if l.startswith("+") and not l.startswith("+++"))
            minus = sum(1 for l in d if l.startswith("-") and not l.startswith("---"))
            show_text(f"{minus} line(s) removed, {plus} added\n\n" + "\n".join(d), diff=True)

        def compare():
            sel = sorted(tree.selection())
            files = list_backups(cur["ip"])
            if len(sel) == 1:
                i = files.index(sel[0])
                if i + 1 >= len(files):
                    show_text("This is the oldest backup - nothing earlier to compare with.")
                    return
                sel = [files[i + 1], sel[0]]
            if len(sel) != 2:
                show_text("Select one backup (compares with the one before it) or two.")
                return
            diff(path(sel[0]), path(sel[1]), sel[0], sel[1])

        def compare_other(v):
            match = [i for i in self.known_devices() if label(i) == v]
            if not match:
                return
            o = match[0]
            mine = tree.selection()[0] if tree.selection() else (list_backups(cur["ip"]) or [None])[0]
            theirs = list_backups(o)
            if not mine or not theirs:
                return
            diff(path(theirs[0], o), path(mine), f"{self.device_name(o)} {theirs[0]}",
                 f"{self.device_name(cur['ip'])} {mine}")

        def open_folder():
            p = backup_dir(cur["ip"])
            os.makedirs(p, exist_ok=True)
            try:
                if sys.platform.startswith("win"):
                    os.startfile(p)
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", p])
                else:
                    subprocess.Popen(["xdg-open", p])
            except Exception as exc:
                H.messagebox.showinfo(H.APP_NAME, f"Backups are in:\n{p}\n\n({exc})")

        tree.bind("<<TreeviewSelect>>", view)
        self.tool_button(bar, "Back up now", "archive",
                         lambda: self.backup_devices([cur["ip"]], then=lambda: w.winfo_exists()
                                                     and fill()), primary=True)
        self.tool_button(bar, "Compare", "git-compare", compare)
        self.tool_button(bar, "Open folder", "folder-open", open_folder)
        fill()
