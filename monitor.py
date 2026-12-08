"""Monitoring for Makito Helper: scheduled background checks with notifications, and a
stream history (one sample per stream read) with charts.

MonitorMixin is mixed into makito_helper.App; `H` is the makito_helper module (bind()).
"""
import json
import os
import re
import time
import tkinter as tk

import customtkinter as ctk

import win_extras

H = None


def bind(module):
    global H
    H = module


INTERVALS = {"Off": 0, "Every 5 minutes": 5, "Every 10 minutes": 10, "Every 15 minutes": 15,
             "Every 30 minutes": 30, "Every hour": 60, "Every 4 hours": 240}
RANGES = {"Last 6 hours": 6 * 3600, "Last 24 hours": 86400, "Last 7 days": 7 * 86400,
          "Last 14 days": 14 * 86400}


def history_dir():
    return os.path.join(H.data_dir(), "history")


def history_file(ip):
    return os.path.join(history_dir(), re.sub(r"[^A-Za-z0-9._-]", "_", ip) + ".jsonl")


def load_history(ip, since=0):
    out = []
    try:
        with open(history_file(ip), encoding="utf-8") as f:
            for line in f:
                try:
                    s = json.loads(line)
                except ValueError:
                    continue
                if s.get("t", 0) >= since:
                    out.append(s)
    except OSError:
        pass
    return out


def nice_max(v):
    """Round an axis maximum up to 1/2/2.5/5 x 10^n."""
    if v <= 0:
        return 1
    import math
    e = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * e:
            return m * e
    return 10 * e


