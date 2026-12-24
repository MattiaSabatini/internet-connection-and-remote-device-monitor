#!/usr/bin/env python3
"""Cross-platform settings, status, tray, and log viewer for Internet Connection & Remote Device Monitor."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import uuid
from datetime import datetime

try:
    import tkinter as tk
    from tkinter import messagebox, ttk
except ImportError:  # The background monitor remains usable on headless Linux systems.
    tk = None  # type: ignore[assignment]
    messagebox = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]

try:
    from PIL import Image, ImageTk
except ImportError:
    Image = None  # type: ignore[assignment]
    ImageTk = None  # type: ignore[assignment]

try:
    import pystray
except Exception:  # Import may fail when Linux has no graphical display or tray backend.
    pystray = None  # type: ignore[assignment]

if __package__:
    from . import monitor as core
else:
    import monitor as core


ROOT = Path(__file__).resolve().parent
ICON_PNG = ROOT / "assets" / "internet-connection-and-remote-device-monitor.png"
ICON_ICO = ROOT / "assets" / "internet-connection-and-remote-device-monitor.ico"
TASK_NAMES = (
    "Internet Connection & Remote Device Monitor",
    "Remote Network Monitor",
    "Remote Modem Monitor",
    "Iliadbox Monitor",
    "Iliadbox Telegram Monitor",
)
GUI_TASK_NAMES = (
    "Internet Connection & Remote Device Monitor GUI",
    "Remote Network Monitor GUI",
    "Remote Modem Monitor GUI",
    "Iliadbox Monitor GUI",
)
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
IS_WINDOWS = os.name == "nt"
LINUX_SERVICE = "internet-connection-and-remote-device-monitor.service"
USER_DIRECTORY = Path(os.path.expanduser("~"))
NOTIFICATION_ENV_KEYS = (
    "TELEGRAM_ENABLED", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
    "EMAIL_ENABLED", "SMTP_HOST", "SMTP_PORT", "SMTP_SECURITY",
    "SMTP_USERNAME", "SMTP_PASSWORD", "EMAIL_FROM", "EMAIL_TO",
    "RSS_ENABLED", "RSS_FILE", "RSS_PUBLIC_URL", "RSS_TITLE",
)


def parse_controls(value: str) -> list[dict[str, object]]:
    controls: list[dict[str, object]] = []
    for line_number, raw in enumerate(value.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        host, separator, port_text = line.rpartition(":")
        if not separator or not host.strip():
            raise ValueError(f"Internet control line {line_number} must use host:port")
        try:
            port = int(port_text)
        except ValueError as exc:
            raise ValueError(f"Internet control line {line_number} has an invalid port") from exc
        if not 1 <= port <= 65535:
            raise ValueError(f"Internet control line {line_number} has a port outside 1-65535")
        controls.append({"host": host.strip(), "port": port})
    if len(controls) < 2:
        raise ValueError("At least two Internet controls are required")
    return controls


def filter_log_lines(lines: list[str], category: str) -> list[str]:
    needles = {
        "All events": (),
        "Remote targets": ("TARGET", "MODEM", "REMOTE MODEM", "ILIADBOX"),
        "Observer Internet": ("OBSERVER INTERNET", "Internet access"),
        "Restarts": ("RESTART", "BOOT"),
        "Notifications": ("TELEGRAM", "EMAIL", "NOTIFICATION", "ALERT SENT"),
    }
    selected = needles.get(category, ())
    if not selected:
        return lines
    return [line for line in lines if any(needle.lower() in line.lower() for needle in selected)]


def read_env_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if separator:
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def update_env_file(path: Path, updates: dict[str, str]) -> None:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    remaining = dict(updates)
    output: list[str] = []
    for line in lines:
        stripped = line.strip()
        key, separator, _value = stripped.partition("=")
        normalized_key = key.strip()
        if separator and normalized_key in remaining and not stripped.startswith("#"):
            output.append(f"{normalized_key}={remaining.pop(normalized_key)}")
        else:
            output.append(line)
    if remaining and output and output[-1] != "":
        output.append("")
    output.extend(f"{key}={value}" for key, value in remaining.items())
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text("\n".join(output) + "\n", encoding="utf-8")
    if not IS_WINDOWS:
        temporary.chmod(0o600)
    os.replace(temporary, path)


def run_powershell(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=15,
        creationflags=CREATE_NO_WINDOW,
        check=False,
    )


def find_monitor_task() -> str | None:
    if not IS_WINDOWS:
        result = subprocess.run(
            ["systemctl", "--user", "show", LINUX_SERVICE, "--property=LoadState", "--value"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return LINUX_SERVICE if result.stdout.strip() == "loaded" else None
    quoted = ",".join(f"'{name.replace(chr(39), chr(39) * 2)}'" for name in TASK_NAMES)
    result = run_powershell(
        f"$names=@({quoted}); foreach($name in $names){{"
        "$task=Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue; "
        "if($task){Write-Output $name; break}}"
    )
    return result.stdout.strip() or None


def restart_monitor_task() -> tuple[bool, str]:
    task_name = find_monitor_task()
    if not task_name:
        return False, "The background monitor service was not found."
    if not IS_WINDOWS:
        result = subprocess.run(
            ["systemctl", "--user", "restart", task_name],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if result.returncode:
            return False, result.stderr.strip() or "The systemd service could not be restarted."
        return True, f"{task_name} was restarted."
    escaped = task_name.replace("'", "''")
    result = run_powershell(
        f"Stop-ScheduledTask -TaskName '{escaped}' -ErrorAction SilentlyContinue; "
        "Start-Sleep -Milliseconds 500; "
        f"Start-ScheduledTask -TaskName '{escaped}'"
    )
    if result.returncode:
        return False, result.stderr.strip() or "Windows could not restart the monitor task."
    return True, f"{task_name} was restarted."


def set_automatic_start(enabled: bool) -> tuple[bool, str]:
    if not IS_WINDOWS:
        action = "enable" if enabled else "disable"
        result = subprocess.run(
            ["systemctl", "--user", action, LINUX_SERVICE],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if result.returncode:
            return False, result.stderr.strip() or "The systemd startup setting could not be changed."
        autostart = USER_DIRECTORY / ".config" / "autostart" / "internet-connection-and-remote-device-monitor-gui.desktop"
        if autostart.exists():
            lines = autostart.read_text(encoding="utf-8").splitlines()
            key = "X-GNOME-Autostart-enabled="
            replacement = key + ("true" if enabled else "false")
            lines = [replacement if line.startswith(key) else line for line in lines]
            if not any(line.startswith(key) for line in lines):
                lines.append(replacement)
            autostart.write_text("\n".join(lines) + "\n", encoding="utf-8")
        state = "enabled" if enabled else "disabled"
        return True, f"Automatic start was {state}."
    value = "$true" if enabled else "$false"
    names = ",".join(
        f"'{name.replace(chr(39), chr(39) * 2)}'"
        for name in (*TASK_NAMES, *GUI_TASK_NAMES)
    )
    result = run_powershell(
        f"$enabled={value}; $names=@({names}); foreach($name in $names){{"
        "$task=Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue; "
        "if($task){foreach($trigger in $task.Triggers){$trigger.Enabled=$enabled}; "
        "Set-ScheduledTask -InputObject $task | Out-Null}}"
    )
    if result.returncode:
        return False, result.stderr.strip() or "Automatic-start settings could not be updated."
    state = "enabled" if enabled else "disabled"
    return True, f"Automatic start was {state}."


def create_desktop_shortcut(app_dir: Path = ROOT) -> tuple[bool, str]:
    if not IS_WINDOWS:
        desktop = USER_DIRECTORY / "Desktop"
        desktop.mkdir(parents=True, exist_ok=True)
        shortcut = desktop / "internet-connection-and-remote-device-monitor.desktop"
        shortcut.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Internet Connection & Remote Device Monitor\n"
            f'Exec="{sys.executable}" "{app_dir / "gui.py"}"\n'
            f"Icon={ICON_PNG}\n"
            "Terminal=false\n"
            "Categories=Network;Utility;\n",
            encoding="utf-8",
        )
        shortcut.chmod(0o755)
        return True, f"Desktop shortcut created: {shortcut}"
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        pythonw = Path(sys.executable)
    desktop = Path(os.environ.get("USERPROFILE", str(app_dir))) / "Desktop"
    shortcut = desktop / "Internet Connection & Remote Device Monitor.lnk"
    arguments = f'"{app_dir / "gui.py"}"'
    script = (
        "$shell=New-Object -ComObject WScript.Shell; "
        f"$shortcut=$shell.CreateShortcut('{str(shortcut).replace(chr(39), chr(39) * 2)}'); "
        f"$shortcut.TargetPath='{str(pythonw).replace(chr(39), chr(39) * 2)}'; "
        f"$shortcut.Arguments='{arguments.replace(chr(39), chr(39) * 2)}'; "
        f"$shortcut.WorkingDirectory='{str(app_dir).replace(chr(39), chr(39) * 2)}'; "
        f"$shortcut.IconLocation='{str(ICON_ICO).replace(chr(39), chr(39) * 2)}'; "
        "$shortcut.Description='Open Internet Connection & Remote Device Monitor'; $shortcut.Save()"
    )
    result = run_powershell(script)
    if result.returncode:
        return False, result.stderr.strip() or "The desktop shortcut could not be created."
    return True, f"Desktop shortcut created: {shortcut}"


class MonitorGUI:
    def __init__(self, config_path: Path, start_minimized: bool = False, *, app_dir: Path = ROOT) -> None:
        if tk is None or Image is None or ImageTk is None:
            raise RuntimeError("The GUI requires Tk and Pillow; the background monitor can run without them")
        if pystray is None:
            raise RuntimeError("The GUI requires pystray and a graphical system-tray backend")
        self.config_path = config_path.resolve()
        self.app_dir = app_dir.resolve()
        self.env_path = self.app_dir / ".env"
        self.use_tray_icon = core.load_settings(self.config_path).use_tray_icon
        self.root = tk.Tk()
        self.root.title("Internet Connection & Remote Device Monitor")
        self.root.geometry("900x680")
        self.root.minsize(760, 560)
        if ICON_PNG.exists():
            window_icon = Image.open(ICON_PNG).convert("RGBA")
            window_icon.thumbnail((64, 64), Image.Resampling.LANCZOS)
            self.window_icon = ImageTk.PhotoImage(window_icon)
            self.root.iconphoto(True, self.window_icon)
        if IS_WINDOWS and ICON_ICO.exists():
            self.root.iconbitmap(default=str(ICON_ICO))
        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)
        self.tray_icon: pystray.Icon | None = None
        self._closing = False
        self._status_refresh_running = False
        self._build_style()
        self._build_ui()
        self.load_form()
        self.load_notification_form()
        self.refresh_logs()
        self.refresh_status()
        if self.use_tray_icon:
            self._start_tray()
        self.root.after(10_000, self._periodic_refresh)
        if start_minimized and self.use_tray_icon:
            self.root.withdraw()

    def _build_style(self) -> None:
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Title.TLabel", font=("Segoe UI", 18, "bold"), foreground="#343a66")
        style.configure("StatusGood.TLabel", font=("Segoe UI", 11, "bold"), foreground="#2d7d68")
        style.configure("StatusBad.TLabel", font=("Segoe UI", 11, "bold"), foreground="#a34d62")
        style.configure("Card.TLabelframe", padding=12)

    def _build_ui(self) -> None:
        header = ttk.Frame(self.root, padding=(18, 14))
        header.pack(fill="x")
        if ICON_PNG.exists():
            image = Image.open(ICON_PNG).convert("RGBA")
            image.thumbnail((64, 64), Image.Resampling.LANCZOS)
            self.header_image = ImageTk.PhotoImage(image)
            ttk.Label(header, image=self.header_image).pack(side="left", padx=(0, 14))
        title_box = ttk.Frame(header)
        title_box.pack(side="left", fill="x", expand=True)
        ttk.Label(title_box, text="Internet Connection & Remote Device Monitor", style="Title.TLabel").pack(anchor="w")

        notebook = ttk.Notebook(self.root)
        notebook.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        self.status_tab = ttk.Frame(notebook, padding=14)
        self.settings_tab = ttk.Frame(notebook, padding=14)
        self.targets_tab = ttk.Frame(notebook, padding=14)
        self.notifications_tab = ttk.Frame(notebook, padding=14)
        self.logs_tab = ttk.Frame(notebook, padding=14)
        notebook.add(self.status_tab, text="Status")
        notebook.add(self.settings_tab, text="Settings")
        notebook.add(self.targets_tab, text="Remote targets")
        notebook.add(self.notifications_tab, text="Notifications")
        notebook.add(self.logs_tab, text="Event logs")
        self._build_status_tab()
        self._build_settings_tab()
        self._build_targets_tab()
        self._build_notifications_tab()
        self._build_logs_tab()

    def _build_status_tab(self) -> None:
        card = ttk.LabelFrame(self.status_tab, text="Live monitor status", style="Card.TLabelframe")
        card.pack(fill="x")
        self.status_values: dict[str, ttk.Label] = {}
        rows = (
            ("Monitor process", "process"),
            ("Scheduled task" if IS_WINDOWS else "Systemd service", "task"),
            ("Observer Internet", "internet"),
            ("Remote targets", "modem"),
            ("Last completed check", "last_cycle"),
            ("Internet failures", "internet_failures"),
            ("Remote target failures", "modem_failures"),
        )
        for row, (label, key) in enumerate(rows):
            ttk.Label(card, text=label + ":").grid(row=row, column=0, sticky="w", padx=(0, 18), pady=5)
            value = ttk.Label(card, text="Loading…")
            value.grid(row=row, column=1, sticky="w", pady=5)
            self.status_values[key] = value
        card.columnconfigure(1, weight=1)

        buttons = ttk.Frame(self.status_tab)
        buttons.pack(fill="x", pady=14)
        ttk.Button(buttons, text="Refresh status", command=self.refresh_status).pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="Restart monitor", command=self.restart_monitor).pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="Create desktop shortcut", command=self.create_shortcut).pack(side="left")
        self.close_behavior_label = ttk.Label(
            self.status_tab,
            wraplength=760,
        )
        self.close_behavior_label.pack(anchor="w", pady=(8, 0))
        self._update_close_behavior_label()

    def _build_settings_tab(self) -> None:
        form = ttk.LabelFrame(self.settings_tab, text="Monitoring settings", style="Card.TLabelframe")
        form.pack(fill="both", expand=True)
        self.entries: dict[str, ttk.Entry] = {}
        fields = (
            ("Check interval (minutes)", "interval"),
            ("Connection timeout (seconds)", "timeout"),
            ("Observer Internet failure threshold", "observer_threshold"),
            ("Minimum successful Internet controls", "min_successes"),
            ("Repeat alert every (minutes)", "repeat_minutes"),
        )
        for row, (label, key) in enumerate(fields):
            ttk.Label(form, text=label + ":").grid(row=row, column=0, sticky="w", padx=(0, 12), pady=5)
            entry = ttk.Entry(form, width=34)
            entry.grid(row=row, column=1, sticky="ew", pady=5)
            self.entries[key] = entry
        ttk.Label(form, text="Internet controls (one host:port per line):").grid(
            row=len(fields), column=0, sticky="nw", padx=(0, 12), pady=5
        )
        self.controls_text = tk.Text(form, height=5, width=44, font=("Consolas", 10))
        self.controls_text.grid(row=len(fields), column=1, sticky="nsew", pady=5)
        self.notify_recovery = tk.BooleanVar(value=True)
        self.notify_observer_recovery = tk.BooleanVar(value=True)
        self.monitor_modem_enabled = tk.BooleanVar(value=True)
        self.monitor_observer_enabled = tk.BooleanVar(value=True)
        self.notify_restarts = tk.BooleanVar(value=True)
        self.repeat_alerts_enabled = tk.BooleanVar(value=False)
        self.start_automatically = tk.BooleanVar(value=True)
        self.use_tray_icon_var = tk.BooleanVar(value=True)
        options_row = len(fields) + 1
        ttk.Separator(form).grid(row=options_row, column=0, columnspan=2, sticky="ew", pady=8)
        ttk.Checkbutton(
            form,
            text="Monitor this computer's Internet connection",
            variable=self.monitor_observer_enabled,
        ).grid(row=options_row + 1, column=1, sticky="w", pady=3)
        ttk.Checkbutton(
            form,
            text="Monitor remote network targets",
            variable=self.monitor_modem_enabled,
        ).grid(row=options_row + 2, column=1, sticky="w", pady=3)
        ttk.Checkbutton(
            form,
            text="Send observer Internet recovery notifications",
            variable=self.notify_observer_recovery,
        ).grid(row=options_row + 3, column=1, sticky="w", pady=3)
        ttk.Checkbutton(
            form,
            text="Send remote-target recovery notifications",
            variable=self.notify_recovery,
        ).grid(row=options_row + 4, column=1, sticky="w", pady=3)
        ttk.Checkbutton(
            form,
            text="Send computer restart notifications",
            variable=self.notify_restarts,
        ).grid(row=options_row + 5, column=1, sticky="w", pady=3)
        ttk.Checkbutton(
            form,
            text="Repeat remote-target alerts while the problem continues",
            variable=self.repeat_alerts_enabled,
        ).grid(row=options_row + 6, column=1, sticky="w", pady=3)
        ttk.Checkbutton(
            form,
            text="Start automatically with the operating system",
            variable=self.start_automatically,
        ).grid(row=options_row + 7, column=1, sticky="w", pady=3)
        ttk.Checkbutton(
            form,
            text="Use the system-tray icon",
            variable=self.use_tray_icon_var,
            command=self._on_tray_option_changed,
        ).grid(row=options_row + 8, column=1, sticky="w", pady=3)
        form.columnconfigure(1, weight=1)
        form.rowconfigure(len(fields), weight=1)

        buttons = ttk.Frame(self.settings_tab)
        buttons.pack(fill="x", pady=(12, 0))
        ttk.Button(buttons, text="Save and restart monitor", command=self.save_settings).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(buttons, text="Reload settings", command=self.load_form).pack(side="left")
        ttk.Button(
            buttons, text="Test observer Internet", command=self.test_observer_internet
        ).pack(side="left", padx=(8, 0))

    def _build_targets_tab(self) -> None:
        self.target_rows: list[dict[str, object]] = []
        container = ttk.Frame(self.targets_tab)
        container.pack(fill="both", expand=True)
        container.columnconfigure(0, weight=3)
        container.columnconfigure(1, weight=2)
        container.rowconfigure(0, weight=1)

        list_card = ttk.LabelFrame(container, text="Configured remote targets", style="Card.TLabelframe")
        list_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.targets_tree = ttk.Treeview(
            list_card,
            columns=("name", "host", "port", "threshold", "enabled"),
            show="headings",
            selectmode="browse",
        )
        headings = {
            "name": ("Name", 145),
            "host": ("Host", 170),
            "port": ("Port", 60),
            "threshold": ("Failures", 65),
            "enabled": ("Enabled", 65),
        }
        for key, (label, width) in headings.items():
            self.targets_tree.heading(key, text=label)
            self.targets_tree.column(key, width=width, minwidth=50)
        target_scroll = ttk.Scrollbar(list_card, orient="vertical", command=self.targets_tree.yview)
        self.targets_tree.configure(yscrollcommand=target_scroll.set)
        self.targets_tree.grid(row=0, column=0, sticky="nsew")
        target_scroll.grid(row=0, column=1, sticky="ns")
        list_card.rowconfigure(0, weight=1)
        list_card.columnconfigure(0, weight=1)
        self.targets_tree.bind("<<TreeviewSelect>>", self._load_selected_target)

        editor = ttk.LabelFrame(container, text="Target details", style="Card.TLabelframe")
        editor.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self.target_entries: dict[str, ttk.Entry] = {}
        target_fields = (
            ("Display name", "name"),
            ("Host or IP", "host"),
            ("TCP port", "port"),
            ("Failure threshold", "failure_threshold"),
        )
        for row, (label, key) in enumerate(target_fields):
            ttk.Label(editor, text=label + ":").grid(row=row, column=0, sticky="w", pady=5)
            entry = ttk.Entry(editor)
            entry.grid(row=row, column=1, sticky="ew", padx=(10, 0), pady=5)
            self.target_entries[key] = entry
        self.target_enabled = tk.BooleanVar(value=True)
        ttk.Checkbutton(editor, text="Enable this target", variable=self.target_enabled).grid(
            row=len(target_fields), column=1, sticky="w", padx=(10, 0), pady=6
        )
        editor.columnconfigure(1, weight=1)
        editor_buttons = ttk.Frame(editor)
        editor_buttons.grid(row=len(target_fields) + 1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(editor_buttons, text="Add new", command=self.add_target).pack(side="left", padx=(0, 6))
        ttk.Button(editor_buttons, text="Update selected", command=self.update_target).pack(side="left", padx=(0, 6))
        ttk.Button(editor_buttons, text="Remove", command=self.remove_target).pack(side="left")
        ttk.Button(editor, text="Test selected target", command=self.test_selected_target).grid(
            row=len(target_fields) + 2, column=0, columnspan=2, sticky="ew", pady=(10, 0)
        )
        ttk.Label(
            self.targets_tab,
            text=(
                "Changes to this list become active after selecting "
                "Save and restart monitor on the Settings tab."
            ),
        ).pack(anchor="w", pady=(10, 0))

    def _build_notifications_tab(self) -> None:
        self.notification_entries: dict[str, ttk.Entry] = {}
        self.telegram_enabled = tk.BooleanVar(value=False)
        self.email_enabled = tk.BooleanVar(value=False)
        self.rss_enabled = tk.BooleanVar(value=False)

        columns = ttk.Frame(self.notifications_tab)
        columns.pack(fill="both", expand=True)
        columns.columnconfigure(0, weight=1)
        columns.columnconfigure(1, weight=1)

        telegram = ttk.LabelFrame(columns, text="Telegram", style="Card.TLabelframe")
        telegram.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=(0, 8))
        ttk.Checkbutton(
            telegram, text="Enable Telegram notifications", variable=self.telegram_enabled
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self._add_notification_entry(telegram, 1, "Bot token", "TELEGRAM_BOT_TOKEN", secret=True)
        self._add_notification_entry(telegram, 2, "Chat ID", "TELEGRAM_CHAT_ID")
        telegram.columnconfigure(1, weight=1)

        email = ttk.LabelFrame(columns, text="Email (SMTP)", style="Card.TLabelframe")
        email.grid(row=0, column=1, rowspan=2, sticky="nsew", padx=(6, 0), pady=(0, 8))
        ttk.Checkbutton(
            email, text="Enable email notifications", variable=self.email_enabled
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        email_fields = (
            ("SMTP host", "SMTP_HOST", False),
            ("SMTP port", "SMTP_PORT", False),
            ("Username", "SMTP_USERNAME", False),
            ("Password", "SMTP_PASSWORD", True),
            ("From address", "EMAIL_FROM", False),
            ("Recipients", "EMAIL_TO", False),
        )
        for row, (label, key, secret) in enumerate(email_fields, start=1):
            self._add_notification_entry(email, row, label, key, secret=secret)
        ttk.Label(email, text="Security:").grid(row=7, column=0, sticky="w", padx=(0, 10), pady=4)
        self.smtp_security = tk.StringVar(value="starttls")
        ttk.Combobox(
            email,
            textvariable=self.smtp_security,
            values=("starttls", "ssl", "none"),
            state="readonly",
            width=18,
        ).grid(row=7, column=1, sticky="ew", pady=4)
        email.columnconfigure(1, weight=1)

        rss = ttk.LabelFrame(columns, text="RSS feed", style="Card.TLabelframe")
        rss.grid(row=1, column=0, sticky="nsew", padx=(0, 6), pady=(0, 8))
        ttk.Checkbutton(rss, text="Enable RSS feed", variable=self.rss_enabled).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 6)
        )
        self._add_notification_entry(rss, 1, "Local feed file", "RSS_FILE")
        self._add_notification_entry(rss, 2, "Public URL (optional)", "RSS_PUBLIC_URL")
        self._add_notification_entry(rss, 3, "Feed title", "RSS_TITLE")
        rss.columnconfigure(1, weight=1)

        ttk.Label(
            self.notifications_tab,
            text=(
                "Credentials are stored only in the local .env file. RSS creates a local XML "
                "file; publishing it on the Internet requires a separate web server or shared folder."
            ),
            wraplength=820,
        ).pack(anchor="w", pady=(2, 8))
        buttons = ttk.Frame(self.notifications_tab)
        buttons.pack(fill="x")
        ttk.Button(
            buttons,
            text="Save and restart monitor",
            command=self.save_notification_settings,
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            buttons, text="Reload notification settings", command=self.load_notification_form
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            buttons, text="Send test notification", command=self.send_test_notification
        ).pack(side="left", padx=(0, 8))
        for channel, label in (("telegram", "Test Telegram"), ("email", "Test email"), ("rss", "Test RSS")):
            ttk.Button(
                buttons,
                text=label,
                command=lambda selected=channel: self.send_test_channel(selected),
            ).pack(side="left", padx=(0, 6))

    def _add_notification_entry(
        self,
        parent: ttk.LabelFrame,
        row: int,
        label: str,
        key: str,
        secret: bool = False,
    ) -> None:
        ttk.Label(parent, text=label + ":").grid(
            row=row, column=0, sticky="w", padx=(0, 10), pady=4
        )
        entry = ttk.Entry(parent, show="•" if secret else "")
        entry.grid(row=row, column=1, sticky="ew", pady=4)
        self.notification_entries[key] = entry

    def _build_logs_tab(self) -> None:
        toolbar = ttk.Frame(self.logs_tab)
        toolbar.pack(fill="x", pady=(0, 8))
        ttk.Label(toolbar, text="Category:").pack(side="left")
        self.log_category = tk.StringVar(value="All events")
        category = ttk.Combobox(
            toolbar,
            textvariable=self.log_category,
            values=("All events", "Remote targets", "Observer Internet", "Restarts", "Notifications"),
            state="readonly",
            width=20,
        )
        category.pack(side="left", padx=8)
        category.bind("<<ComboboxSelected>>", lambda _event: self.refresh_logs())
        ttk.Button(toolbar, text="Refresh logs", command=self.refresh_logs).pack(side="left", padx=(0, 8))
        ttk.Button(toolbar, text="Open log folder", command=self.open_log_folder).pack(side="left")

        container = ttk.Frame(self.logs_tab)
        container.pack(fill="both", expand=True)
        self.log_text = tk.Text(container, wrap="none", font=("Consolas", 9), state="disabled")
        vertical = ttk.Scrollbar(container, orient="vertical", command=self.log_text.yview)
        horizontal = ttk.Scrollbar(container, orient="horizontal", command=self.log_text.xview)
        self.log_text.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        container.rowconfigure(0, weight=1)
        container.columnconfigure(0, weight=1)

    def _target_from_editor(self, target_id: str | None = None) -> dict[str, object]:
        name = self.target_entries["name"].get().strip()
        host = self.target_entries["host"].get().strip()
        if not name:
            raise ValueError("Target display name is required")
        if not host or "://" in host or any(character.isspace() for character in host):
            raise ValueError("Target host is invalid")
        port = int(self.target_entries["port"].get())
        threshold = int(self.target_entries["failure_threshold"].get())
        if not 1 <= port <= 65535:
            raise ValueError("Target port must be between 1 and 65535")
        if threshold < 1:
            raise ValueError("Target failure threshold must be at least 1")
        return {
            "id": target_id or str(uuid.uuid4()),
            "name": name,
            "host": host,
            "port": port,
            "failure_threshold": threshold,
            "enabled": self.target_enabled.get(),
        }

    def _refresh_targets_tree(self, select_id: str | None = None) -> None:
        self.targets_tree.delete(*self.targets_tree.get_children())
        for target in self.target_rows:
            target_id = str(target["id"])
            self.targets_tree.insert(
                "",
                "end",
                iid=target_id,
                values=(
                    target["name"],
                    target["host"],
                    target["port"],
                    target["failure_threshold"],
                    "Yes" if target.get("enabled", True) else "No",
                ),
            )
        if select_id and self.targets_tree.exists(select_id):
            self.targets_tree.selection_set(select_id)
            self.targets_tree.focus(select_id)

    def _load_selected_target(self, _event=None) -> None:
        selection = self.targets_tree.selection()
        if not selection:
            return
        target_id = selection[0]
        target = next((item for item in self.target_rows if str(item["id"]) == target_id), None)
        if target is None:
            return
        for key in ("name", "host", "port", "failure_threshold"):
            self.target_entries[key].delete(0, "end")
            self.target_entries[key].insert(0, str(target[key]))
        self.target_enabled.set(bool(target.get("enabled", True)))

    def add_target(self) -> None:
        try:
            target = self._target_from_editor()
            self.target_rows.append(target)
            self._refresh_targets_tree(str(target["id"]))
        except Exception as exc:
            messagebox.showerror("Target error", str(exc))

    def update_target(self) -> None:
        try:
            selection = self.targets_tree.selection()
            if not selection:
                raise ValueError("Select a target to update")
            target_id = selection[0]
            replacement = self._target_from_editor(target_id)
            index = next(
                index for index, item in enumerate(self.target_rows)
                if str(item["id"]) == target_id
            )
            self.target_rows[index] = replacement
            self._refresh_targets_tree(target_id)
        except Exception as exc:
            messagebox.showerror("Target error", str(exc))

    def remove_target(self) -> None:
        selection = self.targets_tree.selection()
        if not selection:
            messagebox.showerror("Target error", "Select a target to remove")
            return
        if len(self.target_rows) <= 1:
            messagebox.showerror("Target error", "At least one target must remain configured")
            return
        target_id = selection[0]
        self.target_rows = [item for item in self.target_rows if str(item["id"]) != target_id]
        self._refresh_targets_tree()

    def load_form(self) -> None:
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            values = {
                "interval": data["interval_minutes"],
                "timeout": data["timeout_seconds"],
                "observer_threshold": data["observer_failure_threshold"],
                "min_successes": data["internet_min_successes"],
                "repeat_minutes": data.get("repeat_alert_minutes", 60),
            }
            for key, value in values.items():
                self.entries[key].delete(0, "end")
                self.entries[key].insert(0, str(value))
            controls = "\n".join(
                f"{item['host']}:{item['port']}" for item in data["internet_controls"]
            )
            self.controls_text.delete("1.0", "end")
            self.controls_text.insert("1.0", controls)
            self.notify_recovery.set(bool(data.get("notify_recovery", True)))
            self.notify_observer_recovery.set(bool(data.get("notify_observer_recovery", True)))
            self.notify_restarts.set(bool(data.get("notify_restarts", True)))
            self.repeat_alerts_enabled.set(bool(data.get("repeat_alerts_enabled", False)))
            self.monitor_modem_enabled.set(bool(data.get("monitor_modem_enabled", True)))
            self.monitor_observer_enabled.set(
                bool(data.get("monitor_observer_internet_enabled", True))
            )
            self.start_automatically.set(bool(data.get("start_automatically", True)))
            self.use_tray_icon_var.set(bool(data.get("use_tray_icon", True)))
            targets = data.get("targets")
            if not isinstance(targets, list) or not targets:
                legacy = data["modem"]
                targets = [{
                    "id": "default",
                    "name": "Primary remote target",
                    "host": legacy["host"],
                    "port": legacy["port"],
                    "failure_threshold": data.get("failure_threshold", 2),
                    "enabled": True,
                }]
            self.target_rows = [dict(target) for target in targets]
            self._refresh_targets_tree(str(self.target_rows[0]["id"]))
            self._load_selected_target()
        except Exception as exc:
            messagebox.showerror("Settings error", f"Settings could not be loaded:\n{exc}")

    def save_settings(self) -> None:
        try:
            existing = json.loads(self.config_path.read_text(encoding="utf-8"))
            interval = float(self.entries["interval"].get())
            timeout = float(self.entries["timeout"].get())
            observer_threshold = int(self.entries["observer_threshold"].get())
            min_successes = int(self.entries["min_successes"].get())
            repeat_minutes = float(self.entries["repeat_minutes"].get())
            controls = parse_controls(self.controls_text.get("1.0", "end"))
            if interval <= 0 or timeout <= 0:
                raise ValueError("Interval and timeout must be greater than zero")
            if observer_threshold < 1:
                raise ValueError("Observer failure threshold must be at least 1")
            if repeat_minutes <= 0:
                raise ValueError("Repeat alert interval must be greater than zero")
            if not 1 <= min_successes <= len(controls):
                raise ValueError("Minimum successes must fit the number of Internet controls")
            if not self.target_rows:
                raise ValueError("At least one remote target is required")
            first_target = self.target_rows[0]
            existing.update(
                {
                    "modem": {
                        "host": first_target["host"],
                        "port": first_target["port"],
                    },
                    "targets": self.target_rows,
                    "interval_minutes": interval,
                    "timeout_seconds": timeout,
                    "failure_threshold": first_target["failure_threshold"],
                    "internet_controls": controls,
                    "internet_min_successes": min_successes,
                    "observer_failure_threshold": observer_threshold,
                    "notify_recovery": self.notify_recovery.get(),
                    "notify_observer_recovery": self.notify_observer_recovery.get(),
                    "notify_restarts": self.notify_restarts.get(),
                    "repeat_alerts_enabled": self.repeat_alerts_enabled.get(),
                    "repeat_alert_minutes": repeat_minutes,
                    "monitor_modem_enabled": self.monitor_modem_enabled.get(),
                    "monitor_observer_internet_enabled": self.monitor_observer_enabled.get(),
                    "start_automatically": self.start_automatically.get(),
                    "use_tray_icon": self.use_tray_icon_var.get(),
                }
            )
            temporary = self.config_path.with_suffix(self.config_path.suffix + ".tmp")
            temporary.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
            core.load_settings(temporary)
            os.replace(temporary, self.config_path)
            automatic_ok, automatic_detail = set_automatic_start(
                self.start_automatically.get()
            )
            if not automatic_ok:
                raise RuntimeError(automatic_detail)
            success, detail = restart_monitor_task()
            if not success:
                raise RuntimeError(detail)
            self._apply_tray_preference(self.use_tray_icon_var.get())
            messagebox.showinfo("Settings saved", "Settings were saved and the monitor was restarted.")
            self.refresh_status()
        except Exception as exc:
            messagebox.showerror("Settings error", str(exc))

    def load_notification_form(self) -> None:
        try:
            values = read_env_values(self.env_path)
            telegram_default = bool(
                values.get("TELEGRAM_BOT_TOKEN") and values.get("TELEGRAM_CHAT_ID")
            )
            self.telegram_enabled.set(
                values.get("TELEGRAM_ENABLED", str(telegram_default)).lower() == "true"
            )
            self.email_enabled.set(values.get("EMAIL_ENABLED", "false").lower() == "true")
            self.rss_enabled.set(values.get("RSS_ENABLED", "false").lower() == "true")
            defaults = {
                "SMTP_PORT": "587",
                "RSS_FILE": "internet-connection-and-remote-device-monitor.xml",
                "RSS_TITLE": "Internet Connection & Remote Device Monitor events",
            }
            for key, entry in self.notification_entries.items():
                entry.delete(0, "end")
                entry.insert(0, values.get(key, defaults.get(key, "")))
            self.smtp_security.set(values.get("SMTP_SECURITY", "starttls") or "starttls")
        except Exception as exc:
            messagebox.showerror(
                "Notification settings error", f"Notification settings could not be loaded:\n{exc}"
            )

    def save_notification_settings(self) -> None:
        try:
            values = {key: entry.get().strip() for key, entry in self.notification_entries.items()}
            for key, value in values.items():
                if "\n" in value or "\r" in value:
                    raise ValueError(f"{key} cannot contain line breaks")

            telegram_enabled = self.telegram_enabled.get()
            email_enabled = self.email_enabled.get()
            rss_enabled = self.rss_enabled.get()
            if not any((telegram_enabled, email_enabled, rss_enabled)):
                raise ValueError("Enable at least one notification channel")
            if telegram_enabled and not all(
                (values["TELEGRAM_BOT_TOKEN"], values["TELEGRAM_CHAT_ID"])
            ):
                raise ValueError("Telegram requires a bot token and chat ID")
            if email_enabled:
                required = ("SMTP_HOST", "EMAIL_FROM", "EMAIL_TO")
                if not all(values[key] for key in required):
                    raise ValueError("Email requires an SMTP host, sender, and recipient")
                port = int(values["SMTP_PORT"])
                if not 1 <= port <= 65535:
                    raise ValueError("SMTP port must be between 1 and 65535")
            if rss_enabled and not values["RSS_FILE"]:
                raise ValueError("RSS requires a local feed file")

            updates = {
                "TELEGRAM_ENABLED": str(telegram_enabled).lower(),
                "TELEGRAM_BOT_TOKEN": values["TELEGRAM_BOT_TOKEN"],
                "TELEGRAM_CHAT_ID": values["TELEGRAM_CHAT_ID"],
                "EMAIL_ENABLED": str(email_enabled).lower(),
                "SMTP_HOST": values["SMTP_HOST"],
                "SMTP_PORT": values["SMTP_PORT"],
                "SMTP_SECURITY": self.smtp_security.get(),
                "SMTP_USERNAME": values["SMTP_USERNAME"],
                "SMTP_PASSWORD": values["SMTP_PASSWORD"],
                "EMAIL_FROM": values["EMAIL_FROM"],
                "EMAIL_TO": values["EMAIL_TO"],
                "RSS_ENABLED": str(rss_enabled).lower(),
                "RSS_FILE": values["RSS_FILE"],
                "RSS_PUBLIC_URL": values["RSS_PUBLIC_URL"],
                "RSS_TITLE": values["RSS_TITLE"] or "Internet Connection & Remote Device Monitor events",
            }
            update_env_file(self.env_path, updates)
            success, detail = restart_monitor_task()
            if not success:
                raise RuntimeError(detail)
            messagebox.showinfo(
                "Notification settings saved",
                "Notification settings were saved and the monitor was restarted.",
            )
            self.root.after(1500, self.refresh_status)
        except Exception as exc:
            messagebox.showerror("Notification settings error", str(exc))

    def _collect_status(self) -> dict[str, object]:
        settings = core.load_settings(self.config_path)
        state = {}
        if settings.state_file.exists():
            state = json.loads(settings.state_file.read_text(encoding="utf-8"))
        task_name = find_monitor_task()
        task_state = "Not installed"
        process_count = 0
        if task_name:
            if IS_WINDOWS:
                escaped = task_name.replace("'", "''")
                monitor_path = str(self.app_dir / "monitor.py").replace("'", "''")
                result = run_powershell(
                    f"$task=Get-ScheduledTask -TaskName '{escaped}' -ErrorAction SilentlyContinue; "
                    f"$target='{monitor_path}'; "
                    "$count=@(Get-CimInstance Win32_Process | Where-Object {"
                    "$_.Name -match 'python' -and $_.CommandLine -like ('*'+$target+'*')}).Count; "
                    "[pscustomobject]@{State=[string]$task.State;Count=$count}|ConvertTo-Json -Compress"
                )
                if result.stdout.strip():
                    task_data = json.loads(result.stdout)
                    task_state = task_data.get("State", "Unknown")
                    process_count = int(task_data.get("Count", 0))
            else:
                active = subprocess.run(
                    ["systemctl", "--user", "is-active", task_name],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                task_state = "Running" if active.stdout.strip() == "active" else "Stopped"
                pid = subprocess.run(
                    ["systemctl", "--user", "show", task_name, "--property=MainPID", "--value"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                process_count = 1 if pid.stdout.strip() not in {"", "0"} else 0
        task_running = task_state.lower() == "running"
        target_states = state.get("targets", {}) if isinstance(state.get("targets"), dict) else {}
        enabled_targets = [target for target in settings.targets if target.enabled]
        if settings.monitor_modem_enabled and enabled_targets:
            up_count = sum(
                target_states.get(target.target_id, {}).get("status") == "up"
                for target in enabled_targets
            )
            down_count = sum(
                target_states.get(target.target_id, {}).get("status") == "down"
                for target in enabled_targets
            )
            modem_status = f"{up_count}/{len(enabled_targets)} up"
            if down_count:
                modem_status += f", {down_count} down"
            modem_ok = up_count == len(enabled_targets)
            modem_failures = sum(
                int(target_states.get(target.target_id, {}).get("consecutive_failures", 0))
                for target in enabled_targets
            )
        elif settings.monitor_modem_enabled:
            modem_status, modem_ok, modem_failures = "No enabled targets", False, 0
        else:
            modem_status, modem_ok, modem_failures = "Disabled in settings", True, 0
        return {
            # Task Scheduler remains in Running state only while its direct monitor process is alive.
            # This is more reliable across interactive and background Windows sessions than WMI alone.
            "process": "Running" if task_running else "Stopped",
            "process_ok": task_running,
            "task": task_state,
            "task_ok": task_running,
            "modem": modem_status,
            "modem_ok": modem_ok,
            "internet": (
                str(state.get("observer_internet", "unknown")).title()
                if settings.monitor_observer_internet_enabled
                else "Disabled in settings"
            ),
            "internet_ok": (
                not settings.monitor_observer_internet_enabled
                or state.get("observer_internet") == "up"
            ),
            "last_cycle": state.get("last_cycle_at") or "No completed check recorded",
            "modem_failures": modem_failures,
            "internet_failures": state.get("consecutive_observer_failures", 0),
        }

    def refresh_status(self) -> None:
        if self._status_refresh_running or self._closing:
            return
        self._status_refresh_running = True

        def worker() -> None:
            try:
                status = self._collect_status()
                self.root.after(0, lambda: self._apply_status(status))
            except Exception as exc:
                self.root.after(0, lambda: self._apply_status_error(str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_status(self, status: dict[str, object]) -> None:
        self._status_refresh_running = False
        for key in ("process", "task", "modem", "internet", "last_cycle", "modem_failures", "internet_failures"):
            self.status_values[key].configure(text=str(status[key]))
        for key in ("process", "task", "modem", "internet"):
            self.status_values[key].configure(
                style="StatusGood.TLabel" if status.get(f"{key}_ok") else "StatusBad.TLabel"
            )
        healthy = bool(status.get("process_ok") and status.get("modem_ok") and status.get("internet_ok"))
        if self.tray_icon:
            self.tray_icon.title = (
                "Internet Connection & Remote Device Monitor — Running"
                if healthy
                else "Internet Connection & Remote Device Monitor — Attention required"
            )

    def _apply_status_error(self, detail: str) -> None:
        self._status_refresh_running = False
        self.status_values["process"].configure(text=f"Status unavailable: {detail}", style="StatusBad.TLabel")

    def refresh_logs(self) -> None:
        try:
            settings = core.load_settings(self.config_path)
            files = sorted(
                settings.log_file.parent.glob(settings.log_file.name + "*"),
                key=lambda path: path.stat().st_mtime,
            )
            lines: list[str] = []
            for path in files:
                lines.extend(path.read_text(encoding="utf-8", errors="replace").splitlines())
            lines = filter_log_lines(lines, self.log_category.get())[-5000:]
            content = "\n".join(lines) if lines else "No matching events have been recorded."
        except Exception as exc:
            content = f"Logs could not be loaded: {exc}"
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.insert("1.0", content)
        self.log_text.configure(state="disabled")
        self.log_text.see("end")

    def restart_monitor(self) -> None:
        success, detail = restart_monitor_task()
        if success:
            messagebox.showinfo("Monitor restarted", detail)
            self.root.after(1500, self.refresh_status)
        else:
            messagebox.showerror("Restart failed", detail)

    def test_observer_internet(self) -> None:
        def worker() -> None:
            try:
                settings = core.load_settings(self.config_path)
                ok, results = core.verify_observer_internet(settings)
                details = "\n".join(
                    f"{'OK' if result.ok else 'FAILED'} — {result.detail}" for result in results
                )
                title = "Observer Internet test passed" if ok else "Observer Internet test failed"
                self.root.after(0, lambda: messagebox.showinfo(title, details))
            except Exception as exc:
                detail = str(exc)
                self.root.after(0, lambda: messagebox.showerror("Observer Internet test", detail))
        threading.Thread(target=worker, daemon=True).start()

    def test_selected_target(self) -> None:
        selection = self.targets_tree.selection()
        if not selection:
            messagebox.showerror("Target test", "Select a target to test")
            return
        target_id = selection[0]
        target = dict(next(item for item in self.target_rows if str(item["id"]) == target_id))
        try:
            timeout = float(self.entries["timeout"].get())
        except ValueError:
            messagebox.showerror("Target test", "Connection timeout must be numeric")
            return

        def worker() -> None:
            try:
                result = core.tcp_probe(core.Endpoint(str(target["host"]), int(target["port"])), timeout)
                title = "Target test passed" if result.ok else "Target test failed"
                self.root.after(
                    0,
                    lambda: messagebox.showinfo(
                        title, f"{target['name']}\n{result.detail}"
                    ),
                )
            except Exception as exc:
                detail = str(exc)
                self.root.after(0, lambda: messagebox.showerror("Target test", detail))
        threading.Thread(target=worker, daemon=True).start()

    def send_test_notification(self) -> None:
        try:
            for key in NOTIFICATION_ENV_KEYS:
                os.environ.pop(key, None)
            notifier = core.build_notifier(False, self.env_path)
            notifier.send(f"[TEST OK] Internet Connection & Remote Device Monitor GUI\nTime: {core.timestamp()}")
            messagebox.showinfo("Notification test", "The test notification was sent.")
        except Exception as exc:
            messagebox.showerror("Notification test failed", str(exc))

    def send_test_channel(self, channel: str) -> None:
        try:
            for key in NOTIFICATION_ENV_KEYS:
                os.environ.pop(key, None)
            channels = core.build_notification_channels(self.env_path)
            notifier = channels.get(channel)
            if notifier is None:
                raise ValueError(f"{channel.title()} notifications are not enabled")
            notifier.send(
                f"[TEST OK] Internet Connection & Remote Device Monitor {channel.title()} channel\nTime: {core.timestamp()}"
            )
            messagebox.showinfo("Notification test", f"The {channel.title()} test was sent.")
        except Exception as exc:
            messagebox.showerror("Notification test failed", str(exc))

    def create_shortcut(self) -> None:
        success, detail = create_desktop_shortcut(self.app_dir)
        if success:
            messagebox.showinfo("Desktop shortcut", detail)
        else:
            messagebox.showerror("Shortcut error", detail)

    def open_log_folder(self) -> None:
        try:
            settings = core.load_settings(self.config_path)
            if IS_WINDOWS:
                os.startfile(str(settings.log_file.parent))
            else:
                subprocess.Popen(["xdg-open", str(settings.log_file.parent)])
        except Exception as exc:
            messagebox.showerror("Folder error", str(exc))

    def _start_tray(self) -> None:
        if not ICON_PNG.exists() or self.tray_icon is not None:
            return
        image = Image.open(ICON_PNG).convert("RGBA")
        menu = pystray.Menu(
            pystray.MenuItem("Open Internet Connection & Remote Device Monitor", lambda _icon, _item: self.root.after(0, self.show_window), default=True),
            pystray.MenuItem("Refresh status", lambda _icon, _item: self.root.after(0, self.refresh_status)),
            pystray.MenuItem("Exit GUI", lambda _icon, _item: self.root.after(0, self.exit_application)),
        )
        self.tray_icon = pystray.Icon(
            "internet-connection-and-remote-device-monitor", image, "Internet Connection & Remote Device Monitor", menu
        )
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self.refresh_status()

    def hide_window(self) -> None:
        if self.use_tray_icon and self.tray_icon is not None:
            self.root.withdraw()
        else:
            self.exit_application()

    def _on_tray_option_changed(self) -> None:
        enabled = self.use_tray_icon_var.get()
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            data["use_tray_icon"] = enabled
            temporary = self.config_path.with_suffix(self.config_path.suffix + ".tmp")
            temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            core.load_settings(temporary)
            os.replace(temporary, self.config_path)
            self._apply_tray_preference(enabled)
        except Exception as exc:
            self.use_tray_icon_var.set(self.use_tray_icon)
            messagebox.showerror("Notification icon error", str(exc))

    def _apply_tray_preference(self, enabled: bool) -> None:
        self.use_tray_icon = enabled
        if enabled:
            self._start_tray()
        elif self.tray_icon:
            try:
                self.tray_icon.visible = False
            except Exception:
                pass
            self.tray_icon.stop()
            self.tray_icon = None
        self._update_close_behavior_label()

    def _update_close_behavior_label(self) -> None:
        if not hasattr(self, "close_behavior_label"):
            return
        if self.use_tray_icon:
            text = (
                "Closing this window hides it in the system tray. "
                "The background monitor continues independently."
            )
        else:
            text = (
                "The system-tray icon is disabled. Closing this window exits only the GUI; "
                "the background monitor continues independently."
            )
        self.close_behavior_label.configure(text=text)

    def exit_application(self) -> None:
        self._closing = True
        if self.tray_icon:
            self.tray_icon.stop()
        self.root.destroy()

    def _periodic_refresh(self) -> None:
        if self._closing:
            return
        self.refresh_status()
        self.root.after(10_000, self._periodic_refresh)

    def run(self) -> None:
        self.root.mainloop()


def parse_args(app_dir: Path = ROOT) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=app_dir / "config.json")
    parser.add_argument("--minimized", action="store_true", help="start in the notification area")
    return parser.parse_args()


def main(*, app_dir: Path = ROOT) -> int:
    args = parse_args(app_dir)
    app = MonitorGUI(args.config, start_minimized=args.minimized, app_dir=app_dir)
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
