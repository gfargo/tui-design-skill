I built the project to your spec, but I had no way to run code in this session, so I haven't executed any of it, including the tests. I checked the Textual 8 calls against the skill's Python reference and my knowledge of the framework. Running `pytest` once after installing is the first thing to do.

**Layout.** It's a full-screen board with stacked panes, top to bottom: a one-line status bar, the table, the details panel and the key hints.

```
80 columns                                            60 columns
 Filter all   10 tasks   row 5/10        tasks.json   Filter doing  3 of 10  row 2/3
 ID  Title                     Status Assignee      Due   ID  Title           Status Assignee        Due
101  Rotate staging TLS cer…   doing  priya  2026-12-02  101  Rotate staging…  doing  priya   2026-12-02
105  Add retries to the exp…   doing  priya  2026-11-30  105  Add retries to…  doing  priya   2026-11-30
 #105  Add retries to the export worker                    #105  Add retries to the export worker
 Status    doing                                            Status    doing
 Assignee  priya                                            Due       2026-11-30  due in 2 days
 Due       2026-11-30  due in 2 days                       f Filter  r Reload  q Quit
 f Filter  r Reload  q Quit
```

**What makes it hold up in daily use:**
- **Keeps working when the file changes:**
  - It checks `tasks.json` every 2 seconds in a background thread and reloads when the file changes. `r` reloads on demand.
  - If a save leaves the file broken, the last good data stays on screen with a red `! … (showing last good data, r retry)` message.
  - The highlighted task stays selected through reloads, filter changes and resizes. If that task disappears, the selection moves to its nearest neighbor.
- **Handles bad data:**
  - A broken record produces a warning instead of a crash. This covers non-objects, duplicate or missing ids, unknown statuses and bad dates.
  - Titles are never read as markup, so `[bold]` in a title displays literally.
  - Control characters are removed so they can't garble the terminal.
- **Easy to read:**
  - Each status is a word plus a theme color, so it still reads with `NO_COLOR` set. Overdue dates get a `!` and red.
  - There's one border at most and no markers on every row, so the screen stays calm.
- **Narrow terminals:**
  - Titles shorten with `…` to fit the width.
  - Below 60 columns the Assignee column is hidden; it's still in the details panel.
  - Below 40×10 the app shows "Terminal too small: need 40x10" instead of a broken screen.
- **Keys and exiting:**
  - `f` cycles the filter, `Esc` shows all, `j`/`k` move, `q` or `Ctrl+C` quits and `Ctrl+Z` suspends.
  - The terminal is restored on every exit, including SIGTERM.
- **Output for scripts:** `--plain` prints tab-separated rows, as does piping the output. Warnings go to stderr. A missing or broken file at startup gives `error: …` and exit code 1.

File: requirements.txt
```text
textual>=8.2,<9
```

File: requirements-dev.txt
```text
-r requirements.txt
pytest>=8.4
pytest-asyncio>=1.0
```

File: pytest.ini
```ini
[pytest]
asyncio_mode = auto
pythonpath = .
testpaths = tests
```

