"""SSH helpers for turning the HTTP service on/off on a Haivision Makito.

Kept separate from the GUI so it can be tested without a display.
"""
import base64
import datetime
import hashlib
import ipaddress
import json
import os
import re
import ssl
import socket
import subprocess
import sys
import threading
import time

import paramiko

# Text in the CLI output that usually means a command was rejected.
ERROR_PATTERNS = re.compile(
    r"(unknown command|invalid|not found|error|denied|usage:)", re.IGNORECASE
)


# A question the CLI may ask before acting. Makito X asks e.g.
#   "Are you sure you want to do this? (y,N):"
# so accept (y/n) (y,N) [Y/n] (yes/no) etc., or a line ending in "are you sure?".
CONFIRM_PATTERN = re.compile(
    r"([(\[]\s*y(es)?\s*[/,|]\s*n(o)?\s*[)\]]\s*[:?]?|are you sure[^\n]*\?|continue\s*\?)\s*$",
    re.IGNORECASE)


class MakitoError(Exception):
    pass


class HostKeyChanged(MakitoError):
    """The device's SSH key is different from the one saved on first connect."""

    def __init__(self, host, old_fp, new_fp, key_type):
        self.host, self.old_fp, self.new_fp, self.key_type = host, old_fp, new_fp, key_type
        super().__init__(
            f"WARNING: the SSH host key for {host} has CHANGED.\n\n"
            f"Saved:   {old_fp}\nNow:     {new_fp}\n\n"
            "This happens if the unit was replaced, factory reset or re-imaged - "
            "or if something is intercepting the connection.")


def fingerprint(key):
    """SHA256 fingerprint in the same format PuTTY / OpenSSH show."""
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


class HostKeyStore:
    """Remembers each device's SSH key the first time (like PuTTY's cache)."""

    def __init__(self, path):
        self.path = path
        try:
            with open(path, encoding="utf-8") as f:
                self.keys = json.load(f)
        except (OSError, ValueError):
            self.keys = {}

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.keys, f, indent=2)
        except OSError:
            pass

    def check(self, host, key, log=print):
        fp = fingerprint(key)
        saved = self.keys.get(host)
        if saved is None:
            self.keys[host] = {"type": key.get_name(), "fingerprint": fp}
            self.save()
            log(f"First connection - saved the host key ({key.get_name()} {fp}).")
        elif saved["fingerprint"] != fp:
            raise HostKeyChanged(host, saved["fingerprint"], fp, key.get_name())

    def trust(self, host, key_type, fp):
        self.keys[host] = {"type": key_type, "fingerprint": fp}
        self.save()


# A line that looks like a CLI prompt, e.g. "admin@makito:~#", "Makito>", "$".
PROMPT_LIKE = re.compile(r"^\S.{0,60}[#>$%]$|^[#>$%]$")


def _read_until_prompt(chan, prompt, cmd="", timeout=60.0, idle_done=10.0):
    """Read the reply to a command.

    Stops when the prompt comes back (or any prompt-looking line), when the
    device asks a y/n question, or after `idle_done` seconds of silence.
    Returns (text, asked_confirm, finished_cleanly).
    """
    buf = ""
    start = last = time.time()
    while time.time() - start < timeout:
        if chan.recv_ready():
            data = chan.recv(65535)
            if not data:
                break
            buf += data.decode("utf-8", errors="replace").replace("\r", "")
            last = time.time()
            tail = buf.rstrip()
            last_line = (tail.splitlines() or [""])[-1].strip()
            if CONFIRM_PATTERN.search(tail):
                return buf, True, True
            if last_line and last_line != cmd.strip() and (
                    (prompt and last_line.endswith(prompt)) or PROMPT_LIKE.match(last_line)):
                return buf, False, True
        elif chan.closed:
            break
        else:
            if time.time() - last >= idle_done:
                return buf, False, True  # quiet for a while: treat as finished
            time.sleep(0.05)
    return buf, False, chan.closed


def _read_until_idle(chan, idle=1.0, timeout=15.0):
    """Read from an interactive shell until it stops sending data."""
    buf = b""
    start = last = time.time()
    while True:
        if chan.recv_ready():
            data = chan.recv(65535)
            if not data:
                break
            buf += data
            last = time.time()
        elif chan.closed or chan.exit_status_ready():
            break
        else:
            now = time.time()
            if buf and now - last >= idle:
                break
            if now - start >= timeout:
                break
            time.sleep(0.05)
    return buf.decode("utf-8", errors="replace").replace("\r", "")


