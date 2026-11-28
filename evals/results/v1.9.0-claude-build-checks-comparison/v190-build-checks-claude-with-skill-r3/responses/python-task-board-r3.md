I've built the project below, but I haven't run any of it. This session had no shell or Python, so neither the app nor the test suite has been executed. Run `pytest` first; any API mistake should show up there or at startup.

**How it works:**
- **Layout:** the task table is on top and the details panel for the highlighted row is below it. Each panel has one border, and the one with focus gets a heavy border.
- **Status:** todo is blue, doing is yellow and done is green, using the theme's primary, warning and success colours. The status word is always shown too, so nothing depends on colour alone.
- **Overdue:** a task past its due date that isn't done shows its date in red with a trailing `!`. The details panel says "overdue by N days".
- **Filter:** `f` cycles all → todo → doing → done, `F` goes backwards and `Esc` clears it. The highlighted task stays highlighted when it's still visible. Otherwise the cursor moves to the nearest visible task instead of jumping to the top.
- **Small terminals:**
  - At 80×24 you see every column.
  - Below 70 columns the Assignee column is dropped, but the details panel still shows it.
  - Titles are cut short with `…`, measured in screen cells, so wide CJK characters are handled.
  - Below 40×12 you get a "terminal too small" message, and `q` still quits.

**Handling bad data:**
- **Fatal errors:** if the file is missing, unreadable, not valid JSON or not an array, the app prints an error and exits with code 1 before the UI starts.
- **Bad records:** a record with no id, no title, a duplicate id or the wrong type is skipped, not fatal. A warning says which records were skipped, and the table title shows the count.
- **Text cleanup:** control characters, newlines and right-to-left override characters in the text are removed. Text like `[bold]` in a title is shown literally.
- **Auto-reload:** the app checks the file every 2 seconds on a background thread and reloads when it changes. `r` reloads straight away. If a reload fails, it keeps showing the last good data, marks the title `! reload failed` and shows an error.

**Keys:** `f`/`F` filter, `Esc` clear filter, `r` reload, `?` help, `q` or `Ctrl+C` quit, `Ctrl+Z` suspend (Unix only), plus `j`/`k`/`g`/`G` and `Tab` between the table and details. A footer lists the main keys.

**Plain mode:** with `--plain`, or whenever input or output isn't a terminal, the app prints tab-separated rows instead of the UI. That makes `python app.py tasks.json | grep priya` work. `--status doing` starts with a filter applied.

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

