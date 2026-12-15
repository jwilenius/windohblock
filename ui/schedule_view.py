"""Turn block windows into what the UI shows: the next switch and a timeline per weekday."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import time as clock_time

from config_files import CLOCK_FORMAT
from windohblock_sync import DAY_NUMBERS, DAYS_PER_WEEK, BlockWindow, is_block_active

MINUTES_PER_DAY = 24 * 60
MINUTES_PER_WEEK = DAYS_PER_WEEK * MINUTES_PER_DAY
DAY_LABELS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


@dataclass(frozen=True)
class TimelineSpan:
    """A blocked stretch of one day, as percentages of the day for CSS `left` and `width`."""

    start_percent: float
    width_percent: float


@dataclass(frozen=True)
class DayTimeline:
    label: str
    spans: tuple[TimelineSpan, ...]
    is_today: bool


def find_next_switch(windows: Sequence[BlockWindow], now: datetime) -> datetime | None:
    """Return the first minute within a week after `now` at which blocking turns on or off.

    Returns `None` when the schedule never switches, for example when it has no windows.
    """
    is_blocking_now = is_block_active(windows, now)
    current_minute = now.replace(second=0, microsecond=0)
    for offset in range(1, MINUTES_PER_WEEK + 1):
        moment = current_minute + timedelta(minutes=offset)
        if is_block_active(windows, moment) != is_blocking_now:
            return moment
    return None


def build_week_timeline(
    windows: Sequence[BlockWindow], today: int
) -> tuple[DayTimeline, ...]:
    """Return one timeline per weekday, Monday first; a window past midnight continues on the next day."""
    spans_by_day: dict[int, list[TimelineSpan]] = {
        day: [] for day in DAY_NUMBERS.values()
    }
    for window in windows:
        for day in window.days:
            _add_window_spans(spans_by_day, window, day)

    return tuple(
        DayTimeline(
            label=DAY_LABELS[day], spans=tuple(spans_by_day[day]), is_today=day == today
        )
        for day in range(DAYS_PER_WEEK)
    )


def _add_window_spans(
    spans_by_day: dict[int, list[TimelineSpan]], window: BlockWindow, day: int
) -> None:
    start = _minute_of_day(window.start)
    end = _minute_of_day(window.end)
    if start < end:
        spans_by_day[day].append(_span(start, end))
        return

    next_day = (day + 1) % DAYS_PER_WEEK
    spans_by_day[day].append(_span(start, MINUTES_PER_DAY))
    if end > 0:
        spans_by_day[next_day].append(_span(0, end))


def _minute_of_day(clock: clock_time) -> int:
    return clock.hour * 60 + clock.minute


def _span(start_minute: int, end_minute: int) -> TimelineSpan:
    return TimelineSpan(
        start_percent=100 * start_minute / MINUTES_PER_DAY,
        width_percent=100 * (end_minute - start_minute) / MINUTES_PER_DAY,
    )


def describe_moment(moment: datetime, now: datetime) -> str:
    """Describe a moment within the next week in words, such as `tomorrow at 08:00`."""
    clock_text = moment.strftime(CLOCK_FORMAT)
    days_ahead = (moment.date() - now.date()).days
    match days_ahead:
        case 0:
            return f"today at {clock_text}"
        case 1:
            return f"tomorrow at {clock_text}"
        case 7:
            return f"next {moment.strftime('%A')} at {clock_text}"
        case _:
            return f"on {moment.strftime('%A')} at {clock_text}"


def now_percent(now: datetime) -> float:
    """Return how far through its day `now` is, as a percentage for the timeline's now marker."""
    return 100 * _minute_of_day(now.time()) / MINUTES_PER_DAY
