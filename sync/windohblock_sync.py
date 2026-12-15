"""Keep Blocky's `focus` denylist group in step with the block windows in a schedule file."""

import argparse
import http.client
import json
import logging
import time
import tomllib
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from datetime import time as clock_time
from pathlib import Path

logger = logging.getLogger("windohblock-sync")

FOCUS_GROUP = "focus"
DAY_NUMBERS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
DAYS_PER_WEEK = 7
HTTP_TIMEOUT_SECONDS = 5


class ScheduleError(Exception):
    """The schedule file is missing or malformed."""


@dataclass(frozen=True)
class BlockWindow:
    """A weekly time span during which the focus group is blocked.

    `days` holds `datetime.weekday()` numbers of the days the window starts on.
    A window whose `end` is earlier than its `start` runs past midnight into the next day.
    """

    days: frozenset[int]
    start: clock_time
    end: clock_time

    def contains(self, moment: datetime) -> bool:
        today = moment.weekday()
        now = moment.time()
        if self.start < self.end:
            return today in self.days and self.start <= now < self.end

        yesterday = (today - 1) % DAYS_PER_WEEK
        is_in_evening_part = today in self.days and now >= self.start
        is_in_morning_part = yesterday in self.days and now < self.end
        return is_in_evening_part or is_in_morning_part


class BlockyClient:
    """Reads and switches the blocking state of the focus group through Blocky's REST API."""

    def __init__(self, base_url: str) -> None:
        self._base_url = base_url.rstrip("/")

    def is_focus_blocked(self) -> bool:
        status = json.loads(self._get("/api/blocking/status"))
        return FOCUS_GROUP not in status.get("disabledGroups", [])

    def set_focus_blocked(self, is_blocked: bool) -> None:
        if is_blocked:
            self._get("/api/blocking/enable")
            return

        query = urllib.parse.urlencode({"groups": FOCUS_GROUP})
        self._get(f"/api/blocking/disable?{query}")

    def reload_denylists(self) -> None:
        """Make Blocky reread its denylist files and drop the answers it cached before."""
        self._post("/api/lists/refresh")
        self._post("/api/cache/flush")

    def _get(self, path: str) -> bytes:
        with urllib.request.urlopen(
            f"{self._base_url}{path}", timeout=HTTP_TIMEOUT_SECONDS
        ) as response:
            return response.read()

    def _post(self, path: str) -> None:
        request = urllib.request.Request(f"{self._base_url}{path}", method="POST")
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS):
            pass


def load_schedule(path: Path) -> tuple[BlockWindow, ...]:
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ScheduleError(f"Cannot read {path}: {error}") from error

    entries = document.get("window")
    if not isinstance(entries, list):
        raise ScheduleError(f"{path} needs a list of [[window]] tables")
    return tuple(_parse_window(entry, index) for index, entry in enumerate(entries))


def _parse_window(entry: dict[str, object], index: int) -> BlockWindow:
    try:
        days = frozenset(DAY_NUMBERS[name] for name in entry["days"])
        start = _parse_clock(entry["start"])
        end = _parse_clock(entry["end"])
    except (KeyError, TypeError, ValueError) as error:
        raise ScheduleError(f"Window {index} is invalid: {error!r}") from error

    if not days:
        raise ScheduleError(f"Window {index} lists no days")
    if start == end:
        raise ScheduleError(f"Window {index} has the same start and end {start}")
    return BlockWindow(days=days, start=start, end=end)


def _parse_clock(value: object) -> clock_time:
    """Accept a quoted "HH:MM" string or an unquoted TOML local time, without time zone."""
    clock = value if isinstance(value, clock_time) else clock_time.fromisoformat(value)
    if clock.tzinfo is not None:
        raise ValueError(f"{value} has a time zone, but windows use local time")
    return clock


def is_block_active(windows: tuple[BlockWindow, ...], moment: datetime) -> bool:
    return any(window.contains(moment) for window in windows)


def sync_once(schedule_path: Path, blocky: BlockyClient, moment: datetime) -> None:
    windows = load_schedule(schedule_path)
    should_block = is_block_active(windows, moment)
    if blocky.is_focus_blocked() == should_block:
        return

    blocky.set_focus_blocked(should_block)
    logger.info("Turned focus blocking %s", "on" if should_block else "off")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--schedule", type=Path, required=True, help="Path to schedule.toml."
    )
    parser.add_argument(
        "--blocky-url",
        required=True,
        help="Blocky HTTP base URL, e.g. http://blocky:4000.",
    )
    parser.add_argument(
        "--interval", type=float, default=60, help="Seconds between syncs. Default: 60."
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    blocky = BlockyClient(args.blocky_url)
    logger.info(
        "Syncing %s to %s every %s seconds",
        args.schedule,
        args.blocky_url,
        args.interval,
    )

    while True:
        try:
            sync_once(args.schedule, blocky, datetime.now())
        except ScheduleError as error:
            logger.error("Keeping the current blocking state: %s", error)
        except (OSError, ValueError, http.client.HTTPException) as error:
            logger.warning("Blocky is unreachable or answered badly: %s", error)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