File: board.py
```python
"""Task data for the board: loading, validation, and filtering.

Nothing in this module touches the terminal, so it is tested directly.
"""

from __future__ import annotations

import json
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

STATUSES: tuple[str, ...] = ("todo", "doing", "done")
FILTERS: tuple[str, ...] = ("all", *STATUSES)
CORE_FIELDS = frozenset({"id", "title", "status", "assignee", "due"})

# Bidi overrides and isolates can make text display differently from what it says.
_BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


class LoadError(Exception):
    """The file can't be used at all: missing, unreadable, not JSON, or the wrong shape."""


@dataclass(frozen=True, slots=True)
class Task:
    id: int | str
    title: str
    status: str
    assignee: str
    due_text: str
    due: date | None
    extra: tuple[tuple[str, str], ...] = ()

    @property
    def key(self) -> str:
        """Stable identity used for row keys and selection tracking."""
        return str(self.id)

    def days_left(self, today: date) -> int | None:
        return None if self.due is None else (self.due - today).days

    def is_overdue(self, today: date) -> bool:
        days = self.days_left(today)
        return days is not None and days < 0 and self.status != "done"


@dataclass(frozen=True, slots=True)
class Problem:
    position: int  # 1-based position of the record in the file's array
    message: str

    def __str__(self) -> str:
        return f"record {self.position}: {self.message}"


@dataclass(frozen=True, slots=True)
class TaskList:
    tasks: tuple[Task, ...] = ()
    problems: tuple[Problem, ...] = ()

    def counts(self) -> Counter[str]:
        return Counter(task.status for task in self.tasks)


def read_tasks(path: Path) -> TaskList:
    """Read and validate a tasks file. Raises LoadError if the file is unusable."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise LoadError(f"{path}: file not found") from None
    except IsADirectoryError:
        raise LoadError(f"{path}: is a directory, not a file") from None
    except PermissionError:
        raise LoadError(f"{path}: permission denied") from None
    except UnicodeDecodeError as exc:
        raise LoadError(f"{path}: not UTF-8 text (bad byte at offset {exc.start})") from None
    except OSError as exc:
        raise LoadError(f"{path}: {exc.strerror or exc}") from None
    return parse_tasks(text, source=str(path))


def parse_tasks(text: str, source: str = "tasks.json") -> TaskList:
    """Parse JSON text. Bad records are skipped and reported; a bad file raises LoadError."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LoadError(
            f"{source}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from None
    except RecursionError:
        raise LoadError(f"{source}: JSON is nested too deeply") from None

    if isinstance(data, dict) and isinstance(data.get("tasks"), list):
        data = data["tasks"]
    if not isinstance(data, list):
        raise LoadError(f"{source}: expected a JSON array of tasks, found {_json_type(data)}")

    tasks: list[Task] = []
    problems: list[Problem] = []
    seen: set[str] = set()
    for position, item in enumerate(data, start=1):
        try:
            task = parse_task(item)
        except ValueError as exc:
            problems.append(Problem(position, str(exc)))
            continue
        if task.key in seen:
            problems.append(Problem(position, f"duplicate id {task.key}; kept the first one"))
            continue
        seen.add(task.key)
        tasks.append(task)
    return TaskList(tuple(tasks), tuple(problems))


def parse_task(item: Any) -> Task:
    """Validate one record. Raises ValueError with a readable reason."""
    if not isinstance(item, dict):
        raise ValueError(f"expected an object, found {_json_type(item)}")

    raw_id = item.get("id")
    if isinstance(raw_id, bool) or not isinstance(raw_id, (int, str)):
        raise ValueError('missing or invalid "id" (use a number or a string)')
    task_id: int | str = raw_id if isinstance(raw_id, int) else clean(raw_id)
    if task_id == "":
        raise ValueError('"id" is empty')

    title = item.get("title")
    if not isinstance(title, str) or not clean(title):
        raise ValueError(f'task {task_id}: missing "title"')

    due_text = _field(item.get("due"))
    return Task(
        id=task_id,
        title=clean(title),
        status=_field(item.get("status")).lower(),
        assignee=_field(item.get("assignee")),
        due_text=due_text,
        due=parse_due(due_text),
        extra=tuple(
            (clean(str(name)), _field(value))
            for name, value in item.items()
            if name not in CORE_FIELDS
        ),
    )


def clean(value: str) -> str:
    """Make text safe for one terminal row: no control, line-break, or bidi characters."""
    chars: list[str] = []
    for ch in value:
        if ch in _BIDI_CONTROLS:
            continue
        chars.append(" " if unicodedata.category(ch) in ("Cc", "Zl", "Zp") else ch)
    return " ".join("".join(chars).split())


def parse_due(text: str) -> date | None:
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def next_filter(current: str, step: int = 1) -> str:
    index = FILTERS.index(current) if current in FILTERS else 0
    return FILTERS[(index + step) % len(FILTERS)]


def visible(tasks: Sequence[Task], status_filter: str) -> tuple[Task, ...]:
    if status_filter == "all":
        return tuple(tasks)
    return tuple(task for task in tasks if task.status == status_filter)


def resolve_selection(
    order: Sequence[str], shown: Sequence[Task], wanted: str | None
) -> str | None:
    """Choose the row to select after the rows change.

    Keep `wanted` if it is still shown. Otherwise take the nearest shown row after
    it in `order` (the sequence the user was looking at), then the nearest before
    it, and only then the first row.
    """
    if not shown:
        return None
    shown_keys = {task.key for task in shown}
    if wanted in shown_keys:
        return wanted
    order = list(order)
    if wanted is not None and wanted in order:
        position = order.index(wanted)
        for key in order[position + 1 :]:
            if key in shown_keys:
                return key
        for key in reversed(order[:position]):
            if key in shown_keys:
                return key
    return shown[0].key


def _field(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return clean(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return clean(json.dumps(value, ensure_ascii=False))


def _json_type(value: Any) -> str:
    names = {dict: "an object", list: "an array", str: "a string", bool: "true/false"}
    if value is None:
        return "null"
    return names.get(type(value), "a number")
```

