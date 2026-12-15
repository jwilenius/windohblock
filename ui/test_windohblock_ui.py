import base64
import tempfile
import unittest
from datetime import datetime
from datetime import time as clock_time
from pathlib import Path
from unittest import mock

from config_files import render_schedule
from flask.testing import FlaskClient
from werkzeug.test import TestResponse
from windohblock_sync import BlockWindow, load_schedule
from windohblock_ui import (
    BlockingState,
    ConfigEditor,
    Dashboard,
    build_dashboard,
    create_app,
    window_token,
)

PASSWORD = "open sesame"
MONDAY_9_TO_17 = BlockWindow(
    days=frozenset({0}), start=clock_time(9), end=clock_time(17)
)
DENYLIST = "# Sites to block\n*.youtube.com\n"
WEEKEND_FORM = {"days": ["sat", "sun"], "start": "22:00", "end": "07:00"}
SHOWN_MONDAY = {"shown": window_token(MONDAY_9_TO_17)}
MONDAY_8 = datetime(2026, 12, 14, 8)


def basic_auth(password: str) -> dict[str, str]:
    token = base64.b64encode(f"anyone:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


class FakeBlocky:
    def __init__(self) -> None:
        self.is_blocked = False
        self.is_down = False
        self.reload_count = 0

    def is_focus_blocked(self) -> bool:
        self._check_up()
        return self.is_blocked

    def set_focus_blocked(self, is_blocked: bool) -> None:
        self._check_up()
        self.is_blocked = is_blocked

    def reload_denylists(self) -> None:
        self._check_up()
        self.reload_count += 1

    def _check_up(self) -> None:
        if self.is_down:
            raise ConnectionRefusedError("Blocky is down")


class MondayAt8(datetime):
    @classmethod
    def now(cls, tz: object = None) -> datetime:
        return MONDAY_8


class AppTestCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config_dir = Path(directory.name)
        self.schedule_path = self.config_dir / "schedule.toml"
        self.denylist_path = self.config_dir / "focus.txt"
        self.schedule_path.write_text(
            render_schedule([MONDAY_9_TO_17]), encoding="utf-8"
        )
        self.denylist_path.write_text(DENYLIST, encoding="utf-8")
        self.blocky = FakeBlocky()
        self.client = self.make_client(PASSWORD)

    def make_client(self, password: str) -> FlaskClient:
        app = create_app(ConfigEditor(self.config_dir, self.blocky), password=password)
        return app.test_client()

    def get(self, path: str = "/") -> TestResponse:
        return self.client.get(path, headers=basic_auth(PASSWORD))

    def post(self, path: str, data: dict[str, object]) -> TestResponse:
        return self.client.post(
            path, data=data, headers=basic_auth(PASSWORD), follow_redirects=True
        )


class AccessTest(AppTestCase):
    def test_asks_for_password(self) -> None:
        for headers in ({}, basic_auth("wrong")):
            with self.subTest(headers):
                response = self.client.get("/", headers=headers)

                self.assertEqual(response.status_code, 401)
                self.assertIn("Basic", response.headers["WWW-Authenticate"])

    def test_serves_static_files_and_unknown_urls_without_password(self) -> None:
        paths_and_statuses = {"/static/style.css": 200, "/apple-touch-icon.png": 404}
        for path, expected_status in paths_and_statuses.items():
            with self.subTest(path):
                response = self.client.get(path)

                self.assertEqual(response.status_code, expected_status)
                response.close()

    def test_refuses_service_without_configured_password(self) -> None:
        client = self.make_client("")

        response = client.get("/", headers=basic_auth(""))

        self.assertEqual(response.status_code, 503)

    def test_rejects_post_from_another_site(self) -> None:
        headers = {**basic_auth(PASSWORD), "Origin": "http://evil.example"}

        response = self.client.post(
            "/sites", data={"domain": "reddit.com"}, headers=headers
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.denylist_path.read_text(encoding="utf-8"), DENYLIST)

    def test_accepts_post_from_own_page(self) -> None:
        headers = {**basic_auth(PASSWORD), "Origin": "http://localhost"}

        response = self.client.post(
            "/sites", data={"domain": "reddit.com"}, headers=headers
        )

        self.assertEqual(response.status_code, 302)

    def test_rejects_post_that_browser_marks_cross_site(self) -> None:
        headers = {**basic_auth(PASSWORD), "Sec-Fetch-Site": "cross-site"}

        response = self.client.post(
            "/sites", data={"domain": "reddit.com"}, headers=headers
        )

        self.assertEqual(response.status_code, 403)


class DashboardTest(AppTestCase):
    def test_shows_state_windows_and_sites(self) -> None:
        self.blocky.is_blocked = True

        page = self.get().get_data(as_text=True)

        self.assertIn("Blocking is on", page)
        self.assertIn('value="09:00"', page)
        self.assertIn("youtube.com", page)

    def test_shows_when_blocky_does_not_answer(self) -> None:
        self.blocky.is_down = True

        page = self.get().get_data(as_text=True)

        self.assertIn("Blocky does not answer", page)

    def test_shows_broken_schedule_without_failing(self) -> None:
        self.schedule_path.write_text("[[windows]]\n", encoding="utf-8")

        response = self.get()

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "The schedule file cannot be read", response.get_data(as_text=True)
        )

    def test_shows_missing_denylist_without_failing(self) -> None:
        self.denylist_path.unlink()

        response = self.get()

        self.assertEqual(response.status_code, 200)
        self.assertIn("The block list cannot be read", response.get_data(as_text=True))