File: model.py
```python
"""Load, validate and filter tasks.

Nothing in here imports Textual, so all of it can be tested without a terminal.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

STATUSES: tuple[str, ...] = ("todo", "doing", "done")
FILTERS: tuple[str, ...] = ("all", *STATUSES)
CORE_FIELDS = frozenset({"id", "title", "status", "assignee", "due"})

Stamp = tuple[int, int]  # (mtime_ns, size): cheap change detection


class LoadError(Exception):
    """The tasks file cannot be used at all (missing, unreadable, not JSON, wrong shape)."""


@dataclass(frozen=True, slots=True)
class Task:
    key: str  # unique per file, stable across reloads; used as the table row key
    id: str
    title: str
    status: str  # lower-cased; may be "" or an unknown word
    assignee: str
    due: date | None
    due_raw: str  # as written, so an unparseable date is still shown
    extra: tuple[tuple[str, str], ...] = ()  # any other fields, in file order

    def is_overdue(self, today: date) -> bool:
        return self.due is not None and self.status != "done" and self.due < today


@dataclass(frozen=True, slots=True)
class LoadResult:
    tasks: tuple[Task, ...]
    warnings: tuple[str, ...]
    stamp: Stamp | None


@dataclass(frozen=True, slots=True)
class FileCheck:
    """Outcome of one poll of the tasks file."""

    stamp: Stamp | None
    result: LoadResult | None = None
    error: str | None = None
    unchanged: bool = False


# --- text hygiene -------------------------------------------------------------

def _scrub(text: str, keep_newlines: bool = False) -> str:
    """Replace control characters (ESC, tabs, CR, ...) so they cannot corrupt the screen."""
    out = []
    for ch in text:
        if ch == "\n" and keep_newlines:
            out.append(ch)
        elif unicodedata.category(ch) in ("Cc", "Zl", "Zp"):
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def single_line(text: str) -> str:
    """Collapse whitespace and control characters so a value fits one table cell."""
    return " ".join(_scrub(text).split())


def multi_line(text: str) -> str:
    lines = _scrub(text.replace("\r\n", "\n"), keep_newlines=True).split("\n")
    return "\n".join(line.rstrip() for line in lines).strip("\n")


def as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def _json_type(value: Any) -> str:
    names = {dict: "an object", list: "an array", str: "a string", bool: "a boolean", type(None): "null"}
    return names.get(type(value), "a number")


def parse_due(raw: str) -> date | None:
    raw = raw.strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError:
        return None


# --- parsing ------------------------------------------------------------------

def parse_tasks(data: Any) -> tuple[list[Task], list[str]]:
    """Turn decoded JSON into tasks. Bad records become warnings, not crashes."""
    if isinstance(data, dict) and isinstance(data.get("tasks"), list):
        data = data["tasks"]
    if not isinstance(data, list):
        raise LoadError(f"expected a JSON array of tasks, found {_json_type(data)}")

    tasks: list[Task] = []
    warnings: list[str] = []
    seen: dict[str, int] = {}

    for number, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            warnings.append(f"entry {number}: expected an object, found {_json_type(item)}; skipped")
            continue

        task_id = single_line(as_text(item.get("id")))
        label = f"task {task_id}" if task_id else f"entry {number}"
        if not task_id:
            warnings.append(f"{label}: missing id")

        # Keys can't collide with real ids: single_line() strips NUL from them.
        base = task_id or f"\0entry{number}"
        count = seen.get(base, 0)
        seen[base] = count + 1
        if count and task_id:
            warnings.append(f"{label}: duplicate id (entry {number})")
        key = base if count == 0 else f"{base}\0{count}"

        title = single_line(as_text(item.get("title")))
        if not title:
            warnings.append(f"{label}: missing title")

        status = single_line(as_text(item.get("status"))).lower()
        if not status:
            warnings.append(f"{label}: missing status")
        elif status not in STATUSES:
            warnings.append(f"{label}: unknown status {status!r}")

        due_raw = single_line(as_text(item.get("due")))
        due = parse_due(due_raw)
        if due_raw and due is None:
            warnings.append(f"{label}: due date {due_raw!r} is not YYYY-MM-DD")

        extra = tuple(
            (single_line(str(name)), multi_line(as_text(value)))
            for name, value in item.items()
            if name not in CORE_FIELDS
        )

        tasks.append(
            Task(
                key=key,
                id=task_id,
                title=title,
                status=status,
                assignee=single_line(as_text(item.get("assignee"))),
                due=due,
                due_raw=due_raw,
                extra=extra,
            )
        )
    return tasks, warnings


# --- file access (call from a worker thread inside the app) ---------------------

def read_stamp(path: Path) -> Stamp | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def load_file(path: Path) -> LoadResult:
    try:
        st = path.stat()
        raw = path.read_bytes()
    except FileNotFoundError:
        raise LoadError(f"{path}: file not found") from None
    except IsADirectoryError:
        raise LoadError(f"{path}: is a directory, not a file") from None
    except PermissionError:
        raise LoadError(f"{path}: permission denied") from None
    except OSError as exc:
        raise LoadError(f"{path}: {exc.strerror or exc}") from None

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise LoadError(f"{path}: not valid UTF-8 (byte {exc.start})") from None

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LoadError(f"{path}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from None
    except ValueError as exc:  # e.g. integers longer than Python's digit limit
        raise LoadError(f"{path}: {exc}") from None
    except RecursionError:
        raise LoadError(f"{path}: JSON is nested too deeply") from None

    try:
        tasks, warnings = parse_tasks(data)
    except LoadError as exc:
        raise LoadError(f"{path}: {exc}") from None
    return LoadResult(tuple(tasks), tuple(warnings), (st.st_mtime_ns, st.st_size))


def check_file(path: Path, known: Stamp | None, *, force: bool) -> FileCheck:
    """Reload the file if it changed since `known` (or always, when forced)."""
    stamp = read_stamp(path)
    if not force and stamp == known:
        return FileCheck(stamp=stamp, unchanged=True)
    try:
        result = load_file(path)
    except LoadError as exc:
        return FileCheck(stamp=stamp, error=str(exc))
    return FileCheck(stamp=result.stamp, result=result)


# --- view logic ---------------------------------------------------------------

def next_filter(current: str, step: int = 1) -> str:
    try:
        index = FILTERS.index(current)
    except ValueError:
        return FILTERS[0]
    return FILTERS[(index + step) % len(FILTERS)]


def filter_tasks(tasks: Iterable[Task], status_filter: str) -> list[Task]:
    if status_filter == "all":
        return list(tasks)
    return [task for task in tasks if task.status == status_filter]


def resolve_cursor(
    visible: Sequence[Task],
    selected_key: str | None,
    previous_order: Sequence[Task],
    fallback: int = 0,
) -> int:
    """Row index to highlight after a filter change or reload.

    Keep the same task when it is still visible. Otherwise pick its nearest
    surviving neighbour in the previous order (next first, then previous).
    Otherwise clamp the old row index.
    """
    if not visible:
        return 0
    where = {task.key: i for i, task in enumerate(visible)}
    if selected_key is not None:
        if selected_key in where:
            return where[selected_key]
        keys = [task.key for task in previous_order]
        if selected_key in keys:
            pos = keys.index(selected_key)
            for key in keys[pos + 1:]:
                if key in where:
                    return where[key]
            for key in reversed(keys[:pos]):
                if key in where:
                    return where[key]
    return max(0, min(fallback, len(visible) - 1))


def due_phrase(task: Task, today: date) -> str:
    if task.due is None or task.status == "done":
        return ""
    days = (task.due - today).days
    if days == 0:
        return "due today"
    if days == 1:
        return "due tomorrow"
    if days > 1:
        return f"due in {days} days"
    if days == -1:
        return "1 day overdue"
    return f"{-days} days overdue"
```