File: app.py
```python
"""Task board: a terminal UI for a team's tasks.json.

    python app.py tasks.json                  # interactive board
    python app.py tasks.json --status doing   # start filtered
    python app.py tasks.json --plain          # tab-separated rows (automatic when piped)
"""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
from collections.abc import Iterable, Sequence
from datetime import date
from pathlib import Path
from typing import NamedTuple

from rich.cells import cell_len
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.color import Color
from textual.containers import Vertical, VerticalScroll
from textual.events import Resize
from textual.screen import ModalScreen, Screen
from textual.widgets import DataTable, Footer, Static
from textual.widgets.data_table import CellDoesNotExist
from textual.worker import Worker, WorkerState, get_current_worker

import board

MIN_WIDTH = 40
MIN_HEIGHT = 12
ASSIGNEE_MIN_WIDTH = 70  # narrower than this, the assignee lives in the details panel only
POLL_SECONDS = 2.0
SEP = " \u22c5 "  # "⋅" is narrow everywhere; "·" is ambiguous-width

# Semantic status tokens -> (Textual theme variable, ANSI fallback).
STATUS_TOKENS: dict[str, tuple[str, str]] = {
    "todo": ("primary", "blue"),
    "doing": ("warning", "yellow"),
    "done": ("success", "green"),
}

FileSignature = tuple[int, int] | None


def file_signature(path: Path) -> FileSignature:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def escape_markup(text: str) -> str:
    """Escape text for Textual markup contexts (border titles, notifications)."""
    return text.replace("[", r"\[")


def plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


class Columns(NamedTuple):
    id: int
    title: int
    status: int
    assignee: int | None  # None: column hidden at this width
    due: int


def compute_columns(tasks: Sequence[board.Task], width: int) -> Columns:
    """Column widths for a terminal `width`; the title column takes what is left."""

    def widest(values: Iterable[str], header: str, cap: int) -> int:
        return min(cap, max([cell_len(header), *(cell_len(v) for v in values)]))

    id_width = widest((t.key for t in tasks), "ID", 12)
    status_width = widest((t.status or "-" for t in tasks), "Status", 12)
    due_width = widest((t.due_text for t in tasks), "Due", 16) + 2  # room for " !"
    assignee_width = (
        widest((t.assignee for t in tasks), "Assignee", 16)
        if width >= ASSIGNEE_MIN_WIDTH
        else None
    )
    column_count = 4 if assignee_width is None else 5
    # Chrome: 2 border cells, 1 scrollbar, 1 spare; each column pads 1 cell per side.
    spare = (
        width - 4 - 2 * column_count
        - id_width - status_width - due_width - (assignee_width or 0)
    )
    return Columns(id_width, max(6, spare), status_width, assignee_width, due_width)


def fit(value: str, width: int, style: Style | str = "", justify: str = "left") -> Text:
    """A single-line cell, truncated by terminal cell width with an ellipsis."""
    text = Text(value, style=style, justify=justify, no_wrap=True, overflow="ellipsis")
    text.truncate(width, overflow="ellipsis")
    return text


class TaskTable(DataTable):
    BINDINGS = [
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("g", "scroll_top", "First", show=False),
        Binding("G", "scroll_bottom", "Last", show=False),
    ]


HELP_KEYS = (
    ("up/down  j/k", "move between tasks"),
    ("PgUp/PgDn  g/G", "page up/down, first, last"),
    ("f / F", "next / previous status filter: all, todo, doing, done"),
    ("esc", "clear the filter"),
    ("tab", "switch between the table and the details panel"),
    ("r", "reload now (the file is also re-read when it changes)"),
    ("ctrl+p", "command palette, including theme changes"),
    ("ctrl+z", "suspend to the shell; resume with fg"),
    ("q  ctrl+c", "quit"),
)


class HelpScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("question_mark", "close", "Close", show=False),
        Binding("q", "close", "Close", show=False),
    ]

    DEFAULT_CSS = """
    HelpScreen {
        align: center middle;
    }
    HelpScreen > #help {
        width: auto;
        max-width: 90%;
        height: auto;
        max-height: 90%;
        padding: 0 1;
        border: heavy $primary;
        background: $surface;
    }
    """

    def compose(self) -> ComposeResult:
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold", no_wrap=True)
        grid.add_column()
        for key, action in HELP_KEYS:
            grid.add_row(key, action)
        help_box = Static(grid, id="help")
        help_box.border_title = "Keys"
        help_box.border_subtitle = "esc close"
        yield help_box

    def action_close(self) -> None:
        self.dismiss()


class BoardScreen(Screen[None]):
    BINDINGS = [
        Binding("f", "cycle_filter(1)", "Filter"),
        Binding("F", "cycle_filter(-1)", "Filter back", show=False),
        Binding("escape", "clear_filter", "Show all"),
        Binding("r", "reload", "Reload"),
        Binding("question_mark", "help", "Help"),
    ]

    def __init__(
        self,
        path: Path,
        task_list: board.TaskList,
        signature: FileSignature,
        status_filter: str = "all",
    ) -> None:
        super().__init__()
        self.tasks_path = path
        self.task_list = task_list
        self.status_filter = status_filter
        self.reload_error: str | None = None
        self._tasks_by_key = {task.key: task for task in task_list.tasks}
        self._file_sig = signature
        self._shown_tasks: tuple[board.Task, ...] = ()
        self._selected_key: str | None = None
        self._table_columns: Columns | None = None
        self._status_styles: dict[str, Style] = {}
        self._board_today = date.today()
        self._term_width = 0
        self._notified_error: str | None = None
        self._notified_problems: tuple[board.Problem, ...] = ()
        self._board_ready = False

    @property
    def selected_key(self) -> str | None:
        return self._selected_key

    # ---- lifecycle -------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Vertical(id="main"):
            yield TaskTable(id="tasks", cursor_type="row")
            with VerticalScroll(id="detail"):
                yield Static("", id="detail-body")
        yield Static("", id="too-small")
        yield Footer()

    def on_mount(self) -> None:
        self._resolve_styles()
        try:
            self.app.theme_changed_signal.subscribe(self, self._on_theme_changed)
        except AttributeError:
            pass  # older Textual: colors stay as resolved at startup
        self._board_ready = True
        width, height = self.app.size
        self._apply_size(width, height)
        self.query_one(TaskTable).focus()
        self._report_problems()
        self.set_interval(POLL_SECONDS, self._poll)

    def on_resize(self, event: Resize) -> None:
        if self._board_ready:
            self._apply_size(event.size.width, event.size.height)

    def _apply_size(self, width: int, height: int) -> None:
        self._term_width = width
        too_small = width < MIN_WIDTH or height < MIN_HEIGHT
        main = self.query_one("#main")
        notice = self.query_one("#too-small", Static)
        main.display = not too_small
        notice.display = too_small
        if too_small:
            notice.update(
                Text.assemble(
                    ("Terminal too small\n", "bold"),
                    f"The board needs at least {MIN_WIDTH}x{MIN_HEIGHT}; "
                    f"this one is {width}x{height}.\n",
                    "Resize the window, or press q to quit.",
                )
            )
            return
        table = self.query_one(TaskTable)
        if self.focused is None:
            table.focus()
        if compute_columns(self.task_list.tasks, width) != self._table_columns:
            self._refresh_view(self._selected_key)

    # ---- styles ----------------------------------------------------------

    def _resolve_styles(self) -> None:
        try:
            variables = self.app.get_css_variables()
        except Exception:  # theme machinery unavailable: fall back to ANSI colors
            variables = {}

        def token(name: str, fallback: str) -> Style:
            value = variables.get(name)
            if value:
                try:
                    return Style(color=Color.parse(value).rich_color)
                except Exception:
                    pass
            return Style(color=fallback)

        styles = {status: token(var, fb) for status, (var, fb) in STATUS_TOKENS.items()}
        styles["warning"] = token("warning", "yellow")
        styles["error"] = token("error", "red")
        styles["muted"] = Style(dim=True)
        self._status_styles = styles

    def _on_theme_changed(self, _theme: object) -> None:
        self._resolve_styles()
        self._refresh_view(self._selected_key)

    def _status_style(self, status: str) -> Style:
        return self._status_styles.get(status, self._status_styles["muted"])

    # ---- rendering -------------------------------------------------------

    def _refresh_view(self, keep: str | None, order: Sequence[str] | None = None) -> None:
        tasks = self.task_list.tasks
        shown = board.visible(tasks, self.status_filter)
        if order is None:
            order = [task.key for task in tasks]
        target = board.resolve_selection(order, shown, keep)
        columns = compute_columns(tasks, self._term_width)
        table = self.query_one(TaskTable)

        with self.app.batch_update():
            if columns != self._table_columns:
                table.clear(columns=True)
                self._add_columns(table, columns)
                self._table_columns = columns
            else:
                table.clear()
            for task in shown:
                table.add_row(*self._row_cells(task, columns), key=task.key)
            if target is not None:
                table.move_cursor(row=table.get_row_index(target), animate=False)

        self._shown_tasks = shown
        self._selected_key = target
        self._update_titles()
        self._update_detail()

    def _add_columns(self, table: DataTable, columns: Columns) -> None:
        table.add_column(Text("ID", justify="right"), width=columns.id, key="id")
        table.add_column("Title", width=columns.title, key="title")
        table.add_column("Status", width=columns.status, key="status")
        if columns.assignee is not None:
            table.add_column("Assignee", width=columns.assignee, key="assignee")
        table.add_column("Due", width=columns.due, key="due")

    def _row_cells(self, task: board.Task, columns: Columns) -> list[Text]:
        # Cells are always Text: a plain str would be parsed as markup by DataTable.
        cells = [
            fit(task.key, columns.id, justify="right"),
            fit(task.title, columns.title),
            fit(task.status or "-", columns.status, style=self._status_style(task.status)),
        ]
        if columns.assignee is not None:
            cells.append(fit(task.assignee, columns.assignee))
        if task.is_overdue(self._board_today):
            cells.append(fit(f"{task.due_text} !", columns.due, style=self._status_styles["error"]))
        else:
            cells.append(fit(task.due_text, columns.due))
        return cells

    def _update_titles(self) -> None:
        table = self.query_one(TaskTable)
        parts = [escape_markup(self.tasks_path.name)]
        if self.reload_error:
            parts.append("! reload failed, showing last good data")
        if self.task_list.problems:
            parts.append(f"! {len(self.task_list.problems)} skipped")
        counts = self.task_list.counts()
        parts.append(SEP.join(f"{counts.get(s, 0)} {s}" for s in board.STATUSES))
        table.border_title = "  ".join(parts)
        self._update_position()

    def _update_position(self) -> None:
        table = self.query_one(TaskTable)
        shown, total = len(self._shown_tasks), len(self.task_list.tasks)
        position = f"{table.cursor_row + 1}/{shown}" if shown else "0/0"
        if self.status_filter != "all":
            position += f" ({total} total)"
        table.border_subtitle = f"filter: {self.status_filter}{SEP}{position}"

    def _update_detail(self) -> None:
        body = self.query_one("#detail-body", Static)
        panel = self.query_one("#detail", VerticalScroll)
        task = self._tasks_by_key.get(self._selected_key) if self._selected_key else None
        if task is None:
            panel.border_title = "Details"
            body.update(self._empty_message())
        else:
            panel.border_title = f"Task {escape_markup(task.key)}"
            body.update(self._detail_grid(task))
        panel.scroll_home(animate=False)

    def _empty_message(self) -> Text:
        muted = self._status_styles["muted"]
        name = self.tasks_path.name
        if not self.task_list.tasks:
            text = Text.assemble(
                f"No tasks in {name}.\n",
                ("Add tasks to the file; the board picks up changes automatically.", muted),
            )
            problems = self.task_list.problems
            if problems:
                text.append(
                    f"\n! {plural(len(problems), 'record')} skipped. First: {problems[0]}",
                    style=self._status_styles["warning"],
                )
            return text
        return Text.assemble(
            f'No tasks with status "{self.status_filter}".\n',
            (f"f next filter{SEP}esc show all", muted),
        )

    def _detail_grid(self, task: board.Task) -> Table:
        muted = self._status_styles["muted"]
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style=muted, no_wrap=True, max_width=18, overflow="ellipsis")
        grid.add_column(overflow="fold")
        grid.add_row(Text("ID"), Text(task.key))
        grid.add_row(Text("Title"), Text(task.title, style="bold"))
        grid.add_row(
            Text("Status"),
            Text(task.status or "(none)", style=self._status_style(task.status)),
        )
        grid.add_row(
            Text("Assignee"),
            Text(task.assignee) if task.assignee else Text("unassigned", style=muted),
        )
        grid.add_row(Text("Due"), self._due_detail(task))
        for name, value in task.extra:
            grid.add_row(Text(name), Text(value))
        return grid

    def _due_detail(self, task: board.Task) -> Text:
        muted = self._status_styles["muted"]
        if not task.due_text:
            return Text("no due date", style=muted)
        days = task.days_left(self._board_today)
        if days is None:
            return Text.assemble(task.due_text, (" (not a YYYY-MM-DD date)", muted))
        if task.status == "done":
            return Text.assemble(task.due_text, (f"{SEP}done", muted))
        if days < 0:
            return Text(
                f"{task.due_text}{SEP}overdue by {plural(-days, 'day')}",
                style=self._status_styles["error"],
            )
        if days == 0:
            return Text(f"{task.due_text}{SEP}due today", style="bold")
        return Text.assemble(task.due_text, (f"{SEP}in {plural(days, 'day')}", muted))

    # ---- selection -------------------------------------------------------

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        # Read the cursor rather than the event: events queued during a rebuild are stale.
        key = self._cursor_key()
        if key != self._selected_key:
            self._selected_key = key
            self._update_detail()
        self._update_position()

    def _cursor_key(self) -> str | None:
        table = self.query_one(TaskTable)
        if table.row_count == 0:
            return None
        try:
            return table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        except CellDoesNotExist:
            return None

    # ---- actions ---------------------------------------------------------

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "clear_filter":
            return self.status_filter != "all"
        return True

    def action_cycle_filter(self, step: int) -> None:
        self._set_filter(board.next_filter(self.status_filter, step))

    def action_clear_filter(self) -> None:
        self._set_filter("all")

    def _set_filter(self, value: str) -> None:
        if value == self.status_filter:
            return
        self.status_filter = value
        self._refresh_view(self._selected_key)
        self.refresh_bindings()

    def action_reload(self) -> None:
        self._load_file(manual=True)

    def action_help(self) -> None:
        self.app.push_screen(HelpScreen())

    # ---- file loading (off the UI thread) --------------------------------

    def _poll(self) -> None:
        today = date.today()
        if today != self._board_today:  # overdue markers change at midnight
            self._board_today = today
            self._refresh_view(self._selected_key)
        if not any(w.group == "load" and not w.is_finished for w in self.app.workers):
            self._load_file(manual=False)

    @work(thread=True, exclusive=True, group="load", exit_on_error=False)
    def _load_file(self, manual: bool) -> None:
        worker = get_current_worker()
        signature = file_signature(self.tasks_path)
        if not manual and signature == self._file_sig:
            return
        result: board.TaskList | None = None
        error: str | None = None
        try:
            result = board.read_tasks(self.tasks_path)
        except board.LoadError as exc:
            error = str(exc)
        if not worker.is_cancelled:
            self.app.call_from_thread(self._apply_load, signature, result, error, manual)

    def _apply_load(
        self,
        signature: FileSignature,
        result: board.TaskList | None,
        error: str | None,
        manual: bool,
    ) -> None:
        self._file_sig = signature
        name = escape_markup(self.tasks_path.name)
        if error is not None or result is None:
            error = error or "unknown error"
            is_new = error != self._notified_error
            self.reload_error = error
            if manual or is_new:
                self.app.notify(
                    escape_markup(error),
                    title="Reload failed; showing last good data",
                    severity="error",
                    timeout=10,
                )
                self._notified_error = error
            self._update_titles()
            return

        recovered = self.reload_error is not None
        self.reload_error = None
        self._notified_error = None
        previous_order = [task.key for task in self._shown_tasks]
        self.task_list = result
        self._tasks_by_key = {task.key: task for task in result.tasks}
        self._refresh_view(self._selected_key, order=previous_order)
        self._report_problems()
        if manual:
            self.app.notify(f"✓ Reloaded {plural(len(result.tasks), 'task')} from {name}", timeout=3)
        elif recovered:
            self.app.notify(f"✓ {name} reads cleanly again", timeout=3)

    def _report_problems(self) -> None:
        problems = self.task_list.problems
        if problems and problems != self._notified_problems:
            lines = [str(p) for p in problems[:3]]
            if len(problems) > 3:
                lines.append(f"...and {len(problems) - 3} more")
            self.app.notify(
                escape_markup("\n".join(lines)),
                title=f"Skipped {plural(len(problems), 'invalid record')}",
                severity="warning",
                timeout=10,
            )
        self._notified_problems = problems

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker.group == "load" and event.state == WorkerState.ERROR:
            self.app.notify(
                escape_markup(f"Could not reload {self.tasks_path.name}: {event.worker.error}"),
                severity="error",
                timeout=10,
            )


class TaskBoardApp(App[None]):
    TITLE = "Task board"

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("ctrl+c", "quit", "Quit", show=False, priority=True),
        Binding("ctrl+z", "suspend_process", "Suspend", show=False),
    ]

    CSS = """
    #main {
        height: 1fr;
    }
    TaskTable {
        height: 1fr;
        min-height: 5;
        border: round $panel;
        scrollbar-size-vertical: 1;
    }
    TaskTable:focus {
        border: heavy $primary;
    }
    #detail {
        height: auto;
        max-height: 45%;
        border: round $panel;
        padding: 0 1;
    }
    #detail:focus {
        border: heavy $primary;
    }
    #detail-body {
        height: auto;
    }
    #too-small {
        display: none;
        height: 1fr;
        content-align: center middle;
        text-align: center;
    }
    """

    def __init__(
        self,
        path: Path,
        task_list: board.TaskList,
        signature: FileSignature,
        status_filter: str = "all",
    ) -> None:
        super().__init__()
        self._board_args = (path, task_list, signature, status_filter)

    async def on_mount(self) -> None:
        # SIGTERM: let the event loop call exit so Textual restores the terminal.
        try:
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, self._on_sigterm)
        except (NotImplementedError, RuntimeError):
            pass  # Windows has no loop signal handlers
        await self.push_screen(BoardScreen(*self._board_args))

    def _on_sigterm(self) -> None:
        self.exit(return_code=143)


def print_plain(task_list: board.TaskList, status_filter: str) -> None:
    print("id\ttitle\tstatus\tassignee\tdue")
    for task in board.visible(task_list.tasks, status_filter):
        print("\t".join((task.key, task.title, task.status, task.assignee, task.due_text)))


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="app.py", description="A task board for a tasks.json file.")
    parser.add_argument(
        "file", nargs="?", type=Path, default=Path("tasks.json"),
        help="tasks file (default: tasks.json)",
    )
    parser.add_argument(
        "--status", choices=board.FILTERS, default="all",
        help="start with this status filter",
    )
    parser.add_argument(
        "--plain", action="store_true",
        help="print tab-separated rows instead of the board; "
             "automatic when stdin or stdout is not a terminal",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    path: Path = args.file
    signature = file_signature(path)
    try:
        task_list = board.read_tasks(path)
    except board.LoadError as exc:
        print(f"app.py: error: {exc}", file=sys.stderr)
        return 1

    if args.plain or not (sys.stdin.isatty() and sys.stdout.isatty()):
        for problem in task_list.problems:
            print(f"warning: skipped {problem}", file=sys.stderr)
        try:
            print_plain(task_list, args.status)
            sys.stdout.flush()
        except BrokenPipeError:  # e.g. `| head`
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
            return 1
        return 0

    app = TaskBoardApp(path, task_list, signature, args.status)
    app.run()
    return app.return_code or 0


if __name__ == "__main__":
    sys.exit(main())
```

File: tests/conftest.py
```python
import json

import pytest

SAMPLE = [
    {"id": 101, "title": "Rotate staging TLS certificates", "status": "doing", "assignee": "priya", "due": "2026-12-02"},
    {"id": 102, "title": "Write the Q4 incident review", "status": "todo", "assignee": "marco", "due": "2026-12-10"},
    {"id": 103, "title": "Upgrade Postgres to 18.1", "status": "todo", "assignee": "lena", "due": "2026-12-15"},
    {"id": 104, "title": "Remove the legacy billing endpoint", "status": "done", "assignee": "sam", "due": "2026-11-20"},
    {"id": 105, "title": "Add retries to the export worker", "status": "doing", "assignee": "priya", "due": "2026-11-30"},
    {"id": 106, "title": "Audit IAM roles for the data team", "status": "todo", "assignee": "jo", "due": "2026-12-05"},
    {"id": 107, "title": "Fix flaky checkout integration test", "status": "done", "assignee": "marco", "due": "2026-11-22"},
    {"id": 108, "title": "Document the on-call runbook", "status": "doing", "assignee": "lena", "due": "2026-12-01"},
    {"id": 109, "title": "Benchmark the new search cluster", "status": "todo", "assignee": "sam", "due": "2026-12-12"},
    {"id": 110, "title": "Archive 2024 audit logs", "status": "done", "assignee": "jo", "due": "2026-11-15"},
]


@pytest.fixture
def sample():
    return [dict(task) for task in SAMPLE]


@pytest.fixture
def tasks_file(tmp_path, sample):
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps(sample), encoding="utf-8")
    return path
```

