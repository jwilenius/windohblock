"""Web pages that edit the windohblock schedule and the domains it blocks.

Run it with: waitress-serve --call windohblock_ui:create_app_from_env
"""

import hmac
import http.client
import logging
import os
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from datetime import time as clock_time
from enum import Enum
from pathlib import Path
from urllib.parse import urlsplit

from config_files import (
    CLOCK_FORMAT,
    DomainError,
    add_domain,
    normalize_domain,
    read_domains,
    remove_domain,
    replace_file,
    save_schedule,
)
from flask import (
    Flask,
    Response,
    abort,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from schedule_view import (
    DAY_LABELS,
    DayTimeline,
    build_week_timeline,
    describe_moment,
    find_next_switch,
    now_percent,
)
from werkzeug.datastructures import MultiDict
from windohblock_sync import (
    DAY_NUMBERS,
    BlockWindow,
    BlockyClient,
    ScheduleError,
    is_block_active,
    load_schedule,
    sync_once,
)

logger = logging.getLogger("windohblock-ui")

SCHEDULE_FILE = "schedule.toml"
DENYLIST_FILE = "focus.txt"
BLOCKY_ERRORS = (OSError, ValueError, http.client.HTTPException)
DEFAULT_CONFIG_DIR = "/config"
DEFAULT_BLOCKY_URL = "http://blocky:4000"
NO_PASSWORD_MESSAGE = "The windohblock UI has no password yet. Run on the server: ./start-server.sh --ui-password <password>\n"
SCHEDULE_ANCHOR = "#schedule"
SITES_ANCHOR = "#sites"
# `Sec-Fetch-Site` values for a form on the UI's own page, or a request the user typed.
SAME_SITE_FETCHES = frozenset({"same-origin", "none"})
# Static files, and unknown URLs that answer 404, hold nothing secret.
# Browsers fetch icons, including guessed ones such as /apple-touch-icon.png, without the password and would ask for it again.
PUBLIC_ENDPOINTS = frozenset({"static", None})


class EditError(ValueError):
    """The user's edit cannot be applied, and no file changed."""


class BlockingState(Enum):
    ON = "on"
    OFF = "off"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Dashboard:
    """Everything the page shows."""

    state: BlockingState
    # Blocky's state differs from what the schedule asks for now, until `sync` catches up.
    is_out_of_step: bool
    next_switch_text: str
    windows: tuple[BlockWindow, ...]
    schedule_error: str
    timeline: tuple[DayTimeline, ...]
    now_percent: float
    domains: tuple[str, ...]
    denylist_error: str


class ConfigEditor:
    """Applies the UI's edits to the config files and makes Blocky act on them at once."""

    def __init__(self, config_dir: Path, blocky: BlockyClient) -> None:
        self._schedule_path = config_dir / SCHEDULE_FILE
        self._denylist_path = config_dir / DENYLIST_FILE
        self._blocky = blocky
        # waitress serves requests on several threads, and two edits must not read the same old file.
        self._edit_lock = threading.Lock()

    def load_windows(self) -> tuple[BlockWindow, ...]:
        return load_schedule(self._schedule_path)

    def load_domains(self) -> tuple[str, ...]:
        return read_domains(self._denylist_path.read_text(encoding="utf-8"))

    def read_blocking_state(self) -> BlockingState:
        try:
            is_blocked = self._blocky.is_focus_blocked()
        except BLOCKY_ERRORS as error:
            logger.warning("Blocky does not answer: %s", error)
            return BlockingState.UNKNOWN
        return BlockingState.ON if is_blocked else BlockingState.OFF

    def add_window(self, window: BlockWindow) -> bool:
        return self._edit_schedule(lambda windows: windows.append(window))

    def replace_window(self, index: int, shown_token: str, window: BlockWindow) -> bool:
        def replace(windows: list[BlockWindow]) -> None:
            _check_shown_window(windows, index, shown_token)
            windows[index] = window

        return self._edit_schedule(replace)

    def remove_window(self, index: int, shown_token: str) -> bool:
        def remove(windows: list[BlockWindow]) -> None:
            _check_shown_window(windows, index, shown_token)
            del windows[index]

        return self._edit_schedule(remove)

    def add_domain(self, domain: str) -> bool:
        return self._edit_denylist(lambda text: add_domain(text, domain))

    def remove_domain(self, domain: str) -> bool:
        return self._edit_denylist(lambda text: remove_domain(text, domain))

    def _edit_schedule(self, edit: Callable[[list[BlockWindow]], None]) -> bool:
        """Save the edited windows and return whether Blocky switched to match them at once."""
        with self._edit_lock:
            windows = list(self.load_windows())
            edit(windows)
            save_schedule(self._schedule_path, windows)
        try:
            sync_once(self._schedule_path, self._blocky, datetime.now())
        except BLOCKY_ERRORS as error:
            logger.warning("Saved the schedule, but Blocky does not answer: %s", error)
            return False
        return True

    def _edit_denylist(self, edit: Callable[[str], str]) -> bool:
        """Save the edited denylist and return whether Blocky reloaded it at once."""
        with self._edit_lock:
            new_text = edit(self._denylist_path.read_text(encoding="utf-8"))
            replace_file(self._denylist_path, new_text)
        try:
            self._blocky.reload_denylists()
        except BLOCKY_ERRORS as error:
            logger.warning("Saved the denylist, but Blocky does not answer: %s", error)
            return False
        return True


def window_token(window: BlockWindow) -> str:
    """Identify a window in a form, so an edit can tell whether the schedule changed after the page loaded."""
    days = ",".join(str(day) for day in sorted(window.days))
    return f"{days}@{window.start.strftime(CLOCK_FORMAT)}-{window.end.strftime(CLOCK_FORMAT)}"


def _check_shown_window(
    windows: list[BlockWindow], index: int, shown_token: str
) -> None:
    """Refuse the edit unless position `index` still holds the window that the page showed."""
    if not 0 <= index < len(windows) or window_token(windows[index]) != shown_token:
        raise EditError(
            "The schedule changed after this page loaded, so nothing was saved. Here is the current schedule."
        )


def parse_window_form(form: MultiDict[str, str]) -> BlockWindow:
    day_names = form.getlist("days")
    if not day_names:
        raise EditError("Pick at least one day for the window.")
    unknown_days = [name for name in day_names if name not in DAY_NUMBERS]
    if unknown_days:
        raise EditError(f"Unknown day: {', '.join(unknown_days)}.")

    start = _parse_form_clock(form.get("start", ""), "start")
    end = _parse_form_clock(form.get("end", ""), "end")
    if start == end:
        raise EditError(
            "The window starts and ends at the same time. Pick a different end time."
        )
    return BlockWindow(
        days=frozenset(DAY_NUMBERS[name] for name in day_names), start=start, end=end
    )


def _parse_form_clock(value: str, field_name: str) -> clock_time:
    try:
        return datetime.strptime(value, CLOCK_FORMAT).time()
    except ValueError:
        raise EditError(
            f"Enter the {field_name} time as hours and minutes, such as 08:00."
        ) from None


def build_dashboard(editor: ConfigEditor, now: datetime) -> Dashboard:
    try:
        windows = editor.load_windows()
        schedule_error = ""
    except ScheduleError as error:
        windows = ()
        schedule_error = str(error)
    try:
        domains = editor.load_domains()
        denylist_error = ""
    except OSError as error:
        domains = ()
        denylist_error = str(error)

    state = editor.read_blocking_state()
    is_out_of_step = (
        not schedule_error
        and state is not BlockingState.UNKNOWN
        and (state is BlockingState.ON) != is_block_active(windows, now)
    )
    # The next switch is a schedule change, so it would name the wrong moment for Blocky's state.
    next_switch = None if is_out_of_step else find_next_switch(windows, now)
    return Dashboard(
        state=state,
        is_out_of_step=is_out_of_step,
        next_switch_text=""
        if next_switch is None
        else describe_moment(next_switch, now),
        windows=windows,
        schedule_error=schedule_error,
        timeline=build_week_timeline(windows, today=now.weekday()),
        now_percent=now_percent(now),
        domains=domains,
        denylist_error=denylist_error,
    )


def create_app(editor: ConfigEditor, password: str) -> Flask:
    app = Flask(__name__)
    # Messages between a form post and the next page live in a signed cookie; a new key per start is enough.
    app.secret_key = secrets.token_bytes(32)
    app.jinja_env.filters["clock"] = lambda moment: moment.strftime(CLOCK_FORMAT)

    @app.before_request
    def guard_request() -> Response | None:
        if request.endpoint in PUBLIC_ENDPOINTS:
            return None
        if not password:
            return Response(NO_PASSWORD_MESSAGE, status=503, mimetype="text/plain")
        if not _has_password(password):
            return Response(
                "Enter the windohblock password.\n",
                status=401,
                headers={"WWW-Authenticate": 'Basic realm="windohblock"'},
            )
        if request.method == "POST" and _is_cross_site_post():
            abort(403)
        return None

    @app.get("/")
    def show_dashboard() -> str:
        dashboard = build_dashboard(editor, datetime.now())
        return render_template(
            "index.html",
            dashboard=dashboard,
            day_numbers=DAY_NUMBERS,
            day_labels=DAY_LABELS,
            window_token=window_token,
        )

    @app.post("/windows")
    def add_window() -> Response:
        return _apply_edit(
            lambda: editor.add_window(parse_window_form(request.form)),
            "Added the window.",
            SCHEDULE_ANCHOR,
        )

    @app.post("/windows/<int:index>")
    def save_window(index: int) -> Response:
        return _apply_edit(
            lambda: editor.replace_window(
                index, request.form.get("shown", ""), parse_window_form(request.form)
            ),
            "Saved the window.",
            SCHEDULE_ANCHOR,
        )

    @app.post("/windows/<int:index>/remove")
    def remove_window(index: int) -> Response:
        return _apply_edit(
            lambda: editor.remove_window(index, request.form.get("shown", "")),
            "Removed the window.",
            SCHEDULE_ANCHOR,
        )

    @app.post("/sites")
    def add_site() -> Response:
        def add() -> bool:
            include_subdomains = request.form.get("include_subdomains") == "on"
            domain = normalize_domain(
                request.form.get("domain", ""), include_subdomains=include_subdomains
            )
            return editor.add_domain(domain)

        return _apply_edit(add, "Added the site to the block list.", SITES_ANCHOR)

    @app.post("/sites/remove")
    def remove_site() -> Response:
        domain = request.form.get("domain", "")
        return _apply_edit(
            lambda: editor.remove_domain(domain),
            f"Removed {domain.removeprefix('*.')} from the block list.",
            SITES_ANCHOR,
        )

    return app


def _apply_edit(
    edit: Callable[[], bool], success_message: str, anchor: str
) -> Response:
    """Run an edit, report the result on the next page, and redirect so a reload does not post again."""
    try:
        is_applied = edit()
    except (EditError, DomainError, ScheduleError) as error:
        flash(str(error), "error")
        return redirect(url_for("show_dashboard") + anchor)
    except OSError as error:
        logger.error("Cannot change the config files: %s", error)
        flash(
            f"The change is not saved, because the config files cannot be changed: {error}",
            "error",
        )
        return redirect(url_for("show_dashboard") + anchor)

    flash(success_message, "done")
    if not is_applied:
        flash(
            "The change is saved, but Blocky does not answer, so it applies once Blocky runs again.",
            "warning",
        )
    return redirect(url_for("show_dashboard") + anchor)


def _has_password(password: str) -> bool:
    """Accept any user name, because the password alone protects the UI."""
    authorization = request.authorization
    if authorization is None or authorization.password is None:
        return False
    return hmac.compare_digest(authorization.password.encode(), password.encode())


def _is_cross_site_post() -> bool:
    """Reject a form that another website posts through the user's browser, which still sends the saved password."""
    fetch_site = request.headers.get("Sec-Fetch-Site")
    if fetch_site is not None and fetch_site not in SAME_SITE_FETCHES:
        return True
    origin = request.headers.get("Origin")
    if origin is None:
        return False
    return urlsplit(origin).netloc != request.host


def create_app_from_env() -> Flask:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    config_dir = Path(os.environ.get("WINDOHBLOCK_CONFIG_DIR", DEFAULT_CONFIG_DIR))
    blocky = BlockyClient(os.environ.get("WINDOHBLOCK_BLOCKY_URL", DEFAULT_BLOCKY_URL))
    password = os.environ.get("WINDOHBLOCK_UI_PASSWORD", "")
    if not password:
        logger.error(NO_PASSWORD_MESSAGE.strip())
    return create_app(ConfigEditor(config_dir, blocky), password=password)
