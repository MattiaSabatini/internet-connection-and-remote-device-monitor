#!/usr/bin/env python3
"""Monitor local Internet access and optional remote network targets."""

from __future__ import annotations

import argparse
from email.message import EmailMessage
from email.utils import format_datetime
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import smtplib
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Iterable, Optional
import uuid
import xml.etree.ElementTree as ET

import telepot

if __package__:
    from .safe_store import StateWriter, atomic
    from .worker_health import WorkerHealth
else:
    from safe_store import StateWriter, atomic
    from worker_health import WorkerHealth


ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = ROOT / "config.json"
DEFAULT_ENV = ROOT / ".env"


class ConfigurationError(ValueError):
    pass


class UnlimitedRotatingFileHandler(RotatingFileHandler):
    """Rotate full log files without deleting older archives."""

    def doRollover(self) -> None:
        if self.stream:
            self.stream.close()
            self.stream = None

        source = Path(self.baseFilename)
        if source.exists():
            timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            archive = source.with_name(f"{source.name}.{timestamp}")
            counter = 1
            while archive.exists():
                archive = source.with_name(f"{source.name}.{timestamp}.{counter}")
                counter += 1
            os.replace(source, archive)

        if not self.delay:
            self.stream = self._open()


@dataclass(frozen=True)
class Endpoint:
    host: str
    port: int


@dataclass(frozen=True)
class RemoteTarget:
    target_id: str
    name: str
    endpoint: Endpoint
    failure_threshold: int
    enabled: bool = True


@dataclass(frozen=True)
class Settings:
    monitor_modem_enabled: bool
    monitor_observer_internet_enabled: bool
    start_automatically: bool
    use_tray_icon: bool
    modem: Endpoint
    interval_minutes: float
    timeout_seconds: float
    failure_threshold: int
    internet_controls: tuple[Endpoint, ...]
    internet_min_successes: int
    observer_failure_threshold: int
    notify_recovery: bool
    notify_observer_recovery: bool
    state_file: Path
    log_file: Path
    targets: tuple[RemoteTarget, ...] = ()
    notify_restarts: bool = True
    repeat_alerts_enabled: bool = False
    repeat_alert_minutes: float = 60


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    detail: str


class TelegramNotifier:
    def __init__(self, token: str, chat_id: str) -> None:
        self.bot = telepot.Bot(token)
        self.chat_id = chat_id

    def send(self, message: str) -> None:
        self.bot.sendMessage(self.chat_id, message)


class EmailNotifier:
    def __init__(
        self,
        host: str,
        port: int,
        sender: str,
        recipients: list[str],
        username: str = "",
        password: str = "",
        security: str = "starttls",
    ) -> None:
        self.host = host
        self.port = port
        self.sender = sender
        self.recipients = recipients
        self.username = username
        self.password = password
        self.security = security.lower()

    def send(self, message: str) -> None:
        email = EmailMessage()
        first_line = message.splitlines()[0].strip() if message else "Monitor notification"
        email["Subject"] = f"Internet Connection & Remote Device Monitor: {first_line}"
        email["From"] = self.sender
        email["To"] = ", ".join(self.recipients)
        email.set_content(message)

        smtp_class = smtplib.SMTP_SSL if self.security == "ssl" else smtplib.SMTP
        with smtp_class(self.host, self.port, timeout=20) as client:
            if self.security == "starttls":
                client.ehlo()
                client.starttls()
                client.ehlo()
            if self.username:
                client.login(self.username, self.password)
            client.send_message(email)