File: tests/test_board.py
```python
import json
from datetime import date

import pytest

import board


def test_parses_sample(sample):
    task_list = board.parse_tasks(json.dumps(sample))
    assert [t.id for t in task_list.tasks] == list(range(101, 111))
    assert task_list.problems == ()
    assert task_list.counts() == {"todo": 4, "doing": 3, "done": 3}


def test_invalid_json_names_the_position():
    with pytest.raises(board.LoadError, match=r"line 1, column"):
        board.parse_tasks("[{")


def test_wrong_shape_is_fatal():
    with pytest.raises(board.LoadError, match="expected a JSON array"):
        board.parse_tasks('{"id": 1}')


def test_missing_file(tmp_path):
    with pytest.raises(board.LoadError, match="file not found"):
        board.read_tasks(tmp_path / "nope.json")


def test_bad_records_are_skipped_not_fatal():
    records = [
        {"id": 1, "title": "ok"},
        {"title": "no id"},
        "just text",
        {"id": True, "title": "bool id"},
        {"id": 1, "title": "duplicate"},
        {"id": 2},
    ]
    task_list = board.parse_tasks(json.dumps(records))
    assert [t.id for t in task_list.tasks] == [1]
    assert [p.position for p in task_list.problems] == [2, 3, 4, 5, 6]


def test_text_is_single_line_and_safe():
    task = board.parse_task(
        {"id": 1, "title": "line one\nline\ttwo\x1b[31m \u202eevil", "status": " Doing "}
    )
    assert task.title == "line one line two [31m evil"
    assert task.status == "doing"


def test_due_dates_and_overdue():
    today = date(2026, 11, 28)
    late = board.parse_task({"id": 1, "title": "x", "status": "todo", "due": "2026-11-20"})
    assert late.is_overdue(today)
    finished = board.parse_task({"id": 2, "title": "x", "status": "done", "due": "2026-11-20"})
    assert not finished.is_overdue(today)
    odd = board.parse_task({"id": 3, "title": "x", "due": "next week"})
    assert odd.due is None and odd.due_text == "next week"


def test_filter_cycle():
    assert board.next_filter("all") == "todo"
    assert board.next_filter("done") == "all"
    assert board.next_filter("all", -1) == "done"


def test_resolve_selection_prefers_nearest_neighbour(sample):
    task_list = board.parse_tasks(json.dumps(sample))
    order = [t.key for t in task_list.tasks]
    doing = board.visible(task_list.tasks, "doing")
    assert board.resolve_selection(order, doing, "101") == "101"
    assert board.resolve_selection(order, doing, "102") == "105"
    assert board.resolve_selection(order, doing, "110") == "108"
    assert board.resolve_selection(order, doing, None) == "101"
    assert board.resolve_selection(order, (), "101") is None
```

