# SI Makito Helper

*By Streaming Idiot - part of the SI tool family.*

A small Windows app that turns on the web interface of a Haivision Makito, opens it, and turns it off again when you're done.

![Makito Helper window](release/screenshot.png)

## Look and feel

The app follows the **Streaming Idiot style guide** (SI plugin family), the look shared by every Broadcast Tools app, and it is now the default theme (Haivision stays in the Theme menu): the purple-navy plugin ground, near-black glass display panels in a bevelled frame, the SI header lockup (the SI emblem with its speed streaks, **SI** + **MAKITO HELPER** in the accent in Bai Jamjuree SemiBold, *by Streaming Idiot*), and **Inter** for all other text. Makito Helper's accent is golden yellow (`#ffd23f`); its icon is the shared SI emblem (tilted yellow-to-gold tile, speed streaks, white power symbol), one of the Broadcast Tools icon family where each tool has its own colours and symbol. Its one loud moment is the peach-to-gold **ENABLE HTTP & OPEN** action pill. Status colours: green = on, cyan = switching, red = problem. All colours are in `THEME` at the top of `makito_helper.py`.

Bundled assets: Inter and Bai Jamjuree (SIL Open Font License, `assets/fonts/`) and Lucide icons (ISC, `assets/icons/`).

## Startup

Double-clicking the exe shows an *Opening...* card straight away (while Windows unpacks the one-file exe), then a splash in your theme with a progress bar and what is loading: settings, window, device list, log and saved host keys, the Windows password store, and your saved devices. The main window appears when it's ready.

## Themes

Pick a theme from the **Theme** menu at the top right:

- **Haivision** (default) - styled like the Makito X4 web UI: charcoal background, grey cards, a slate-blue device pane, teal for active items and buttons, and the white HAIVISION wordmark.
- **Streaming Idiot** - the SI broadcast-tools look (navy, golden yellow, peach action pill).

It switches straight away without restarting; devices that are on stay on. The choice is saved as `theme` in `makito_helper.json` (`haivision` or `streaming_idiot`).

## How it works

The window has two panes:

- **Left - your devices and groups.** Every saved device is listed with a status dot (green = HTTP on, amber = switching, red = problem, grey = idle), its nickname, an ENC/DEC badge, DNS name and IP, and its auto-off countdown or a certificate warning. Filter with **All / Encoders / Decoders / Problems**, or type in the search box. Typing a new IP or DNS name and pressing Enter starts **Add device**. Groups are listed below with how many members are on.
- **Right - the selected device (or group).**
  - The main button changes with the state: **Enable HTTP & Open** when it is off, **Open Web Page** when it is on. Next to it: **Disable HTTP** and **Check Status**.
  - **Overview** tab: model, part number, serial and firmware (read with `haiversion` on connect) beside ports, ping, hop count and HTTPS certificate expiry (from **Check Status**).
  - **Streams & encoders** (under the Overview cards): every stream with its destination, SRT caller/listener, state, bitrate, SRT round-trip time, dropped packets and last error, plus each video encoder's input (e.g. `BNC-1 → 1280x720p59`), state, bitrate, dropped frames, load and up time. See [Stream health](#stream-health).
  - **Login** tab: IP / DNS name, nickname, username, password, *Remember password*, and **Remove from list**.
  - **Log** tab: that device's activity (tick *Show all devices* for everything), plus **Open log folder**.
  - Selecting a **group** shows its members with **Enable Group**, **Disable Group** and **Edit Group...**.
- **Bottom bar:** latest status message, how many devices are active, the **Auto-off** time and **Disable All**.

What happens when you enable a device: the app checks it's reachable, logs in over SSH (checking the saved host key), runs `haiversion`, reads the streams and encoders, runs `service http start`, waits up to 60 s for the web server, **stays logged in** while HTTP is on (the Makito web server can stop when its SSH session closes), and opens `http://<ip>/`. **Disable HTTP** sends `service http stop` over that session (answering the `(y,N)` question) and confirms port 80 closed.