class BuildDashboardTest(AppTestCase):
    def build(self) -> Dashboard:
        return build_dashboard(ConfigEditor(self.config_dir, self.blocky), MONDAY_8)

    def test_names_next_switch_when_blocky_matches_schedule(self) -> None:
        dashboard = self.build()

        self.assertIs(dashboard.state, BlockingState.OFF)
        self.assertFalse(dashboard.is_out_of_step)
        self.assertEqual(dashboard.next_switch_text, "today at 09:00")

    def test_names_no_switch_while_blocky_lags_behind_schedule(self) -> None:
        self.blocky.is_blocked = True

        dashboard = self.build()

        self.assertIs(dashboard.state, BlockingState.ON)
        self.assertTrue(dashboard.is_out_of_step)
        self.assertEqual(dashboard.next_switch_text, "")

    def test_page_explains_blocky_lagging_behind_schedule(self) -> None:
        self.blocky.is_blocked = True

        with mock.patch("windohblock_ui.datetime", MondayAt8):
            page = self.get().get_data(as_text=True)

        self.assertIn("The schedule says sites are open now.", page)
        self.assertNotIn("until today at 09:00", page)

    def test_unknown_state_is_not_out_of_step(self) -> None:
        self.blocky.is_down = True

        self.assertFalse(self.build().is_out_of_step)


class WindowEditTest(AppTestCase):
    def test_adds_window(self) -> None:
        page = self.post("/windows", WEEKEND_FORM).get_data(as_text=True)

        windows = load_schedule(self.schedule_path)
        self.assertEqual(len(windows), 2)
        self.assertEqual(
            windows[1],
            BlockWindow(
                days=frozenset({5, 6}), start=clock_time(22), end=clock_time(7)
            ),
        )
        self.assertIn("Added the window.", page)

    def test_saves_window(self) -> None:
        self.post("/windows/0", {**WEEKEND_FORM, **SHOWN_MONDAY})

        self.assertEqual(load_schedule(self.schedule_path)[0].days, frozenset({5, 6}))

    def test_removes_last_window(self) -> None:
        self.post("/windows/0/remove", SHOWN_MONDAY)

        self.assertEqual(load_schedule(self.schedule_path), ())

    def test_bad_form_leaves_schedule_alone(self) -> None:
        before = self.schedule_path.read_text(encoding="utf-8")
        cases = {
            "/windows": {"start": "09:00", "end": "10:00"},
            "/windows/0": {
                "days": ["mon"],
                "start": "09:00",
                "end": "09:00",
                **SHOWN_MONDAY,
            },
            "/windows/0?seconds": {
                "days": ["mon"],
                "start": "09:00:30",
                "end": "10:00",
                **SHOWN_MONDAY,
            },
            "/windows/5": {**WEEKEND_FORM, **SHOWN_MONDAY},
            "/windows/1/remove": SHOWN_MONDAY,
            "/windows/0/remove": {
                "shown": window_token(
                    BlockWindow(
                        days=frozenset({1}), start=clock_time(9), end=clock_time(17)
                    )
                )
            },
            "/windows/0/remove?no-token": {},
        }
        for path, form in cases.items():
            with self.subTest(path):
                page = self.post(path, form).get_data(as_text=True)

                self.assertIn("message-error", page)
                self.assertEqual(self.schedule_path.read_text(encoding="utf-8"), before)

    def test_applies_schedule_to_blocky(self) -> None:
        self.blocky.is_blocked = True

        self.post("/windows/0/remove", SHOWN_MONDAY)

        self.assertFalse(self.blocky.is_blocked)

    def test_warns_when_blocky_does_not_answer(self) -> None:
        self.blocky.is_down = True

        page = self.post("/windows", WEEKEND_FORM).get_data(as_text=True)

        self.assertIn("message-warning", page)
        self.assertEqual(len(load_schedule(self.schedule_path)), 2)


class SiteEditTest(AppTestCase):
    def test_adds_site_with_subdomains(self) -> None:
        self.post("/sites", {"domain": " Reddit.com ", "include_subdomains": "on"})

        self.assertEqual(
            self.denylist_path.read_text(encoding="utf-8"), f"{DENYLIST}*.reddit.com\n"
        )
        self.assertEqual(self.blocky.reload_count, 1)

    def test_adds_site_alone(self) -> None:
        self.post("/sites", {"domain": "reddit.com"})

        self.assertEqual(
            self.denylist_path.read_text(encoding="utf-8"), f"{DENYLIST}reddit.com\n"
        )

    def test_removes_site(self) -> None:
        page = self.post("/sites/remove", {"domain": "*.youtube.com"}).get_data(
            as_text=True
        )

        self.assertEqual(
            self.denylist_path.read_text(encoding="utf-8"), "# Sites to block\n"
        )
        self.assertIn("Removed youtube.com from the block list.", page)

    def test_bad_input_leaves_denylist_alone(self) -> None:
        cases = {
            "/sites": {"domain": "not a domain"},
            "/sites/remove": {"domain": "*.reddit.com"},
            "/sites/remove?blank": {"domain": ""},
            "/sites/remove?comment": {"domain": "# Sites to block"},
        }
        for path, form in cases.items():
            with self.subTest(path):
                page = self.post(path, form).get_data(as_text=True)

                self.assertIn("message-error", page)
                self.assertEqual(
                    self.denylist_path.read_text(encoding="utf-8"), DENYLIST
                )
                self.assertEqual(self.blocky.reload_count, 0)

    def test_reports_unwritable_config_without_failing(self) -> None:
        self.denylist_path.unlink()

        response = self.post("/sites", {"domain": "reddit.com"})

        self.assertEqual(response.status_code, 200)
        self.assertIn("The change is not saved", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