File: tests/test_app.py
```python
import json

import board
from app import BoardScreen, HelpScreen, TaskBoardApp, TaskTable, file_signature


def make_app(path, status_filter="all"):
    return TaskBoardApp(path, board.read_tasks(path), file_signature(path), status_filter)


async def board_screen(app, pilot) -> BoardScreen:
    await pilot.pause()
    assert isinstance(app.screen, BoardScreen)
    return app.screen


async def test_filter_cycles_and_keeps_selection(tasks_file):
    app = make_app(tasks_file)
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await board_screen(app, pilot)
        table = screen.query_one(TaskTable)
        assert table.row_count == 10

        await pilot.press("down")
        await pilot.pause()
        assert screen.selected_key == "102"

        await pilot.press("f")
        await pilot.pause()
        assert screen.status_filter == "todo"
        assert table.row_count == 4
        assert screen.selected_key == "102"

        await pilot.press("f")
        await pilot.pause()
        assert screen.status_filter == "doing"
        assert screen.selected_key == "105"  # nearest doing task after 102

        await pilot.press("escape")
        await pilot.pause()
        assert screen.status_filter == "all"
        assert table.row_count == 10
        assert screen.selected_key == "105"


async def test_narrow_terminal_drops_assignee_column(tasks_file):
    app = make_app(tasks_file)
    async with app.run_test(size=(60, 20)) as pilot:
        screen = await board_screen(app, pilot)
        keys = [key.value for key in screen.query_one(TaskTable).columns]
        assert "assignee" not in keys
        assert keys[-1] == "due"


async def test_too_small_terminal_says_so(tasks_file):
    app = make_app(tasks_file)
    async with app.run_test(size=(30, 10)) as pilot:
        screen = await board_screen(app, pilot)
        assert screen.query_one("#too-small").display
        assert not screen.query_one("#main").display


async def test_reload_keeps_last_good_data_on_bad_json(tasks_file, sample):
    app = make_app(tasks_file)
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await board_screen(app, pilot)
        table = screen.query_one(TaskTable)

        tasks_file.write_text("[{", encoding="utf-8")
        await pilot.press("r")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert screen.reload_error and "invalid JSON" in screen.reload_error
        assert table.row_count == 10

        tasks_file.write_text(json.dumps(sample[:3]), encoding="utf-8")
        await pilot.press("r")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert screen.reload_error is None
        assert table.row_count == 3


async def test_markup_in_data_is_shown_literally(tmp_path):
    path = tmp_path / "tasks.json"
    path.write_text(
        json.dumps([{"id": "[x]", "title": "[bold]not markup[/", "status": "todo"}]),
        encoding="utf-8",
    )
    app = make_app(path)
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await board_screen(app, pilot)
        assert screen.query_one(TaskTable).row_count == 1
        assert screen.selected_key == "[x]"


async def test_help_opens_and_closes(tasks_file):
    app = make_app(tasks_file)
    async with app.run_test(size=(80, 24)) as pilot:
        await board_screen(app, pilot)
        await pilot.press("question_mark")
        await pilot.pause()
        assert isinstance(app.screen, HelpScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, BoardScreen)
```

File: README.md
````markdown
# Task board

```
pip install -r requirements.txt
python app.py tasks.json
```

| Key | Action |
|---|---|
| up/down, j/k, PgUp/PgDn, g/G | move |
| f / F | next / previous status filter (all, todo, doing, done) |
| esc | clear the filter |
| tab | switch between the table and the details panel |
| r | reload now (the file is also re-read within 2 s of any change) |
| ? | all keys |
| q, ctrl+c | quit |

Other modes:

- `python app.py tasks.json --status doing` starts with a filter applied.
- `python app.py tasks.json --plain` prints tab-separated rows. The same happens automatically when the output is piped.
- Set `NO_COLOR=1` to turn colour off. The status words and the `!` overdue marker keep their meaning without it.

Records with a missing id or title, a duplicate id, or the wrong type are skipped and reported. The rest of the board still loads.

Tests:

```
pip install -r requirements-dev.txt
pytest
```
````
