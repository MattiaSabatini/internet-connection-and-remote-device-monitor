# Internet Connection & Remote Device Monitor

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)

Internet Connection & Remote Device Monitor is a Windows and Linux application with two independent uses:

1. it monitors the Internet connection of the computer on which it runs;
2. it checks whether an optional remote modem, router, server, or other network endpoint
   is reachable.

For local Internet monitoring, the application records when the observer computer loses
connectivity. It cannot send an online notification during that interruption, so it sends
a recovery notification as soon as Internet access returns, including the estimated
outage duration.

For remote endpoint monitoring, the same computer periodically contacts a configured
device or service at another location. If that target stops responding—for example because
its Internet connection failed, its modem or router turned off, or power was interrupted
at that location—the application sends an alert. Before doing so, it independently checks
the observer computer's own Internet connection. This avoids reporting the remote target
as unavailable when the actual problem is local to the observer.

The alert reports that the remote endpoint is unreachable rather than claiming a specific
cause, because a timeout alone cannot distinguish a power failure from a line, device,
firewall, DNS, or routing problem.

Notifications can be published through Telegram, email, RSS, or any combination of them. The two monitoring functions
can be enabled or disabled independently from the graphical interface.

The program does not require another computer at the monitored location. It runs on a
separate computer and contacts the configured remote endpoint directly.

## Compatible devices and services

The monitoring engine is not tied to one modem brand. It opens a TCP connection to a
configurable hostname and port, so it can monitor:

- a modem or router with a remotely reachable TCP service;
- a public IP address or DDNS hostname;
- a service exposed through a VPN;
- a server, gateway, firewall, or other network endpoint.

An Iliadbox remote endpoint is one compatible example. Other devices work when they
provide an externally reachable hostname or address and TCP port.

Direct monitoring may not work when the target is behind CGNAT, blocks incoming
connections, or exposes no remote TCP service. In that situation, use a VPN or another
reachable endpoint associated with the remote network.

## Main features

- configurable checks performed at regular intervals;
- multiple named remote targets, each with its own host, TCP port, failure threshold, and enabled state;
- independent remote-modem and observer-computer Internet monitoring;
- protection against alerts caused by brief network interruptions;
- Telegram, email, and RSS alerts and recovery messages;
- optional repeat reminders at a configurable interval while a remote target remains down;
- estimated observer Internet outage duration;
- automatic restart and power-interruption reporting;
- optional desktop GUI for settings, status, and event logs;
- optional system-tray icon;
- optional automatic startup with Windows or Linux;
- a local watchdog that restarts a stopped or unresponsive monitor;
- desktop shortcut;
- event-only log files with unlimited timestamped archives.

## How monitoring works

### Remote target monitoring

For each enabled target, the application attempts a TCP connection to its configured host
and port. A single failed attempt does not immediately generate an alert. That target's
configured number of consecutive failures must be reached first.

Before declaring any remote target unreachable, the program verifies that the monitoring
computer itself has Internet access. This prevents a local Internet problem from being
incorrectly reported as a remote-modem failure.

### Observer Internet monitor

The observer is the computer running the application. Its Internet connection
is checked through several independent public destinations.

The program cannot send a remote notification while this computer has no Internet access.
When connectivity returns, it sends an `[OBSERVER RESTORED]` message containing the first
failed check, the estimated outage duration, and the recovery time.

### Independent operation

The GUI provides two separate options:

- `Monitor this computer's Internet connection`
- `Monitor remote network targets`

Either function can run alone, or both can run together.

When only remote-target monitoring is enabled, the application still performs a silent
Internet diagnostic after a failed target check. This diagnostic prevents false alerts
but does not enable observer-outage notifications.

## Recommended settings

| Setting | Recommended | Meaning |
|---|---:|---|
| `Check interval (minutes)` | `1` | Run one monitoring cycle every minute. |
| `Connection timeout (seconds)` | `5` | Wait up to five seconds for each connection attempt. |
| `Observer Internet failure threshold` | `2` | Require two consecutive failed cycles before recording an observer outage. |
| `Minimum successful Internet controls` | `2` | Require at least two of the three Internet controls to respond. |
| `Repeat alert every (minutes)` | `60` | When reminders are enabled, wait this long before repeating an unresolved target alert. |
| Per-target `Failure threshold` | `2` | Require two consecutive failures for that target before sending an alert. |

