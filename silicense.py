"""
silicense.py — drop-in licensing for SI desktop apps (standard library only, no extra packages).

Copy this file (and silicense_qt.py if the app uses PySide6) next to the app's main script, then:

    from silicense import LicenseManager
    LIC = LicenseManager(
        product_slug="si-upscale-hdr",                 # must match the product slug in WordPress
        public_key="PASTE-PUBLIC-KEY-FROM-WORDPRESS",  # SI Licenses > Settings & Keys
        server_url="https://yoursite.com/",            # optional: online check, requests, lost codes
        trial_days=30,
    )
    st = LIC.status()
    st.allowed   -> True while licensed or inside the trial
    st.state     -> "licensed" | "trial" | "trial_expired" | "license_expired"
    st.tier      -> edition number from WordPress (use it to switch Pro features on)

How the code works: WordPress signs (product, email, edition, expiry) with an Ed25519 secret key. This
module has only the matching PUBLIC key, so it can prove a code is genuine for that email, offline, but it
cannot make codes — and nobody who takes the app apart can either. Registering any number of times on any
number of machines is fine: the code is tied to the person's email, not to a computer.

The trial clock is stored in two places (registry + a hidden file) and sealed with a machine-specific
HMAC, and clock roll-backs are caught. A determined person can still reset a local trial; the registration
code itself cannot be forged.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

__all__ = ["LicenseManager", "LicenseStatus", "verify_code", "normalize_email", "clean_code"]
__version__ = "1.0.0"

EPOCH = 1577836800  # 2020-01-01 UTC; expiry is stored as whole days since then (0 = never)
DAY = 86400


# ─────────────────────────── Ed25519 (RFC 8032), verify + sign ───────────────────────────
# Pure Python so apps need no extra packages. Verifying one code takes a few milliseconds.

_p = 2 ** 255 - 19
_q = 2 ** 252 + 27742317777372353535851937790883648493
_d = -121665 * pow(121666, _p - 2, _p) % _p
_I = pow(2, (_p - 1) // 4, _p)


def _inv(x):
    return pow(x, _p - 2, _p)


def _add(P, Q):
    A = (P[1] - P[0]) * (Q[1] - Q[0]) % _p
    B = (P[1] + P[0]) * (Q[1] + Q[0]) % _p
    C = 2 * P[3] * Q[3] * _d % _p
    D = 2 * P[2] * Q[2] % _p
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _p, G * H % _p, F * G % _p, E * H % _p)


def _mul(s, P):
    Q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            Q = _add(Q, P)
        P = _add(P, P)
        s >>= 1
    return Q


def _eq(P, Q):
    return (P[0] * Q[2] - Q[0] * P[2]) % _p == 0 and (P[1] * Q[2] - Q[1] * P[2]) % _p == 0


def _recover_x(y, sign):
    if y >= _p:
        return None
    x2 = (y * y - 1) * _inv(_d * y * y + 1) % _p
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_p + 3) // 8, _p)
    if (x * x - x2) % _p:
        x = x * _I % _p
    if (x * x - x2) % _p:
        return None
    if (x & 1) != sign:
        x = _p - x
    return x


_gy = 4 * _inv(5) % _p
_gx = _recover_x(_gy, 0)
_G = (_gx, _gy, 1, _gx * _gy % _p)


def _compress(P):
    zi = _inv(P[2])
    x, y = P[0] * zi % _p, P[1] * zi % _p
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _decompress(b):
    if len(b) != 32:
        return None
    y = int.from_bytes(b, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _p)


def _hq(b):
    return int.from_bytes(hashlib.sha512(b).digest(), "little") % _q


def _expand(seed):
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def ed25519_public(seed: bytes) -> bytes:
    return _compress(_mul(_expand(seed)[0], _G))


def ed25519_sign(seed: bytes, msg: bytes) -> bytes:
    a, prefix = _expand(seed)
    A = _compress(_mul(a, _G))
    r = _hq(prefix + msg)
    R = _compress(_mul(r, _G))
    s = (r + _hq(R + A + msg) * a) % _q
    return R + int.to_bytes(s, 32, "little")


def ed25519_verify(public: bytes, msg: bytes, sig: bytes) -> bool:
    if len(public) != 32 or len(sig) != 64:
        return False
    A = _decompress(public)
    R = _decompress(sig[:32])
    if A is None or R is None:
        return False
    s = int.from_bytes(sig[32:], "little")
    if s >= _q:
        return False
    h = _hq(sig[:32] + public + msg)
    return _eq(_mul(s, _G), _add(R, _mul(h, A)))


# ─────────────────────────── code format (matches class-silm-crypto.php) ───────────────────────────

_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def normalize_email(email: str) -> str:
    return (email or "").strip(" \t\n\r\0\x0b").translate(_ASCII_LOWER)


def normalize_slug(slug: str) -> str:
    return "".join(c for c in (slug or "").strip().translate(_ASCII_LOWER) if c.isascii() and (c.isalnum() or c == "-"))


def clean_code(code: str) -> str:
    c = "".join(ch for ch in (code or "") if ch not in " \t\r\n-_").upper()
    return c.translate(str.maketrans({"0": "O", "1": "I", "8": "B"}))


def format_code(b32: str) -> str:
    return "-".join(b32[i:i + 5] for i in range(0, len(b32), 5))


def _message(slug: str, email: str, data: bytes) -> bytes:
    return b"SILM1|" + normalize_slug(slug).encode() + b"|" + normalize_email(email).encode("utf-8") + b"|" + data


def make_code(seed: bytes, slug: str, email: str, tier: int, expires_ts: int = 0) -> str:
    """Make a code (needs the SECRET seed — used by tools/silm_tool.py and tests, never inside an app)."""
    days = 0 if not expires_ts else max(1, min(65535, (int(expires_ts) - EPOCH) // DAY))
    data = struct.pack(">BBH", 1, max(0, min(255, int(tier))), days)
    sig = ed25519_sign(seed, _message(slug, email, data))
    return format_code(base64.b32encode(data + sig).decode().rstrip("="))


def verify_code(public_key: bytes, slug: str, email: str, code: str):
    """Return {"tier": int, "expires": ts or 0} if the code is genuine for this email + product, else None.
    Does not check whether it has expired."""
    c = clean_code(code)
    if not c or len(c) > 200:
        return None
    try:
        raw = base64.b32decode(c + "=" * (-len(c) % 8))
    except Exception:
        return None
    if len(raw) != 68:
        return None
    data, sig = raw[:4], raw[4:]
    ver, tier, days = struct.unpack(">BBH", data)
    if ver != 1 or not ed25519_verify(public_key, _message(slug, email, data), sig):
        return None
    return {"tier": tier, "expires": (EPOCH + days * DAY) if days else 0}


# ─────────────────────────── local storage ───────────────────────────

def _machine_id() -> str:
    if sys.platform == "win32":
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                               winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0))
            return str(winreg.QueryValueEx(k, "MachineGuid")[0])
        except OSError:
            pass
    for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            with open(p) as f:
                return f.read().strip()
        except OSError:
            pass
    import uuid
    return str(uuid.getnode())


class _Store:
    """A small JSON record kept in the registry (Windows) and in a hidden file, sealed with an HMAC."""

    def __init__(self, vendor: str, slug: str):
        self.vendor, self.slug = vendor, slug
        self._key = hashlib.sha256(f"silm|{vendor}|{slug}|{_machine_id()}".encode()).digest()
        tag = hashlib.sha256(f"{vendor}/{slug}".encode()).hexdigest()[:16]
        if sys.platform == "win32":
            base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        else:
            base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
        self._file = os.path.join(base, vendor, f".{tag}.dat")
        self._reg = rf"Software\{vendor}\Licensing"
        self._regname = tag

    def _seal(self, rec: dict) -> str:
        body = json.dumps(rec, sort_keys=True, separators=(",", ":"))
        mac = hmac.new(self._key, body.encode(), hashlib.sha256).hexdigest()
        return base64.b64encode(json.dumps({"b": body, "m": mac}).encode()).decode()

    def _open(self, blob):
        """None = nothing stored, False = tampered, dict = good."""
        if not blob:
            return None
        try:
            env = json.loads(base64.b64decode(blob))
            mac = hmac.new(self._key, env["b"].encode(), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(mac, env["m"]):
                return False
            return json.loads(env["b"])
        except Exception:
            return False

    def _read_reg(self):
        if sys.platform != "win32":
            return None
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self._reg) as k:
                return winreg.QueryValueEx(k, self._regname)[0]
        except OSError:
            return None

    def _read_file(self):
        try:
            with open(self._file, "r", encoding="ascii") as f:
                return f.read().strip()
        except OSError:
            return None

    def load(self):
        """Merge both copies. Returns (record, tampered)."""
        recs = [self._open(self._read_reg()), self._open(self._read_file())]
        tampered = any(r is False for r in recs)
        good = [r for r in recs if isinstance(r, dict)]
        if not good:
            return {}, tampered
        rec = dict(good[0])
        for r in good[1:]:
            # The earliest first-run and latest last-seen win, so deleting one copy doesn't help.
            for k, v in r.items():
                if k == "first_run":
                    rec[k] = min(rec.get(k, v), v)
                elif k == "last_seen":
                    rec[k] = max(rec.get(k, v), v)
                else:
                    rec.setdefault(k, v)
        return rec, tampered

    def save(self, rec: dict):
        blob = self._seal(rec)
        if sys.platform == "win32":
            try:
                import winreg
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self._reg) as k:
                    winreg.SetValueEx(k, self._regname, 0, winreg.REG_SZ, blob)
            except OSError:
                pass
        try:
            os.makedirs(os.path.dirname(self._file), exist_ok=True)
            tmp = self._file + ".tmp"
            with open(tmp, "w", encoding="ascii") as f:
                f.write(blob)
            os.replace(tmp, self._file)
            if sys.platform == "win32":
                try:
                    import ctypes
                    ctypes.windll.kernel32.SetFileAttributesW(self._file, 0x2)  # hidden
                except Exception:
                    pass
        except OSError:
            pass


# ─────────────────────────── public API ───────────────────────────

@dataclass
class LicenseStatus:
    state: str                 # "licensed" | "trial" | "trial_expired" | "license_expired"
    allowed: bool              # may the app run its full features right now?
    days_left: int = 0         # trial days left, or days until a timed license ends (-1 = never)
    email: str = ""
    tier: int = 0
    tier_name: str = ""
    expires: int = 0           # unix time the license ends (0 = lifetime)
    message: str = ""          # one line you can show the user

    @property
    def licensed(self) -> bool:
        return self.state == "licensed"


class LicenseManager:
    def __init__(self, product_slug: str, public_key: str, *, server_url: str = "", trial_days: int = 30,
                 vendor: str = "SI", tiers: dict | None = None, buy_url: str = "", buy_label: str = "Buy a license",
                 recheck_days: int = 14,
                 timeout: float = 8.0):
        self.slug = normalize_slug(product_slug)
        self.public_key = base64.b64decode(public_key)
        if len(self.public_key) != 32:
            raise ValueError("PUBLIC_KEY must be the 32-byte base64 key from SI Licenses > Settings & Keys")
        self.server_url = server_url.rstrip("/") + "/" if server_url else ""
        self.trial_days = int(trial_days)
        self.tiers = tiers or {}
        self.buy_url = buy_url
        self.buy_label = buy_label
        self.recheck_days = recheck_days
        self.timeout = timeout
        self._store = _Store(vendor, self.slug)
        self._lock = threading.Lock()

    # ---------- reading ----------

    def _now_and_record(self):
        rec, tampered = self._store.load()
        now = int(time.time())
        changed = False
        if not rec.get("first_run"):
            rec["first_run"] = now
            changed = True
        last = int(rec.get("last_seen", 0))
        if last and now < last - DAY:
            rec["rolled_back"] = True      # clock was set back by more than a day
            changed = True
            eff_now = last
        else:
            eff_now = now
            if now > last:
                rec["last_seen"] = now
                changed = True
        if tampered:
            rec["tampered"] = True
            changed = True
        if changed:
            self._store.save(rec)
        return eff_now, rec

    def tier_name(self, tier: int) -> str:
        return self.tiers.get(tier, f"Edition {tier}" if tier else "")

    def status(self) -> LicenseStatus:
        with self._lock:
            now, rec = self._now_and_record()
        email, code = rec.get("email", ""), rec.get("code", "")
        if email and code and not rec.get("revoked"):
            info = verify_code(self.public_key, self.slug, email, code)
            if info:
                exp = info["expires"]
                tn = self.tier_name(info["tier"])
                if exp and now >= exp + DAY:
                    return LicenseStatus("license_expired", False, 0, email, info["tier"], tn, exp,
                                         "Your license has expired. Renew to keep using all features.")
                left = -1 if not exp else max(0, (exp + DAY - now) // DAY)
                msg = f"Registered to {email}" + (f" — {tn}" if tn else "")
                if exp:
                    msg += f" (until {time.strftime('%Y-%m-%d', time.gmtime(exp))})"
                return LicenseStatus("licensed", True, left, email, info["tier"], tn, exp, msg)

        if rec.get("tampered") or rec.get("rolled_back"):
            return LicenseStatus("trial_expired", False, 0, message="The trial has ended. Please register to continue.")
        used = max(0, now - int(rec["first_run"]))
        left = self.trial_days - used // DAY
        if left > 0:
            return LicenseStatus("trial", True, left,
                                 message=f"Trial: {left} day{'s' if left != 1 else ''} left. Register to keep using it.")
        return LicenseStatus("trial_expired", False, 0, message="The 30-day trial has ended. Please register to continue."
                             if self.trial_days == 30 else "The trial has ended. Please register to continue.")

    # ---------- registering ----------

    def activate(self, email: str, code: str, online: bool = True) -> tuple[bool, str]:
        """Check and store a code. Works offline; if the server is reachable it can refuse a revoked code."""
        email = normalize_email(email)
        info = verify_code(self.public_key, self.slug, email, code)
        if not info:
            return False, ("That code doesn't match this email address. Use the exact email the code was sent to, "
                           "and copy the whole code.")
        if info["expires"] and time.time() >= info["expires"] + DAY:
            return False, "That code has expired. Renew your license to get a new one."
        if online and self.server_url:
            res = self._post("silm/v1/activate", {"product": self.slug, "email": email, "key": clean_code(code)})
            if res and res.get("valid") is False and res.get("reason") in ("revoked", "expired"):
                return False, "That code has been revoked." if res["reason"] == "revoked" else "That code has expired."
        with self._lock:
            rec, _ = self._store.load()
            rec.update({"email": email, "code": format_code(clean_code(code)), "checked": int(time.time())})
            for k in ("revoked", "tampered", "rolled_back"):
                rec.pop(k, None)
            rec.setdefault("first_run", int(time.time()))
            self._store.save(rec)
        return True, "Thank you for registering!"

    def deactivate(self):
        with self._lock:
            rec, _ = self._store.load()
            for k in ("email", "code", "checked", "revoked"):
                rec.pop(k, None)
            self._store.save(rec)

    def recheck_in_background(self):
        """Every `recheck_days`, quietly ask the server whether the stored code was revoked.
        Never blocks and never fails the app when offline; a revoked code stops working on the next start."""
        if not self.server_url:
            return
        rec, _ = self._store.load()
        if not rec.get("code") or time.time() - int(rec.get("checked", 0)) < self.recheck_days * DAY:
            return

        def run():
            res = self._post("silm/v1/activate", {"product": self.slug, "email": rec["email"], "key": clean_code(rec["code"])})
            if res is None:
                return
            with self._lock:
                r, _ = self._store.load()
                if r.get("code") != rec["code"]:
                    return
                r["checked"] = int(time.time())
                if res.get("valid") is False and res.get("reason") == "revoked":
                    r["revoked"] = True
                self._store.save(r)

        threading.Thread(target=run, daemon=True).start()

    def request_license(self, name: str, email: str, message: str = "") -> tuple[bool, str]:
        res = self._post("silm/v1/request", {"product": self.slug, "name": name, "email": email, "message": message})
        if res is None:
            return False, "Couldn't reach the license server. Check your internet connection and try again."
        return bool(res.get("ok")), res.get("message", "")

    def resend_codes(self, email: str) -> tuple[bool, str]:
        res = self._post("silm/v1/resend", {"product": self.slug, "email": email})
        if res is None:
            return False, "Couldn't reach the license server. Check your internet connection and try again."
        return bool(res.get("ok")), res.get("message", "")

    # ---------- http ----------

    def _post(self, path: str, data: dict):
        """JSON POST; returns the decoded body (also for 4xx answers) or None when offline."""
        if not self.server_url:
            return None
        req = urllib.request.Request(self.server_url + "wp-json/" + path, data=json.dumps(data).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": f"silicense/{__version__}"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                return json.loads(e.read().decode() or "{}")
            except Exception:
                return None
        except Exception:
            return None
