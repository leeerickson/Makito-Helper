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
| **Check All Devices** | Checks HTTP on all saved devices at once and warns if any were left on. |
| **Check Status** | Checks from your PC whether HTTP (port 80) and SSH answer. Changes nothing on the device. |
| **Active Devices** | One row per device with HTTP on: status dot, auto-off countdown, **Open** (reopen its web page) and **Disable**. Click a device's name to load it into the form. |
| **Disable All** | Turns HTTP off on every active device at once. |
| **✕** next to the IP | Removes that IP from the recent list. |

If you close the window while devices are active, the app asks whether to turn them all off first.

The **Device Info** section shows the model, part number, serial number and firmware read from the selected device (saved from the last connect). The **Activity Log** section shows everything the device prints; it starts collapsed and opens automatically on an error. Click either heading to expand or collapse it.

Everything the devices print shows up in the activity log, each line tagged with the device's nickname, DNS name or IP. The log is also saved to `logs\MakitoHelper_YYYY-MM-DD.log` next to the exe, including which Windows user enabled or disabled HTTP on which device and when.

## Getting the .exe

- **From GitHub:** every push runs the *Build Windows exe* workflow. Open the run on the Actions tab and download the `MakitoHelper` artifact.
- **Build it yourself on Windows:** install Python 3.10+ and run `build.bat`. The file ends up at `dist\MakitoHelper.exe`.
- **Run from source:** `pip install -r requirements.txt` then `python makito_helper.py`.

## Settings

The app saves `makito_helper.json` next to the exe the first time you connect (it stores the last 10 devices, the DNS name and username for each, and your options, **never the password**). You can edit that file to change:

| Key | Default | Meaning |
|---|---|---|
| `http_on_commands` | `["service http start"]` | CLI commands run to turn HTTP on |
| `http_off_commands` | `["service http stop"]` | CLI commands run to turn HTTP off |
| `ssh_port` | `22` | SSH port |
| `web_url` | `http://{ip}/` | Page opened in the browser |
| `info_command` | `haiversion` | Read-only command whose model/serial/firmware lines are logged on connect (`""` to skip) |

If your firmware uses different commands (for example, if it needs `service http enable` as well), add them to the lists.

## Notes

- The SSH host key is accepted without checking, since Makito units normally use self-generated keys on a private network.
- If a command's output contains words like `unknown command`, `invalid` or `error`, the app stops and shows the message.