Other behaviour:

- Several devices can be on at once; each has its own SSH session and auto-off countdown, and a Windows notification appears when auto-off turns one off.
- **Check All** (bottom of the list) checks every saved device at once - HTTP left on by someone else, ping, hops, certificates, and streams/encoders on devices with a saved password.
- *All encoders (auto)* and *All decoders (auto)* groups are built from each device's card type; create your own with **+ New group...** (always under the Groups list) and change them with **Edit Group...**.
- Closing the window while devices are on offers to turn them all off first.

## Stream health

Reading is read-only. It runs two show commands over SSH:

- `stream all get all` on every unit (encoders and decoders)
- `videnc all get all` on encoders (skipped on units known to be decoders)
- `viddec all get all` on decoders (skipped on encoders) - **decoder health**; the field names were written without real decoder output, so check them against your units (`viddec_command` changes the command)
- `haiversion` (`info_command`), so the **Device** card, the ENC/DEC type and the firmware are filled in by Check Status and Check All too, without enabling HTTP

When: on **Enable HTTP** (same login, before HTTP starts), on **Check Status**, and on **Check All**. Check Status and Check All need the password - the open session if the device is on, otherwise a saved password (or the one typed in the Login tab). Devices without one just get the network checks.

How each line is judged:

| Shown | Meaning |
|---|---|
| **Live** (green) | running and the bitrate is above 0 |
| **Connecting** (amber) | `CONNECTING` / `LISTENING` / `RECONNECTING`, or running with no data - the far end isn't there |
| **Error** (red) | the state contains `ERROR` or `FAIL` |
| **Stopped** (grey) | `STOPPED` - bitrate/RTT are hidden because the Makito keeps the last run's counters |
| **No input** (red) | a video encoder with `Input Present: No` |
| **No signal** (red) | a video decoder whose state says it is waiting / starved / has no stream |

Hover over a row for everything about it (full last error, latency, AES, counters). The **Streams** column in the device list sums this up (`2 live · 7.9 Mb/s`, `⚠ 1 connecting`, `✖ no input`, `stopped`) and sorts problems to the top. Check All lists every stream or encoder problem in its summary.

### Starting and stopping a stream

