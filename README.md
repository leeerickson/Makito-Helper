# Makito Helper

A small Windows app that turns on the web interface of a Haivision Makito, opens it, and turns it off again when you're done.

![Makito Helper window](release/screenshot.png)

## How it works

1. Type the Makito's **IP address**, **username** (default `admin`) and **password**.
2. Pick a recent IP from the dropdown (the last 5 are remembered) or type a new one, then click **Enable HTTP & Open Web UI**. The app:
   - logs in to the Makito over SSH (port 22)
   - runs `service http start`
   - waits for port 80 to answer, then opens `http://<ip>/` in your browser
3. When you're done, click **Disconnect & Disable HTTP**. The app logs in over SSH again and runs `service http stop`. The app stays open so you can do the next unit.
   If you close the window with the X instead, it asks whether to turn HTTP off first.

Everything the device prints shows up in the log box in the window.

## Getting the .exe

- **From GitHub:** every push runs the *Build Windows exe* workflow. Open the run on the Actions tab and download the `MakitoHelper` artifact.
- **Build it yourself on Windows:** install Python 3.10+ and run `build.bat`. The file ends up at `dist\MakitoHelper.exe`.
- **Run from source:** `pip install -r requirements.txt` then `python makito_helper.py`.

## Settings

The app saves `makito_helper.json` next to the exe the first time you connect (it stores the last 5 IPs and the username, **never the password**). You can edit that file to change:

| Key | Default | Meaning |
|---|---|---|
| `http_on_commands` | `["service http start"]` | CLI commands run to turn HTTP on |
| `http_off_commands` | `["service http stop"]` | CLI commands run to turn HTTP off |
| `ssh_port` | `22` | SSH port |
| `web_url` | `http://{ip}/` | Page opened in the browser |

If your firmware uses different commands (for example, if it needs `service http enable` as well), add them to the lists.

## Notes

- The SSH host key is accepted without checking, since Makito units normally use self-generated keys on a private network.
- If a command's output contains words like `unknown command`, `invalid` or `error`, the app stops and shows the message.
