"""Browser back end of FreeCell Coach: it takes the place of the Flask server.

What this module does, exactly. It runs inside Pyodide, in a Web Worker
(web/worker.js), and is the only Python file written for the web version:
the engine, the coach, the solver, the database and the game service are the
ones of the desktop version, unchanged.

- ``start`` creates the database in the folder that the browser keeps
  (IndexedDB), adds the starter deals, plugs the WebAssembly build of fc-solve
  in place of ``fc-solve.exe``, and returns what the page needs to draw itself
  (texts, lessons, preferences, card formats).
- ``handle`` answers the same "/api/..." requests as app.py did, with the same
  JSON, so that the interface did not have to change.
- There are no threads in a browser. The solvability checks are queued and run
  by ``run_pending`` just after the answer was sent; the pool of verified deals
  is filled one deal at a time by ``generate_one``, when the game is idle.
- ``save`` records the game in progress, with its playing time, when the page
  is hidden or closed.
"""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from urllib.parse import parse_qsl, unquote, urlsplit

import config
from coach.lessons import (
    complete_lesson,
    get_lesson,
    grade_lesson,
    lessons_with_progress,
    sync_progress,
)
from coach.texts import TEXTS
from db.repository import Database
from engine.state import State
from game_service import ApiError, GameService
from preferences import clean_preferences, default_preferences, load_preferences
from solver import fcsolve
from workers.deal_pool import DealPool

logger = logging.getLogger("freecell_coach.web")

# Verified deals kept ready for each level. Lower than on the desktop: the
# browser only generates them while the page is open.
POOL_TARGET = 10
# Some levels are rare: without limits, looking for them would go on for ever and
# the saved database would keep growing.
POOL_MAX_DEALS = 300
POOL_MAX_PER_VISIT = 40

# fc-solve "scan" names of the desktop adapter, and the matching preset of the
# WebAssembly library.
_PRESETS = {"a-star": "lg", "soft-dfs": "default", "random-dfs": "ve"}


class _Queue:
    """Stands for the thread pool of the game service."""

    def __init__(self) -> None:
        self.jobs: list[tuple[Callable[..., Any], tuple[Any, ...]]] = []

    def submit(self, fn: Callable[..., Any], *args: Any) -> None:
        self.jobs.append((fn, args))

    def shutdown(self, **_: Any) -> None:
        self.jobs.clear()


_database: Database
_pool: DealPool
_service: GameService
_queue = _Queue()
_generated = 0


def _plug_solver(solve_board: Callable[[str, int, str, float], str]) -> None:
    """Send the calls meant for fc-solve.exe to the WebAssembly library."""

    def run(args: list[str], input: bytes, timeout: float, **_: Any) -> Any:  # noqa: A002
        cells = int(args[args.index("--freecells-num") + 1])
        preset = _PRESETS.get(args[args.index("--method") + 1], "lg")
        output = solve_board(input.decode("ascii"), cells, preset, timeout * 1000)
        if output == "TIMEOUT":
            raise subprocess.TimeoutExpired(args, timeout)
        return subprocess.CompletedProcess(args, 0, output.encode(), b"")

    fcsolve.find_binary = lambda: Path("fc-solve.wasm")
    fcsolve.subprocess = SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired)


def start(solve_board: Callable[[str, int, str, float], str], card_formats_json: str) -> str:
    """Open the database and return the data the page starts with (JSON)."""
    global _database, _pool, _service
    _plug_solver(solve_board)
    config.ensure_directories()
    config.configure_logging()
    config.ensure_working_database()
    _database = Database()
    _database.init_schema()
    _database.merge_seed(config.SEED_DB_PATH)
    sync_progress(_database)
    _pool = DealPool(_database, target=POOL_TARGET)
    _service = GameService(_database, _pool)
    _service.executor.shutdown()
    _service.executor = _queue
    return json.dumps(
        {
            "texts": TEXTS,
            "lessons": lessons_with_progress(_database),
            "config": {
                "pool_enabled": True,
                "auto_play": config.AUTO_PLAY_DEFAULT,
                "no_net": config.NO_NET_DEFAULT,
                "hint_time_limit": config.HINT_TIME_LIMIT,
            },
            "preferences": load_preferences(_database),
            "card_formats": json.loads(card_formats_json),
        }
    )


def run_pending() -> None:
    """Run the solvability checks queued by the last request."""
    while _queue.jobs:
        fn, args = _queue.jobs.pop(0)
        fn(*args)


def generate_one() -> bool:
    """Add one verified deal to the pool. False when the pool is full."""
    global _generated
    level = _pool._next_target_level()
    if level is None or _generated >= POOL_MAX_PER_VISIT:
        return False
    if sum(_database.pool_summary().values()) >= POOL_MAX_DEALS:
        return False
    _generated += 1
    _pool.generate_one(target_level=level)
    return True


def save() -> None:
    """Record the game in progress."""
    for session in list(_service.sessions.values()):
        _service._save(session)


def handle(method: str, url: str, body: str | None) -> str:
    """Answer one request: ``{"status": ..., "data": ...}`` as JSON."""
    parts = urlsplit(url)
    data: dict[str, Any] = dict(parse_qsl(parts.query))
    try:
        if body:
            parsed = json.loads(body)
            if isinstance(parsed, dict):
                data.update(parsed)
        result = _route(method.upper(), parts.path, data)
        return json.dumps({"status": 200, "data": result})
    except ApiError as error:
        return _error(error.status, error.message)
    except Exception:
        logger.exception("Unhandled error on %s %s", method, parts.path)
        return _error(500, "Internal error.")


def _error(status: int, message: str) -> str:
    return json.dumps({"status": status, "data": {"error": message, "status": status}})


