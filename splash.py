"""Startup splash: shows that the app is opening and what it is loading.

Two parts:
- While the one-file exe unpacks itself, PyInstaller's bootloader shows
  assets/splash_boot.png (built with --splash). Python isn't running yet.
- As soon as Python is up, this module shows a themed splash with a progress
  bar and the current step, then closes the bootloader image.
"""
import os
import time
import tkinter as tk

import customtkinter as ctk
from PIL import Image

import ui_widgets as uw


def close_boot_splash():
    """Close PyInstaller's bootloader splash (only exists in the built exe)."""
    try:
        import pyi_splash  # noqa: provided by the PyInstaller bootloader
        pyi_splash.close()
    except Exception:
        pass


def boot_splash_text(text):
    try:
        import pyi_splash
        pyi_splash.update_text(text)
    except Exception:
        pass


class Splash:
    """Borderless window centred on the screen: logo, name, version, progress, step."""

    W, H = 460, 250

    def __init__(self, root, title, version, haivision=False, min_seconds=0.6):
        T, F = uw.THEME, uw.FONT
        self.root, self.t0, self.min_seconds = root, time.time(), min_seconds
        w = self.win = tk.Toplevel(root)
        w.overrideredirect(True)
        w.configure(bg=T["bezel"])
        try:
            w.attributes("-topmost", True)
        except Exception:
            pass
        k = max(1.0, root.winfo_fpixels("1i") / 96.0)
        W, H = int(self.W * k), int(self.H * k)
        x = (w.winfo_screenwidth() - W) // 2
        y = (w.winfo_screenheight() - H) // 3
        w.geometry(f"{W}x{H}+{x}+{y}")
        inner = ctk.CTkFrame(w, fg_color=T["side"] if haivision else T["header"],
                             corner_radius=0)
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        top = ctk.CTkFrame(inner, fg_color="transparent")
        top.pack(fill="x", padx=28, pady=(28, 0))
        self._imgs = []
        if haivision:
            mark = uw.wordmark("haivision_logo.png", 13, "#FFFFFF")
            if mark:
                ctk.CTkLabel(top, image=mark, text="").pack(anchor="w")
            ctk.CTkLabel(top, text="Makito Helper", font=(F, 28), text_color=T["text"],
                         anchor="w").pack(anchor="w", pady=(2, 0))
            ctk.CTkLabel(top, text="FLEET CONTROL", font=(F, 13, "bold"),
                         text_color=T["accent"], anchor="w").pack(anchor="w")
        else:
            row = ctk.CTkFrame(top, fg_color="transparent")
            row.pack(anchor="w")
            self._image(row, "app_icon.png", height=52, side="left", padx=(0, 14))
            words = ctk.CTkFrame(row, fg_color="transparent")
            words.pack(side="left")
            line = ctk.CTkFrame(words, fg_color="transparent")
            line.pack(anchor="w")
            ctk.CTkLabel(line, text="SI", font=(F, 24, "bold"), text_color=T["text"]).pack(
                side="left")
            ctk.CTkLabel(line, text=" MAKITO HELPER", font=(F, 24, "bold"),
                         text_color=T["accent"]).pack(side="left")
            ctk.CTkLabel(words, text="B Y   S T R E A M I N G   I D I O T",
                         font=(F, 8, "bold"), text_color=T["muted"]).pack(anchor="w")
        ctk.CTkLabel(top, text=f"Version {version}", font=(F, 11), text_color=T["muted"],
                     anchor="w").pack(anchor="w", pady=(6, 0))

        bottom = ctk.CTkFrame(inner, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=28, pady=(0, 24))
        self.step_lbl = ctk.CTkLabel(bottom, text="Starting…", font=(F, 12),
                                     text_color=T["body"], anchor="w")
        self.step_lbl.pack(fill="x")
        self.bar = ctk.CTkProgressBar(bottom, height=6, corner_radius=3,
                                      fg_color=T["display"], progress_color=T["accent"])
        self.bar.set(0)
        self.bar.pack(fill="x", pady=(8, 0))
        self.pct = ctk.CTkLabel(bottom, text="0 %", font=(F, 10), text_color=T["faint"],
                                anchor="e")
        self.pct.pack(fill="x", pady=(4, 0))
        self._paint()
        close_boot_splash()  # our window is up: hand over from the bootloader image

    def _image(self, parent, name, height, **pack):
        try:
            img = Image.open(uw.resource_path(os.path.join("assets", name)))
            ci = ctk.CTkImage(img, size=(int(img.width * height / img.height), height))
            self._imgs.append(ci)
            ctk.CTkLabel(parent, image=ci, text="").pack(**pack)
        except Exception:
            pass

    def _paint(self):
        try:
            self.win.update()
        except tk.TclError:
            pass

    def step(self, text, frac):
        """Show the current step and move the bar (frac 0..1)."""
        if not self.win.winfo_exists():
            return
        self.step_lbl.configure(text=text)
        self.bar.set(max(0.0, min(1.0, frac)))
        self.pct.configure(text=f"{int(frac * 100)} %")
        self._paint()

    def close(self):
        """Finish the bar, keep it up for a moment so it can be read, then close."""
        self.step("Ready", 1.0)
        left = self.min_seconds - (time.time() - self.t0)
        if left > 0:
            time.sleep(min(left, 0.6))
        try:
            self.win.destroy()
        except tk.TclError:
            pass
