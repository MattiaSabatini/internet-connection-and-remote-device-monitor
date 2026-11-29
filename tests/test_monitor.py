import logging
import json
from dataclasses import replace
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from monitor import (  # noqa: E402
    CompositeNotifier,
    EmailNotifier,
    Endpoint,
    ProbeResult,
    RSSNotifier,
    RemoteTarget,
    Settings,
    UnlimitedRotatingFileHandler,
    build_boot_message,
    format_duration,
    fresh_state,
    handle_observation,
    handle_target_observation,
    load_settings,
    prepare_boot_notification,
    run_cycle,
)
from gui import filter_log_lines, parse_controls, read_env_values, update_env_file  # noqa: E402


class LoggingTests(unittest.TestCase):
    def test_rollover_keeps_archived_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "monitor.log"
            handler = UnlimitedRotatingFileHandler(
                path, maxBytes=50, backupCount=0, encoding="utf-8"
            )
            try:
                handler.emit(logging.LogRecord("test", logging.WARNING, "", 0, "x" * 40, (), None))
                handler.emit(logging.LogRecord("test", logging.WARNING, "", 0, "y" * 40, (), None))
            finally:
                handler.close()

            archives = list(path.parent.glob("monitor.log.*"))
            self.assertEqual(len(archives), 1)
            self.assertIn("x" * 40, archives[0].read_text(encoding="utf-8"))
            self.assertIn("y" * 40, path.read_text(encoding="utf-8"))


class GUIHelperTests(unittest.TestCase):
    def test_notification_env_update_preserves_unrelated_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text("# local settings\nUNRELATED=keep\nEMAIL_ENABLED=false\n", encoding="utf-8")
            update_env_file(path, {"EMAIL_ENABLED": "true", "SMTP_PORT": "587"})
            values = read_env_values(path)
            self.assertEqual(values["UNRELATED"], "keep")
            self.assertEqual(values["EMAIL_ENABLED"], "true")
            self.assertEqual(values["SMTP_PORT"], "587")
            self.assertIn("# local settings", path.read_text(encoding="utf-8"))

    def test_parse_controls(self):
        self.assertEqual(
            parse_controls("api.telegram.org:443\n8.8.8.8:53\n"),
            [
                {"host": "api.telegram.org", "port": 443},
                {"host": "8.8.8.8", "port": 53},
            ],
        )

    def test_parse_controls_requires_two_entries(self):
        with self.assertRaises(ValueError):
            parse_controls("1.1.1.1:443")

    def test_filter_log_lines(self):
        lines = ["MODEM FAILED", "OBSERVER INTERNET RESTORED", "OBSERVER RESTART DETECTED"]
        self.assertEqual(filter_log_lines(lines, "Remote targets"), ["MODEM FAILED"])
        self.assertEqual(filter_log_lines(lines, "Restarts"), ["OBSERVER RESTART DETECTED"])