Select a stream in **Streams & Encoders** and click **Start** or **Stop** (or right-click it). The app asks first - stopping shows what the stream is carrying and where it goes, with a red **Stop stream** button - then sends `stream <id> start` or `stream <id> stop` (answering the unit's `(y,N)` question), reads the streams again and shows the new state. It uses the open session if HTTP is on, otherwise the saved password, or asks for one.

Every request and its result go in the audit log with the Windows user, e.g. `stream 15 "9 PACK (JSC)" STOPPED by jsmith on PC-42 - now Stopped`. Stopping asks for an optional **reason**, which is logged too (turn the box off in **Tools**).

To start or stop streams on **several devices** at once, select them (or a group's members), right-click > **Streams** > *Start stopped streams* / *Stop running streams*. You get one confirmation with how many are live and how much they carry, and one summary at the end.

### Stream history

Every stream read (Enable, Check Status, Check All, background checks) saves one sample per stream: state, bitrate, RTT and lost packets. Right-click a stream > **History...** (or **Tools > Stream history**) for a chart of bitrate and RTT over the last 6 hours to 14 days, with a health strip underneath (green healthy, amber connecting, red error / no input, grey stopped) and the value under the mouse. **Save CSV...** exports it. Kept for `history_days` (14) in `history\` next to the settings. For a regular history, turn on background checks.

## Tools menu

**Tools** (top right) has:

- **Find a feed...** (Ctrl+G) - search every device's streams by name, destination address, port or input; double-click to jump to it.
- **Firmware report...** - devices grouped by firmware version (older versions in amber), with model; **Read missing** checks the ones not read yet; **Save CSV...**.
- **Certificates...** - every device's HTTPS certificate, soonest expiry first, with **Check now** for full details (subject, issuer, dates) and how to renew.
- **Fleet report (HTML / PDF)...** - one page with totals and every device (type, model, firmware, HTTP, streams, certificate, problems), opened in your browser; use *Print > Save as PDF* for a PDF. **Fleet report (CSV)...** has the same in a spreadsheet.
- **Stream history...** and **Configuration backups...** - see below.
- **Background checks...** - check devices every 5 minutes to 4 hours while the app is open (all devices or just pinned ones). A Windows notification appears only when a **new** problem shows up (HTTP left on, certificate, stream down, no input); every run goes in the log.
- **Shared device list...** - point the app at a CSV or JSON file on a network share. At every start it adds new devices and updates nicknames, types and groups from it (it never deletes yours); **Publish my list** writes yours to it. Passwords are never shared.
- **Read-only mode** - blocks stream start/stop and reboot (HTTP on/off still works). Shown as a READ-ONLY chip in the header.
- **Ask for a reason when stopping / rebooting**.

## Reboot

Right-click a device (or several) > **Reboot...**. You confirm (with how many streams are live) and can give a reason; the app sends `reboot` (`reboot_command`, answering the `(y,N)` question), waits for the unit to go down and answer SSH again (up to `reboot_wait_s`, 7 minutes), then reads its streams and logs how long it took (`REBOOTED - back after 2:31, 3 stream(s) live`). The list shows *rebooting...* meanwhile. Up to 8 devices reboot in parallel. Check the reboot command on one unit first.

## Configuration backups

Right-click a device (or several) > **Back up configuration** runs the read-only `... get all` commands in `backup_commands` (`haiversion`, `stream`, `videnc`, `audenc`, `viddec`, `auddec`; commands a unit doesn't have are skipped) and saves the **settings only** - statistics and counters are left out, so two backups compare cleanly. A new file is only saved when something changed. **Tools > Configuration backups...** lists them per device, shows one, and **Compare** shows what changed (one backup against the one before it, or any two), in red and green. *Compare with another device...* diffs two units, e.g. a working encoder against a broken one. Files are plain text in `backups\<ip>\`.

## When a unit gets a new IP address

Right-click the device > **Change IP address...** (or **Change IP...** on its Login tab) and type the new address. Everything saved for it moves to the new IP: nickname, groups, pin, saved password, SSH host key (so there's no "host key changed" warning), stream history and configuration backups. The app then checks the unit at its new address and compares the **serial number**: if a different unit answers there it warns you and offers to put the device back on its old address. The change is written to the audit log.

If the device was added by DNS name, the dialog suggests the address the name points to now, and **Check All** flags devices that stopped answering SSH while their DNS name moved to a new IP ("probably a new IP address").

## Pinning devices

Right-click > **Pin to top** puts a device (★) at the top of the list whatever the sort. Background checks can be limited to pinned devices.

## Working faster

- **Select several devices** with Ctrl-click / Shift-click (Ctrl+A for all shown); a bar appears with **Enable / Disable / Check** for just those devices.
- **Right-click** a device (or a selection) for Enable & Open, Open web page, Disable, Check status, Copy IP address, **Pin to top**, **Streams**, **Back up configuration**, **Reboot**, **Add to group** (or a new group with the selection) and Remove.
- **Sort** the device list by clicking a column heading - Device, IP, Type, **Streams** (problems first), **Cert** (days left; `⚠` = expiring soon, `✖` = expired) or State.
- **Problems** filter (above the list) shows only devices that need a look: stream down or no input, certificate expiring, HTTP left on, or a failed switch.
- **Keyboard:** Ctrl+F search, Ctrl+G find a feed, Enter enable/open the selection, F5 check status, Delete remove, Esc clear the search.
- Hover over buttons and list cells for **tooltips**; routine successes appear as a small notice in the corner, errors still pop up. A progress bar shows group operations, Check All and imports.

## Large fleets

The app is built for hundreds of units (tested with 450): the device and group lists are native lists that redraw in milliseconds, **Enable Group** switches devices on 8 at a time (`max_parallel`) with the rest shown as *queued*, asks **once** for a password to use for any devices without a saved one, and shows a single summary at the end instead of a pop-up per device. **Check All** checks 32 devices at a time with a progress count. The group editor has a filter and *Tick all shown* / *Untick all shown*.

## Importing devices from a CSV

Click **Import CSV...** (bottom of the device list). The file needs a header row; only `ip` is required:

```
ip,nickname,username,groups,type
10.10.20.11,Studio B encoder,admin,Studio B;Control Room,Encoder
cpenc7.example.com,Truck 3,admin,Trucks,Encoder
10.10.20.30,Control Rm decoder,admin,Control Room,Decoder
```

| Column | Meaning |
|---|---|
| `ip` | IP address or DNS name (DNS names are looked up; the device is saved by IP and the name remembered) |
| `nickname` | Name shown in the list, e.g. "Studio B encoder" |
| `username` | SSH login for that device (blank = the default) |
| `groups` | One or more group names separated by `;` - groups are created as needed |
| `type` | `Encoder` or `Decoder` (sets the ENC/DEC badge and the automatic groups before the first connect) |

- Headers like `IP Address`, `Name`, `User`, `Group` are recognised too; commas or semicolons both work (Excel "CSV UTF-8" is fine).
- Re-importing updates existing devices (matched by IP) instead of duplicating them.
- **Passwords are never imported** - you're asked once per device, then they're kept in Windows Credential Manager.
- **Export CSV...** writes the same format (without passwords) so techs can share one device list. A template is in `docs/devices_template.csv`.

Saved devices stay in the list until you remove them (Login tab > **Remove from list**).

## Getting the .exe

- **From GitHub (recommended):** open the repository's **Releases** page and download `MakitoHelper.exe` from the latest release.
- **Latest development build:** `release/MakitoHelper.exe` on the branch, or the `MakitoHelper` artifact of a build run on the Actions tab.
- **Mac:** each build run also makes an unsigned `MakitoHelper-mac` artifact (a zipped `Makito Helper.app`; attached to releases too). The first time, right-click the app > **Open**. Passwords go to the macOS Keychain.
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
| `max_parallel` | `8` | How many devices are switched on at the same time; the rest wait in a queue (Enable Group, many enables) |
| `check_parallel` | `32` | How many devices Check All / Disable Group check at the same time (16 when it also logs in to read streams) |
| `theme` | `haivision` | `haivision` or `streaming_idiot` (also on the Theme menu) |
| `check_streams` | `true` | Check All also reads streams and encoders on devices with a saved password |
| `viddec_command` | `viddec all get all` | Decoder health command (`""` to skip) |
| `reboot_command` | `reboot` | Sent by **Reboot** |
| `reboot_wait_s` | `420` | How long to wait for a rebooted unit to answer SSH again |
| `ask_reason` | `true` | Ask for an optional reason on Stop stream and Reboot |
| `read_only` | `false` | Read-only mode (also on the Tools menu) |
| `auto_check_minutes` | `0` | Background checks every N minutes (0 = off) |
| `auto_check_scope` | `all` | `all` or `favorites` (pinned devices) |
| `notify_problems` | `true` | Windows notification when a background check finds a new problem |
| `history_days` | `14` | Days of stream history kept |
| `shared_list` | `""` | Path of the shared device list (CSV or JSON) |
| `backup_commands` | see above | Commands saved by **Back up configuration** |
| `favorites` | `[]` | Pinned devices |

If your firmware uses different commands (for example, if it needs `service http enable` as well), add them to the lists.

## Notes

- The SSH host key of each device is saved on first connect and checked every time after (see below).
- If a command's output contains words like `unknown command`, `invalid` or `error`, the app stops and shows the message.

## For IT / security reviewers

- **SSH host keys** are checked like PuTTY does: the first key seen for each device is saved (`known_hosts.json`) and the password is only sent if later connections present the same key. If a key changes, the app shows both fingerprints and asks before continuing; the decision is logged.
- **Passwords** are stored only in Windows Credential Manager (entries named `MakitoHelper`), never in files. Untick *Remember password* to delete them.
- **Where files go:** settings, logs and saved host keys are kept next to the exe when that folder is writable (portable use). If it isn't (e.g. installed under Program Files) they go to `%APPDATA%\MakitoHelper`.
- **Audit log:** `logs\MakitoHelper_YYYY-MM-DD.log` records which Windows user enabled or disabled HTTP on which device and when.
- **Stream checks and backups** (`haiversion`, `stream / videnc / viddec / audenc / auddec ... get all`) only display settings and statistics. The only commands that change anything are `stream <id> start|stop` and `reboot`, sent after the user confirms, and logged with their Windows user name and optional reason.
- **Policy file:** IT can lock settings with `policy.json` next to the exe or in `%ProgramData%\MakitoHelper\` - e.g. `{"read_only": true, "require_reason": true, "allow_http": true, "shared_list": "\\\\server\\share\\makito.csv", "reboot_command": "reboot"}`. Locked settings are greyed out in the app.
- **Background checks** only run while the app is open and use the same read-only checks as Check All. Checks run on Enable, Check Status and Check All (`check_streams: false` turns the Check All part off).
- **Network use:** SSH (22) to the devices, TCP checks of ports 80/443, ICMP ping, and a TLS handshake on 443 to read the certificate (it is read, not trusted). Nothing else.
- **Version:** shown in the title bar and in the exe's *Properties > Details*.

## Releases

Bump `__version__` in `version.py` and commit to `main`. Then either push a matching tag (`git tag v1.1.0 && git push origin v1.1.0`) or create a release on GitHub (*Releases > Draft a new release*, new tag `v1.1.0` on `main`, *Publish*). GitHub Actions builds the exe and attaches it to the release.

### Code signing (Windows)

The build signs `MakitoHelper.exe` automatically as soon as the repository has the secrets for **one** of these options (*Settings > Secrets and variables > Actions > New repository secret*). Until then the exe is built unsigned. Every build log has a **Show signature** step that says whether the exe was signed and by whom.

**Option A - Microsoft Trusted Signing (recommended for most organizations).** Microsoft's cloud signing service (Azure); no hardware token, low monthly cost, trusted by Windows and SmartScreen. In Azure: create a *Trusted Signing account* and a *certificate profile* (Public Trust, after identity validation of the organization), then an *app registration* with the **Trusted Signing Certificate Profile Signer** role on that profile. Add these secrets:

| Secret | Value |
|---|---|
| `AZURE_TENANT_ID` | Directory (tenant) ID |
| `AZURE_CLIENT_ID` | App registration (client) ID |
| `AZURE_CLIENT_SECRET` | A client secret of that app registration |
| `TRUSTED_SIGNING_ENDPOINT` | Region endpoint of the account, e.g. `https://eus.codesigning.azure.net/` |
| `TRUSTED_SIGNING_ACCOUNT` | Trusted Signing account name |
| `TRUSTED_SIGNING_PROFILE` | Certificate profile name (case-sensitive) |

**Option B - a `.pfx` certificate**, typically issued by your agency's own certificate authority (trusted on agency-managed PCs). Certificates from public authorities (DigiCert, Sectigo, ...) can no longer be exported as `.pfx` - they live on a hardware token or the provider's cloud signing service - so use option A, or ask for those to be added. Secrets:

| Secret | Value |
|---|---|
| `SIGNING_CERT_PFX_BASE64` | The .pfx encoded as base64 (PowerShell: `[Convert]::ToBase64String([IO.File]::ReadAllBytes("cert.pfx"))`) |
| `SIGNING_CERT_PASSWORD` | The .pfx password |

If both are configured, option A is used. Each build also **self-tests** the packaged exe on a Windows machine (`MakitoHelper.exe --selftest report.json`: window opens, icons and logo load, Credential Manager is reachable) and fails if it doesn't start.