File: app.py
```python
"""Task board: browse a tasks.json file in the terminal.

    python app.py [tasks.json] [--status todo|doing|done] [--plain]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from rich.cells import cell_len
from rich.color import Color, ColorParseError
from rich.console import Group
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.geometry import Size
from textual.timer import Timer
from textual.widgets import DataTable, Footer, Static
from textual.worker import Worker, WorkerState, get_current_worker

from model import (
    FILTERS,
    FileCheck,
    LoadError,
    LoadResult,
    Task,
    check_file,
    due_phrase,
    filter_tasks,
    load_file,
    next_filter,
    resolve_cursor,
)

MIN_WIDTH = 40  # below this, show the "too small" message
MIN_HEIGHT = 10
HIDE_ASSIGNEE_BELOW = 60  # the assignee stays visible in the detail panel
POLL_SECONDS = 2.0
CELL_PADDING = 1  # DataTable default, per side
SCROLLBAR = 2  # DataTable's vertical scrollbar width
MIN_TITLE = 10
MISSING = "-"

# Semantic colors come from the active Textual theme; ANSI names are the fallback.
STATUS_TOKEN = {"todo": "primary", "doing": "warning", "done": "success"}
ANSI_FALLBACK = {"primary": "blue", "warning": "yellow", "success": "green", "error": "red"}
DIM = Style(dim=True)


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _cell(text: str, width: int, style: Style | str = "", justify: str = "left") -> Text:
    """A table cell as Rich Text (never parsed as markup), truncated by cell width."""
    cell = Text(text, style=style, justify=justify, no_wrap=True, overflow="ellipsis")  # type: ignore[arg-type]
    cell.truncate(width, overflow="ellipsis")
    return cell


class TaskBoard(App[None]):
    TITLE = "Task board"

    CSS = """
    #bar { height: 1; padding: 0 1; background: $panel; }
    #table { height: 1fr; }
    #table.-stale { text-opacity: 60%; }
    #detail { height: 35%; min-height: 4; max-height: 12; padding: 0 1; background: $panel; }
    #too-small { height: 1fr; content-align: center middle; text-align: center; display: none; }
    """

    BINDINGS = [
        Binding("f", "cycle_filter", "Filter"),
        Binding("r", "reload", "Reload"),
        Binding("q", "quit", "Quit"),
        Binding("escape", "show_all", "Show all", show=False),
        Binding("j", "table_down", "Down", show=False),
        Binding("k", "table_up", "Up", show=False),
        Binding("ctrl+c", "quit", "Quit", show=False, priority=True),
        Binding("ctrl+z", "suspend_process", "Suspend", show=False),
    ]

    def __init__(
        self,
        tasks_path: Path,
        initial: LoadResult,
        *,
        status_filter: str = "all",
        watch_file: bool = True,
    ) -> None:
        super().__init__()
        self.tasks_path = tasks_path
        self.all_tasks: tuple[Task, ...] = initial.tasks
        self.load_warnings: tuple[str, ...] = initial.warnings
        self.status_filter = status_filter if status_filter in FILTERS else "all"
        self.shown_tasks: list[Task] = []
        self.selected_key: str | None = None
        self.reload_error: str | None = None
        self._watch_file = watch_file
        self._seen_stamp = initial.stamp
        self._today = date.today()
        self._layout_width: int | None = None
        self._resize_timer: Timer | None = None
        self._load_running = False
        self._load_queued = False
        self._ready = False

    # --- layout -----------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Vertical(id="main"):
            yield Static(id="bar")
            yield DataTable(id="table", cursor_type="row")
            with VerticalScroll(id="detail"):
                yield Static(id="detail-body")
        yield Static(id="too-small")
        yield Footer()

    @property
    def table(self) -> DataTable:
        return self.query_one("#table", DataTable)

    def on_mount(self) -> None:
        self._install_signal_handlers()
        for name, callback in (
            ("theme_changed_signal", self._on_theme_changed),
            ("app_resume_signal", self._on_resume),
        ):
            sig = getattr(self, name, None)
            if sig is not None:
                sig.subscribe(self, callback)
        self._ready = True
        self._apply_size(self.size)
        self._rebuild()
        if self._watch_file:
            self.set_interval(POLL_SECONDS, self._tick)
        if self.load_warnings:
            self._announce_warnings()

    def _install_signal_handlers(self) -> None:
        """SIGTERM/SIGHUP take the normal exit path, so Textual restores the terminal."""
        if sys.platform == "win32":
            return
        loop = asyncio.get_running_loop()
        for signum, code in ((signal.SIGTERM, 143), (signal.SIGHUP, 129)):
            try:
                loop.add_signal_handler(signum, lambda code=code: self.exit(return_code=code))
            except (NotImplementedError, RuntimeError, ValueError):
                pass

    def on_resize(self, event: events.Resize) -> None:
        if not self._ready:
            return
        self._apply_size(event.size)
        if self._resize_timer is not None:
            self._resize_timer.stop()
        self._resize_timer = self.set_timer(0.05, self._relayout)  # coalesce drag bursts

    def _relayout(self) -> None:
        self._resize_timer = None
        if self.size.width != self._layout_width:
            self._rebuild()

    def _apply_size(self, size: Size) -> None:
        fits = size.width >= MIN_WIDTH and size.height >= MIN_HEIGHT
        main = self.query_one("#main")
        small = self.query_one("#too-small", Static)
        main.display = fits
        small.display = not fits
        if not fits:
            small.update(
                Text(
                    f"Terminal too small: need {MIN_WIDTH}x{MIN_HEIGHT}, now {size.width}x{size.height}.\n"
                    "Resize the window, or press q to quit."
                )
            )
        elif self.focused is None:
            self.table.focus()

    # --- rendering ----------------------------------------------------------------

    def _styles(self) -> dict[str, Style]:
        variables = getattr(self, "theme_variables", None) or {}

        def tone(token: str) -> Style:
            value = variables.get(token)
            if isinstance(value, str) and value:
                try:
                    return Style(color=Color.parse(value))
                except ColorParseError:
                    pass
            return Style(color=ANSI_FALLBACK[token])

        styles = {status: tone(token) for status, token in STATUS_TOKEN.items()}
        styles["error"] = tone("error") + Style(bold=True)
        return styles

    def _rebuild(self, previous_order: Sequence[Task] | None = None) -> None:
        """Repopulate the table from state, keeping the selection on the same task."""
        if not self._ready:
            return
        table = self.table
        width = self.size.width
        today = self._today
        tasks = filter_tasks(self.all_tasks, self.status_filter)
        styles = self._styles()

        show_assignee = width >= HIDE_ASSIGNEE_BELOW
        any_overdue = any(task.is_overdue(today) for task in tasks)
        id_w = _clamp(max((cell_len(t.id) for t in tasks), default=2), 2, 8)
        status_w = _clamp(max((cell_len(t.status or MISSING) for t in tasks), default=6), 6, 10)
        assignee_w = _clamp(max((cell_len(t.assignee) for t in tasks), default=8), 8, 14)
        due_w = 11 if any_overdue else 10  # room for the "!" overdue marker
        fixed = id_w + status_w + due_w + (assignee_w if show_assignee else 0)
        columns = 5 if show_assignee else 4
        room = width - fixed - columns * 2 * CELL_PADDING - SCROLLBAR
        longest = max((cell_len(t.title) for t in tasks), default=5)
        title_w = max(MIN_TITLE, min(room, max(longest, 5)))

        order = previous_order if previous_order is not None else self.all_tasks
        index = resolve_cursor(tasks, self.selected_key, order, table.cursor_row)

        table.clear(columns=True)
        table.add_column(Text("ID", justify="right"), width=id_w, key="id")
        table.add_column("Title", width=title_w, key="title")
        table.add_column("Status", width=status_w, key="status")
        if show_assignee:
            table.add_column("Assignee", width=assignee_w, key="assignee")
        table.add_column(Text("Due", justify="right"), width=due_w, key="due")

        for task in tasks:
            cells = [
                _cell(task.id or MISSING, id_w, justify="right"),
                _cell(task.title or "(untitled)", title_w, "" if task.title else DIM),
                _cell(task.status or MISSING, status_w, styles.get(task.status, "")),
            ]
            if show_assignee:
                cells.append(_cell(task.assignee or MISSING, assignee_w, "" if task.assignee else DIM))
            if task.is_overdue(today):
                cells.append(_cell(f"!{task.due_raw}", due_w, styles["error"], justify="right"))
            else:
                cells.append(_cell(task.due_raw or MISSING, due_w, "" if task.due else DIM, justify="right"))
            table.add_row(*cells, key=task.key)

        self.shown_tasks = tasks
        if tasks:
            table.move_cursor(row=index, animate=False)
            self.selected_key = tasks[index].key
        table.set_class(self.reload_error is not None, "-stale")
        self._layout_width = width
        self._render_detail()
        self._render_bar()

    def _current_task(self) -> Task | None:
        row = self.table.cursor_row
        if 0 <= row < len(self.shown_tasks):
            return self.shown_tasks[row]
        return None

    def _render_detail(self) -> None:
        body = self.query_one("#detail-body", Static)
        task = self._current_task()
        if task is None:
            if not self.all_tasks:
                body.update(
                    Text.assemble(
                        (f"{self.tasks_path.name} has no tasks. ", "bold"),
                        "Add some to the file; the board picks up changes automatically.",
                    )
                )
            else:
                body.update(
                    Text.assemble((f"No {self.status_filter} tasks. ", "bold"), "Press f for the next filter.")
                )
            return

        styles = self._styles()
        heading = Text()
        heading.append(f"#{task.id}  " if task.id else "(no id)  ", style=DIM)
        heading.append(task.title or "(untitled)", style="bold" if task.title else DIM)

        due = Text(task.due_raw or "none", style="" if task.due_raw else DIM)
        phrase = due_phrase(task, self._today)
        if phrase:
            due.append("  ")
            due.append(phrase, style=styles["error"] if task.is_overdue(self._today) else DIM)
        elif task.due_raw and task.due is None:
            due.append("  (not a YYYY-MM-DD date)", style=DIM)

        grid = Table.grid(padding=(0, 2))
        grid.add_column(style=DIM, no_wrap=True)
        grid.add_column(overflow="fold")
        grid.add_row(Text("Status"), Text(task.status or MISSING, style=styles.get(task.status, "")))
        grid.add_row(
            Text("Assignee"),
            Text(task.assignee or "unassigned", style="" if task.assignee else DIM),
        )
        grid.add_row(Text("Due"), due)
        for name, value in task.extra:
            grid.add_row(Text(name[:1].upper() + name[1:]), Text(value))
        body.update(Group(heading, grid))

    def _render_bar(self) -> None:
        styles = self._styles()
        total = len(self.all_tasks)
        shown = len(self.shown_tasks)

        left = Text(no_wrap=True, overflow="ellipsis")
        left.append("Filter ", style=DIM)
        left.append(self.status_filter, style=styles.get(self.status_filter, Style()) + Style(bold=True))
        left.append("   ")
        if self.status_filter == "all":
            left.append(f"{total} task{'' if total == 1 else 's'}")
        else:
            left.append(f"{shown} of {total}")
        if shown:
            left.append(f"   row {self.table.cursor_row + 1}/{shown}", style=DIM)

        if self.reload_error:
            right = Text(f"! {self.reload_error} (showing last good data, r retry)", style=styles["error"])
        elif self.load_warnings:
            n = len(self.load_warnings)
            right = Text(f"! {n} problem{'' if n == 1 else 's'} in {self.tasks_path.name}", style=styles["doing"])
        else:
            right = Text(self.tasks_path.name, style=DIM)
        right.truncate(max(10, self.size.width // 2), overflow="ellipsis")

        grid = Table.grid(expand=True)
        grid.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        grid.add_column(justify="right", no_wrap=True)
        grid.add_row(left, right)
        self.query_one("#bar", Static).update(grid)

    def _announce_warnings(self) -> None:
        warnings = self.load_warnings
        lines = list(warnings[:5])
        if len(warnings) > 5:
            lines.append(f"...and {len(warnings) - 5} more (--plain lists them all)")
        self.notify(
            "\n".join(lines),
            title=f"{len(warnings)} problem{'' if len(warnings) == 1 else 's'} in {self.tasks_path.name}",
            severity="warning",
            timeout=10,
            markup=False,
        )

    # --- events and actions -----------------------------------------------------

    @on(DataTable.RowHighlighted, "#table")
    def _row_highlighted(self) -> None:
        # Read the live cursor rather than the event payload: a rebuild may have
        # queued an event for a row that no longer exists.
        task = self._current_task()
        if task is not None:
            self.selected_key = task.key
        self._render_detail()
        self._render_bar()

    def action_cycle_filter(self) -> None:
        self.status_filter = next_filter(self.status_filter)
        self._rebuild()

    def action_show_all(self) -> None:
        if self.status_filter != "all":
            self.status_filter = "all"
            self._rebuild()

    def action_table_down(self) -> None:
        self.table.action_cursor_down()

    def action_table_up(self) -> None:
        self.table.action_cursor_up()

    def action_reload(self) -> None:
        self._start_load(manual=True)

    def _on_theme_changed(self, _theme: object = None) -> None:
        self.call_after_refresh(self._rebuild)  # recolor with the new theme's tokens

    def _on_resume(self, _app: object = None) -> None:
        self._start_load(manual=False)  # the file may have changed while suspended

    def _tick(self) -> None:
        today = date.today()
        if today != self._today:  # "due in N days" and overdue markers roll over at midnight
            self._today = today
            self._rebuild()
        self._start_load(manual=False)

    # --- background loading -------------------------------------------------------

    def _start_load(self, manual: bool) -> None:
        if self._load_running:
            self._load_queued = self._load_queued or manual
            return
        self._load_running = True
        self._load_worker(manual)

    @work(thread=True, exit_on_error=False, group="load")
    def _load_worker(self, manual: bool) -> None:
        outcome = check_file(self.tasks_path, self._seen_stamp, force=manual)
        if get_current_worker().is_cancelled:
            return
        try:
            self.call_from_thread(self._apply_load, outcome, manual)
        except RuntimeError:
            pass  # the app is shutting down

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker.group != "load":
            return
        if event.state is WorkerState.ERROR:
            self.notify(f"Reload failed unexpectedly: {event.worker.error!r}", severity="error", markup=False)
        if event.state in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            self._load_running = False
            if self._load_queued:
                self._load_queued = False
                self._start_load(manual=True)

    def _apply_load(self, outcome: FileCheck, manual: bool) -> None:
        self._seen_stamp = outcome.stamp
        if outcome.unchanged:
            return
        name = self.tasks_path.name

        if outcome.error is not None:
            changed = outcome.error != self.reload_error
            self.reload_error = outcome.error
            if manual or changed:
                self.notify(outcome.error, title=f"Could not reload {name}", severity="error", timeout=8, markup=False)
            self.table.set_class(True, "-stale")
            self._render_bar()
            return

        result = outcome.result
        if result is None:
            return
        previous = self.all_tasks
        self.all_tasks = result.tasks
        self.load_warnings = result.warnings
        self.reload_error = None
        self._rebuild(previous_order=previous)
        count = len(result.tasks)
        if manual:
            self.notify(f"Reloaded {count} task{'' if count == 1 else 's'} from {name}", timeout=3, markup=False)
        else:
            self.notify(f"{name} changed on disk; reloaded", timeout=3, markup=False)
        if result.warnings:
            self._announce_warnings()


# --- plain mode and entry point ------------------------------------------------

def run_plain(result: LoadResult, status_filter: str) -> int:
    """Tab-separated rows on stdout for scripts and screen readers; warnings on stderr."""
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    try:
        print("id\tstatus\tassignee\tdue\ttitle")
        for task in filter_tasks(result.tasks, status_filter):
            print("\t".join((task.id, task.status, task.assignee, task.due_raw, task.title)))
        sys.stdout.flush()
    except BrokenPipeError:  # e.g. piped into `head`
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.py", description="Browse tasks from a JSON file.")
    parser.add_argument("file", nargs="?", type=Path, default=Path("tasks.json"),
                        help="tasks file (default: tasks.json)")
    parser.add_argument("--status", choices=FILTERS, default="all",
                        help="starting filter (in --plain mode, the only rows printed)")
    parser.add_argument("--plain", action="store_true",
                        help="print tab-separated rows instead of the full-screen board "
                             "(automatic when stdout is not a terminal)")
    args = parser.parse_args(argv)

    try:
        initial = load_file(args.file)
    except LoadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.plain or not sys.stdout.isatty():
        return run_plain(initial, args.status)
    if not sys.stdin.isatty():
        print("error: the board needs an interactive terminal; use --plain", file=sys.stderr)
        return 2

    app = TaskBoard(args.file, initial, status_filter=args.status)
    app.run()
    return app.return_code or 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
```