With a one-minute interval and a threshold of two, a confirmed problem is normally
detected after approximately one or two minutes.

## Settings reference

### Check interval (minutes)

Time between complete monitoring cycles. `1` means one cycle every minute.

### Connection timeout (seconds)

Maximum wait for each connection attempt. `5` allows an endpoint up to five seconds to
respond before the attempt is considered failed.

### Per-target failure threshold

Each target has its own number of consecutive failed checks required before an alert is
sent. A successful check resets that target's counter to zero.

### Repeat alert every (minutes)

Used only when `Repeat remote-target alerts while the problem continues` is enabled. The
default is `60`, meaning an additional reminder can be sent once per hour until the target
recovers. The value can be changed to any number greater than zero.

### Observer Internet failure threshold

Number of consecutive failed observer-Internet cycles required before recording an
outage. A successful cycle resets the counter.

### Minimum successful Internet controls

Number of destinations in `Internet controls` that must respond to confirm Internet
access on the observer computer.

Default controls:

```text
api.telegram.org:443
1.1.1.1:443
8.8.8.8:53
```

- `api.telegram.org:443` checks HTTPS connectivity to Telegram;
- `1.1.1.1:443` checks HTTPS connectivity to Cloudflare;
- `8.8.8.8:53` checks Google Public DNS connectivity;
- port `443` is normally used for HTTPS;
- port `53` is normally used for DNS.

With three controls and a minimum of two successes:

| Successful controls | Result |
|---:|---|
| 3 of 3 | Internet confirmed |
| 2 of 3 | Internet confirmed |
| 1 of 3 | Internet not confirmed |
| 0 of 3 | Internet not confirmed |

These are public services, not private credentials. Normally they do not need changing.

### Remote targets

The `Remote targets` tab can add, update, remove, enable, disable, and test multiple
devices. Every target contains a display name, externally reachable hostname or IP
address, TCP port, and failure threshold.

To add a target:

1. enter its details and select `Add new`;
2. return to `Settings`;
3. select `Save and restart monitor` to activate the new list.

To edit an existing target, select it in the table, change its fields, select
`Update selected`, and then save and restart from `Settings`. Removing or enabling a
target also becomes effective only after that final save. `Test selected target` performs
an immediate diagnostic and does not modify the saved configuration.

Generic example:

```text
Host: modem.example.com
Port: 443
```

Iliadbox example:

```text
Host: your-endpoint.ibxos.it
Port: your-assigned-port
```

Do not include `https://` in the host field.

### Recovery notifications

- `Send observer Internet recovery notifications` reports observer connectivity recovery.
- `Send remote-target recovery notifications` reports target connectivity recovery.
- `Send computer restart notifications` independently controls observer restart alerts.

### Start automatically with the operating system

Controls Windows Task Scheduler or the Linux systemd user service and desktop autostart.
Disabling it affects future starts and does not abruptly stop an already running monitor.

### Use the system-tray icon

When enabled, closing the GUI hides it in the system tray. Use the icon to
open the window or select `Exit GUI` to close only the interface.

When disabled, the icon is removed immediately and closing the window exits only the GUI.
The background monitor continues running. This preference is saved immediately.

## Status tab

| Status item | Meaning |
|---|---|
| `Monitor process` | `Running` means the background monitor is active. |
| `Scheduled task` / `Systemd service` | `Running` means the operating-system background service is active. |
| `Observer Internet` | `Up` means the observer computer has confirmed Internet access. |
| `Remote targets` | Shows how many enabled targets are currently reachable or down. |
| `Last completed check` | Time of the latest completed monitoring cycle. |
| `Internet failures` | Current consecutive failed observer cycles. |
| `Remote target failures` | Total current failed cycles across enabled targets. |

Consecutive failure counters return to zero after a successful check. This prevents a
single brief timeout from generating an unnecessary alert.

## Notification configuration

Telegram, email, and RSS are independent channels. Enable one or any combination in `.env`.
The same values can be edited from the GUI's `Notifications` tab. Tokens and passwords
are masked on screen and remain in the local `.env` file, which is ignored by Git. Use
`Save and restart monitor` after a change, then `Send test notification` to verify every
enabled channel.

### Telegram

#### 1. Create a bot

Open Telegram, contact `@BotFather`, and use `/newbot`. Keep the returned token secret.

#### 2. Obtain the chat ID

1. Open the bot and press `Start` or send it a message.
2. Open this address after replacing `<TOKEN>`:

```text
https://api.telegram.org/bot<TOKEN>/getUpdates
```

3. Copy the `id` inside the `chat` object. Do not use `update_id`.

If the result is empty, send another message to the bot and reload the address.

### Email through SMTP

Email notifications use the Python standard library and work with ordinary SMTP
providers. Required `.env` values:

```text
EMAIL_ENABLED=true
SMTP_HOST=smtp.example.com
SMTP_PORT=587
SMTP_SECURITY=starttls
SMTP_USERNAME=your_username
SMTP_PASSWORD=your_password
EMAIL_FROM=monitor@example.com
EMAIL_TO=recipient@example.com
```

`SMTP_SECURITY` accepts:

- `starttls`, normally with port `587`;
- `ssl`, normally with port `465`;
- `none`, only for a trusted SMTP relay that does not require encryption.

Multiple recipients can be separated with commas or semicolons. If the SMTP server does
not require authentication, leave `SMTP_USERNAME` and `SMTP_PASSWORD` empty.

To use email without Telegram, set:

```text
TELEGRAM_ENABLED=false
EMAIL_ENABLED=true
```

### RSS feed

RSS is a pull-based channel: the application updates a standard RSS 2.0 XML file, and an
RSS reader periodically retrieves that file. It does not contact or push data to the
reader directly.

Enable it in `.env`:

```text
RSS_ENABLED=true
RSS_FILE=internet-connection-and-remote-device-monitor.xml
RSS_PUBLIC_URL=
RSS_TITLE=Internet Connection & Remote Device Monitor events
```

`RSS_FILE` is the local file written by the monitor. A relative path is resolved from the
project directory. `RSS_PUBLIC_URL` is optional; when present, it is the address displayed
inside the feed and should match the URL used by readers after the file is exposed through
a web server, shared folder, or other publishing service. Otherwise, the local file URI is
used. The program does not make the file public by itself.

Each alert, recovery, restart, and test notification becomes a feed item. Successful
routine checks are not added. Existing items are retained.

To use only RSS:

```text
TELEGRAM_ENABLED=false
EMAIL_ENABLED=false
RSS_ENABLED=true
```

### Create local configuration files

From the project directory:

```bat
copy config.example.json config.json
copy .env.example .env
```

Edit `config.json` with the real target endpoint. In `.env`, enable and configure the
desired notification channels. Telegram example:

```text
TELEGRAM_ENABLED=true
TELEGRAM_BOT_TOKEN=your_bot_token
TELEGRAM_CHAT_ID=your_chat_id
EMAIL_ENABLED=false
```

Both files are ignored by Git. Never commit or share them.

## Windows installation

Activate the Python environment you want to use. The installer uses the active
`python.exe` and the matching `pythonw.exe`. No particular Conda environment is required.

Open Command Prompt or Anaconda Prompt:

```bat
cd /d C:\path\to\internet-connection-and-remote-device-monitor
copy config.example.json config.json
copy .env.example .env
python.exe -m pip install -r requirements.txt
```

Edit the two copied files before continuing.

### Test without sending notifications

```bat
python.exe monitor.py --once --dry-run
```

### Test every enabled notification channel

```bat
python.exe monitor.py --test-notification
```

The GUI also provides `Send test notification`.

### Install Windows integration

Open an elevated PowerShell in the project directory. Make sure local scripts can run
under your organization's policy. You can also specify `-Python C:\path\to\python.exe`.

```powershell
.\install_scheduled_task.ps1
```