class NotificationTests(unittest.TestCase):
    def test_rss_notifier_creates_feed_and_keeps_events(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.xml"
            notifier = RSSNotifier(path, "https://example.com/events.xml", "Monitor events")
            notifier.send("[ALERT] First event\nDetails")
            notifier.send("[RESTORED] Second event")

            import xml.etree.ElementTree as ET

            channel = ET.parse(path).getroot().find("channel")
            self.assertIsNotNone(channel)
            self.assertEqual(channel.findtext("title"), "Monitor events")
            self.assertEqual(channel.findtext("link"), "https://example.com/events.xml")
            items = channel.findall("item")
            self.assertEqual(len(items), 2)
            self.assertEqual(items[0].findtext("title"), "[RESTORED] Second event")

    def test_email_notifier_uses_starttls_and_authentication(self):
        calls = []

        class FakeSMTP:
            def __init__(self, host, port, timeout):
                calls.append(("connect", host, port, timeout))

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def ehlo(self):
                calls.append(("ehlo",))

            def starttls(self):
                calls.append(("starttls",))

            def login(self, username, password):
                calls.append(("login", username, password))

            def send_message(self, message):
                calls.append(("send", message["To"], message.get_content().strip()))

        notifier = EmailNotifier(
            "smtp.example.com",
            587,
            "sender@example.com",
            ["one@example.com", "two@example.com"],
            "user",
            "password",
            "starttls",
        )
        with patch("monitor.smtplib.SMTP", FakeSMTP):
            notifier.send("Test message")
        self.assertIn(("starttls",), calls)
        self.assertIn(("login", "user", "password"), calls)
        self.assertIn(("send", "one@example.com, two@example.com", "Test message"), calls)

    def test_composite_notifier_succeeds_when_one_channel_succeeds(self):
        class FailingNotifier:
            def send(self, _message):
                raise RuntimeError("unavailable")

        successful = FakeNotifier()
        CompositeNotifier([FailingNotifier(), successful]).send("hello")
        self.assertEqual(successful.messages, ["hello"])


class FakeNotifier:
    def __init__(self):
        self.messages = []

    def send(self, message):
        self.messages.append(message)


class StateMachineTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(
            monitor_modem_enabled=True,
            monitor_observer_internet_enabled=True,
            start_automatically=True,
            use_tray_icon=True,
            modem=Endpoint("box.example", 40770),
            interval_minutes=5,
            timeout_seconds=1,
            failure_threshold=2,
            internet_controls=(Endpoint("a.example", 443), Endpoint("b.example", 443)),
            internet_min_successes=2,
            observer_failure_threshold=2,
            notify_recovery=True,
            notify_observer_recovery=True,
            state_file=Path("state.json"),
            log_file=Path("monitor.log"),
        )
        self.state = fresh_state()
        self.notifier = FakeNotifier()
        self.logger = logging.getLogger("tests")

    def observe(self, modem_ok, internet_ok=None, now="2026-10-02T21:00:00+02:00"):
        self.state = handle_observation(
            self.state,
            ProbeResult(modem_ok, "test"),
            internet_ok,
            self.settings,
            self.notifier,
            self.logger,
            now,
        )

    def test_repeat_alert_uses_configurable_interval(self):
        target = RemoteTarget("router", "Main router", Endpoint("router.example", 443), 1)
        settings = replace(
            self.settings,
            targets=(target,),
            repeat_alerts_enabled=True,
            repeat_alert_minutes=60,
        )
        state = handle_target_observation(
            {}, target, ProbeResult(False, "timeout"), True, settings,
            self.notifier, self.logger, "2026-10-02T20:00:00+02:00"
        )
        self.assertEqual(len(self.notifier.messages), 1)
        state = handle_target_observation(
            state, target, ProbeResult(False, "timeout"), True, settings,
            self.notifier, self.logger, "2026-10-02T20:59:00+02:00"
        )
        self.assertEqual(len(self.notifier.messages), 1)
        state = handle_target_observation(
            state, target, ProbeResult(False, "timeout"), True, settings,
            self.notifier, self.logger, "2026-10-02T21:00:00+02:00"
        )
        self.assertEqual(len(self.notifier.messages), 2)
        self.assertIn("[REMINDER]", self.notifier.messages[-1])

    def test_run_cycle_tracks_multiple_targets_independently(self):
        targets = (
            RemoteTarget("router", "Router", Endpoint("router.example", 443), 1),
            RemoteTarget("server", "Server", Endpoint("server.example", 22), 1),
        )
        settings = replace(self.settings, targets=targets)

        def probe(endpoint, _timeout):
            if endpoint.host in {"a.example", "b.example", "server.example"}:
                return ProbeResult(True, "reachable")
            return ProbeResult(False, "timeout")

        state = run_cycle(settings, self.state, self.notifier, self.logger, probe)
        self.assertEqual(state["targets"]["router"]["status"], "down")
        self.assertEqual(state["targets"]["server"]["status"], "up")
        self.assertEqual(len(self.notifier.messages), 1)
        self.assertIn("Name: Router", self.notifier.messages[0])


    def test_load_settings_accepts_named_targets_and_repeat_interval(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(
                json.dumps({
                    "monitor_modem_enabled": True,
                    "monitor_observer_internet_enabled": True,
                    "start_automatically": True,
                    "use_tray_icon": True,
                    "targets": [{
                        "id": "router", "name": "Main router",
                        "host": "router.example", "port": 443,
                        "failure_threshold": 3, "enabled": True,
                    }],
                    "interval_minutes": 1,
                    "timeout_seconds": 5,
                    "internet_controls": [
                        {"host": "1.1.1.1", "port": 443},
                        {"host": "8.8.8.8", "port": 53},
                    ],
                    "internet_min_successes": 1,
                    "observer_failure_threshold": 2,
                    "notify_restarts": False,
                    "repeat_alerts_enabled": True,
                    "repeat_alert_minutes": 45,
                }),
                encoding="utf-8",
            )
            settings = load_settings(path)
            self.assertEqual(settings.targets[0].name, "Main router")
            self.assertEqual(settings.targets[0].failure_threshold, 3)
            self.assertEqual(settings.repeat_alert_minutes, 45)
            self.assertFalse(settings.notify_restarts)

    def test_observer_internet_failure_never_counts_as_modem_failure(self):
        self.observe(False, False)
        self.observe(False, False)
        self.observe(False, False)
        self.assertEqual(self.state["consecutive_modem_failures"], 0)
        self.assertEqual(self.notifier.messages, [])

    def test_single_observer_failure_does_not_trigger_later_recovery_message(self):
        self.observe(False, False)
        self.observe(True)
        self.assertEqual(self.notifier.messages, [])

    def test_observer_recovery_sends_distinct_message_once(self):
        self.observe(False, False, "2026-10-02T21:00:00+02:00")
        self.observe(False, False, "2026-10-02T21:01:00+02:00")
        self.observe(True, True, now="2026-10-02T21:12:34+02:00")
        self.observe(True, True, now="2026-10-02T21:13:34+02:00")
        self.assertEqual(len(self.notifier.messages), 1)
        self.assertIn("OBSERVER RESTORED", self.notifier.messages[0])
        self.assertNotIn("Remote modem is reachable again", self.notifier.messages[0])
        self.assertIn("Outage duration: 12 minutes 34 seconds", self.notifier.messages[0])

    def test_initial_success_does_not_send_observer_recovery(self):
        self.observe(True)
        self.assertEqual(self.notifier.messages, [])

    def test_internet_recovery_starts_modem_count_from_zero(self):
        self.observe(False, True)
        self.observe(False, False)
        self.observe(False, False)
        self.observe(False, True)
        self.assertEqual(self.state["consecutive_modem_failures"], 1)
        self.assertEqual(len(self.notifier.messages), 1)
        self.assertIn("OBSERVER RESTORED", self.notifier.messages[0])

    def test_confirmed_modem_failure_alerts_once(self):
        self.observe(False, True)
        self.observe(False, True)
        self.observe(False, True)
        self.assertEqual(len(self.notifier.messages), 1)
        self.assertIn("Observer Internet access was verified", self.notifier.messages[0])

    def test_recovery_only_after_real_alert(self):
        self.observe(False, True)
        self.observe(False, True)
        self.observe(True)
        self.assertEqual(len(self.notifier.messages), 2)
        self.assertIn("RESTORED", self.notifier.messages[1])

    def test_modem_up_never_needs_control_probes(self):
        self.observe(True)
        self.assertEqual(self.state["status"], "up")
        self.assertEqual(self.notifier.messages, [])

    def test_observer_only_mode_never_probes_modem(self):
        settings = replace(self.settings, monitor_modem_enabled=False)
        calls = []

        def probe(endpoint, _timeout):
            calls.append(endpoint)
            return ProbeResult(True, "test")

        state = run_cycle(settings, self.state, self.notifier, self.logger, probe)
        self.assertEqual(calls, list(settings.internet_controls))
        self.assertEqual(state["status"], "disabled")
        self.assertEqual(state["observer_internet"], "up")

    def test_modem_only_mode_skips_controls_when_modem_is_up(self):
        settings = replace(self.settings, monitor_observer_internet_enabled=False)
        calls = []

        def probe(endpoint, _timeout):
            calls.append(endpoint)
            return ProbeResult(True, "test")

        state = run_cycle(settings, self.state, self.notifier, self.logger, probe)
        self.assertEqual(calls, [settings.modem])
        self.assertEqual(state["status"], "up")
        self.assertEqual(state["observer_internet"], "disabled")

    def test_modem_only_mode_uses_controls_to_prevent_false_alert(self):
        settings = replace(
            self.settings,
            monitor_observer_internet_enabled=False,
            failure_threshold=1,
        )
        calls = []

        def probe(endpoint, _timeout):
            calls.append(endpoint)
            return ProbeResult(False, "test")

        state = run_cycle(settings, self.state, self.notifier, self.logger, probe)
        self.assertEqual(calls, [settings.modem, *settings.internet_controls])
        self.assertEqual(state["consecutive_modem_failures"], 0)
        self.assertEqual(self.notifier.messages, [])

    def test_both_monitors_can_be_disabled(self):
        settings = replace(
            self.settings,
            monitor_modem_enabled=False,
            monitor_observer_internet_enabled=False,
        )

        def probe(_endpoint, _timeout):
            self.fail("No network probe should run when both monitors are disabled")

        state = run_cycle(settings, self.state, self.notifier, self.logger, probe)
        self.assertEqual(state["status"], "disabled")
        self.assertEqual(state["observer_internet"], "disabled")

    def test_unexpected_restart_message_includes_downtime(self):
        snapshot = {
            "Boot": "2026-10-02T21:12:34+00:00",
            "Events": [
                {
                    "Id": 41,
                    "Time": "2026-10-02T21:12:40+00:00",
                    "Message": "Kernel power",
                }
            ],
        }
        _, message = build_boot_message(snapshot, "2026-10-02T21:00:00+00:00")
        self.assertIn("possible power outage, crash, or forced reset", message)
        self.assertIn("approximately 12 minutes 34 seconds", message)

    def test_planned_update_restart_is_classified(self):
        snapshot = {
            "Boot": "2026-10-02T21:12:34+00:00",
            "Events": [
                {
                    "Id": 1074,
                    "Time": "2026-10-02T21:11:00+00:00",
                    "Message": "Windows Update started the restart",
                }
            ],
        }
        _, message = build_boot_message(snapshot, "2026-10-02T21:00:00+00:00")
        self.assertIn("Windows updates", message)

    def test_linux_restart_message_is_platform_neutral(self):
        snapshot = {
            "Platform": "Linux",
            "Boot": "2026-10-02T21:12:34+00:00",
            "Events": [],
            "Reason": "restart detected; cause unavailable",
        }
        _, message = build_boot_message(snapshot, "2026-10-02T21:00:00+00:00")
        self.assertIn("Linux boot", message)
        self.assertIn("cause unavailable", message)

    def test_windows_seven_digit_utc_timestamp_is_supported(self):
        duration = format_duration(
            "2026-10-03T06:00:00.0000000Z",
            "2026-10-03T06:13:23.1013680Z",
        )
        self.assertEqual(duration, "13 minutes 23 seconds")

    def test_same_boot_with_different_precision_is_not_reported(self):
        state = fresh_state()
        state["last_notified_boot"] = "2026-07-10T10:17:20.350657+00:00"
        state["last_cycle_at"] = "2026-10-04T12:11:44+02:00"
        snapshot = {"Boot": "2026-07-10T10:17:20.3506570Z", "Events": []}
        with patch("monitor.system_boot_snapshot", return_value=snapshot):
            prepare_boot_notification(state, self.logger)
        self.assertIsNone(state["boot_notification_pending"])
        self.assertEqual(
            state["last_notified_boot"],
            "2026-07-10T10:17:20.350657+00:00",
        )


if __name__ == "__main__":
    unittest.main()
