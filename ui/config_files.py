"""Read and rewrite the schedule file and the denylist file that the windohblock UI edits."""

import os
import re
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from windohblock_sync import DAY_NUMBERS, BlockWindow, load_schedule

SCHEDULE_HEADER = """\
# Block windows in local time.
# Each window blocks from `start` up to, but not including, `end` on the listed days.
# Days: mon, tue, wed, thu, fri, sat, sun.
# A window whose end is earlier than its start runs past midnight into the next day.
# windohblock-sync rereads this file every minute.
# The windohblock UI rewrites this file and keeps only these header comments.
"""
WILDCARD_PREFIX = "*."
COMMENT_PREFIX = "#"
# One or more labels and a top-level domain, such as `youtube.com` or `www.bbc.co.uk`.
HOST_NAME_PATTERN = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9][a-z0-9-]{0,61}[a-z0-9]"
)
CLOCK_FORMAT = "%H:%M"


class DomainError(ValueError):
    """A domain that the user entered cannot go into the denylist."""


def render_schedule(windows: Sequence[BlockWindow]) -> str:
    if not windows:
        # `sync` rejects a file without a `window` key, which protects against a misspelled table name.
        return f"{SCHEDULE_HEADER}\nwindow = []\n"

    tables = (_render_window(window) for window in windows)
    return SCHEDULE_HEADER + "".join(f"\n{table}" for table in tables)


def _render_window(window: BlockWindow) -> str:
    day_names = [name for name, number in DAY_NUMBERS.items() if number in window.days]
    quoted_days = ", ".join(f'"{name}"' for name in day_names)
    return (
        "[[window]]\n"
        f"days = [{quoted_days}]\n"
        f'start = "{window.start.strftime(CLOCK_FORMAT)}"\n'
        f'end = "{window.end.strftime(CLOCK_FORMAT)}"\n'
    )


def save_schedule(path: Path, windows: Sequence[BlockWindow]) -> None:
    """Replace the schedule only if `load_schedule` accepts the new text, so `sync` never reads a file it rejects."""
    replace_file(path, render_schedule(windows), validate=load_schedule)


def read_domains(denylist_text: str) -> tuple[str, ...]:
    """Return the denylist entries in file order, without comments and blank lines."""
    lines = (line.strip() for line in denylist_text.splitlines())
    return tuple(line for line in lines if line and not line.startswith(COMMENT_PREFIX))


def normalize_domain(raw_domain: str, *, include_subdomains: bool) -> str:
    """Turn user input such as ` YouTube.com. ` into a denylist entry such as `*.youtube.com`."""
    domain = raw_domain.strip().lower().rstrip(".")
    host = domain.removeprefix(WILDCARD_PREFIX)
    if not HOST_NAME_PATTERN.fullmatch(host):
        raise DomainError(
            f'"{raw_domain.strip()}" is not a domain name. Enter one like youtube.com.'
        )

    is_wildcard = include_subdomains or domain.startswith(WILDCARD_PREFIX)
    return f"{WILDCARD_PREFIX}{host}" if is_wildcard else host


def add_domain(denylist_text: str, domain: str) -> str:
    if domain in read_domains(denylist_text):
        raise DomainError(f"{domain} is already blocked.")

    separator = "" if denylist_text.endswith("\n") or not denylist_text else "\n"
    return f"{denylist_text}{separator}{domain}\n"


def remove_domain(denylist_text: str, domain: str) -> str:
    """Remove the entry for `domain` and keep every other line, comments included."""
    if domain not in read_domains(denylist_text):
        raise DomainError(f"{domain} is not on the list anymore. Reload the page.")
    lines = denylist_text.splitlines(keepends=True)
    return "".join(line for line in lines if line.strip() != domain)


def replace_file(
    path: Path, text: str, validate: Callable[[Path], object] | None = None
) -> None:
    """Write `text` to a temporary file next to `path`, check it, and move it over `path` in one step.

    Readers such as Blocky and `sync` see either the old or the new file, never a partial one.
    The new file keeps the permission bits of the old one, because Blocky runs as another user and must read it.
    """
    file_descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as temporary_file:
            temporary_file.write(text)
        temporary_path.chmod(path.stat().st_mode)
        if validate is not None:
            validate(temporary_path)
        temporary_path.replace(path)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise
