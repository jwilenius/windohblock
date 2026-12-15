import stat
import tempfile
import unittest
from datetime import time as clock_time
from pathlib import Path

from config_files import (
    SCHEDULE_HEADER,
    DomainError,
    add_domain,
    normalize_domain,
    read_domains,
    remove_domain,
    render_schedule,
    replace_file,
    save_schedule,
)
from windohblock_sync import BlockWindow, ScheduleError, load_schedule

WEEKDAY_MORNINGS = BlockWindow(
    days=frozenset({0, 1, 2, 3, 4}), start=clock_time(8), end=clock_time(12)
)
WEEKEND_NIGHTS = BlockWindow(
    days=frozenset({5, 6}), start=clock_time(22, 30), end=clock_time(7)
)
DENYLIST = "# Header comment\n*.youtube.com\n\n# Video\nnetflix.com\n"
COMMITTED_SCHEDULE = Path(__file__).parent.parent / "config" / "schedule.toml"


class FileTestCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)


class RenderScheduleTest(FileTestCase):
    def test_round_trips_through_load_schedule(self) -> None:
        path = self.directory / "schedule.toml"
        windows = (WEEKDAY_MORNINGS, WEEKEND_NIGHTS)

        path.write_text(render_schedule(windows), encoding="utf-8")

        self.assertEqual(load_schedule(path), windows)

    def test_writes_days_in_week_order(self) -> None:
        window = BlockWindow(
            days=frozenset({6, 0, 3}), start=clock_time(9), end=clock_time(10)
        )

        text = render_schedule([window])

        self.assertIn('days = ["mon", "thu", "sun"]', text)

    def test_empty_schedule_loads_as_no_windows(self) -> None:
        path = self.directory / "schedule.toml"

        path.write_text(render_schedule([]), encoding="utf-8")

        self.assertEqual(load_schedule(path), ())

    def test_committed_schedule_has_same_header(self) -> None:
        # The UI writes `SCHEDULE_HEADER`, so a different header in the repository would change on the first save.
        committed_text = COMMITTED_SCHEDULE.read_text(encoding="utf-8")

        self.assertTrue(committed_text.startswith(SCHEDULE_HEADER))


class SaveScheduleTest(FileTestCase):
    def test_keeps_file_mode(self) -> None:
        path = self.directory / "schedule.toml"
        path.write_text(render_schedule([]), encoding="utf-8")
        path.chmod(0o664)

        save_schedule(path, [WEEKDAY_MORNINGS])

        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o664)
        self.assertEqual(load_schedule(path), (WEEKDAY_MORNINGS,))

    def test_rejected_text_leaves_file_and_no_temporary_file(self) -> None:
        path = self.directory / "schedule.toml"
        path.write_text("original", encoding="utf-8")

        def reject(_path: Path) -> None:
            raise ScheduleError("rejected")

        with self.assertRaises(ScheduleError):
            replace_file(path, "new", validate=reject)

        self.assertEqual(path.read_text(encoding="utf-8"), "original")
        self.assertEqual(
            [entry.name for entry in self.directory.iterdir()], ["schedule.toml"]
        )


class NormalizeDomainTest(unittest.TestCase):
    def test_cleans_user_input(self) -> None:
        cases = {
            (" YouTube.com. ", True): "*.youtube.com",
            ("youtube.com", False): "youtube.com",
            ("*.reddit.com", False): "*.reddit.com",
            ("www.bbc.co.uk", True): "*.www.bbc.co.uk",
        }
        for (raw, include_subdomains), expected in cases.items():
            with self.subTest(raw):
                self.assertEqual(
                    normalize_domain(raw, include_subdomains=include_subdomains),
                    expected,
                )

    def test_rejects_non_domains(self) -> None:
        for raw in (
            "",
            "youtube",
            "https://youtube.com",
            "you tube.com",
            "-bad.com",
            "*.",
            "a..com",
        ):
            with self.subTest(raw), self.assertRaises(DomainError):
                normalize_domain(raw, include_subdomains=True)


class DenylistEditTest(unittest.TestCase):
    def test_reads_entries_without_comments_or_blanks(self) -> None:
        self.assertEqual(read_domains(DENYLIST), ("*.youtube.com", "netflix.com"))

    def test_add_appends_and_keeps_comments(self) -> None:
        self.assertEqual(
            add_domain(DENYLIST, "*.reddit.com"), f"{DENYLIST}*.reddit.com\n"
        )

    def test_add_ends_previous_line_first(self) -> None:
        self.assertEqual(
            add_domain("netflix.com", "*.reddit.com"), "netflix.com\n*.reddit.com\n"
        )

    def test_add_rejects_duplicate(self) -> None:
        with self.assertRaises(DomainError):
            add_domain(DENYLIST, "netflix.com")

    def test_remove_keeps_other_lines(self) -> None:
        self.assertEqual(
            remove_domain(DENYLIST, "*.youtube.com"),
            "# Header comment\n\n# Video\nnetflix.com\n",
        )

    def test_remove_rejects_anything_but_an_entry(self) -> None:
        for domain in ("*.reddit.com", "", "# Video"):
            with self.subTest(domain), self.assertRaises(DomainError):
                remove_domain(DENYLIST, domain)


if __name__ == "__main__":
    unittest.main()
