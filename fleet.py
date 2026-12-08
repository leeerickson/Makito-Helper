"""Fleet tools for Makito Helper: the Tools menu, firmware report, fleet report (CSV / HTML),
shared device list, "find a feed" and the certificate overview.

FleetMixin is mixed into makito_helper.App; `H` is the makito_helper module (set by bind()),
so these methods use the same THEME, fonts, dialogs and settings as the rest of the app.
"""
import csv
import html
import json
import os
import time
import tkinter as tk
import webbrowser

import customtkinter as ctk

import ui_widgets as uw
import win_extras

H = None   # the makito_helper module


def bind(module):
    global H
    H = module


def info_value(lines, *words, skip=()):
    """Value of the first `Key: value` line whose key contains one of the words."""
    for l in lines:
        k, _, v = l.partition(":")
        k = k.lower()
        if v.strip() and any(w in k for w in words) and not any(s in k for s in skip):
            return v.strip()
    return ""


class FleetMixin:
    # ---- shared helpers ------------------------------------------------------
    def tool_window(self, title, size=(760, 520), key=None):
        """A themed window for a tool; only one per key (an open one is brought forward)."""
        wins = self.__dict__.setdefault("_tool_wins", {})
        old = wins.get(key)
        try:
            if old is not None and old.winfo_exists():
                old.deiconify()
                old.lift()
                old.focus_force()
                return None
        except tk.TclError:
            pass
        T = H.THEME
        w = ctk.CTkToplevel(self.root)
        w.withdraw()
        w.title(f"{title} - {H.APP_NAME}")
        w.configure(fg_color=T["bg"])
        w.transient(self.root)
        uw.style_window(w)
        w.geometry(f"{size[0]}x{size[1]}")
        w.minsize(min(size[0], 560), min(size[1], 360))
        w.bind("<Escape>", lambda e: w.destroy())
        try:
            self.root.update_idletasks()
            s = getattr(w, "_get_window_scaling", lambda: 1.0)()
            x = self.root.winfo_rootx() + (self.root.winfo_width() - int(size[0] * s)) // 2
            y = self.root.winfo_rooty() + (self.root.winfo_height() - int(size[1] * s)) // 3
            w.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception:
            pass
        w.after(20, lambda: (w.deiconify(), w.lift(), w.focus_force()))
        wins[key] = w
        return w

    def tool_header(self, w, title, sub=""):
        T = H.THEME
        ctk.CTkLabel(w, text=title, font=H.xb(18), text_color=T["text"], anchor="w").pack(
            fill="x", padx=18, pady=(14, 0))
        lbl = ctk.CTkLabel(w, text=sub, font=(H.FONT, 12), text_color=T["muted"], anchor="w",
                           justify="left", wraplength=900)
        lbl.pack(fill="x", padx=18, pady=(0, 8))
        return lbl

    def tool_buttons(self, w):
        bar = ctk.CTkFrame(w, fg_color="transparent")
        bar.pack(side="bottom", fill="x", padx=18, pady=(8, 14))
        ctk.CTkButton(bar, text="Close", width=90, height=30, font=(H.FONT, 12),
                      command=w.destroy, **self.secondary).pack(side="right")
        return bar

    def tool_button(self, bar, text, icon, cmd, primary=False, side="left", width=None):
        style = self.primary if primary else self.secondary
        b = ctk.CTkButton(bar, text=text, height=30, font=(H.FONT, 12),
                          image=uw.icon(icon, "navy" if primary else "white", 14),
                          command=cmd, width=width or 0, **style)
        b.pack(side=side, padx=(0, 8) if side == "left" else (8, 0))
        return b

    def tool_tree(self, w, columns, headings, widths, stretch=("#0",), select="browse"):
        panel = self.display_panel(w)
        panel.pack(fill="both", expand=True, padx=18)
        tree, bar = self.make_tree(panel, columns, headings, widths, select=select,
                                   stretch=stretch)
        tree.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        T = H.THEME
        for tag, col in (("bad", T["error"]), ("warn", T["warn"]), ("ok", T["ok"]),
                         ("idle", T["muted"]), ("head", T["accent"])):
            tree.tag_configure(tag, foreground=col)
        return tree

    def save_path(self, title, name, ext, kinds):
        from tkinter import filedialog
        return filedialog.asksaveasfilename(parent=self.root, title=title, defaultextension=ext,
                                            initialfile=name, filetypes=kinds)

    def model(self, ip):
        lines = self.cfg["device_info"].get(ip, {}).get("lines", [])
        return info_value(lines, "model", "product", "card type", "part number")

    def serial(self, ip):
        return info_value(self.cfg["device_info"].get(ip, {}).get("lines", []), "serial")

    # ---- Tools menu ----------------------------------------------------------
    def build_tools_button(self, header):
        T = H.THEME
        box = ctk.CTkFrame(header, fg_color="transparent")
        box.pack(side="right", padx=(0, 10))
        self.tools_btn = ctk.CTkButton(box, text="Tools", width=92, height=26, font=(H.FONT, 12),
                                       image=uw.icon("wrench", "white", 14),
                                       command=self.show_tools_menu, **self.secondary)
        self.tools_btn.pack(side="right")
        self.ro_chip = ctk.CTkLabel(box, text="  ● READ-ONLY  ", font=(H.FONT, 10, "bold"),
                                    text_color=T["warn"], fg_color=T["card"], corner_radius=10,
                                    height=22)
        self.update_read_only_chip()

    def update_read_only_chip(self):
        if not hasattr(self, "ro_chip"):
            return
        if self.read_only():
            self.ro_chip.pack(side="right", padx=(0, 8))
        else:
            self.ro_chip.pack_forget()

    def show_tools_menu(self):
        m = tk.Menu(self.root, **self.ctx_opts)
        item = self.ctx_item
        ip = self.sel_ip() if self.sel[0] == "device" else None
        item(m, "Find a feed…", "search", self.open_find_feed, "Ctrl+G")
        item(m, "Firmware report…", "server", self.open_firmware_report)
        item(m, "Certificates…", "shield-check", self.open_cert_helper)
        item(m, "Fleet report (HTML / PDF)…", "file-text", lambda: self.on_fleet_report("html"))
        item(m, "Fleet report (CSV)…", "file-text", lambda: self.on_fleet_report("csv"))
        m.add_separator()
        item(m, "Stream history…", "chart-line", lambda: self.open_history(ip))
        m.entryconfigure(m.index("end"), state="normal" if ip else "disabled")
        item(m, "Configuration backups…", "archive", lambda: self.open_backups(ip))
        m.add_separator()
        mins = int(self.cfg.get("auto_check_minutes", 0) or 0)
        item(m, "Background checks…" + (f"  (every {mins} min)" if mins else "  (off)"),
             "clock", self.open_monitor_settings)
        shared = self.shared_path()
        item(m, "Shared device list…" + ("  (on)" if shared else ""), "share-2",
             self.open_shared_settings)
        m.add_separator()
        self._ro_var = tk.BooleanVar(value=self.read_only())
        m.add_checkbutton(label="  Read-only mode (no stream stop / reboot)",
                          variable=self._ro_var, command=self.toggle_read_only,
                          state="disabled" if "read_only" in self.policy else "normal")
        self._reason_var = tk.BooleanVar(value=bool(self.cfg.get("ask_reason", True)))
        m.add_checkbutton(label="  Ask for a reason when stopping / rebooting",
                          variable=self._reason_var, command=self.toggle_ask_reason,
                          state="disabled" if self.policy.get("require_reason") else "normal")
        b = self.tools_btn
        try:
            m.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height() + 2)
        finally:
            m.grab_release()

    def toggle_ask_reason(self):
        self.cfg["ask_reason"] = bool(self._reason_var.get())
        self.save_soon()

    # ---- firmware report -----------------------------------------------------
    def open_firmware_report(self):
        w = self.tool_window("Firmware report", (860, 580), "fw")
        if not w:
            return
        sub = self.tool_header(w, "Firmware report")
        bar = self.tool_buttons(w)
        tree = self.tool_tree(w, ("ip", "type", "model", "read"),
                              ("Firmware / device", "IP", "Type", "Model", "Read"),
                              (230, 110, 76, 180, 128), stretch=("model",))

        def fill():
            tree.delete(*tree.get_children())
            by = {}
            devs = self.known_devices()
            for ip in devs:
                by.setdefault(self.firmware(ip) or "", []).append(ip)
            versions = sorted((v for v in by if v), key=H.natural_key, reverse=True)
            newest = versions[0] if versions else None
            for v in versions + ([""] if "" in by else []):
                ips = sorted(by[v], key=lambda i: H.natural_key(self.device_name(i)))
                label = v or "Not read yet"
                tag = "idle" if not v else ("ok" if v == newest else "warn")
                pid = tree.insert("", "end", iid="v:" + label, open=True,
                                  text=f"  {label}   ({len(ips)} device{'s' if len(ips) != 1 else ''})",
                                  tags=(tag,))
                for ip in ips:
                    info = self.cfg["device_info"].get(ip, {})
                    tree.insert(pid, "end", iid=ip, text="  " + self.device_name(ip),
                                values=(ip, self.device_type(ip), self.model(ip),
                                        info.get("time", "")))
            missing = by.get("", [])
            known = len(devs) - len(missing)
            parts = [f"{v} ×{len(by[v])}" for v in versions]
            sub.configure(text=(f"{len(versions)} firmware version(s) across {known} device(s): "
                                + ", ".join(parts) if versions else "No firmware read yet.")
                          + (f"   ·   {len(missing)} not read yet" if missing else "")
                          + "\nRead on Enable HTTP, Check Status and Check All (needs the "
                            "saved password). Older versions are amber.")
            check_btn.configure(text=f"Read {len(missing)} missing" if missing else "Read missing",
                                state="normal" if missing else "disabled")
            return missing

        def read_missing():
            missing = fill()
            if missing:
                self.check_many(missing, f"{len(missing)} devices without firmware info")
                w.after(2000, wait_and_fill)

        def wait_and_fill():
            if not w.winfo_exists():
                return
            if self.busy:
                w.after(1500, wait_and_fill)
            else:
                fill()

        def save():
            path = self.save_path("Save firmware report", "makito_firmware.csv", ".csv",
                                  [("CSV files", "*.csv")])
            if not path:
                return
            rows = [(self.device_name(ip), ip, self.device_type(ip), self.model(ip),
                     self.firmware(ip), self.serial(ip),
                     self.cfg["device_info"].get(ip, {}).get("time", ""))
                    for ip in self.known_devices()]
            self.write_csv(path, ("name", "ip", "type", "model", "firmware", "serial", "read"),
                           rows)

        check_btn = self.tool_button(bar, "Read missing", "refresh-cw", read_missing)
        self.tool_button(bar, "Save CSV…", "download", save)
        tree.bind("<Double-1>", lambda e: self.open_from_tool(tree.focus()))
        fill()

    def open_from_tool(self, ip, stream_row=None):
        if not ip or ip.startswith(("v:", "g:")) or ip not in self.known_devices():
            return
        self.select_device(ip)
        self.show_tab("Overview")
        self.root.lift()
        if stream_row:
            t = self.ov_streams
            self.root.after(80, lambda: t.exists(stream_row) and (
                t.selection_set(stream_row), t.focus(stream_row), t.see(stream_row)))

    def write_csv(self, path, header, rows):
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(header)
                w.writerows(rows)
        except OSError as exc:
            H.messagebox.showerror(H.APP_NAME, f"Could not write {path}: {exc}")
            return False
        self.log(f"Saved {len(rows)} rows to {path}")
        self.toast.show("Saved", os.path.basename(path))
        return True

    # ---- fleet report ----------------------------------------------------------
    REPORT_COLS = ("name", "ip", "dns", "type", "model", "firmware", "serial", "groups", "http",
                   "streams", "problems", "cert_days", "last_check", "pinned")

    def fleet_rows(self):
        rows = []
        for ip in sorted(self.known_devices(), key=lambda i: H.natural_key(self.device_name(i))):
            d = self.active.get(ip)
            net = self.cfg["net_info"].get(ip, {})
            http = ("ON (this app)" if d and d["state"] == "on" else
                    "ON" if net.get("lines", [""])[0].startswith("HTTP ON") else
                    "off" if net else "")
            rows.append({
                "name": self.device_name(ip), "ip": ip, "dns": self.cfg["names"].get(ip, ""),
                "type": self.device_type(ip), "model": self.model(ip),
                "firmware": self.firmware(ip), "serial": self.serial(ip),
                "groups": "; ".join(g for g, m in sorted(self.cfg["groups"].items()) if ip in m),
                "http": http, "streams": self.stream_health(ip)[0],
                "problems": "; ".join(self.device_problems(ip) + self.stream_problems(ip)),
                "cert_days": "" if self.cert_days(ip) is None else self.cert_days(ip),
                "last_check": net.get("time", ""),
                "pinned": "yes" if ip in self.cfg.get("favorites", []) else "",
            })
        return rows

    def on_fleet_report(self, kind):
        stamp = time.strftime("%Y-%m-%d")
        if kind == "csv":
            path = self.save_path("Save fleet report", f"Makito fleet report {stamp}.csv", ".csv",
                                  [("CSV files", "*.csv")])
            if path:
                rows = self.fleet_rows()
                self.write_csv(path, self.REPORT_COLS,
                               [[r[c] for c in self.REPORT_COLS] for r in rows])
            return
        path = self.save_path("Save fleet report", f"Makito fleet report {stamp}.html", ".html",
                              [("Web page", "*.html")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.fleet_html())
        except OSError as exc:
            H.messagebox.showerror(H.APP_NAME, f"Could not write {path}: {exc}")
            return
        self.log(f"Fleet report saved to {path}")
        try:
            webbrowser.open("file:///" + os.path.abspath(path).replace("\\", "/"))
        except Exception:
            pass
        self.toast.show("Fleet report saved", "Opened in your browser - use Print → "
                                              "Save as PDF for a PDF.", kind="info", seconds=8)

    def fleet_html(self):
        rows = self.fleet_rows()
        e = html.escape
        n_prob = sum(1 for r in rows if r["problems"])
        certs = sum(1 for r in rows if r["cert_days"] != "" and
                    r["cert_days"] <= int(self.cfg.get("cert_warn_days", 30)))
        live = sum(sum(1 for st in self.device_streams(r["ip"]) if st["health"] == "live")
                   for r in rows)
        fw = {}
        for r in rows:
            if r["firmware"]:
                fw[r["firmware"]] = fw.get(r["firmware"], 0) + 1
        cards = [("Devices", len(rows), ""),
                 ("Encoders", sum(1 for r in rows if r["type"] == "Encoder"), ""),
                 ("Decoders", sum(1 for r in rows if r["type"] == "Decoder"), ""),
                 ("Live streams", live, "ok" if live else ""),
                 ("Need a look", n_prob, "bad" if n_prob else "ok"),
                 ("Certificates due", certs, "warn" if certs else "ok")]
        body = []
        for r in rows:
            cls = ' class="bad"' if r["problems"] else ""
            cd = r["cert_days"]
            cert = "" if cd == "" else ("expired" if cd < 0 else f"{cd} d")
            body.append(
                f"<tr{cls}><td><b>{e(r['name'])}</b><br><span>{e(r['dns'])}</span></td>"
                f"<td>{e(r['ip'])}</td><td>{e(r['type'])}</td><td>{e(r['model'])}</td>"
                f"<td>{e(r['firmware'])}</td><td>{e(r['http'])}</td><td>{e(r['streams'])}</td>"
                f"<td>{e(cert)}</td><td>{e(r['problems'])}</td><td>{e(r['last_check'])}</td></tr>")
        fw_line = ", ".join(f"{e(v)} &times;{n}" for v, n in
                            sorted(fw.items(), key=lambda x: H.natural_key(x[0]), reverse=True))
        return f"""<!doctype html><html><head><meta charset="utf-8">
<title>Makito fleet report {time.strftime('%Y-%m-%d')}</title>
<style>
body{{font:13px/1.45 "Segoe UI",system-ui,sans-serif;color:#1d1f24;margin:28px;background:#fff}}
h1{{font-size:22px;margin:0}} .sub{{color:#5b5e66;margin:2px 0 18px}}
.cards{{display:flex;flex-wrap:wrap;gap:10px;margin-bottom:18px}}
.card{{border:1px solid #d8dae0;border-radius:6px;padding:10px 14px;min-width:120px}}
.card b{{display:block;font-size:22px}} .card.bad b{{color:#c62828}} .card.ok b{{color:#2e7d32}}
.card.warn b{{color:#b26a00}}
table{{border-collapse:collapse;width:100%}} th,td{{text-align:left;padding:6px 8px;
border-bottom:1px solid #e3e5ea;vertical-align:top}} th{{background:#f2f3f6;font-size:11px;
text-transform:uppercase;letter-spacing:.04em;color:#4a4d55}} td span{{color:#6b6e76;font-size:11px}}
tr.bad td{{background:#fff4f4}} tr.bad td:nth-child(9){{color:#c62828;font-weight:600}}
@media print{{body{{margin:10mm}} tr{{page-break-inside:avoid}}}}
</style></head><body>
<h1>Makito fleet report</h1>
<div class="sub">{e(time.strftime('%Y-%m-%d %H:%M'))} &middot; by {e(win_extras.who())} &middot;
from the last check of each device (Check All refreshes it){' &middot; firmware: ' + fw_line if fw_line else ''}</div>
<div class="cards">{''.join(f'<div class="card {c}"><b>{v}</b>{e(k)}</div>' for k, v, c in cards)}</div>
<table><thead><tr><th>Device</th><th>IP</th><th>Type</th><th>Model</th><th>Firmware</th>
<th>HTTP</th><th>Streams</th><th>Cert</th><th>Problems</th><th>Checked</th></tr></thead>
<tbody>{''.join(body)}</tbody></table>
<p class="sub">Makito Helper v{e(H.__version__)}</p></body></html>"""

    # ---- shared device list ------------------------------------------------------
    def shared_path(self):
        return (self.policy.get("shared_list") or self.cfg.get("shared_list") or "").strip()

    def read_shared(self, path):
        """Rows (ip, nickname, username, groups, type) from a shared CSV or JSON list."""
        if path.lower().endswith(".json"):
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError) as exc:
                raise H.MakitoError(f"Could not read {path}: {exc}") from exc
            out = []
            for d in data.get("devices", []) if isinstance(data, dict) else data:
                if isinstance(d, dict) and d.get("ip"):
                    g = d.get("groups", "")
                    out.append({"ip": str(d["ip"]).strip(), "nickname": d.get("nickname", ""),
                                "username": d.get("username", ""), "type": d.get("type", ""),
                                "groups": ";".join(g) if isinstance(g, list) else str(g)})
            return out
        return self.read_csv(path)

    def sync_shared_list(self, quiet=False):
        """Merge the shared list into ours: adds devices, updates names, types and groups.
        Never removes anything from this computer's list."""
        path = self.shared_path()
        if not path:
            return

        def work():
            rows = self.read_shared(path)
            out = []
            for r in rows:
                host = r["ip"]
                try:
                    ip = H.resolve_ip(host)
                except H.MakitoError:
                    continue
                out.append((r, ip, host if host != ip else None))
            return out

        def done(res, err):
            if err:
                self.log(f"Shared device list: {err}")
                if not quiet:
                    H.messagebox.showerror(H.APP_NAME, f"Could not read the shared list:\n\n{err}")
                return
            added, changed = 0, 0
            state = lambda ip: json.dumps([self.cfg["nicknames"].get(ip), self.cfg["types"].get(ip),
                                           sorted(g for g, m in self.cfg["groups"].items()
                                                  if ip in m)])
            for r, ip, dns in res:
                is_new = ip not in self.cfg["devices"]
                before = state(ip)
                if is_new:
                    self.cfg["devices"].append(ip)
                    added += 1
                if dns:
                    self.cfg["names"].setdefault(ip, dns)
                if r.get("nickname"):
                    self.cfg["nicknames"][ip] = r["nickname"]
                if r.get("username") and ip not in self.cfg["users"]:
                    self.cfg["users"][ip] = r["username"]
                kind = (r.get("type") or "").lower()
                if kind.startswith(("enc", "dec")):
                    self.cfg["types"][ip] = "Encoder" if kind.startswith("enc") else "Decoder"
                for g in [x.strip() for x in (r.get("groups") or "").replace("|", ";").split(";")]:
                    if g and g not in self.AUTO_GROUPS:
                        members = self.cfg["groups"].setdefault(g, [])
                        if ip not in members:
                            members.append(ip)
                if not is_new and state(ip) != before:
                    changed += 1
            self.cfg["shared_synced"] = time.strftime("%Y-%m-%d %H:%M")
            H.save_config(self.cfg)
            self.refresh_sidebar()
            msg = f"{len(res)} devices in the list: {added} new, {changed} updated"
            self.log(f"Shared device list synced from {path}: {msg}")
            if added or changed or not quiet:
                self.toast.show("Shared device list synced", msg, kind="info")
            if self.sel[0] == "new" and self.cfg["devices"] and added:
                self.go_home()

        self.in_thread(work, done)

    def publish_shared_list(self):
        path = self.shared_path()
        if not path:
            return
        n = len(self.known_devices())
        if not H.messagebox.askyesno(H.APP_NAME, f"Publish your {n} devices to the shared list?"
                                     f"\n\n{path}\n\nThis replaces the file. Other computers pick "
                                     "the changes up when they next sync (at start-up, or Sync "
                                     "now). Passwords are never included.",
                                     yes="Publish", no="Cancel"):
            return
        tmp = path + ".tmp"
        try:
            if path.lower().endswith(".json"):
                devs = [{"ip": ip, "nickname": self.cfg["nicknames"].get(ip, ""),
                         "username": self.cfg["users"].get(ip, ""), "type": self.device_type(ip),
                         "groups": [g for g, m in sorted(self.cfg["groups"].items()) if ip in m]}
                        for ip in self.known_devices()]
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"updated": time.strftime("%Y-%m-%d %H:%M"),
                               "updated_by": win_extras.who(), "devices": devs}, f, indent=1)
            else:
                with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
                    w = csv.writer(f)
                    w.writerow(self.CSV_COLUMNS)
                    for ip in self.known_devices():
                        w.writerow([ip, self.cfg["nicknames"].get(ip, ""),
                                    self.cfg["users"].get(ip, ""),
                                    ";".join(g for g, m in sorted(self.cfg["groups"].items())
                                             if ip in m), self.device_type(ip)])
            os.replace(tmp, path)
        except OSError as exc:
            H.messagebox.showerror(H.APP_NAME, f"Could not write the shared list:\n\n{exc}")
            return
        self.log(f"Published {n} devices to the shared list {path} ({win_extras.who()})")
        self.toast.show("Shared list published", f"{n} devices → {os.path.basename(path)}")

    def open_shared_settings(self):
        w = self.tool_window("Shared device list", (640, 330), "shared")
        if not w:
            return
        T = H.THEME
        self.tool_header(w, "Shared device list",
                         "Keep one device list on a network share so every tech has the same "
                         "devices, nicknames and groups. This computer reads it at start-up and "
                         "adds anything new; it never deletes your devices. CSV (same columns as "
                         "Export CSV) or JSON. Passwords are never shared.")
        path_var = tk.StringVar(value=self.shared_path())
        row = ctk.CTkFrame(w, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(6, 4))
        locked = bool(self.policy.get("shared_list"))
        ctk.CTkEntry(row, textvariable=path_var, height=30, font=(H.FONT, 12),
                     fg_color=T["input"], border_color=T["border"], text_color=T["text"],
                     state="disabled" if locked else "normal").pack(side="left", fill="x",
                                                                     expand=True)

        def choose():
            from tkinter import filedialog
            p = filedialog.asksaveasfilename(
                parent=w, title="Shared device list (pick an existing file or type a new name)",
                confirmoverwrite=False, defaultextension=".csv",
                filetypes=[("CSV files", "*.csv"), ("JSON files", "*.json")])
            if p:
                path_var.set(p)
                apply()

        def apply():
            self.cfg["shared_list"] = path_var.get().strip()
            H.save_config(self.cfg)
            refresh()

        def refresh():
            p = self.shared_path()
            exists = bool(p) and os.path.exists(p)
            state.configure(text=("Not set up." if not p else
                                  f"Last synced {self.cfg.get('shared_synced', 'never')}" +
                                  ("" if exists else "   ·   file not found yet - "
                                   "Publish creates it") + ("   ·   set by policy" if locked
                                                             else "")))
            for b in (sync_b, pub_b):
                b.configure(state="normal" if p else "disabled")
            sync_b.configure(state="normal" if exists else "disabled")

        if not locked:
            ctk.CTkButton(row, text="Browse…", width=90, height=30, font=(H.FONT, 12),
                          command=choose, **self.secondary).pack(side="left", padx=(8, 0))
        state = ctk.CTkLabel(w, text="", font=(H.FONT, 11), text_color=T["faint"], anchor="w")
        state.pack(fill="x", padx=18)
        bar = self.tool_buttons(w)
        sync_b = self.tool_button(bar, "Sync now", "refresh-cw",
                                  lambda: (apply(), self.sync_shared_list(), w.after(800, refresh)),
                                  primary=True)
        pub_b = self.tool_button(bar, "Publish my list…", "upload",
                                 lambda: (apply(), self.publish_shared_list(), refresh()))
        if not locked:
            self.tool_button(bar, "Stop using", "x",
                             lambda: (path_var.set(""), apply()))
        refresh()

    # ---- find a feed ---------------------------------------------------------------
    def open_find_feed(self):
        w = self.tool_window("Find a feed", (900, 560), "feed")
        if not w:
            return
        T = H.THEME
        self.tool_header(w, "Find a feed",
                               "Search every device's streams by name, destination address, "
                               "port or input. Uses the last read of each device - Check All "
                               "refreshes them. Double-click to open.")
        box = ctk.CTkFrame(w, fg_color=T["input"], corner_radius=3, border_width=1,
                           border_color=T["border"], height=34)
        box.pack(fill="x", padx=18, pady=(0, 8))
        ctk.CTkLabel(box, text="", image=uw.icon("search", "muted", 15), width=20).pack(
            side="left", padx=(8, 0))
        q = ctk.CTkEntry(box, height=30, border_width=0, fg_color=T["input"], corner_radius=0,
                         text_color=T["text"], font=(H.FONT, 13),
                         placeholder_text="e.g. CDN, 10.20.30.40, 7001, Studio B")
        q.pack(side="left", fill="x", expand=True, padx=4, pady=1)
        bar = self.tool_buttons(w)
        tree = self.tool_tree(w, ("stream", "dest", "state", "rate", "read"),
                              ("Device", "Stream", "Destination / input", "State", "Bitrate",
                               "Read"), (190, 220, 190, 100, 90, 120), stretch=("stream",))
        count = ctk.CTkLabel(bar, text="", font=(H.FONT, 11), text_color=T["faint"])
        count.pack(side="left")
        level = {"live": "ok", "connecting": "warn", "error": "bad", "stopped": "idle",
                 "ok": "ok", "no_input": "bad"}

        def search(_e=None):
            text = q.get().strip().lower()
            tree.delete(*tree.get_children())
            n = 0
            for ip in self.known_devices():
                data = self.cfg["streams"].get(ip)
                if not data:
                    continue
                dev = self.device_name(ip)
                items = [("s", st, f"{st['id']}  {st.get('name', '')}",
                          f"{st['address']}:{st.get('port', '')}" if st.get("address") else "")
                         for st in data.get("list", [])]
                items += [("e", e, f"Video enc {e['id']}  {e.get('name', '')}", e.get("input", ""))
                          for e in data.get("encoders", [])]
                items += [("d", d, f"Video dec {d['id']}  {d.get('name', '')}", d.get("input", ""))
                          for d in data.get("decoders", [])]
                for kind, x, name, dest in items:
                    hay = " ".join([dev, ip, name, dest, str(x.get("port", "")),
                                    x.get("encapsulation", "") or ""]).lower()
                    if text and text not in hay:
                        continue
                    r = x.get("bitrate_kbps")
                    r = "" if r is None or x["health"] in ("stopped", "no_input") else (
                        f"{r / 1000:.1f} Mb/s" if r >= 1000 else f"{r:.0f} kb/s")
                    n += 1
                    if n > 2000:
                        break
                    tree.insert("", "end", iid=f"{ip}|{kind}:{x['id']}", text="  " + dev,
                                values=(name, dest, (x.get("state") or "").title(), r,
                                        data.get("time", "")),
                                tags=(level.get(x["health"], "idle"),))
            count.configure(text=f"{min(n, 2000)} match{'es' if n != 1 else ''}"
                                 + (" (first 2000)" if n > 2000 else ""))

        def open_row(_e=None):
            row = tree.focus()
            if row:
                ip, _, srow = row.partition("|")
                self.open_from_tool(ip, srow)

        q.bind("<KeyRelease>", search)
        q.bind("<Return>", open_row)
        tree.bind("<Double-1>", open_row)
        tree.bind("<Return>", open_row)
        w.after(60, q.focus_set)
        search()

    # ---- certificates -------------------------------------------------------------
    def open_cert_helper(self):
        w = self.tool_window("Certificates", (900, 600), "certs")
        if not w:
            return
        T = H.THEME
        warn = int(self.cfg.get("cert_warn_days", 30))
        sub = self.tool_header(w, "HTTPS certificates")
        bar = self.tool_buttons(w)
        detail = ctk.CTkTextbox(w, height=150, font=(H.MONO, 11), fg_color=T["display"],
                                text_color=T["body"], border_width=1, border_color=T["bezel"],
                                wrap="word")
        detail.pack(side="bottom", fill="x", padx=18, pady=(8, 0))
        tree = self.tool_tree(w, ("ip", "days", "until", "checked"),
                              ("Device", "IP", "Expires in", "Valid until / issuer", "Checked"),
                              (200, 110, 96, 250, 124), stretch=("until",))

        def until(ip):
            line = next((l for l in self.cfg["net_info"].get(ip, {}).get("lines", [])
                         if "certificate" in l.lower()), "")
            line = line.split(": ", 1)[-1].replace("  - RENEW SOON", "") if line else ""
            return "" if line.startswith("not checked") else line

        def fill():
            tree.delete(*tree.get_children())
            devs = self.known_devices()
            rank = lambda ip: (self.cert_days(ip) if self.cert_days(ip) is not None else 10 ** 6)
            due = 0
            for ip in sorted(devs, key=lambda i: (rank(i), H.natural_key(self.device_name(i)))):
                days = self.cert_days(ip)
                if days is None:
                    txt, tag = "not checked", "idle"
                elif days < 0:
                    txt, tag = "EXPIRED", "bad"
                else:
                    txt, tag = f"{days} days", "warn" if days <= warn else "ok"
                due += tag in ("bad", "warn")
                tree.insert("", "end", iid=ip, text="  " + self.device_name(ip),
                            values=(ip, txt, until(ip),
                                    self.cfg["net_info"].get(ip, {}).get("time", "")),
                            tags=(tag,))
            sub.configure(text=f"{due} of {len(devs)} expired or due within {warn} days. "
                               "Sorted soonest first. Select a device for details and how to "
                               "renew.")

        def show(_e=None):
            ip = tree.focus()
            if not ip:
                return
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.insert("end", f"{self.label_for(ip)}\n{until(ip) or 'Not checked yet.'}\n\n"
                                 "To renew: click 'Enable HTTP & open', then in the Makito web "
                                 "UI go to Administration → Security / Certificates, create "
                                 "a signing request (or a new self-signed certificate), have it "
                                 "signed by your CA and import it. Then click 'Check now' here.")
            detail.configure(state="disabled")

        def check_now():
            ip = tree.focus()
            if not ip:
                return
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.insert("end", f"Reading the certificate of {ip} …")
            detail.configure(state="disabled")

            def done(c, err):
                if not w.winfo_exists():
                    return
                detail.configure(state="normal")
                detail.delete("1.0", "end")
                if err or not c:
                    detail.insert("end", f"{self.label_for(ip)}\nHTTPS (port 443) is not "
                                         "answering, so the certificate can't be read.")
                else:
                    line, _ = H.describe_cert(c, warn)
                    net = self.cfg["net_info"].setdefault(ip, {"lines": [], "time": ""})
                    lines = [l for l in net.get("lines", []) if "certificate" not in l.lower()]
                    net["lines"] = lines[:3] + [line] + lines[3:] if len(lines) >= 3 else (
                        lines + [line])
                    net["time"] = time.strftime("%Y-%m-%d %H:%M")
                    detail.insert("end", "\n".join([
                        self.label_for(ip),
                        f"Subject      {c['subject']}",
                        f"Issuer       {c['issuer']}" + ("  (self-signed)" if c["self_signed"]
                                                         else ""),
                        f"Valid from   {c['not_before']:%Y-%m-%d %H:%M} UTC",
                        f"Valid until  {c['not_after']:%Y-%m-%d %H:%M} UTC",
                        f"Days left    {c['days_left']}" + ("  EXPIRED" if c["expired"] else "")]))
                    self.save_soon()
                    self.update_row(ip)
                    sel = ip
                    fill()
                    if tree.exists(sel):
                        tree.selection_set(sel)
                        tree.focus(sel)
                detail.configure(state="disabled")
            self.in_thread(lambda: H.cert_info(ip), done)

        tree.bind("<<TreeviewSelect>>", show)
        tree.bind("<Double-1>", lambda e: self.open_from_tool(tree.focus()))
        self.tool_button(bar, "Check now", "refresh-cw", check_now)
        self.tool_button(bar, "Enable HTTP & open", "globe",
                         lambda: tree.focus() and (self.open_from_tool(tree.focus()),
                                                   self.on_primary()))
        self.tool_button(bar, "Check all", "activity",
                         lambda: (self.on_check_all(), w.after(2000, wait)))

        def wait():
            if w.winfo_exists():
                (w.after(1500, wait) if self.busy else fill())
        fill()