File: tests/test_model.py
```python
import json
from datetime import date

import pytest

from model import (
    FILTERS,
    LoadError,
    check_file,
    due_phrase,
    filter_tasks,
    load_file,
    next_filter,
    parse_tasks,
    resolve_cursor,
    single_line,
)

SAMPLE = [
    {"id": 101, "title": "Rotate staging TLS certificates", "status": "doing", "assignee": "priya", "due": "2026-12-02"},
    {"id": 102, "title": "Write the Q4 incident review", "status": "todo", "assignee": "marco", "due": "2026-12-10"},
    {"id": 104, "title": "Remove the legacy billing endpoint", "status": "done", "assignee": "sam", "due": "2026-11-20"},
    {"id": 105, "title": "Add retries to the export worker", "status": "doing", "assignee": "priya", "due": "2026-11-30"},
]
TODAY = date(2026, 11, 28)


def write(tmp_path, content):
    path = tmp_path / "tasks.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return path


def test_parses_sample_cleanly():
    tasks, warnings = parse_tasks(SAMPLE)
    assert [t.id for t in tasks] == ["101", "102", "104", "105"]
    assert warnings == []
    assert tasks[0].due == date(2026, 12, 2)


def test_filter_cycle_wraps():
    assert [next_filter(f) for f in FILTERS] == ["todo", "doing", "done", "all"]
    assert next_filter("bogus") == "all"


def test_filter_tasks():
    tasks, _ = parse_tasks(SAMPLE)
    assert [t.id for t in filter_tasks(tasks, "doing")] == ["101", "105"]
    assert len(filter_tasks(tasks, "all")) == 4


def test_bad_records_warn_instead_of_crashing():
    tasks, warnings = parse_tasks([
        SAMPLE[0],
        "oops",
        {"id": 101, "title": "dupe", "status": "Blocked", "due": "soon"},
        {"title": "no id"},
    ])
    assert len(tasks) == 3
    assert len({t.key for t in tasks}) == 3
    joined = "\n".join(warnings)
    for fragment in ("entry 2", "duplicate id", "unknown status 'blocked'", "'soon'", "missing id"):
        assert fragment in joined


def test_status_is_normalised():
    tasks, _ = parse_tasks([{"id": 1, "title": "x", "status": " Doing ", "due": "2026-12-01"}])
    assert tasks[0].status == "doing"


def test_control_characters_are_scrubbed():
    assert single_line("a\tb\nc\x1b[31m") == "a b c [31m"


def test_shape_errors():
    with pytest.raises(LoadError, match="JSON array"):
        parse_tasks({"id": 1})
    tasks, _ = parse_tasks({"tasks": SAMPLE})
    assert len(tasks) == 4


def test_load_errors(tmp_path):
    with pytest.raises(LoadError, match="not found"):
        load_file(tmp_path / "missing.json")
    with pytest.raises(LoadError, match="line 1"):
        load_file(write(tmp_path, "[{"))


def test_check_file_detects_changes(tmp_path):
    path = write(tmp_path, SAMPLE)
    first = check_file(path, None, force=False)
    assert first.result is not None
    assert check_file(path, first.stamp, force=False).unchanged
    assert check_file(path, first.stamp, force=True).result is not None
    path.unlink()
    gone = check_file(path, first.stamp, force=False)
    assert gone.error and "not found" in gone.error
    assert check_file(path, gone.stamp, force=False).unchanged  # reported once, not every poll


def test_selection_follows_task_or_nearest_neighbour():
    tasks, _ = parse_tasks(SAMPLE)
    doing = filter_tasks(tasks, "doing")  # 101, 105
    assert resolve_cursor(doing, "105", tasks, 0) == 1
    assert resolve_cursor(doing, "102", tasks, 0) == 1  # next surviving after 102 is 105
    todo = filter_tasks(tasks, "todo")  # 102
    assert resolve_cursor(todo, "105", tasks, 0) == 0  # nothing after 105, so look back
    assert resolve_cursor([], "101", tasks, 3) == 0
    assert resolve_cursor(doing, None, tasks, 7) == 1  # clamps the old index


def test_due_phrases_and_overdue():
    tasks, _ = parse_tasks(SAMPLE)
    by_id = {t.id: t for t in tasks}
    assert due_phrase(by_id["105"], TODAY) == "due in 2 days"
    assert due_phrase(by_id["104"], TODAY) == ""
    assert not by_id["104"].is_overdue(TODAY)  # done tasks are never overdue
    late = parse_tasks([{"id": 9, "title": "x", "status": "todo", "due": "2026-11-25"}])[0][0]
    assert late.is_overdue(TODAY)
    assert due_phrase(late, TODAY) == "3 days overdue"
```

