"""Windows helpers: saved passwords, pop-up notifications and the log file.

Everything here fails quietly - the app keeps working if a feature is
unavailable (e.g. no Credential Manager when testing on Linux).
"""
import datetime
import getpass
import os
import socket
import subprocess
import sys

SERVICE = "MakitoHelper"  # name shown in Windows Credential Manager
_keyring = None


def _kr():
    """The keyring module, set up to use Windows Credential Manager / macOS Keychain directly."""
    global _keyring
    if _keyring is None:
        import keyring
        if sys.platform.startswith("win"):
            from keyring.backends import Windows
            keyring.set_keyring(Windows.WinVaultKeyring())
        elif sys.platform == "darwin":
            from keyring.backends import macOS
            keyring.set_keyring(macOS.Keyring())
        _keyring = keyring
    return _keyring


def _key(ip, user):
    return f"{user}@{ip}"


def get_password(ip, user):
    try:
        return _kr().get_password(SERVICE, _key(ip, user))
    except Exception:
        return None


def save_password(ip, user, password):
    try:
        _kr().set_password(SERVICE, _key(ip, user), password)
        return True
    except Exception:
        return False


def delete_password(ip, user):
    try:
        _kr().delete_password(SERVICE, _key(ip, user))
    except Exception:
        pass


def notify(title, message):
    """Show a Windows / macOS notification. Non-blocking."""
    if sys.platform == "darwin":
        esc = lambda t: t.replace("\\", "\\\\").replace('"', '\\"')
        try:
            subprocess.Popen(["osascript", "-e", f'display notification "{esc(message)}" '
                                                  f'with title "{esc(title)}"'],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        return
    if not sys.platform.startswith("win"):
        return
    q = lambda t: t.replace("'", "''")  # PowerShell single-quote escaping
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing;"
        "$n = New-Object System.Windows.Forms.NotifyIcon;"
        "$n.Icon = [System.Drawing.SystemIcons]::Information;"
        f"$n.BalloonTipTitle = '{q(title)}'; $n.BalloonTipText = '{q(message)}';"
        "$n.Visible = $true; $n.ShowBalloonTip(15000); Start-Sleep -Seconds 16; $n.Dispose()"
    )
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", script],
            creationflags=0x08000000,  # CREATE_NO_WINDOW
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def who():
    """Windows user and computer name, for the log."""
    try:
        user = getpass.getuser()
    except Exception:
        user = os.environ.get("USERNAME", "unknown")
    return f"{user} on {socket.gethostname()}"


class LogFile:
    """Appends to logs/MakitoHelper_YYYY-MM-DD.log next to the exe."""

    def __init__(self, base_dir):
        self.dir = os.path.join(base_dir, "logs")

    def path(self):
        return os.path.join(self.dir, f"MakitoHelper_{datetime.date.today():%Y-%m-%d}.log")

    def write(self, line):
        try:
            os.makedirs(self.dir, exist_ok=True)
            with open(self.path(), "a", encoding="utf-8") as f:
                f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  {line}\n")
        except OSError:
            pass  # read-only folder etc. - not fatal