def is_ip(text):
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


def resolve_ip(host):
    """IP address for an IP or DNS name. Raises MakitoError if the name is unknown."""
    if is_ip(host):
        return host
    try:
        return socket.gethostbyname(host)
    except OSError as exc:
        raise MakitoError(f'Could not find a device named "{host}" in DNS.') from exc


def reverse_dns(ip, timeout=3.0):
    """DNS name for an IP, or None.

    Only returns a name that this PC can also resolve back to the same IP,
    so the browser can actually open it.
    """
    result = {}

    def lookup():
        try:
            name = socket.gethostbyaddr(ip)[0].rstrip(".")
            ips = {ai[4][0] for ai in socket.getaddrinfo(name, None)}
            if name and name != ip and ip in ips:
                result["name"] = name
        except OSError:
            pass

    t = threading.Thread(target=lookup, daemon=True)  # lookups can hang; cap the wait
    t.start()
    t.join(timeout)
    return result.get("name")


def ping(host, timeout_ms=1000):
    """One ICMP ping using the system ping command. Returns True if it answered."""
    if sys.platform.startswith("win"):
        cmd = ["ping", "-n", "1", "-w", str(timeout_ms), host]
        flags = 0x08000000  # CREATE_NO_WINDOW - no console flash
    elif sys.platform == "darwin":
        cmd = ["ping", "-c", "1", "-W", str(timeout_ms), host]  # macOS: -W is milliseconds
        flags = 0
    else:
        cmd = ["ping", "-c", "1", "-W", str(max(1, timeout_ms // 1000)), host]
        flags = 0
    try:
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=timeout_ms / 1000 + 3, creationflags=flags)
        return r.returncode == 0
    except Exception:
        return False


def ping_stats(host, count=4, timeout_ms=1000):
    """Ping a few times. Returns {"avg_ms", "loss_pct", "ttl", "hops"} (values may be None).

    hops is estimated from the reply TTL: Makito units start at 64, so a reply
    with TTL 61 crossed 3 routers.
    """
    if sys.platform.startswith("win"):
        cmd = ["ping", "-n", str(count), "-w", str(timeout_ms), host]
        flags = 0x08000000  # CREATE_NO_WINDOW
    elif sys.platform == "darwin":
        cmd = ["ping", "-c", str(count), "-W", str(timeout_ms), host]  # -W in milliseconds
        flags = 0
    else:
        cmd = ["ping", "-c", str(count), "-W", str(max(1, timeout_ms // 1000)), host]
        flags = 0
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, creationflags=flags,
                             timeout=count * (timeout_ms / 1000 + 1) + 5).stdout
    except Exception:
        return {"avg_ms": None, "loss_pct": None, "ttl": None, "hops": None}
    return parse_ping(out, count)


def parse_ping(out, count=4):
    times, ttls = [], []
    for line in out.splitlines():
        t = re.search(r"time\s*[=<]\s*([\d.]+)\s*ms", line, re.IGNORECASE)
        ttl = re.search(r"ttl\s*=\s*(\d+)", line, re.IGNORECASE)
        if t and ttl:
            times.append(float(t.group(1)))
            ttls.append(int(ttl.group(1)))
    loss = None
    m = re.search(r"\((\d+)% loss\)|(\d+(?:\.\d+)?)% packet loss", out)
    if m:
        loss = float(m.group(1) or m.group(2))
    elif count:
        loss = 100.0 * (count - len(times)) / count
    ttl = max(ttls) if ttls else None
    hops = None
    if ttl is not None:
        start = next(s for s in (64, 128, 255) if ttl <= s)  # usual starting TTLs
        hops = start - ttl
    avg = round(sum(times) / len(times), 1) if times else None
    return {"avg_ms": avg, "loss_pct": loss, "ttl": ttl, "hops": hops}


def cert_info(host, port=443, timeout=5.0):
    """Read the device's HTTPS certificate (without trusting it) and its expiry.

    Returns a dict, or None if nothing answers on the port.
    """
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # we only want to read it, not trust it
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                der = tls.getpeercert(binary_form=True)
    except (OSError, ssl.SSLError):
        return None
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    cert = x509.load_der_x509_certificate(der)
    try:
        not_after = cert.not_valid_after_utc
        not_before = cert.not_valid_before_utc
    except AttributeError:  # older cryptography versions
        not_after = cert.not_valid_after.replace(tzinfo=datetime.timezone.utc)
        not_before = cert.not_valid_before.replace(tzinfo=datetime.timezone.utc)

    def cn(name):
        attrs = name.get_attributes_for_oid(NameOID.COMMON_NAME)
        return attrs[0].value if attrs else name.rfc4514_string()

    now = datetime.datetime.now(datetime.timezone.utc)
    return {
        "subject": cn(cert.subject),
        "issuer": cn(cert.issuer),
        "self_signed": cert.subject == cert.issuer,
        "not_before": not_before,
        "not_after": not_after,
        "days_left": (not_after - now).days,
        "expired": now > not_after,
        "not_yet_valid": now < not_before,
    }


def describe_cert(c, warn_days=30):
    """One-line summary, and a level: ok | warn | bad | none."""
    if c is None:
        return "HTTPS certificate: not checked (HTTPS/port 443 not answering)", "none"
    when = c["not_after"].strftime("%Y-%m-%d")
    who = "self-signed" if c["self_signed"] else f"issued by {c['issuer']}"
    if c["expired"]:
        return f"HTTPS certificate: EXPIRED on {when} ({who})", "bad"
    if c["not_yet_valid"]:
        return f"HTTPS certificate: not valid until {c['not_before']:%Y-%m-%d} ({who})", "bad"
    level = "warn" if c["days_left"] <= warn_days else "ok"
    note = "  - RENEW SOON" if level == "warn" else ""
    return f"HTTPS certificate: valid until {when} ({c['days_left']} days, {who}){note}", level


def unreachable_message(host, port):
    if ping(host):
        return (f"{host} answers ping, but SSH (port {port}) is not reachable.\n"
                "Check that SSH is enabled on the Makito.")
    return (f"{host} is not reachable.\n"
            "Check the IP address and the network connection.")


class MakitoSession:
    """A logged-in interactive SSH shell on the Makito.

    Can stay open between commands - the Makito web server may stop when the
    SSH session that started it closes, so the app keeps this open while
    HTTP is on (like leaving a PuTTY window open).
    """

    def __init__(self, host, username, password, port=22, log=print, timeout=10.0,
                 host_keys=None):
        self.host, self.log, self.timeout = host, log, timeout
        self._lock = threading.Lock()   # one command at a time on this shell
        log(f"Connecting to {host}:{port} ...")
        try:
            sock = socket.create_connection((host, port), timeout=5)
        except OSError as exc:
            raise MakitoError(unreachable_message(host, port)) from exc

        transport = paramiko.Transport(sock)
        try:
            transport.banner_timeout = timeout
            transport.start_client(timeout=timeout)
            # Check the device's key before sending the password: the first key
            # seen is saved, and a different key later is refused.
            if host_keys is not None:
                host_keys.check(host, transport.get_remote_server_key(), log)
            try:
                transport.auth_password(username, password)
            except (paramiko.BadAuthenticationType, paramiko.AuthenticationException):
                # Some firmware only offers keyboard-interactive login.
                transport.auth_interactive(
                    username, lambda title, instr, prompts: [password] * len(prompts))
            if not transport.is_authenticated():
                raise paramiko.AuthenticationException()
        except HostKeyChanged:
            transport.close()
            raise
        except paramiko.AuthenticationException as exc:
            transport.close()
            raise MakitoError("Login failed - check the username and password.") from exc
        except (paramiko.SSHException, OSError) as exc:
            transport.close()
            raise MakitoError(f"SSH error talking to {host}: {exc}") from exc

        self.transport = transport
        log("Logged in.")
        try:
            transport.set_keepalive(30)  # keep long-lived sessions from timing out
            self.chan = transport.open_session(timeout=timeout)
            self.chan.get_pty(width=200, height=50)
            self.chan.invoke_shell()
            banner = _read_until_idle(self.chan, idle=1.0, timeout=timeout)
        except Exception as exc:
            self.close(quiet=True)
            raise MakitoError(f"SSH error talking to {host}: {exc}") from exc
        if banner.strip():
            log(banner.strip())
        # The last line the device printed is its prompt, e.g. "admin@makito:~$".
        lines = [l.strip() for l in banner.splitlines() if l.strip()]
        self.prompt = lines[-1] if lines else ""

    def alive(self):
        return (self.transport is not None and self.transport.is_active()
                and not self.chan.closed)

    def run(self, commands, check_errors=True, show=True):
        """Run each command, answering y/n questions.

        Raises MakitoError if a reply looks like an error (unless check_errors=False).
        show=False keeps the reply out of the log (it is still returned).
        """
        with self._lock:
            return self._run(commands, check_errors, show)

    def _run(self, commands, check_errors, show):
        output_all = []
        chan, prompt, log = self.chan, self.prompt, self.log
        for cmd in commands:
            log(f"> {cmd}")
            chan.send(cmd + "\n")
            out, asked, ok = _read_until_prompt(chan, prompt, cmd)
            answers = 0
            while asked and answers < 3:
                log(out.strip())
                log("> y   (answering the confirmation question)")
                chan.send("y\n")
                answers += 1
                more, asked, ok = _read_until_prompt(chan, prompt, "y")
                out += more
            if not ok:
                log("(warning: the device did not show its prompt again within 60 s)")
            # Drop the echoed command and the prompt line from the output.
            shown = [l for l in out.splitlines()
                     if l.strip() and l.strip() not in (cmd.strip(), prompt)
                     and not PROMPT_LIKE.match(l.strip())]
            out = "\n".join(shown).strip()
            if out and show:
                log(out)
            output_all.append(out)
            if check_errors and ERROR_PATTERNS.search(out):
                raise MakitoError(f'The device rejected "{cmd}". See the log for details.')
        return "\n".join(output_all)

    def close(self, quiet=False):
        if self.transport is None:
            return
        try:
            if not self.chan.closed:
                self.chan.send("exit\n")
                time.sleep(0.5)  # let the device process the logout cleanly
        except Exception:
            pass
        self.transport.close()
        self.transport = None
        if not quiet:
            self.log("Logged out of SSH.")


# ---- streams -------------------------------------------------------------
STREAM_COMMAND = "stream all get all"   # read-only; works on Makito decoders and encoders


def _num(text):
    """First number in a value like "73,092 kbps" or "43.774 ms" (None if none)."""
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", text or "")
    return float(m.group(0).replace(",", "")) if m else None


def parse_streams(text):
    """Parse `stream all get all` into a list of dicts.

    Each stream: {"id", "name", "config": {...}, "stats": {...}, "srt": {...}} plus
    convenience fields: address, port, encapsulation, mode, aes, latency, state,
    output, uptime, bitrate_kbps, lost, srt_lost, srt_dropped, rtt_ms,
    reconnections, last_error, health ("live" | "connecting" | "stopped" | "error").
    """
    streams, cur, section = [], None, None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        m = re.match(r"^(\s*)([^:]+?)\s*:\s*(.*)$", line)
        if not m:
            continue
        key, val = m.group(2).strip(), m.group(3).strip()
        if key == "Stream ID":
            cur = {"id": val, "name": "", "config": {}, "stats": {}, "srt": {}}
            streams.append(cur)
            section = None
            continue
        if cur is None:
            continue
        if val == "" and (key in ("Configuration", "Statistics") or re.match(r"SRT\b", key)):
            # decoders print "SRT :", encoders "SRT v1.3.2:" (or "SRT v:" if never connected)
            section = {"Configuration": "config", "Statistics": "stats"}.get(key, "srt")
            continue
        val = val.strip('"')
        if key == "Name" and section is None:
            cur["name"] = val
        elif section:
            cur[section][key] = val
    for st in streams:
        c, t, srt = st["config"], st["stats"], st["srt"]
        st.update({
            "address": c.get("Address", c.get("Destination Address", "")),
            "port": c.get("UDP Port", c.get("Port", "")),
            "encapsulation": c.get("Encapsulation", ""),
            "mode": c.get("Mode", ""),
            "aes": c.get("AES Encryption", ""),
            "latency": c.get("Latency", c.get("Added Latency", srt.get("Latency", ""))),
            "state": t.get("State", "").upper(),
            "output": t.get("Output", ""),
            "uptime": t.get("Up Time", ""),
            "bitrate_kbps": _num(t.get("Bitrate")),
            "lost": _num(t.get("MPEG2TS Lost Packets")),
            "srt_lost": _num(srt.get("Lost Packets")),
            "srt_dropped": _num(srt.get("Dropped Packets")),
            "srt_resent": _num(srt.get("Resent Packets")),
            "rtt_ms": _num(srt.get("RTT")),
            "reconnections": _num(srt.get("Reconnections")),
            "last_error": t.get("Last Error", ""),
            "error_when": t.get("Occurred", ""),
        })
        state = st["state"]
        if state in ("STOPPED", "", "DISABLED"):
            st["health"] = "stopped"
        elif state in ("CONNECTING", "LISTENING", "RECONNECTING", "WAITING"):
            st["health"] = "connecting"
        elif "ERROR" in state or "FAIL" in state:
            st["health"] = "error"
        elif (st["bitrate_kbps"] or 0) > 0:
            st["health"] = "live"
        else:
            st["health"] = "connecting"  # running but no data flowing
    return streams


def stream_summary(streams):
    """(short text, level) for a device's streams; level: ok | warn | bad | idle | none."""
    if not streams:
        return "", "none"
    live = sum(1 for s in streams if s["health"] == "live")
    trouble = [s for s in streams if s["health"] in ("connecting", "error")]
    if trouble:
        word = "error" if any(s["health"] == "error" for s in trouble) else "connecting"
        return f"{len(trouble)} {word}", "bad" if word == "error" else "warn"
    if live:
        rate = sum(s["bitrate_kbps"] or 0 for s in streams if s["health"] == "live")
        return (f"{live} live · {rate / 1000:.1f} Mb/s" if rate else f"{live} live"), "ok"
    return "stopped", "idle"


VIDENC_COMMAND = "videnc all get all"   # encoders only; decoders answer "command not found"


def parse_encoders(text):
    """Parse `videnc <n|all> get all` into a list of video-encoder dicts.

    Each: {"id", "name", "config", "stats"} plus input, input_present, input_format,
    resolution, state, uptime, fps, bitrate_kbps, dropped, resets, load, cc,
    health ("ok" | "no_input" | "stopped" | "error").
    """
    encs, cur, section = [], None, None
    for raw in text.splitlines():
        m = re.match(r"^(\s*)([^:]+?)\s*:\s*(.*)$", raw.rstrip())
        if not m:
            continue
        key, val = m.group(2).strip(), m.group(3).strip()
        if key == "Encoder ID":
            cur = {"id": val, "name": "", "config": {}, "stats": {}}
            encs.append(cur)
            section = None
            continue
        if cur is None:
            continue
        if val == "" and key in ("Configuration", "Statistics"):
            section = "config" if key == "Configuration" else "stats"
            continue
        val = val.strip('"')
        if key == "Name" and section is None:
            cur["name"] = val
        elif section:
            cur[section][key] = val
    for e in encs:
        c, t = e["config"], e["stats"]
        load = _num(t.get("Encoder Load"))
        e.update({
            "input": c.get("Video Input", ""),
            "input_present": t.get("Input Present", "").lower().startswith("y"),
            "input_format": t.get("Input Format", ""),
            "resolution": t.get("Output Resolution", c.get("Output Resolution", "")),
            "state": t.get("State", "").upper(),
            "uptime": t.get("Up Time", ""),
            "fps": _num(t.get("Encoded Frame Rate")),
            "bitrate_kbps": _num(t.get("Encoded Bitrate")),
            "dropped": _num(t.get("Dropped Frames")),
            "resets": _num(t.get("Encoder Resets")),
            "load": load,
            "cc": t.get("Closed Captioning", ""),
        })
        state = e["state"]
        if state in ("STOPPED", "", "DISABLED", "IDLE"):
            e["health"] = "stopped"
        elif "ERROR" in state or "FAIL" in state:
            e["health"] = "error"
        elif not e["input_present"]:
            e["health"] = "no_input"
        else:
            e["health"] = "ok"
    return encs


VIDDEC_COMMAND = "viddec all get all"   # decoders; encoders answer "command not found"

# Field names differ between firmware versions, so each value is looked up under
# several likely names (first match wins).
_DEC_FIELDS = {
    "input": ("Stream", "Input Stream", "Source", "Input", "Stream ID"),
    "state": ("State", "Status", "Decoder State"),
    "format": ("Input Format", "Video Format", "Stream Format", "Format", "Codec"),
    "resolution": ("Output Resolution", "Resolution", "Display Resolution", "Output Format"),
    "fps": ("Output Frame Rate", "Frame Rate", "Decoded Frame Rate", "Display Frame Rate"),
    "bitrate": ("Bitrate", "Input Bitrate", "Video Bitrate", "Received Bitrate"),
    "dropped": ("Dropped Frames", "Skipped Frames", "Frames Dropped"),
    "uptime": ("Up Time", "Uptime"),
    "buffer": ("Buffering", "Buffer Level", "Latency"),
}


def parse_decoders(text):
    """Parse `viddec <n|all> get all` (video decoders) into a list of dicts.

    Built like the encoder parser, but the field names are matched loosely because they
    have not been checked against every firmware. Each: id, name, input, state, format,
    resolution, fps, bitrate_kbps, dropped, uptime, buffer, config, stats, and
    health ("ok" | "no_input" | "stopped" | "error").
    """
    decs, cur, section = [], None, None
    for raw in text.splitlines():
        m = re.match(r"^(\s*)([^:]+?)\s*:\s*(.*)$", raw.rstrip())
        if not m:
            continue
        indent, key, val = m.group(1), m.group(2).strip(), m.group(3).strip()
        if not indent and re.fullmatch(r"(Video )?Decoder ID|ID", key):
            cur = {"id": val, "name": "", "config": {}, "stats": {}}
            decs.append(cur)
            section = None
            continue
        if cur is None:
            continue
        if val == "" and key in ("Configuration", "Statistics", "Status"):
            section = "config" if key == "Configuration" else "stats"
            continue
        val = val.strip('"')
        if key == "Name" and section is None:
            cur["name"] = val
        else:
            cur[section or "config"][key] = val

    def pick(d, field):
        for name in _DEC_FIELDS[field]:
            for where in (d["stats"], d["config"]):
                if where.get(name):
                    return where[name]
        return ""

    for d in decs:
        d.update({f: pick(d, f) for f in _DEC_FIELDS})
        d["state"] = d["state"].upper()
        d["bitrate_kbps"] = _num(d.pop("bitrate"))
        d["fps"] = _num(d["fps"])
        d["dropped"] = _num(d["dropped"])
        st = d["state"]
        if st in ("STOPPED", "", "DISABLED", "IDLE"):
            d["health"] = "stopped"
        elif "ERROR" in st or "FAIL" in st:
            d["health"] = "error"
        elif any(w in st for w in ("WAIT", "NO SIGNAL", "NO STREAM", "NO INPUT", "STARVED",
                                   "BUFFERING", "STARTING", "UNDERRUN")):
            d["health"] = "no_input"
        else:
            d["health"] = "ok"
    return decs


def config_only(text):
    """Drop the Statistics blocks (counters, up times) from `... get all` output, leaving
    the settings, so two backups taken at different times compare cleanly."""
    out, skip = [], None
    for line in text.splitlines():
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()
        if skip is not None:
            if stripped and indent <= skip:
                skip = None
            else:
                continue
        if re.fullmatch(r"(Statistics|Status)\s*:", stripped):
            skip = indent
            continue
        out.append(line.rstrip())
    return "\n".join(out).strip() + "\n"


# Lines of "haiversion" output worth showing so the tech can confirm the box.
INFO_KEYS = re.compile(r"(card type|part number|serial|firmware|version|build|product|model)",
                       re.IGNORECASE)


def device_info_lines(text, limit=8):
    """Pick the interesting lines (model, part number, serial, firmware) from haiversion."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    picked = [l for l in lines if INFO_KEYS.search(l) and not PROMPT_LIKE.match(l)]
    return picked[:limit] if picked else lines[:limit]


def run_commands(host, username, password, commands, port=22, log=print,
                 timeout=10.0, host_keys=None):
    """Log in, run the commands, log out. Returns the combined output."""
    session = MakitoSession(host, username, password, port, log, timeout, host_keys)
    try:
        return session.run(commands)
    finally:
        session.close()


def port_open(host, port, timeout=2.0):
    """True if a TCP port accepts a connection."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_port_closed(host, port=80, timeout=20.0):
    """Wait until a TCP port stops accepting connections. Returns True if it did."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection((host, port), timeout=2):
                pass
            time.sleep(1)
        except OSError:
            return True
    return False


def wait_for_port(host, port=80, timeout=20.0):
    """Wait until a TCP port accepts connections. Returns True if it did."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection((host, port), timeout=2):
                return True
        except OSError:
            time.sleep(1)
    return False