File: tests/test_app.py
```python
import json

from app import TaskBoard
from model import load_file

TASKS = [
    {"id": 101, "title": "Rotate staging TLS certificates", "status": "doing", "assignee": "priya", "due": "2026-12-02"},
    {"id": 102, "title": "Write the Q4 incident review", "status": "todo", "assignee": "marco", "due": "2026-12-10"},
    {"id": 103, "title": "Upgrade Postgres to 18.1", "status": "todo", "assignee": "lena", "due": "2026-12-15"},
    {"id": 104, "title": "Remove the legacy billing endpoint", "status": "done", "assignee": "sam", "due": "2026-11-20"},
    {"id": 105, "title": "[bold]Fix [/] markup [link=x]parser", "status": "doing", "assignee": "jo", "due": "2026-11-30"},
]


def make_app(tmp_path, data=TASKS):
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return TaskBoard(path, load_file(path), watch_file=False)


async def test_filter_cycles(tmp_path):
    app = make_app(tmp_path)
    async with app.run_test(size=(80, 24)) as pilot:
        assert app.table.row_count == len(TASKS)
        await pilot.press("f")
        await pilot.pause()
        assert app.status_filter == "todo"
        assert [t.id for t in app.shown_tasks] == ["102", "103"]
        assert app.table.row_count == 2
        await pilot.press("f", "f", "f")
        await pilot.pause()
        assert app.status_filter == "all"
        assert app.table.row_count == len(TASKS)


async def test_selection_survives_filter(tmp_path):
    app = make_app(tmp_path)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("down", "down")
        await pilot.pause()
        assert app.selected_key == "103"
        await pilot.press("f")  # todo: 102, 103
        await pilot.pause()
        assert app.selected_key == "103"
        assert app.table.cursor_row == 1


async def test_too_small_state(tmp_path):
    app = make_app(tmp_path)
    async with app.run_test(size=(30, 8)) as pilot:
        await pilot.pause()
        assert app.query_one("#too-small").display
        assert not app.query_one("#main").display


async def test_narrow_hides_assignee_column(tmp_path):
    app = make_app(tmp_path)
    async with app.run_test(size=(50, 20)) as pilot:
        await pilot.pause()
        assert "assignee" not in [str(key.value) for key in app.table.columns]


async def test_reload_keeps_last_good_data_on_bad_json(tmp_path):
    app = make_app(tmp_path)
    async with app.run_test(size=(80, 24)) as pilot:
        app.tasks_path.write_text("[{", encoding="utf-8")
        await pilot.press("r")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.reload_error is not None
        assert app.table.row_count == len(TASKS)

        app.tasks_path.write_text(json.dumps(TASKS[:2]), encoding="utf-8")
        await pilot.press("r")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.reload_error is None
        assert app.table.row_count == 2
```