The installer creates:

- `Internet Connection & Remote Device Monitor`: background task started with Windows;
- `Internet Connection & Remote Device Monitor - Watchdog`: independent recovery check every minute;
- `Internet Connection & Remote Device Monitor GUI`: interface started after user logon;
- `Internet Connection & Remote Device Monitor.lnk`: desktop shortcut.

Old tasks and shortcuts from the previous Iliadbox-specific version are removed during
migration. The background task has no maximum runtime.

## Automatic recovery

After updating an existing installation, rerun the installer for your operating system
to enable the watchdog. Running the Python program manually does not install a service.

- **Windows:** the monitor updates `.monitor-runtime/worker.heartbeat` about every ten
  seconds. A separate scheduled task checks once a minute, starts a stopped monitor,
  or restarts it if there has been no progress for 105 seconds. It allows startup time,
  respects disabled tasks and startup triggers, and logs recovery actions to `watchdog.log`.
  For maintenance, create an empty `.monitor-runtime/watchdog.pause` before stopping the
  task and remove it when finished.
- **Linux:** the user service sends progress notifications to systemd. The service uses
  a 105-second watchdog timeout and a ten-second restart delay. Use `systemctl --user stop
  internet-connection-and-remote-device-monitor.service` for planned maintenance.

The watchdog checks local program progress, not the result of a network probe.
Long waits between cycles continue to report progress. A single blocking operation
must finish within the watchdog timeout. A restart affects the monitor, not the computer.
State writes retry transient file locks; if a snapshot cannot be replaced, the monitor
keeps running and retries on a later cycle.

## Linux installation

The background monitor works on headless Linux systems. The GUI is optional.

Required packages vary by distribution. Debian or Ubuntu example:

```bash
sudo apt update
sudo apt install python3 python3-venv python3-pip
```

For the GUI and system-tray icon, also install:

```bash
sudo apt install python3-tk libayatana-appindicator3-1
```

Prepare the configuration:

```bash
cp config.example.json config.json
cp .env.example .env
chmod +x install_linux.sh
./install_linux.sh
```

The installer:

- creates a local `.venv`;
- installs Python dependencies;
- creates and starts `internet-connection-and-remote-device-monitor.service` as a systemd user service;
- creates a GUI autostart entry;
- creates a desktop shortcut when a `Desktop` directory exists.

Check the service:

```bash
systemctl --user status internet-connection-and-remote-device-monitor.service
journalctl --user -u internet-connection-and-remote-device-monitor.service -f
```

By default, a systemd user service starts after user login. To monitor before login, an
administrator can enable lingering once:

```bash
sudo loginctl enable-linger "$USER"
```

## Opening the GUI manually

Use the desktop shortcut or run:

Windows:

```powershell
pythonw.exe gui.py
```

Linux:

```bash
.venv/bin/python gui.py
```

On a headless Linux server, use the background service without the GUI.

The GUI contains:

- `Status`: current process and connectivity information;
- `Settings`: monitoring configuration;
- `Remote targets`: named target management and individual connectivity tests;
- `Notifications`: Telegram, email, and RSS configuration and testing;
- `Event logs`: filterable current and archived events.

The GUI also provides a separate observer-Internet test and individual Telegram, email,
and RSS tests. These diagnostics do not require waiting for a real outage.

Use `Save and restart monitor` after changing monitoring settings. The notification-icon
preference is applied and saved immediately.

## Notifications

Typical messages include:

- `[ALERT] Remote target is unreachable`;
- `[REMINDER] Remote target is still unreachable`, when repeat alerts are enabled;
- `[RESTORED] Remote target is reachable again`;
- `[OBSERVER RESTORED] Internet connection is available again`;
- `[OBSERVER RESTARTED]` after a detected observer-computer restart.

The same alert is not repeatedly sent while one problem continues. State is stored in
`state.json`, preventing duplicate notifications after a normal program restart.

## Logs

`monitor.log` stores important events only:

- remote-modem failures and recoveries;
- observer Internet failures and recoveries;
- notification delivery;
- detected observer-computer restarts.

