"""SSH helpers for turning the HTTP service on/off on a Haivision Makito.

Kept separate from the GUI so it can be tested without a display.
"""
import re
import socket
import time

import paramiko

# Text in the CLI output that usually means a command was rejected.
ERROR_PATTERNS = re.compile(
    r"(unknown command|invalid|not found|error|denied|usage:)", re.IGNORECASE
)


class MakitoError(Exception):
    pass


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
    return buf.decode("utf-8", errors="replace")


def run_commands(host, username, password, commands, port=22, log=print,
                 timeout=10.0):
    """SSH into the device, log in, and run each command in an interactive shell.

    Returns the combined output. Raises MakitoError on connection/login problems
    or if a command's output looks like an error.
    """
    log(f"Connecting to {host}:{port} ...")
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except (socket.timeout, TimeoutError) as exc:
        raise MakitoError(f"Timed out connecting to {host}:{port}.") from exc
    except OSError as exc:
        raise MakitoError(f"Could not connect to {host}:{port}: {exc}") from exc

    transport = paramiko.Transport(sock)
    try:
        transport.banner_timeout = timeout
        transport.start_client(timeout=timeout)
        # Makito units are on private networks with self-generated host keys,
        # so the host key is accepted without checking.
        try:
            transport.auth_password(username, password)
        except (paramiko.BadAuthenticationType, paramiko.AuthenticationException):
            # Some firmware only offers keyboard-interactive login.
            transport.auth_interactive(
                username, lambda title, instr, prompts: [password] * len(prompts)
            )
        if not transport.is_authenticated():
            raise paramiko.AuthenticationException()
    except paramiko.AuthenticationException as exc:
        transport.close()
        raise MakitoError("Login failed - check the username and password.") from exc
    except (paramiko.SSHException, OSError) as exc:
        transport.close()
        raise MakitoError(f"SSH error talking to {host}: {exc}") from exc

    log("Logged in.")
    output_all = []
    try:
        chan = transport.open_session(timeout=timeout)
        chan.get_pty(width=200, height=50)
        chan.invoke_shell()
        banner = _read_until_idle(chan, idle=1.0, timeout=timeout)
        if banner.strip():
            log(banner.strip())
        for cmd in commands:
            log(f"> {cmd}")
            chan.send(cmd + "\n")
            out = _read_until_idle(chan, idle=1.5, timeout=30.0)
            # Drop the echoed command line from the output.
            lines = [l for l in out.splitlines() if l.strip() != cmd.strip()]
            out = "\n".join(lines).strip()
            if out:
                log(out)
            output_all.append(out)
            if ERROR_PATTERNS.search(out):
                raise MakitoError(
                    f'The device rejected "{cmd}". See the log for details.'
                )
        try:
            chan.send("exit\n")
        except Exception:
            pass
    finally:
        transport.close()
        log("Disconnected.")
    return "\n".join(output_all)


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