class RSSNotifier:
    def __init__(self, path: Path, public_url: str, title: str) -> None:
        self.path = path
        self.public_url = public_url
        self.title = title

    def send(self, message: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                root = ET.parse(self.path).getroot()
                channel = root.find("channel")
            except (ET.ParseError, OSError):
                root, channel = self._new_feed()
        else:
            root, channel = self._new_feed()
        if channel is None:
            root, channel = self._new_feed()

        item = ET.Element("item")
        first_line = message.splitlines()[0].strip() if message else "Monitor notification"
        ET.SubElement(item, "title").text = first_line
        ET.SubElement(item, "description").text = message
        ET.SubElement(item, "pubDate").text = format_datetime(datetime.now().astimezone())
        guid = ET.SubElement(item, "guid", isPermaLink="false")
        guid.text = str(uuid.uuid4())
        first_item = channel.find("item")
        position = list(channel).index(first_item) if first_item is not None else len(channel)
        channel.insert(position, item)

        old_build_date = channel.find("lastBuildDate")
        if old_build_date is not None:
            channel.remove(old_build_date)
        ET.SubElement(channel, "lastBuildDate").text = format_datetime(datetime.now().astimezone())

        temporary = self.path.with_name(self.path.name + ".tmp")
        ET.ElementTree(root).write(temporary, encoding="utf-8", xml_declaration=True)
        temporary.replace(self.path)

    def _new_feed(self) -> tuple[ET.Element, ET.Element]:
        root = ET.Element("rss", version="2.0")
        channel = ET.SubElement(root, "channel")
        ET.SubElement(channel, "title").text = self.title
        ET.SubElement(channel, "link").text = self.public_url
        ET.SubElement(channel, "description").text = (
            "Connectivity events generated by Internet Connection & Remote Device Monitor"
        )
        return root, channel


class CompositeNotifier:
    def __init__(self, notifiers: list[Any]) -> None:
        self.notifiers = notifiers

    def send(self, message: str) -> None:
        errors: list[str] = []
        delivered = 0
        for notifier in self.notifiers:
            try:
                notifier.send(message)
                delivered += 1
            except Exception as exc:
                errors.append(f"{type(notifier).__name__}: {exc}")
        if delivered == 0 and errors:
            raise RuntimeError("; ".join(errors))


class DryRunNotifier:
    def send(self, message: str) -> None:
        print(f"[NOTIFICATION SIMULATION]\n{message}")


def load_env(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if separator:
            value = value.strip().strip("\"'")
            os.environ.setdefault(key.strip(), value)


def endpoint_from_dict(data: Any, name: str) -> Endpoint:
    if not isinstance(data, dict):
        raise ConfigurationError(f"'{name}' must be an object containing host and port")
    host = str(data.get("host", "")).strip()
    if not host or "://" in host or any(char.isspace() for char in host):
        raise ConfigurationError(f"'{name}.host' is invalid")
    try:
        port = int(data.get("port"))
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(f"'{name}.port' must be numeric") from exc
    if not 1 <= port <= 65535:
        raise ConfigurationError(f"'{name}.port' must be between 1 and 65535")
    return Endpoint(host, port)


def target_from_dict(data: Any, index: int, default_threshold: int) -> RemoteTarget:
    name_path = f"targets[{index}]"
    endpoint = endpoint_from_dict(data, name_path)
    target_id = str(data.get("id", "")).strip() if isinstance(data, dict) else ""
    if not target_id:
        target_id = f"target-{index + 1}"
    if any(character.isspace() for character in target_id):
        raise ConfigurationError(f"'{name_path}.id' cannot contain spaces")
    display_name = str(data.get("name", "")).strip() if isinstance(data, dict) else ""
    if not display_name:
        display_name = endpoint.host
    try:
        threshold = int(data.get("failure_threshold", default_threshold))
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(f"'{name_path}.failure_threshold' must be numeric") from exc
    if threshold < 1:
        raise ConfigurationError(f"'{name_path}.failure_threshold' must be at least 1")
    enabled = data.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigurationError(f"'{name_path}.enabled' must be true or false")
    return RemoteTarget(target_id, display_name, endpoint, threshold, enabled)


def relative_path(value: Any, base: Path, name: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"'{name}' must be a path")
    path = Path(value)
    return path if path.is_absolute() else base / path


def load_settings(path: Path) -> Settings:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigurationError(f"Configuration not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigurationError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigurationError("The configuration must be a JSON object")

    targets_data = data.get("targets")
    legacy_modem_data = data.get("modem")
    if legacy_modem_data is None and isinstance(targets_data, list) and targets_data:
        legacy_modem_data = targets_data[0]
    modem = endpoint_from_dict(legacy_modem_data, "modem")
    controls_data = data.get("internet_controls")
    if not isinstance(controls_data, list) or len(controls_data) < 2:
        raise ConfigurationError("At least two 'internet_controls' are required")
    controls = tuple(
        endpoint_from_dict(value, f"internet_controls[{index}]")
        for index, value in enumerate(controls_data)
    )
    try:
        interval = float(data.get("interval_minutes", 5))
        timeout = float(data.get("timeout_seconds", 5))
        threshold = int(data.get("failure_threshold", 2))
        min_successes = int(data.get("internet_min_successes", 2))
        observer_threshold = int(data.get("observer_failure_threshold", 2))
        repeat_alert_minutes = float(data.get("repeat_alert_minutes", 60))
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("Intervals, timeouts, and thresholds must be numeric") from exc
    if interval <= 0 or timeout <= 0:
        raise ConfigurationError("Interval and timeout must be greater than zero")
    if threshold < 1:
        raise ConfigurationError("'failure_threshold' must be at least 1")
    if observer_threshold < 1:
        raise ConfigurationError("'observer_failure_threshold' must be at least 1")
    if repeat_alert_minutes <= 0:
        raise ConfigurationError("'repeat_alert_minutes' must be greater than zero")
    if not 1 <= min_successes <= len(controls):
        raise ConfigurationError("'internet_min_successes' is incompatible with the configured checks")
    notify_recovery = data.get("notify_recovery", True)
    if not isinstance(notify_recovery, bool):
        raise ConfigurationError("'notify_recovery' must be true or false")
    notify_observer_recovery = data.get("notify_observer_recovery", True)
    if not isinstance(notify_observer_recovery, bool):
        raise ConfigurationError("'notify_observer_recovery' must be true or false")
    boolean_settings = {
        "monitor_modem_enabled": data.get("monitor_modem_enabled", True),
        "monitor_observer_internet_enabled": data.get(
            "monitor_observer_internet_enabled", True
        ),
        "start_automatically": data.get("start_automatically", True),
        "use_tray_icon": data.get("use_tray_icon", True),
        "notify_restarts": data.get("notify_restarts", True),
        "repeat_alerts_enabled": data.get("repeat_alerts_enabled", False),
    }
    for name, value in boolean_settings.items():
        if not isinstance(value, bool):
            raise ConfigurationError(f"'{name}' must be true or false")
    base = path.resolve().parent
    if targets_data is None:
        targets = (
            RemoteTarget("default", "Primary remote target", modem, threshold, True),
        )
    else:
        if not isinstance(targets_data, list) or not targets_data:
            raise ConfigurationError("'targets' must contain at least one remote target")
        targets = tuple(
            target_from_dict(value, index, threshold)
            for index, value in enumerate(targets_data)
        )
        ids = [target.target_id for target in targets]
        if len(ids) != len(set(ids)):
            raise ConfigurationError("Every remote target must have a unique id")
    return Settings(
        monitor_modem_enabled=boolean_settings["monitor_modem_enabled"],
        monitor_observer_internet_enabled=boolean_settings[
            "monitor_observer_internet_enabled"
        ],
        start_automatically=boolean_settings["start_automatically"],
        use_tray_icon=boolean_settings["use_tray_icon"],
        modem=modem,
        interval_minutes=interval,
        timeout_seconds=timeout,
        failure_threshold=threshold,
        internet_controls=controls,
        internet_min_successes=min_successes,
        observer_failure_threshold=observer_threshold,
        notify_recovery=notify_recovery,
        notify_observer_recovery=notify_observer_recovery,
        state_file=relative_path(data.get("state_file", "state.json"), base, "state_file"),
        log_file=relative_path(data.get("log_file", "monitor.log"), base, "log_file"),
        targets=targets,
        notify_restarts=boolean_settings["notify_restarts"],
        repeat_alerts_enabled=boolean_settings["repeat_alerts_enabled"],
        repeat_alert_minutes=repeat_alert_minutes,
    )


def configure_logging(path: Path) -> logging.Logger:
    logger = logging.getLogger("internet_connection_and_remote_device_monitor")
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return logger
    path.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    file_handler = UnlimitedRotatingFileHandler(
        path, maxBytes=1_000_000, backupCount=0, encoding="utf-8"
    )
    # The file stores only anomalies and state transitions; successful checks stay on the console.
    file_handler.setLevel(logging.WARNING)
    file_handler.setFormatter(formatter)
    logger.addHandler(console)
    logger.addHandler(file_handler)
    return logger


def tcp_probe(endpoint: Endpoint, timeout: float) -> ProbeResult:
    started = time.monotonic()
    try:
        with socket.create_connection((endpoint.host, endpoint.port), timeout=timeout):
            elapsed = time.monotonic() - started
            return ProbeResult(True, f"{endpoint.host}:{endpoint.port} reachable in {elapsed:.2f}s")
    except socket.gaierror as exc:
        return ProbeResult(False, f"DNS failed for {endpoint.host}: {exc}")
    except socket.timeout:
        return ProbeResult(False, f"timeout connecting to {endpoint.host}:{endpoint.port}")
    except OSError as exc:
        return ProbeResult(False, f"{endpoint.host}:{endpoint.port} unreachable: {exc}")


def verify_observer_internet(
    settings: Settings,
    probe: Callable[[Endpoint, float], ProbeResult] = tcp_probe,
) -> tuple[bool, list[ProbeResult]]:
    results = [probe(endpoint, settings.timeout_seconds) for endpoint in settings.internet_controls]
    successes = sum(result.ok for result in results)
    return successes >= settings.internet_min_successes, results


def fresh_state() -> dict[str, Any]:
    return {
        "status": "unknown",
        "consecutive_modem_failures": 0,
        "down_since": None,
        "alert_sent": False,
        "observer_internet": "unknown",
        "consecutive_observer_failures": 0,
        "observer_outage_since": None,
        "observer_recovery_pending": False,
        "last_cycle_at": None,
        "last_notified_boot": None,
        "boot_notification_pending": None,
        "targets": {},
    }


def fresh_target_state() -> dict[str, Any]:
    return {
        "status": "unknown",
        "consecutive_failures": 0,
        "down_since": None,
        "alert_sent": False,
        "last_alert_at": None,
    }


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return fresh_state()
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(stored, dict):
            raise ValueError
    except (OSError, ValueError, json.JSONDecodeError):
        return fresh_state()
    state = fresh_state()
    state.update(stored)
    return state


def save_state(path: Path, state: dict[str, Any]) -> None:
    atomic(path, state)


def timestamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_iso_datetime(value: str) -> datetime:
    normalized = str(value).strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    normalized = re.sub(
        r"(\.\d{6})\d+(?=[+-]\d{2}:\d{2}$)",
        r"\1",
        normalized,
    )
    return datetime.fromisoformat(normalized)


def canonical_iso_datetime(value: str) -> str:
    return parse_iso_datetime(value).isoformat(timespec="microseconds")


def format_duration(start: Optional[str], end: str) -> Optional[str]:
    if not start:
        return None
    try:
        total_seconds = max(
            0,
            int((parse_iso_datetime(end) - parse_iso_datetime(start)).total_seconds()),
        )
    except (TypeError, ValueError):
        return None
    days, remainder = divmod(total_seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)
    parts = []
    if days:
        parts.append(f"{days} {'day' if days == 1 else 'days'}")
    if hours:
        parts.append(f"{hours} {'hour' if hours == 1 else 'hours'}")
    if minutes:
        parts.append(f"{minutes} {'minute' if minutes == 1 else 'minutes'}")
    if seconds or not parts:
        parts.append(f"{seconds} {'second' if seconds == 1 else 'seconds'}")
    return " ".join(parts)


def windows_boot_snapshot() -> Optional[dict[str, Any]]:
    if os.name != "nt":
        return None
    script = r"""
$boot = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime
$events = @(Get-WinEvent -FilterHashtable @{LogName='System'; Id=41,1074,6008} -MaxEvents 30 -ErrorAction SilentlyContinue | ForEach-Object {
    [pscustomobject]@{
        Id = [int]$_.Id
        Time = $_.TimeCreated.ToUniversalTime().ToString('o')
        Message = [string]$_.FormatDescription()
    }
})
[pscustomobject]@{
    Boot = $boot.ToUniversalTime().ToString('o')
    Events = $events
} | ConvertTo-Json -Depth 4 -Compress
"""
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        snapshot = json.loads(completed.stdout.strip())
        snapshot["Platform"] = "Windows"
        return snapshot
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None


def linux_boot_snapshot() -> Optional[dict[str, Any]]:
    if not sys.platform.startswith("linux"):
        return None
    try:
        boot_line = next(
            line for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines()
            if line.startswith("btime ")
        )
        boot_epoch = int(boot_line.split()[1])
        boot = datetime.fromtimestamp(boot_epoch).astimezone().isoformat()
        return {
            "Platform": "Linux",
            "Boot": boot,
            "Events": [],
            "Reason": "restart or power interruption; Linux did not provide a definitive cause",
        }
    except (OSError, StopIteration, ValueError):
        return None


def system_boot_snapshot() -> Optional[dict[str, Any]]:
    if os.name == "nt":
        return windows_boot_snapshot()
    if sys.platform.startswith("linux"):
        return linux_boot_snapshot()
    return None


def build_boot_message(
    snapshot: dict[str, Any],
    last_cycle_at: Optional[str],
) -> tuple[str, str]:
    boot = canonical_iso_datetime(str(snapshot["Boot"]))
    boot_dt = parse_iso_datetime(boot)
    last_dt = parse_iso_datetime(last_cycle_at) if last_cycle_at else None
    events = snapshot.get("Events") or []
    if isinstance(events, dict):
        events = [events]

    platform_name = str(snapshot.get("Platform", "Windows"))
    if platform_name == "Linux":
        reason = str(
            snapshot.get(
                "Reason",
                "restart detected; a definitive cause was not available from the operating system",
            )
        )
    else:
        planned = None
        unexpected = False
        for event in events:
            try:
                event_dt = parse_iso_datetime(str(event["Time"]))
                event_id = int(event["Id"])
            except (KeyError, TypeError, ValueError):
                continue
            if event_id == 1074 and event_dt <= boot_dt:
                if last_dt is None or event_dt >= last_dt:
                    planned = str(event.get("Message", ""))
                    break
            if event_id in {41, 6008} and abs((event_dt - boot_dt).total_seconds()) <= 600:
                unexpected = True

        if planned is not None:
            planned_lower = planned.lower()
            if "update" in planned_lower or "aggiorn" in planned_lower:
                reason = "planned restart, probably caused by Windows updates"
            else:
                reason = "shutdown or restart planned by Windows or a user"
        elif unexpected:
            reason = "unexpected interruption: possible power outage, crash, or forced reset"
        else:
            reason = "reason could not be determined from the Windows logs"

    duration = format_duration(last_cycle_at, boot)
    message = (
        "[OBSERVER RESTARTED] The monitor started automatically\n"
        f"{platform_name} boot: {boot}\n"
        f"Likely reason: {reason}"
    )
    if last_cycle_at:
        message += f"\nPrevious last check: {last_cycle_at}"
    if duration:
        message += f"\nTime without monitoring: approximately {duration}"
    return boot, message


def prepare_boot_notification(state: dict[str, Any], logger: logging.Logger) -> None:
    snapshot = system_boot_snapshot()
    if not snapshot:
        logger.warning("Unable to read operating-system boot information")
        return
    raw_boot = str(snapshot.get("Boot", ""))
    if not raw_boot:
        return
    try:
        boot = canonical_iso_datetime(raw_boot)
    except ValueError:
        logger.warning("Unable to parse operating-system boot time: %s", raw_boot)
        return
    last_notified = state.get("last_notified_boot")
    if last_notified:
        try:
            last_notified = canonical_iso_datetime(str(last_notified))
        except ValueError:
            last_notified = str(last_notified)
    if state.get("last_notified_boot") is None and state.get("last_cycle_at") is None:
        # First installation: record the current boot without reporting a restart.
        state["last_notified_boot"] = boot
        return
    if last_notified == boot:
        state["last_notified_boot"] = boot
        state["boot_notification_pending"] = None
        return
    last_cycle_at = state.get("last_cycle_at")
    if last_cycle_at:
        try:
            if parse_iso_datetime(boot) <= parse_iso_datetime(str(last_cycle_at)):
                # Same historical boot encoded differently; never report it as a restart.
                state["last_notified_boot"] = boot
                state["boot_notification_pending"] = None
                return
        except ValueError:
            pass
    _, message = build_boot_message(snapshot, last_cycle_at)
    state["boot_notification_pending"] = {"boot": boot, "message": message}
    logger.warning("OBSERVER RESTART DETECTED | %s", message.replace("\n", " | "))


def send_pending_boot_notification(
    state: dict[str, Any], notifier: Any, logger: logging.Logger
) -> None:
    pending = state.get("boot_notification_pending")
    if not isinstance(pending, dict) or not pending.get("message"):
        return
    if safe_notify(notifier, str(pending["message"]), logger):
        state["last_notified_boot"] = pending.get("boot")
        state["boot_notification_pending"] = None
        logger.warning("OBSERVER RESTART NOTIFICATION SENT")


def safe_notify(notifier: Any, message: str, logger: logging.Logger) -> bool:
    try:
        notifier.send(message)
        return True
    except Exception as exc:
        logger.error("Notification delivery failed; retrying when appropriate: %s", exc)
        return False


def mark_observer_online(
    state: dict[str, Any],
    settings: Settings,
    notifier: Any,
    logger: logging.Logger,
    now: str,
) -> None:
    previous = state.get("observer_internet")
    outage_since = state.get("observer_outage_since")
    state["observer_internet"] = "up"
    state["consecutive_observer_failures"] = 0
    should_notify = previous == "down_or_uncertain" or bool(state.get("observer_recovery_pending"))
    if should_notify and settings.notify_observer_recovery:
        duration = format_duration(outage_since, now)
        logger.warning(
            "OBSERVER INTERNET RESTORED | start=%s | duration=%s",
            outage_since or "unavailable",
            duration or "unavailable",
        )
        message = (
            "[OBSERVER RESTORED] Internet connection is available again\n"
            f"Time: {now}\n"
            "Connectivity monitoring has resumed."
        )
        if outage_since:
            message += f"\nOutage detected since: {outage_since}"
        if duration:
            message += f"\nOutage duration: {duration}"
        sent = safe_notify(notifier, message, logger)
        state["observer_recovery_pending"] = not sent
        if sent:
            state["observer_outage_since"] = None
    else:
        state["observer_recovery_pending"] = False
        state["observer_outage_since"] = None


def handle_observer_observation(
    state: dict[str, Any],
    observer_internet_ok: bool,
    settings: Settings,
    notifier: Any,
    logger: logging.Logger,
    now: Optional[str] = None,
) -> dict[str, Any]:
    state = dict(state)
    now = now or timestamp()
    if observer_internet_ok:
        mark_observer_online(state, settings, notifier, logger, now)
        return state

    observer_failures = int(state.get("consecutive_observer_failures", 0)) + 1
    state["consecutive_observer_failures"] = observer_failures
    if observer_failures == 1:
        state["observer_outage_since"] = now
    if observer_failures < settings.observer_failure_threshold:
        logger.warning(
            "Observer Internet access not confirmed: attempt %d/%d; no outage declared",
            observer_failures,
            settings.observer_failure_threshold,
        )
        return state
    state["observer_recovery_pending"] = True
    state["observer_internet"] = "down_or_uncertain"
    logger.warning(
        "Observer Internet access not confirmed for %d checks: outage recorded",
        observer_failures,
    )
    return state


def handle_modem_observation(
    state: dict[str, Any],
    modem_result: ProbeResult,
    observer_internet_ok: Optional[bool],
    settings: Settings,
    notifier: Any,
    logger: logging.Logger,
    now: Optional[str] = None,
) -> dict[str, Any]:
    state = dict(state)
    now = now or timestamp()

    if modem_result.ok:
        was_alerted = bool(state.get("alert_sent"))
        down_since = state.get("down_since")
        state.update(
            status="up",
            consecutive_modem_failures=0,
            down_since=None,
            alert_sent=False,
        )
        if was_alerted and settings.notify_recovery:
            logger.warning(
                "REMOTE MODEM RESTORED | target=%s:%d | outage_since=%s",
                settings.modem.host,
                settings.modem.port,
                down_since or "unavailable",
            )
            message = (
                "[RESTORED] Remote modem is reachable again\n"
                f"Target: {settings.modem.host}:{settings.modem.port}\n"
                f"Time: {now}"
            )
            if down_since:
                message += f"\nFailure detected since: {down_since}"
            safe_notify(notifier, message, logger)
        return state

    if observer_internet_ok is not True:
        # Never blame the remote modem when this computer cannot confirm Internet access.
        state["consecutive_modem_failures"] = 0
        return state

    failures = int(state.get("consecutive_modem_failures", 0)) + 1
    state["consecutive_modem_failures"] = failures
    logger.warning(
        "Modem unreachable while observer Internet is active: failure %d/%d",
        failures,
        settings.failure_threshold,
    )
    if failures < settings.failure_threshold:
        return state

    if state.get("status") != "down":
        state["status"] = "down"
        state["down_since"] = now
        state["alert_sent"] = False

    if not state.get("alert_sent"):
        message = (
            "[ALERT] Remote modem is unreachable\n"
            f"Target: {settings.modem.host}:{settings.modem.port}\n"
            f"Time: {now}\n"
            f"Consecutive failures: {failures}\n"
            "Observer Internet access was verified through independent checks."
        )
        state["alert_sent"] = safe_notify(notifier, message, logger)
        if state["alert_sent"]:
            logger.warning(
                "REMOTE MODEM ALERT SENT | target=%s:%d | failures=%d",
                settings.modem.host,
                settings.modem.port,
                failures,
            )
    return state


def handle_target_observation(
    target_state: dict[str, Any],
    target: RemoteTarget,
    result: ProbeResult,
    observer_internet_ok: Optional[bool],
    settings: Settings,
    notifier: Any,
    logger: logging.Logger,
    now: str,
) -> dict[str, Any]:
    target_state = fresh_target_state() | dict(target_state)
    endpoint = target.endpoint

    if result.ok:
        was_alerted = bool(target_state.get("alert_sent"))
        down_since = target_state.get("down_since")
        target_state.update(
            status="up",
            consecutive_failures=0,
            down_since=None,
            alert_sent=False,
            last_alert_at=None,
        )
        if was_alerted and settings.notify_recovery:
            logger.warning(
                "REMOTE TARGET RESTORED | name=%s | target=%s:%d | outage_since=%s",
                target.name,
                endpoint.host,
                endpoint.port,
                down_since or "unavailable",
            )
            message = (
                "[RESTORED] Remote target is reachable again\n"
                f"Name: {target.name}\n"
                f"Target: {endpoint.host}:{endpoint.port}\n"
                f"Time: {now}"
            )
            if down_since:
                message += f"\nFailure detected since: {down_since}"
                duration = format_duration(down_since, now)
                if duration:
                    message += f"\nOutage duration: {duration}"
            safe_notify(notifier, message, logger)
        return target_state

    if observer_internet_ok is not True:
        target_state["consecutive_failures"] = 0
        return target_state

    failures = int(target_state.get("consecutive_failures", 0)) + 1
    target_state["consecutive_failures"] = failures
    logger.warning(
        "Remote target unreachable while observer Internet is active: name=%s failure=%d/%d",
        target.name,
        failures,
        target.failure_threshold,
    )
    if failures < target.failure_threshold:
        return target_state

    if target_state.get("status") != "down":
        target_state.update(status="down", down_since=now, alert_sent=False, last_alert_at=None)

    is_reminder = False
    if target_state.get("alert_sent") and settings.repeat_alerts_enabled:
        last_alert_at = target_state.get("last_alert_at")
        if last_alert_at:
            try:
                elapsed_minutes = (
                    parse_iso_datetime(now) - parse_iso_datetime(str(last_alert_at))
                ).total_seconds() / 60
                is_reminder = elapsed_minutes >= settings.repeat_alert_minutes
            except ValueError:
                is_reminder = True

    if not target_state.get("alert_sent") or is_reminder:
        heading = "[REMINDER] Remote target is still unreachable" if is_reminder else "[ALERT] Remote target is unreachable"
        message = (
            f"{heading}\n"
            f"Name: {target.name}\n"
            f"Target: {endpoint.host}:{endpoint.port}\n"
            f"Time: {now}\n"
            f"Consecutive failures: {failures}\n"
            "Observer Internet access was verified through independent checks."
        )
        if target_state.get("down_since"):
            message += f"\nFailure detected since: {target_state['down_since']}"
        sent = safe_notify(notifier, message, logger)
        if sent:
            target_state["alert_sent"] = True
            target_state["last_alert_at"] = now
            logger.warning(
                "%s | name=%s | target=%s:%d | failures=%d",
                "REMOTE TARGET REMINDER SENT" if is_reminder else "REMOTE TARGET ALERT SENT",
                target.name,
                endpoint.host,
                endpoint.port,
                failures,
            )
    return target_state


def handle_observation(
    state: dict[str, Any],
    modem_result: ProbeResult,
    observer_internet_ok: Optional[bool],
    settings: Settings,
    notifier: Any,
    logger: logging.Logger,
    now: Optional[str] = None,
) -> dict[str, Any]:
    now = now or timestamp()
    if observer_internet_ok is not None:
        state = handle_observer_observation(
            state, observer_internet_ok, settings, notifier, logger, now
        )
    return handle_modem_observation(
        state, modem_result, observer_internet_ok, settings, notifier, logger, now
    )


def run_cycle(
    settings: Settings,
    state: dict[str, Any],
    notifier: Any,
    logger: logging.Logger,
    probe: Callable[[Endpoint, float], ProbeResult] = tcp_probe,
) -> dict[str, Any]:
    now = timestamp()
    internet_ok: Optional[bool] = None

    if settings.monitor_observer_internet_enabled:
        internet_ok, control_results = verify_observer_internet(settings, probe)
        for endpoint, result in zip(settings.internet_controls, control_results):
            logger.info(
                "INTERNET CHECK %s:%d | %s | %s",
                endpoint.host,
                endpoint.port,
                "OK" if result.ok else "FAILED",
                result.detail,
            )
        if not internet_ok:
            successful_controls = sum(result.ok for result in control_results)
            logger.warning(
                "OBSERVER INTERNET NOT CONFIRMED | successful_checks=%d/%d | required=%d",
                successful_controls,
                len(control_results),
                settings.internet_min_successes,
            )
        state = handle_observer_observation(
            state, internet_ok, settings, notifier, logger, now
        )
    else:
        state = dict(state)
        state.update(
            observer_internet="disabled",
            consecutive_observer_failures=0,
            observer_outage_since=None,
            observer_recovery_pending=False,
        )

    if not settings.monitor_modem_enabled:
        disabled_targets = {
            target.target_id: fresh_target_state() | {"status": "disabled"}
            for target in (settings.targets or (
                RemoteTarget("default", "Primary remote target", settings.modem, settings.failure_threshold),
            ))
        }
        state.update(
            status="disabled",
            consecutive_modem_failures=0,
            down_since=None,
            alert_sent=False,
            targets=disabled_targets,
        )
        return state

    targets = settings.targets or (
        RemoteTarget("default", "Primary remote target", settings.modem, settings.failure_threshold),
    )
    stored_targets = state.get("targets")
    if not isinstance(stored_targets, dict):
        stored_targets = {}
    updated_targets: dict[str, Any] = {}

    for index, target in enumerate(targets):
        if not target.enabled:
            updated_targets[target.target_id] = fresh_target_state() | {"status": "disabled"}
            continue
        target_state = stored_targets.get(target.target_id)
        if not isinstance(target_state, dict):
            if index == 0 and not stored_targets:
                target_state = {
                    "status": state.get("status", "unknown"),
                    "consecutive_failures": state.get("consecutive_modem_failures", 0),
                    "down_since": state.get("down_since"),
                    "alert_sent": state.get("alert_sent", False),
                    "last_alert_at": state.get("last_alert_at"),
                }
            else:
                target_state = fresh_target_state()

        result = probe(target.endpoint, settings.timeout_seconds)
        if result.ok:
            logger.info("REMOTE TARGET OK | name=%s | %s", target.name, result.detail)
        else:
            logger.warning("REMOTE TARGET FAILED | name=%s | %s", target.name, result.detail)
            if internet_ok is None:
                # A silent diagnostic check prevents local Internet loss from causing target alerts.
                internet_ok, _ = verify_observer_internet(settings, probe)
        updated_targets[target.target_id] = handle_target_observation(
            target_state,
            target,
            result,
            internet_ok,
            settings,
            notifier,
            logger,
            now,
        )

    state["targets"] = updated_targets
    first_state = updated_targets.get(targets[0].target_id, fresh_target_state())
    state.update(
        status=first_state.get("status", "unknown"),
        consecutive_modem_failures=first_state.get("consecutive_failures", 0),
        down_since=first_state.get("down_since"),
        alert_sent=first_state.get("alert_sent", False),
        last_alert_at=first_state.get("last_alert_at"),
    )
    return state


def env_flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"'{name}' must be true or false")


def build_notification_channels(env_path: Path) -> dict[str, Any]:
    load_env(env_path)
    channels: dict[str, Any] = {}

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    telegram_enabled = env_flag("TELEGRAM_ENABLED", bool(token and chat_id))
    if telegram_enabled:
        if not token or not chat_id:
            raise ConfigurationError(f"Telegram credentials are missing from {env_path}")
        channels["telegram"] = TelegramNotifier(token, chat_id)

    if env_flag("EMAIL_ENABLED", False):
        smtp_host = os.environ.get("SMTP_HOST", "").strip()
        smtp_port_text = os.environ.get("SMTP_PORT", "587").strip()
        sender = os.environ.get("EMAIL_FROM", "").strip()
        recipients = [
            value.strip()
            for value in os.environ.get("EMAIL_TO", "").replace(";", ",").split(",")
            if value.strip()
        ]
        try:
            smtp_port = int(smtp_port_text)
        except ValueError as exc:
            raise ConfigurationError("'SMTP_PORT' must be numeric") from exc
        security = os.environ.get("SMTP_SECURITY", "starttls").strip().lower()
        if security not in {"starttls", "ssl", "none"}:
            raise ConfigurationError("'SMTP_SECURITY' must be starttls, ssl, or none")
        if not smtp_host or not sender or not recipients:
            raise ConfigurationError(
                "Email notifications require SMTP_HOST, EMAIL_FROM, and EMAIL_TO"
            )
        channels["email"] = EmailNotifier(
                host=smtp_host,
                port=smtp_port,
                sender=sender,
                recipients=recipients,
                username=os.environ.get("SMTP_USERNAME", "").strip(),
                password=os.environ.get("SMTP_PASSWORD", ""),
                security=security,
        )

    if env_flag("RSS_ENABLED", False):
        rss_file_text = os.environ.get("RSS_FILE", "internet-connection-and-remote-device-monitor.xml").strip()
        if not rss_file_text:
            raise ConfigurationError("'RSS_FILE' cannot be empty when RSS is enabled")
        rss_path = Path(rss_file_text).expanduser()
        if not rss_path.is_absolute():
            rss_path = env_path.resolve().parent / rss_path
        channels["rss"] = RSSNotifier(
                path=rss_path,
                public_url=os.environ.get("RSS_PUBLIC_URL", "").strip()
                or rss_path.resolve().as_uri(),
                title=os.environ.get("RSS_TITLE", "Internet Connection & Remote Device Monitor events").strip()
                or "Internet Connection & Remote Device Monitor events",
        )

    if not channels:
        raise ConfigurationError(
            f"No notification channel is enabled in {env_path}; configure Telegram, email, or RSS"
        )
    return channels


def build_notifier(dry_run: bool, env_path: Path) -> Any:
    if dry_run:
        return DryRunNotifier()
    channels = build_notification_channels(env_path)
    notifiers = list(channels.values())
    return notifiers[0] if len(notifiers) == 1 else CompositeNotifier(notifiers)


def parse_args(argv: Optional[Iterable[str]] = None, *, app_dir: Path = ROOT) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=app_dir / "config.json")
    parser.add_argument("--env", type=Path, default=app_dir / ".env")
    parser.add_argument("--watchdog", action="store_true", help="signal local progress to the installed supervisor")
    parser.add_argument("--once", action="store_true", help="run a single cycle")
    parser.add_argument("--dry-run", action="store_true", help="do not send notifications")
    parser.add_argument(
        "--test-notification",
        "--test-telegram",
        dest="test_notification",
        action="store_true",
        help="send a test through every enabled notification channel",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Iterable[str]] = None, *, app_dir: Path = ROOT) -> int:
    args = parse_args(argv, app_dir=app_dir)
    try:
        settings = load_settings(args.config)
        logger = configure_logging(settings.log_file)
        notifier = build_notifier(args.dry_run, args.env)
        if args.test_notification:
            notifier.send(f"[TEST OK] Internet Connection & Remote Device Monitor configured\nTime: {timestamp()}")
            print("Test notification sent.")
            return 0

        supervised = args.watchdog and not args.once and not args.dry_run
        health = WorkerHealth(
            logger,
            path=app_dir / ".monitor-runtime" / "worker.heartbeat" if supervised and os.name == "nt" else None,
            notify_socket=os.environ.get("NOTIFY_SOCKET") if supervised and sys.platform.startswith("linux") else None,
        )
        writer = StateWriter(logger)

        def checked_probe(endpoint: Endpoint, timeout: float) -> ProbeResult:
            health.pulse()
            return tcp_probe(endpoint, timeout)

        health.pulse()
        state = load_state(settings.state_file)
        if settings.notify_restarts:
            prepare_boot_notification(state, logger)
        else:
            state["boot_notification_pending"] = None
        logger.info(
            "Monitor started: remote_targets=%d, interval=%g min, observer_threshold=%d",
            sum(target.enabled for target in settings.targets),
            settings.interval_minutes,
            settings.observer_failure_threshold,
        )
        while True:
            if settings.notify_restarts:
                send_pending_boot_notification(state, notifier, logger)
            health.pulse()
            state = run_cycle(settings, state, notifier, logger, probe=checked_probe)
            state["last_cycle_at"] = timestamp()
            if args.once:
                save_state(settings.state_file, state)
                return 0
            writer.write(settings.state_file, state)
            health.wait(settings.interval_minutes * 60)
    except ConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Monitor stopped.")
        return 0
    except Exception as exc:
        print(f"Unexpected error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