Successful cycles are not stored. When the log reaches approximately 1 MB, it is archived
with a unique timestamp and a new log starts. Archives are kept indefinitely and are not
deleted automatically. The GUI can display and filter current and archived events.

## Observer-computer restarts

When `Monitor this computer's Internet connection` is enabled, Internet Connection & Remote Device Monitor
also detects whether the observer computer restarted between two monitoring sessions.
After Windows or Linux starts and the monitor launches automatically, it compares the
current boot information with its saved state.

The `[OBSERVER RESTARTED]` notification can include:

- the operating-system boot time;
- the last completed check before the computer stopped;
- the estimated time during which the computer was off or not monitored;
- a best-effort explanation of the restart cause.

The restart notification is published through every enabled channel: Telegram, email,
and/or RSS. Windows may identify a planned restart or Windows Update. Linux reports the
restart and estimated downtime but may not provide a definitive cause. An unexpected
interruption may indicate a power loss, crash, or forced reset, but without a UPS the
operating system cannot always distinguish these causes reliably.

Restart detection is controlled independently by `Send computer restart notifications`.
It can remain enabled even when observer-Internet monitoring is disabled.

## Files

| File | Purpose |
|---|---|
| `monitor.py` | Background monitoring engine. |
| `gui.py` | Optional Windows/Linux GUI and system-tray integration. |
| `config.example.json` | Safe configuration template with placeholder values. |
| `config.json` | Local operational settings; ignored by Git. |
| `.env` | Local Telegram, email, and RSS configuration; ignored by Git. |
| `internet-connection-and-remote-device-monitor.xml` | Locally generated RSS feed; ignored by Git. |
| `state.json` | Persistent alert and recovery state. |
| `monitor.log` | Current important-event log. |
| `install_scheduled_task.ps1` | Windows task and shortcut installer. |
| `install_watchdog.ps1`, `watchdog.ps1` | Windows watchdog registration and recovery. |
| `worker_health.py`, `safe_store.py` | Local progress reporting and resilient state storage. |
| `install_linux.sh` | Linux systemd user-service and desktop installer. |
| `assets/internet-connection-and-remote-device-monitor.ico` | Application and shortcut icon. |

## Troubleshooting

### Monitor process shows Stopped

Use `Restart monitor` in the GUI. If the scheduled task or systemd service is also stopped,
run the appropriate installer again and review any displayed error.

### Notification test fails

- verify the enabled channels and their values in `.env`;
- for Telegram, make sure the bot has received a message from the intended chat;
- for email, verify the SMTP host, port, security mode, credentials, sender, and recipients;
- for RSS, verify that the configured directory is writable and that the generated file is published separately;
- confirm that the observer computer can reach the selected provider.

### A remote target is reported unavailable

- verify the host and port;
- confirm the target service is externally reachable;
- check `Observer Internet` to rule out a local connectivity problem;
- review `Event logs` for a timeout or DNS error.

### The notification icon is not visible

- enable `Use the system-tray icon`;
- check hidden tray icons and confirm that the desktop supports tray indicators;
- confirm `Internet Connection & Remote Device Monitor GUI` is running;
- use the desktop shortcut to open the GUI.

### Changed settings are not active

Select `Save and restart monitor` so the background process reloads `config.json`.

## Tests

Run `python -m unittest discover -s tests` for local tests. On Windows,
`.\tests\test_watchdog.ps1` exercises scheduler decisions using mocks; it does not
register, stop or restart any real task.

## Security

- Never commit `.env` or `config.json`.
- Never publish a Telegram token, chat ID, SMTP password, operational hostname, or public address.
- Revoke an exposed bot token through `@BotFather`.

## License

This project is free software licensed under the **GNU General Public License v3.0**.
You may use, study, modify, and redistribute it under the conditions described in
[`LICENSE`](LICENSE). If you distribute the program or a modified version, the GPL requires
the corresponding source code to remain available under the same license.

Copyright notices and the full license text must be preserved when redistributing the
software. See the [GNU GPL v3 overview](https://www.gnu.org/licenses/gpl-3.0.html) for more
information.