File: README.md
````markdown
# Task board

A terminal task board for `tasks.json`, built with Textual 8.

```sh
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python app.py tasks.json
```

| Key | Action |
|---|---|
| `↑` `↓` / `j` `k`, `PgUp` `PgDn`, `Home` `End` | Move through tasks |
| `f` | Cycle filter: all → todo → doing → done |
| `Esc` | Show all tasks |
| `r` | Reload now (changes are also picked up automatically every 2 s) |
| `Tab` | Focus the details panel to scroll long details |
| `Ctrl+P` | Command palette (themes, etc.) |
| `q` / `Ctrl+C` | Quit · `Ctrl+Z` suspends |

- If the file stops being valid JSON, the board keeps the last good data and shows the error in the top bar.
- Problems in individual records (unknown status, bad date, duplicate id) appear as warnings and don't stop the board.
- `python app.py tasks.json --plain` prints tab-separated rows, as does piping the output. `--status doing` sets the filter.
- The board needs at least 40×10. Below 60 columns the Assignee column is hidden; it still shows in the details panel.

Tests: `pip install -r requirements-dev.txt && pytest`
````

**Choices you might not expect:**
- **No header widget.** The top bar shows the filter, the count, the row position and file status instead.
- **Extra fields appear in details.** Any fields beyond the five columns (e.g. `description`) appear in the details panel.
- **Filtering.** Tasks with an unknown status appear only under "all".
- **Possible version issues.** Two calls might not behave as expected on your exact Textual 8 version:
  - `notify(markup=False)`: if your version lacks it, the app will crash with an error when a notification appears.
  - The theme-change signal: if missing, colors just won't update when you switch themes.

  The tests will expose either one.
- **Optional test files.** If you don't want tests, you can delete `tests/`, `pytest.ini` and `requirements-dev.txt`; `app.py` only needs `model.py`.