def _route(method: str, path: str, data: dict[str, Any]) -> Any:
    name = path.removeprefix("/api/")
    post = method == "POST"

    # Deals and games ------------------------------------------------------
    if name == "deal/new":
        return _new_deal(data)
    if name == "game/current":
        return {"game": _service.current_game()}
    if name == "game/import" and post:
        return _service.new_game_from_state(
            _parse_state(data),
            mode=str(data.get("mode", "import")),
            no_net=_optional_bool(data.get("no_net")),
            auto_play=_optional_bool(data.get("auto_play")),
            allow_uncertain=bool(_optional_bool(data.get("allow_uncertain"))),
        )
    if name == "move" and post:
        move = data.get("move")
        if not isinstance(move, dict):
            raise ApiError("Move is missing or malformed.", 422)
        return _service.play_move(_game_id(data), move)
    if post and name in ("undo", "redo", "restart", "abandon"):
        return getattr(_service, name)(_game_id(data))
    if name == "last-safe" and post:
        return _service.last_safe(_game_id(data))

    # Coach ----------------------------------------------------------------
    if name == "hint" and post:
        return _service.hint(_game_id(data), str(data.get("level", "medium")))
    if name == "analyze" and post:
        return _service.analyze_game(_game_id(data))
    if name == "check":
        return _service.check_status(_game_id(data))
    if name == "solution":
        return _service.solution(_game_id(data))
    if name == "position/export" and post:
        state = _service.get_session(_game_id(data)).state
        return {
            "state_text": state.to_text(),
            "position_code": state.position_code(),
            "state": state.to_dict(),
        }

    # Lessons, statistics, settings, deal pool -----------------------------
    if name == "lessons":
        return {"lessons": lessons_with_progress(_database)}
    if name.startswith("lessons/"):
        return _lesson(method, name.split("/")[1:], data)
    if name == "stats":
        stats = _database.stats()
        progress = _database.get_progress()
        stats["lessons_completed"] = sum(
            1 for item in progress.values() if item.get("status") == "completed"
        )
        stats["lessons_total"] = len(progress)
        return stats
    if name == "settings":
        preferences = load_preferences(_database)
        if post:
            preferences = clean_preferences({**preferences, **data})
            _database.set_setting("preferences", preferences)
        return preferences
    if name == "settings/reset" and post:
        preferences = default_preferences()
        _database.set_setting("preferences", preferences)
        return preferences
    if name == "progress/reset" and post:
        _queue.jobs.clear()
        count = _service.reset_progress(config.SEED_DB_PATH)
        sync_progress(_database)
        return {"ok": True, "starter_deals": count, "lessons": lessons_with_progress(_database)}
    if name == "pool":
        return _pool.summary()

    raise ApiError("Not found.", 404)


def _new_deal(data: dict[str, Any]) -> Any:
    source = str(data.get("source", "pool"))
    number = _optional_int(data.get("number"))
    cells = _optional_int(data.get("cells", data.get("freecells")))
    no_net = _optional_bool(data.get("no_net"))
    if number is not None and source == "pool":
        source = "ms"
    return _service.new_game(
        level=int(data.get("level", 1)),
        source=source,
        number=number,
        seed=_optional_int(data.get("seed")),
        mode=str(data.get("mode", "no_net" if no_net else "normal")),
        no_net=no_net,
        auto_play=_optional_bool(data.get("auto_play")),
        cells=cells,
    )


def _lesson(method: str, parts: list[str], data: dict[str, Any]) -> Any:
    lesson_id = unquote(parts[0])
    action = parts[1] if len(parts) > 1 else None
    progress = _database.get_progress().get(lesson_id, {})
    if action is None:
        lesson = get_lesson(lesson_id)
        if lesson is None:
            raise ApiError("Lesson not found.", 404)
        detail = dict(lesson)
        detail.pop("_file", None)
        detail["status"] = progress.get("status", "locked")
        detail["attempts"] = int(progress.get("attempts", 0))
        return detail
    if method != "POST" or action not in ("submit", "complete"):
        raise ApiError("Not found.", 404)
    if progress.get("status") == "locked":
        raise ApiError("This lesson is still locked.", 403)
    if action == "submit":
        answers = data.get("answers", [])
        if not isinstance(answers, list):
            raise ApiError("Invalid answers.", 422)
        result = grade_lesson(lesson_id, [int(value) for value in answers])
        if not result.get("passed"):
            return result
        result.update(complete_lesson(lesson_id, _database))
    else:
        result = complete_lesson(lesson_id, _database)
    result["lessons"] = lessons_with_progress(_database)
    return result


def _game_id(data: dict[str, Any]) -> str:
    value = data.get("game_id")
    if not value:
        raise ApiError("Missing game_id parameter.", 422)
    return str(value)


def _optional_int(value: Any) -> int | None:
    return None if value in (None, "") else int(value)


def _optional_bool(value: Any) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _parse_state(data: dict[str, Any]) -> State:
    """Read a position given as ``state``, ``state_text`` or ``position_code``."""
    try:
        state = data.get("state")
        if isinstance(state, dict):
            return State.from_dict(state)
        if isinstance(state, str):
            return State.from_text(state)
        if isinstance(data.get("state_text"), str):
            raw = data["state_text"].strip()
            try:
                return State.from_text(raw)
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                return State.from_position_code(raw)
        if isinstance(data.get("position_code"), str):
            return State.from_position_code(data["position_code"])
    except Exception as exc:
        raise ApiError(f"Invalid position: {exc}", 422) from exc
    raise ApiError("No position supplied (state, state_text or position_code).", 422)
