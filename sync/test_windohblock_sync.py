import io
import tempfile
import unittest
from datetime import datetime
from datetime import time as clock_time
from pathlib import Path
from unittest import mock

from windohblock_sync import (
    BlockWindow,
    BlockyClient,
    ScheduleError,
    is_block_active,
    load_schedule,
    sync_once,
)

# 2026-12-07 is a Monday.
MONDAY = 7
SUNDAY = 13
WEEKDAYS = frozenset(range(5))
MONDAY_9_TO_5 = '[[window]]\ndays = ["mon"]\nstart = "09:00"\nend = "17:00"\n'


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute)


class FakeBlocky:
    def __init__(self, is_blocked: bool) -> None:
        self.is_blocked = is_blocked
        self.calls: list[bool] = []

    def is_focus_blocked(self) -> bool:
        return self.is_blocked

    def set_focus_blocked(self, is_blocked: bool) -> None:
        self.calls.append(is_blocked)
        self.is_blocked = is_blocked


class ScheduleFileTestCase(unittest.TestCase):
    def write_schedule(self, text: str) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "schedule.toml"
        path.write_text(text, encoding="utf-8")
        return path


class BlockWindowTest(unittest.TestCase):
    def test_daytime_window_covers_start_but_not_end(self) -> None:
        window = BlockWindow(days=WEEKDAYS, start=clock_time(9), end=clock_time(17))

        self.assertFalse(window.contains(at(MONDAY, 8, 59)))
        self.assertTrue(window.contains(at(MONDAY, 9, 0)))
        self.assertTrue(window.contains(at(MONDAY, 16, 59)))
        self.assertFalse(window.contains(at(MONDAY, 17, 0)))

    def test_daytime_window_skips_unlisted_days(self) -> None:
        window = BlockWindow(days=WEEKDAYS, start=clock_time(9), end=clock_time(17))

        self.assertFalse(window.contains(at(SUNDAY, 12)))

    def test_overnight_window_runs_into_next_day(self) -> None:
        sunday_only = frozenset({6})
        window = BlockWindow(days=sunday_only, start=clock_time(22), end=clock_time(6))

        self.assertTrue(window.contains(at(SUNDAY, 23)))
        self.assertTrue(window.contains(at(SUNDAY + 1, 5, 59)))
        self.assertFalse(window.contains(at(SUNDAY + 1, 6)))
        self.assertFalse(window.contains(at(SUNDAY, 5)))

    def test_no_windows_means_no_block(self) -> None:
        self.assertFalse(is_block_active((), at(MONDAY, 12)))


class LoadScheduleTest(ScheduleFileTestCase):
    def test_reads_windows(self) -> None:
        path = self.write_schedule(
            '[[window]]\ndays = ["mon", "sun"]\nstart = "09:00"\nend = "17:30"\n'
        )

        windows = load_schedule(path)

        expected = BlockWindow(
            days=frozenset({0, 6}), start=clock_time(9), end=clock_time(17, 30)
        )
        self.assertEqual(windows, (expected,))

    def test_reads_unquoted_toml_times(self) -> None:
        path = self.write_schedule(
            '[[window]]\ndays = ["mon"]\nstart = 09:00:00\nend = 17:00:00\n'
        )

        windows = load_schedule(path)

        self.assertEqual(windows[0].start, clock_time(9))

    def test_rejects_invalid_windows(self) -> None:
        invalid_schedules = {
            "unknown day": '[[window]]\ndays = ["monday"]\nstart = "09:00"\nend = "17:00"\n',
            "no days": '[[window]]\ndays = []\nstart = "09:00"\nend = "17:00"\n',
            "bad time": '[[window]]\ndays = ["mon"]\nstart = "9am"\nend = "17:00"\n',
            "time zone": '[[window]]\ndays = ["mon"]\nstart = "09:00+01:00"\nend = "17:00"\n',
            "equal times": '[[window]]\ndays = ["mon"]\nstart = "09:00"\nend = "09:00"\n',
            "misspelled table": '[[windows]]\ndays = ["mon"]\nstart = "09:00"\nend = "17:00"\n',
            "empty file": "",
            "not a list": "window = 5\n",
        }
        for case, text in invalid_schedules.items():
            with self.subTest(case), self.assertRaises(ScheduleError):
                load_schedule(self.write_schedule(text))

    def test_rejects_missing_file(self) -> None:
        with self.assertRaises(ScheduleError):
            load_schedule(Path("/nonexistent/schedule.toml"))


class SyncOnceTest(ScheduleFileTestCase):
    def test_turns_blocking_on_inside_window(self) -> None:
        blocky = FakeBlocky(is_blocked=False)

        sync_once(self.write_schedule(MONDAY_9_TO_5), blocky, at(MONDAY, 10))

        self.assertEqual(blocky.calls, [True])

    def test_turns_blocking_off_outside_window(self) -> None:
        blocky = FakeBlocky(is_blocked=True)

        sync_once(self.write_schedule(MONDAY_9_TO_5), blocky, at(MONDAY, 18))

        self.assertEqual(blocky.calls, [False])

    def test_leaves_matching_state_alone(self) -> None:
        blocky = FakeBlocky(is_blocked=True)

        sync_once(self.write_schedule(MONDAY_9_TO_5), blocky, at(MONDAY, 10))

        self.assertEqual(blocky.calls, [])

    def test_leaves_state_alone_on_invalid_schedule(self) -> None:
        blocky = FakeBlocky(is_blocked=True)

        with self.assertRaises(ScheduleError):
            sync_once(self.write_schedule("window = 5\n"), blocky, at(MONDAY, 18))

        self.assertEqual(blocky.calls, [])


class BlockyClientTest(unittest.TestCase):
    """Responses mirror what Blocky v0.37.0 returns from `/api/blocking/status`."""

    def request_with_response(self, body: bytes) -> mock.MagicMock:
        response = mock.MagicMock()
        response.__enter__.return_value = io.BytesIO(body)
        patcher = mock.patch("urllib.request.urlopen", return_value=response)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_reads_focus_state_from_status(self) -> None:
        statuses = {
            b'{"enabled":true}': True,
            b'{"disabledGroups":["focus"],"enabled":false}': False,
            b'{"disabledGroups":["doh-canary"],"enabled":false}': True,
            b'{"disabledGroups":["default","doh-canary","focus"],"enabled":false}': False,
        }
        for body, is_expected_blocked in statuses.items():
            with self.subTest(body.decode()):
                self.request_with_response(body)

                self.assertEqual(
                    BlockyClient("http://blocky:4000/").is_focus_blocked(),
                    is_expected_blocked,
                )

    def test_requests_enable_and_focus_disable(self) -> None:
        urlopen = self.request_with_response(b"")
        blocky = BlockyClient("http://blocky:4000/")

        blocky.set_focus_blocked(True)
        blocky.set_focus_blocked(False)

        requested_urls = [call.args[0] for call in urlopen.call_args_list]
        self.assertEqual(
            requested_urls,
            [
                "http://blocky:4000/api/blocking/enable",
                "http://blocky:4000/api/blocking/disable?groups=focus",
            ],
        )

    def test_reloads_denylists_with_posts(self) -> None:
        urlopen = self.request_with_response(b"")
        blocky = BlockyClient("http://blocky:4000/")

        blocky.reload_denylists()

        requests = [call.args[0] for call in urlopen.call_args_list]
        self.assertEqual(
            [(request.method, request.full_url) for request in requests],
            [
                ("POST", "http://blocky:4000/api/lists/refresh"),
                ("POST", "http://blocky:4000/api/cache/flush"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
