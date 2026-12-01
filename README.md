# Makito Helper

A small Windows app that turns on the web interface of a Haivision Makito, opens it, and turns it off again when you're done.

![Makito Helper window](release/screenshot.png)

## How it works

1. Pick a recent device from the dropdown (the last 10 are remembered, shown as `IP — nickname — DNS name`) or type an IP or DNS name. The DNS name shows under the box; the nickname, username and saved password are filled in. Optionally type a **nickname** (e.g. "Studio B encoder").
2. Click **Enable HTTP & Open Web UI**. The app:
   - checks the Makito is reachable (with a clear message if it isn't)
   - logs in over SSH, runs `haiversion` and shows the model, part number, serial number and firmware in the log so you can confirm it's the right box
   - runs `service http start`
   - looks up the device's DNS name and remembers it (shown in the recent list)
   - waits up to 60 s for the web server to answer, then opens `http://<ip>/` in your browser
   - **stays logged in** while HTTP is on (the Makito web server can stop when the SSH session that started it closes, just like closing a PuTTY window)
   Repeat for more devices - each one you enable gets its own row in **Active Devices** (with its own SSH session and auto-off countdown), and they don't wait for each other.
3. When you're done, click **Disable** on a device's row (or **Disconnect & Disable HTTP** for the device in the form, or **Disable All**). The app uses the open SSH session (or logs in again if it dropped), runs `service http stop` (answering "yes" if the device asks to confirm), and checks that port 80 really closed. The app stays open.

Other controls:

| Control | What it does |
|---|---|
| **Auto-off** | Turns the web interface off automatically after 15 min, 30 min (default), 1 or 2 hours. A countdown shows in the status line, and a Windows notification pops up when it fires. Set to *Off* to disable. |
| **Remember password** | Saves each device's password in Windows Credential Manager (under "MakitoHelper"), never in the settings file. Untick to delete all saved passwords. |
| **Check All Devices** | Checks every saved device at once - HTTP left on, ping, hops and certificate expiry - and warns about units left on by someone else and certificates that are expired or expiring. |
| **Check Status** | Checks the device in the form from your PC: HTTP / HTTPS / SSH ports, **ping** time and packet loss, **hop count** (estimated from the reply TTL - Makito units start at 64), and the **HTTPS certificate** expiry (warns within 30 days, red if expired). Results also show in Device Info. Changes nothing on the device. |
| **Groups** | Pick a group and click **Enable Group** / **Disable Group** to switch all its encoders and decoders at once (pages aren't opened automatically - use each row's **Open**). **Edit...** creates, changes or deletes groups. *All encoders (auto)* and *All decoders (auto)* are built from each device's card type. Saved passwords are used; you're asked for any that are missing. |
| **Active Devices** | One row per device with HTTP on: status dot, auto-off countdown, **Open** (reopen its web page) and **Disable**. Click a device's name to load it into the form. |
| **Disable All** | Turns HTTP off on every active device at once. |
| **✕** next to the IP | Removes that IP from the recent list. |

If you close the window while devices are active, the app asks whether to turn them all off first.

The **Device Info** section shows the model, part number, serial number and firmware read from the selected device (saved from the last connect). The **Activity Log** section shows everything the device prints; it starts collapsed and opens automatically on an error. Click either heading to expand or collapse it.

Everything the devices print shows up in the activity log, each line tagged with the device's nickname, DNS name or IP. The log is also saved to `logs\MakitoHelper_YYYY-MM-DD.log` next to the exe, including which Windows user enabled or disabled HTTP on which device and when.

## Getting the .exe

- **From GitHub (recommended):** open the repository's **Releases** page and download `MakitoHelper.exe` from the latest release.
- **Latest development build:** `release/MakitoHelper.exe` on the branch, or the `MakitoHelper` artifact of a *Build Windows exe* run on the Actions tab.
- **Build it yourself on Windows:** install Python 3.10+ and run `build.bat`. The file ends up at `dist\MakitoHelper.exe`.
- **Run from source:** `pip install -r requirements.txt` then `python makito_helper.py`.

## Settings

The app saves `makito_helper.json` next to the exe (or in `%APPDATA%\MakitoHelper` if that folder is read-only). It stores the last 10 devices with their DNS name, nickname, username and device info, your groups and options - **never passwords**. You can edit it to change:

| Key | Default | Meaning |
|---|---|---|
| `http_on_commands` | `["service http start"]` | CLI commands run to turn HTTP on |
| `http_off_commands` | `["service http stop"]` | CLI commands run to turn HTTP off |
| `ssh_port` | `22` | SSH port |
| `web_url` | `http://{ip}/` | Page opened in the browser |
| `info_command` | `haiversion` | Read-only command whose model/serial/firmware lines are logged on connect (`""` to skip) |
| `cert_warn_days` | `30` | Warn when the HTTPS certificate expires within this many days |

If your firmware uses different commands (for example, if it needs `service http enable` as well), add them to the lists.

## Notes

- The SSH host key of each device is saved on first connect and checked every time after (see below).
- If a command's output contains words like `unknown command`, `invalid` or `error`, the app stops and shows the message.

## For IT / security reviewers

- **SSH host keys** are checked like PuTTY does: the first key seen for each device is saved (`known_hosts.json`) and the password is only sent if later connections present the same key. If a key changes, the app shows both fingerprints and asks before continuing; the decision is logged.
- **Passwords** are stored only in Windows Credential Manager (entries named `MakitoHelper`), never in files. Untick *Remember password* to delete them.
- **Where files go:** settings, logs and saved host keys are kept next to the exe when that folder is writable (portable use). If it isn't (e.g. installed under Program Files) they go to `%APPDATA%\MakitoHelper`.
- **Audit log:** `logs\MakitoHelper_YYYY-MM-DD.log` records which Windows user enabled or disabled HTTP on which device and when.
- **Network use:** SSH (22) to the devices, TCP checks of ports 80/443, ICMP ping, and a TLS handshake on 443 to read the certificate (it is read, not trusted). Nothing else.
- **Version:** shown in the title bar and in the exe's *Properties > Details*.

## Releases

Bump `__version__` in `version.py` and commit to `main`. Then either push a matching tag (`git tag v1.1.0 && git push origin v1.1.0`) or create a release on GitHub (*Releases > Draft a new release*, new tag `v1.1.0` on `main`, *Publish*). GitHub Actions builds the exe and attaches it to the release.

### Code signing

The build signs the exe automatically when the repository has two secrets (*Settings > Secrets and variables > Actions*):

- `SIGNING_CERT_PFX_BASE64` - your code-signing certificate (.pfx) encoded as base64 (PowerShell: `[Convert]::ToBase64String([IO.File]::ReadAllBytes("cert.pfx"))`)
- `SIGNING_CERT_PASSWORD` - the .pfx password

Without them the exe is built unsigned (Windows SmartScreen may warn on first run).
