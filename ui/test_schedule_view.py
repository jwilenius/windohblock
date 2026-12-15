import unittest
from datetime import datetime
from datetime import time as clock_time

from schedule_view import (
    TimelineSpan,
    build_week_timeline,
    describe_moment,
    find_next_switch,
    now_percent,
)
from windohblock_sync import BlockWindow

# 2026-12-07 is a Monday.
MONDAY = 7
MONDAY_9_TO_17 = BlockWindow(
    days=frozenset({0}), start=clock_time(9), end=clock_time(17)
)
SUNDAY_NIGHT = BlockWindow(days=frozenset({6}), start=clock_time(18), end=clock_time(6))


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute)


class FindNextSwitchTest(unittest.TestCase):
    def test_finds_start_and_end(self) -> None:
        cases = {
            at(MONDAY, 8, 30): at(MONDAY, 9),
            at(MONDAY, 12, 0): at(MONDAY, 17),
            at(MONDAY, 18, 0): at(MONDAY + 7, 9),
        }
        for now, expected in cases.items():
            with self.subTest(now):
                self.assertEqual(find_next_switch([MONDAY_9_TO_17], now), expected)

    def test_no_windows_never_switch(self) -> None:
        self.assertIsNone(find_next_switch([], at(MONDAY, 12)))


class BuildWeekTimelineTest(unittest.TestCase):
    def test_overnight_window_continues_on_next_day(self) -> None:
        timeline = build_week_timeline([SUNDAY_NIGHT], today=0)

        self.assertEqual(
            timeline[6].spans, (TimelineSpan(start_percent=75, width_percent=25),)
        )
        self.assertEqual(
            timeline[0].spans, (TimelineSpan(start_percent=0, width_percent=25),)
        )

    def test_marks_today(self) -> None:
        timeline = build_week_timeline([MONDAY_9_TO_17], today=2)

        self.assertEqual([day.label for day in timeline if day.is_today], ["Wed"])


class DescribeMomentTest(unittest.TestCase):
    def test_names_the_day(self) -> None:
        now = at(MONDAY, 12)
        cases = {
            at(MONDAY, 17): "today at 17:00",
            at(MONDAY + 1, 8, 5): "tomorrow at 08:05",
            at(MONDAY + 3, 9): "on Thursday at 09:00",
            at(MONDAY + 7, 8): "next Monday at 08:00",
        }
        for moment, expected in cases.items():
            with self.subTest(expected):
                self.assertEqual(describe_moment(moment, now), expected)


class NowPercentTest(unittest.TestCase):
    def test_noon_is_half_way(self) -> None:
        self.assertEqual(now_percent(at(MONDAY, 12)), 50)


if __name__ == "__main__":
    unittest.main()