class MonitorMixin:
    # ---- scheduled background checks ------------------------------------------
    def start_monitor(self):
        self._bg_last = time.time()
        self._bg_problems = None     # problems seen by the last background check
        self.root.after(30_000, self.monitor_tick)

    def monitor_tick(self):
        try:
            mins = int(self.cfg.get("auto_check_minutes", 0) or 0)
            if mins and not self.busy and not self.closing and \
                    time.time() - self._bg_last >= mins * 60:
                self.run_background_check()
        finally:
            if not self.closing:
                self.root.after(30_000, self.monitor_tick)

    def background_targets(self):
        ips = self.known_devices()
        if self.cfg.get("auto_check_scope") == "favorites":
            fav = set(self.cfg.get("favorites", []))
            ips = [ip for ip in ips if ip in fav]
        return ips

    def run_background_check(self):
        ips = self.background_targets()
        self._bg_last = time.time()
        if ips:
            self.check_many(ips, f"{len(ips)} devices (background check)", quiet=True)

    def background_done(self, left_on, certs, stream_issues, unreachable):
        """After a quiet check_many: notify only about problems that are new."""
        problems = ([f"HTTP left on: {x}" for x in left_on] + [f"Certificate: {x}" for x in certs]
                    + list(stream_issues))
        old = self._bg_problems if self._bg_problems is not None else set()
        new = [p for p in problems if p not in old]
        gone = [p for p in old if p not in problems]
        self._bg_problems = set(problems)
        stamp = time.strftime("%H:%M")
        self.cfg["last_background_check"] = time.strftime("%Y-%m-%d %H:%M")
        self.log(f"Background check: {len(problems)} problem(s), {len(new)} new, "
                 f"{len(gone)} cleared" + (f", {len(unreachable)} not reachable"
                                            if unreachable else ""))
        for p in new:
            self.log("  NEW: " + p)
        for p in gone:
            self.log("  cleared: " + p)
        if problems:
            self.set_status(f"Background check {stamp}: {len(problems)} problem(s)"
                            + (f", {len(new)} new" if new else "") + " - see the Log.", "error")
        else:
            self.set_status(f"Background check {stamp}: all clear.", "idle")
        if new:
            head = f"{len(new)} new problem{'s' if len(new) != 1 else ''}"
            body = "; ".join(new[:3]) + (f" (+{len(new) - 3} more)" if len(new) > 3 else "")
            self.toast.show(head, body, kind="error", seconds=12)
            if self.cfg.get("notify_problems", True):
                win_extras.notify(f"{H.APP_NAME}: {head}", body[:240])
                self.flash_window()
        elif gone and not problems:
            self.toast.show("All clear again", f"{len(gone)} problem(s) cleared", kind="success")

    def flash_window(self):
        """Flash the taskbar button (Windows) so a minimised window gets noticed."""
        import sys
        if not sys.platform.startswith("win"):
            return
        try:
            import ctypes
            from ctypes import wintypes

            class FLASHWINFO(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND),
                            ("dwFlags", wintypes.DWORD), ("uCount", wintypes.UINT),
                            ("dwTimeout", wintypes.DWORD)]
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 0x3 | 0xC, 5, 0)  # all, until fg
            ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
        except Exception:
            pass

    def open_monitor_settings(self):
        w = self.tool_window("Background checks", (600, 380), "monitor")
        if not w:
            return
        T = H.THEME
        self.tool_header(w, "Background checks",
                         "Check devices on a timer while the app is open (minimised is fine): "
                         "HTTP left on, certificates, and streams for devices with a saved "
                         "password. You get a Windows notification only when a NEW problem "
                         "appears, and every run is written to the log.")
        form = ctk.CTkFrame(w, fg_color="transparent")
        form.pack(fill="x", padx=18, pady=6)
        mins = int(self.cfg.get("auto_check_minutes", 0) or 0)
        label = next((k for k, v in INTERVALS.items() if v == mins), f"Every {mins} minutes")
        iv = tk.StringVar(value=label)
        scope = tk.StringVar(value="Pinned devices only" if self.cfg.get("auto_check_scope") ==
                             "favorites" else "All saved devices")
        notify = tk.BooleanVar(value=bool(self.cfg.get("notify_problems", True)))
        opt = dict(height=28, corner_radius=3, font=(H.FONT, 12), fg_color=T["input"],
                   button_color=T["border"], button_hover_color=T["accent"], text_color=T["text"],
                   dropdown_fg_color=T["lavender"], dropdown_hover_color=T["current"],
                   dropdown_text_color=T["text"], width=220)
        for r, (text, widget) in enumerate((
                ("Run", ctk.CTkOptionMenu(form, values=list(INTERVALS), variable=iv, **opt)),
                ("Devices", ctk.CTkOptionMenu(form, values=["All saved devices",
                                                            "Pinned devices only"],
                                              variable=scope, **opt)))):
            ctk.CTkLabel(form, text=text, text_color=T["muted"], font=(H.FONT, 12), width=80,
                         anchor="w").grid(row=r, column=0, sticky="w", pady=4)
            widget.grid(row=r, column=1, sticky="w", pady=4)
        ctk.CTkCheckBox(form, text="Windows notification for new problems", variable=notify,
                        font=(H.FONT, 12), text_color=T["text"], fg_color=T["accent"],
                        hover_color=T["accent_hover"], checkmark_color=T["accent_text"],
                        border_color=T["border"]).grid(row=2, column=1, sticky="w", pady=(8, 4))
        last = self.cfg.get("last_background_check")
        ctk.CTkLabel(w, text=f"Last background check: {last or 'never'}.  Large lists are "
                             "checked 16-32 at a time.", font=(H.FONT, 11),
                     text_color=T["faint"], anchor="w").pack(fill="x", padx=18, pady=(6, 0))
        bar = self.tool_buttons(w)

        def save(run_now=False):
            self.cfg["auto_check_minutes"] = INTERVALS.get(iv.get(), mins)
            self.cfg["auto_check_scope"] = "favorites" if scope.get().startswith("Pinned") else "all"
            self.cfg["notify_problems"] = bool(notify.get())
            H.save_config(self.cfg)
            m = self.cfg["auto_check_minutes"]
            self.log(f"Background checks: {'every ' + str(m) + ' min' if m else 'off'} "
                     f"({self.cfg['auto_check_scope']})")
            w.destroy()
            if run_now:
                if not self.background_targets():
                    H.messagebox.showinfo(H.APP_NAME, "No devices to check (pin some, or "
                                                      "choose All saved devices).")
                elif not self.busy:
                    self.run_background_check()
            else:
                self.toast.show("Background checks " + (f"every {m} min" if m else "off"),
                                kind="info")
        self.tool_button(bar, "Save", "check", save, primary=True)
        self.tool_button(bar, "Save and run now", "activity", lambda: save(True))

    # ---- stream history -----------------------------------------------------------
    def record_history(self, ip):
        """Append one sample (every stream / encoder / decoder) after each stream read."""
        data = self.cfg["streams"].get(ip)
        if not data:
            return
        pick = lambda x: [x.get("health"), x.get("bitrate_kbps"), x.get("rtt_ms"),
                          x.get("srt_lost") if x.get("srt_lost") is not None else x.get("lost")]
        sample = {"t": int(time.time()),
                  "s": {st["id"]: pick(st) for st in data.get("list", [])},
                  "e": {e["id"]: [e.get("health"), e.get("bitrate_kbps"), None, e.get("dropped")]
                        for e in data.get("encoders", [])},
                  "d": {d["id"]: [d.get("health"), d.get("bitrate_kbps"), None, d.get("dropped")]
                        for d in data.get("decoders", [])},
                  "n": {st["id"]: st.get("name", "") for st in data.get("list", [])}}
        path = history_file(ip)
        try:
            os.makedirs(history_dir(), exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(sample, separators=(",", ":")) + "\n")
            pruned = self.__dict__.setdefault("_pruned", set())
            if ip not in pruned and os.path.getsize(path) > 256 * 1024:
                pruned.add(ip)
                keep = time.time() - int(self.cfg.get("history_days", 14)) * 86400
                rows = load_history(ip, keep)
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    for r in rows:
                        f.write(json.dumps(r, separators=(",", ":")) + "\n")
                os.replace(tmp, path)
        except OSError:
            pass

    def open_history(self, ip, item=None):
        if not ip:
            H.messagebox.showinfo(H.APP_NAME, "Select a device first.")
            return
        w = self.tool_window(f"Stream history - {self.device_name(ip)}", (940, 600), "hist:" + ip)
        if not w:
            return
        T = H.THEME
        sub = self.tool_header(w, f"Stream history · {self.device_name(ip)}")
        top = ctk.CTkFrame(w, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(0, 6))
        everything = load_history(ip)
        names = {}
        for s in everything:
            names.update({f"s:{k}": f"Stream {k}  {v}" for k, v in s.get("n", {}).items()})
            for k in s.get("s", {}):
                names.setdefault(f"s:{k}", f"Stream {k}")
            for k in s.get("e", {}):
                names.setdefault(f"e:{k}", f"Video encoder {k}")
            for k in s.get("d", {}):
                names.setdefault(f"d:{k}", f"Video decoder {k}")
        keys = sorted(names, key=lambda k: ({"s": 0, "e": 1, "d": 2}[k[0]], H.natural_key(k)))
        labels = [names[k] for k in keys] or ["(no history yet)"]
        item_var = tk.StringVar(value=names.get(item) or labels[0])
        range_var = tk.StringVar(value="Last 24 hours")
        opt = dict(height=28, corner_radius=3, font=(H.FONT, 12), fg_color=T["input"],
                   button_color=T["border"], button_hover_color=T["accent"], text_color=T["text"],
                   dropdown_fg_color=T["lavender"], dropdown_hover_color=T["current"],
                   dropdown_text_color=T["text"])
        ctk.CTkOptionMenu(top, values=labels, variable=item_var, width=320,
                          command=lambda _: draw(), **opt).pack(side="left")
        ctk.CTkOptionMenu(top, values=list(RANGES), variable=range_var, width=150,
                          command=lambda _: draw(), **opt).pack(side="left", padx=8)
        readout = ctk.CTkLabel(top, text="", font=(H.MONO, 11), text_color=T["body"], anchor="e")
        readout.pack(side="right")
        bar = self.tool_buttons(w)
        legend = ctk.CTkLabel(bar, text="", font=(H.FONT, 11), text_color=T["faint"])
        legend.pack(side="left")
        panel = self.display_panel(w)
        panel.pack(fill="both", expand=True, padx=18)
        cv = tk.Canvas(panel.inner, bg=T["display"], highlightthickness=0)
        cv.pack(fill="both", expand=True)
        state = {"pts": []}
        hcol = {"live": T["ok"], "ok": T["ok"], "connecting": T["warn"], "no_input": T["error"],
                "error": T["error"], "stopped": T["idle"]}

        def series():
            key = next((k for k in keys if names[k] == item_var.get()), None)
            if not key:
                return None, []
            kind, rid = key.split(":", 1)
            since = time.time() - RANGES[range_var.get()]
            pts = [(s["t"], s[kind][rid]) for s in everything
                   if s["t"] >= since and rid in s.get(kind, {})]
            return key, pts

        def draw(_e=None):
            cv.delete("all")
            W, Hh = max(cv.winfo_width(), 200), max(cv.winfo_height(), 150)
            L, R, Tp, B = 64, 64, 34, 52
            key, pts = series()
            state["pts"], state["geom"] = pts, (W, Hh, L, R, Tp, B)
            t1 = time.time()
            t0 = t1 - RANGES[range_var.get()]
            if not pts:
                cv.create_text(W / 2, Hh / 2, fill=T["muted"], font=(H.FONT, 11),
                               text="No samples in this range yet.\nEvery stream read (Enable, "
                                    "Check Status, Check All and background checks) adds one.\n"
                                    "Turn on Tools → Background checks for a regular history.",
                               justify="center")
                sub.configure(text="")
                legend.configure(text="")
                return
            X = lambda t: L + (t - t0) / (t1 - t0) * (W - L - R)
            rates = [p[1][1] / 1000 for p in pts if p[1][1] is not None]
            rtts = [p[1][2] for p in pts if p[1][2] is not None]
            rmax, tmax = nice_max(max(rates or [0]) * 1.1), nice_max(max(rtts or [0]) * 1.1)
            plot_b = Hh - B
            Y = lambda v, m: plot_b - v / m * (plot_b - Tp)
            for i in range(5):      # grid + axis labels
                y = Tp + i * (plot_b - Tp) / 4
                cv.create_line(L, y, W - R, y, fill=T["bezel"])
                cv.create_text(L - 6, y, anchor="e", fill=T["accent"], font=(H.FONT, 9),
                               text=f"{rmax * (4 - i) / 4:g}")
                if rtts:
                    cv.create_text(W - R + 6, y, anchor="w", fill=T["busy"], font=(H.FONT, 9),
                                   text=f"{tmax * (4 - i) / 4:g}")
            cv.create_text(L - 6, Tp - 20, anchor="e", fill=T["accent"], font=(H.FONT, 9, "bold"),
                           text="Mb/s")
            if rtts:
                cv.create_text(W - R + 6, Tp - 20, anchor="w", fill=T["busy"],
                               font=(H.FONT, 9, "bold"), text="RTT ms")
            span = t1 - t0
            fmt = "%H:%M" if span <= 86400 else "%a %d"
            for i in range(7):
                t = t0 + i * span / 6
                cv.create_text(X(t), Hh - 8, fill=T["muted"], font=(H.FONT, 9),
                               text=time.strftime(fmt, time.localtime(t)))
            # gaps: no line across a stretch with no samples
            dts = sorted(b[0] - a[0] for a, b in zip(pts, pts[1:])) or [600]
            gap = max(3 * dts[len(dts) // 2], 900)
            strip_y = plot_b + 8
            for i, (t, v) in enumerate(pts):     # health strip under the plot
                nxt = pts[i + 1][0] if i + 1 < len(pts) else t1
                end = min(nxt, t + gap)
                cv.create_rectangle(X(t), strip_y, max(X(end), X(t) + 2), strip_y + 9,
                                    fill=hcol.get(v[0], T["idle"]), width=0)
            for idx, col, scale in ((2, T["busy"], tmax), (1, T["accent"], rmax)):
                seg = []
                for i, (t, v) in enumerate(pts):
                    val = v[idx]
                    if val is None or (idx == 1 and v[0] in ("stopped",)):
                        val = None
                    if val is not None:
                        val = val / 1000 if idx == 1 else val
                    brk = i and t - pts[i - 1][0] > gap
                    if val is None or brk:
                        if len(seg) >= 4:
                            cv.create_line(*seg, fill=col, width=2)
                        seg = []
                    if val is not None:
                        x, y = X(t), Y(val, scale)
                        seg += [x, y]
                        cv.create_oval(x - 3, y - 3, x + 3, y + 3, fill=col, outline="")
                if len(seg) >= 4:
                    cv.create_line(*seg, fill=col, width=2)
            healths = [v[0] for _, v in pts]
            good = sum(1 for h in healths if h in ("live", "ok"))
            lost = [v[3] for _, v in pts if v[3] is not None]
            bits = [f"{len(pts)} samples", f"healthy in {good * 100 // len(pts)}%"]
            if rates:
                bits.append(f"avg {sum(rates) / len(rates):.1f} Mb/s")
            if rtts:
                bits.append(f"max RTT {max(rtts):.0f} ms")
            if len(lost) > 1 and lost[-1] >= lost[0]:
                bits.append(f"+{lost[-1] - lost[0]:.0f} lost / dropped")
            sub.configure(text="  ·  ".join(bits))
            legend.configure(text="— bitrate (left)   — RTT (right)   strip: green "
                                  "healthy · amber connecting · red error / no input "
                                  "· grey stopped")

        def hover(e):
            pts = state["pts"]
            if not pts:
                return
            W, Hh, L, R, Tp, B = state["geom"]
            t1 = time.time()
            t0 = t1 - RANGES[range_var.get()]
            t = t0 + (e.x - L) / max(1, (W - L - R)) * (t1 - t0)
            tt, v = min(pts, key=lambda p: abs(p[0] - t))
            cv.delete("hover")
            x = L + (tt - t0) / (t1 - t0) * (W - L - R)
            cv.create_line(x, Tp, x, Hh - B + 17, fill=T["muted"], dash=(2, 3), tags="hover")
            parts = [time.strftime("%a %H:%M", time.localtime(tt)), (v[0] or "?")]
            if v[1] is not None and v[0] != "stopped":
                parts.append(f"{v[1] / 1000:.2f} Mb/s")
            if v[2] is not None:
                parts.append(f"RTT {v[2]:.0f} ms")
            if v[3] is not None:
                parts.append(f"lost {v[3]:.0f}")
            readout.configure(text="  ".join(parts))

        cv.bind("<Configure>", draw)
        cv.bind("<Motion>", hover)
        cv.bind("<Leave>", lambda e: (cv.delete("hover"), readout.configure(text="")))

        def export():
            key, pts = series()
            if not pts:
                return
            path = self.save_path("Save history", f"history_{ip}_{key.replace(':', '')}.csv",
                                  ".csv", [("CSV files", "*.csv")])
            if path:
                self.write_csv(path, ("time", "health", "bitrate_kbps", "rtt_ms", "lost"),
                               [(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)), *v)
                                for t, v in pts])
        self.tool_button(bar, "Save CSV…", "download", export, side="right")
