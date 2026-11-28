I couldn't run anything in this session: there's no shell here and Textual isn't installed. So none of this has been executed. The first thing to run is `python -m pytest`. Every Textual call is one I'm confident exists in 8.x, but treat it as untested until the tests pass.

**Layout:** a single-row bar at the top, the table, then a fixed-height details panel. Keeping the panel's height fixed means the table doesn't jump as you move between tasks.

```
80 columns                                          60 columns (assignee moves to details)
 tasks.json              filter todo  4 of 10        tasks.json      filter todo  4 of 10
  ID Title                  Status Assignee Due        ID Title             Status Due
 102 Write the Q4 incident… todo   marco    2026-…    102 Write the Q4 in…  todo   2026-12-10
 ── Details ─────────────────────────────────────     ── Details ──────────────────────────
 #102 Write the Q4 incident review                    #102 Write the Q4 incident review
 Status    todo                                       Status    todo
 Assignee  marco                                      Assignee  marco
 Due       2026-12-10  in 12 days                     Due       2026-12-10  in 12 days
 f Filter  r Reload  q Quit  ^p palette               f Filter  r Reload  q Quit
```

**Keys**
- **`f` / `F`:** cycle the filter forward or back: all → todo → doing → done.
- **`esc`:** show all tasks again.
- **`r`:** reload from disk.
- **`w`:** list data warnings (only appears when there are some).
- **`j` / `k` / `g` / `G`:** move down, up, to the top and to the bottom (the arrow keys also work).
- **`q` or Ctrl+C:** quit. Ctrl+Z suspends.

**Why it should hold up in daily use**
- **Errors:** a missing or broken `tasks.json` at startup prints an error and exits with code 1, without opening the screen.
- **Auto-reload:** the file is checked every 2 seconds without freezing the screen, and it reloads when someone edits it. A broken edit leaves the last good data on screen, with a "reload failed" marker and one error message (not one every 2 seconds).
- **Bad records:** missing fields, unknown statuses, duplicate ids and invalid dates are shown and counted as warnings instead of crashing the app.
- **Selection:** the highlighted task stays put through filtering and reloads. If it gets filtered out, the cursor moves to the next task in file order.
- **Status meaning:** the status word always carries the meaning, so it still reads under `NO_COLOR`. Colors come from the active theme: todo is blue, doing is yellow and done is green.
- **Overdue:** overdue tasks get red plus a `!` and "overdue by N days". This updates at midnight if the app is left open.
- **Narrow terminals:** long titles are cut off with `…` in the table, and the details panel shows them in full. Below 64 columns the assignee column moves to the details panel. Below 40×12 the app says the terminal is too small.
- **Scripting:** `--plain`, which is also used automatically when output is piped, prints tab-separated rows. `--status` works in both modes.

**Additions you didn't ask for:** the overdue marker, auto-reload, the warnings key, `--plain`/`--status`, and the tests. They're easy to remove if you don't want them.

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

File: app.py
```python
#!/usr/bin/env python3
"""Task board: a terminal view of a tasks.json file.

Usage:
    python app.py tasks.json                  interactive board
    python app.py tasks.json --status doing   start with a filter
    python app.py tasks.json --plain          tab-separated output (automatic when stdout is piped)

Keys: f/F cycle filter, esc show all, r reload, w warnings, j/k/g/G move, q or ctrl+c quit.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
import stat
import sys
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterable, TextIO

from rich.cells import cell_len
from rich.markup import escape
from rich.style import Style
from rich.text import Text
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.color import Color
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.timer import Timer
from textual.widgets import DataTable, Footer, Static
from textual.worker import Worker, WorkerState, get_current_worker

STATUSES = ("todo", "doing", "done")
FILTERS = ("all", *STATUSES)
KNOWN_FIELDS = ("id", "title", "status", "assignee", "due")

# Status -> (theme variable, fallback ANSI color). Meaning is carried by the word itself;
# color only reinforces it, so the board still reads correctly under NO_COLOR.
STATUS_TOKENS = {
    "todo": ("primary", "blue"),
    "doing": ("warning", "yellow"),
    "done": ("success", "green"),
}

MIN_WIDTH, MIN_HEIGHT = 40, 12
NARROW_WIDTH = 64          # below this the assignee column moves to the details panel
DETAILS_HEIGHT = 7         # fixed so the table never jumps while moving the cursor
DETAILS_HEIGHT_SHORT = 5   # used when the terminal is shorter than 20 rows
SCROLLBAR_WIDTH = 1
POLL_SECONDS = 2.0
RESIZE_DEBOUNCE = 0.05


# --------------------------------------------------------------------------- data


class LoadError(Exception):
    """tasks.json could not be read or is not a list of tasks."""


@dataclass(frozen=True)
class Task:
    key: str  # unique row key (id, de-duplicated)
    id: str
    title: str
    status: str
    assignee: str
    due_raw: str
    due: date | None
    extra: tuple[tuple[str, str], ...] = ()

    def is_overdue(self, today: date) -> bool:
        return self.due is not None and self.status != "done" and self.due < today


@dataclass(frozen=True)
class Board:
    tasks: tuple[Task, ...]
    warnings: tuple[str, ...] = ()


_BIDI_CONTROLS = frozenset(range(0x202A, 0x202F)) | frozenset(range(0x2066, 0x206A))


def one_line(value: str) -> str:
    """Make a string safe for a single table cell: no control chars, no bidi overrides."""
    chars = []
    for ch in value:
        if ord(ch) in _BIDI_CONTROLS:
            continue
        chars.append(" " if unicodedata.category(ch) in ("Cc", "Zl", "Zp") else ch)
    return " ".join("".join(chars).split())


def clean_multiline(value: str) -> str:
    return "\n".join(one_line(line) for line in value.splitlines()).strip("\n")


def as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def parse_date(value: str) -> date | None:
    if len(value) != 10:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def parse_board(data: Any) -> Board:
    """Turn decoded JSON into a Board. Bad entries become warnings, not crashes."""
    if isinstance(data, dict) and isinstance(data.get("tasks"), list):
        data = data["tasks"]
    if not isinstance(data, list):
        raise LoadError(f"expected a JSON array of tasks, found {type(data).__name__}")

    tasks: list[Task] = []
    warnings: list[str] = []
    used_keys: set[str] = set()
    duplicate_ids: set[str] = set()

    for n, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            warnings.append(f"entry {n} is not an object; skipped")
            continue

        task_id = one_line(as_text(item.get("id")))
        if not task_id:
            task_id = "?"
            warnings.append(f"entry {n} has no id")
        key, copy = task_id, 1
        while key in used_keys:
            copy += 1
            key = f"{task_id}#{copy}"
        if copy > 1 and task_id not in duplicate_ids:
            duplicate_ids.add(task_id)
            warnings.append(f"id {task_id} appears more than once")
        used_keys.add(key)

        status = one_line(as_text(item.get("status"))).lower()
        if status not in STATUSES:
            warnings.append(f"task {task_id}: unknown status {status or '(empty)'!r}")

        due_raw = one_line(as_text(item.get("due")))
        due = parse_date(due_raw)
        if due_raw and due is None:
            warnings.append(f"task {task_id}: due {due_raw!r} is not a YYYY-MM-DD date")

        extra = tuple(
            (one_line(str(k)), clean_multiline(as_text(v)))
            for k, v in item.items()
            if k not in KNOWN_FIELDS
        )
        tasks.append(
            Task(
                key=key,
                id=task_id,
                title=clean_multiline(as_text(item.get("title"))).strip(),
                status=status,
                assignee=one_line(as_text(item.get("assignee"))),
                due_raw=due_raw,
                due=due,
                extra=extra,
            )
        )
    return Board(tuple(tasks), tuple(warnings))


def _os_message(path: Path, error: OSError) -> str:
    return f"{path}: {error.strerror or error}"


def file_signature(path: Path) -> tuple[int, int]:
    """Cheap change detector: (mtime in ns, size)."""
    try:
        st = path.stat()
    except OSError as error:
        raise LoadError(_os_message(path, error)) from None
    if not stat.S_ISREG(st.st_mode):
        raise LoadError(f"{path}: not a regular file")
    return (st.st_mtime_ns, st.st_size)


def load_board(path: Path) -> Board:
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise LoadError(_os_message(path, error)) from None
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise LoadError(f"{path}: not valid UTF-8 (byte {error.start})") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise LoadError(
            f"{path}: invalid JSON at line {error.lineno}, column {error.colno}: {error.msg}"
        ) from None
    return parse_board(data)


def filter_tasks(tasks: Iterable[Task], status_filter: str) -> list[Task]:
    if status_filter == "all":
        return list(tasks)
    return [t for t in tasks if t.status == status_filter]


def choose_selection(reference: list[str], selected: str | None, shown: list[str]) -> int | None:
    """Row index to highlight after a filter or reload.

    Keep the selected task if it is still shown; otherwise take its nearest surviving
    neighbour in file order (next, then previous); otherwise the first row.
    """
    if not shown:
        return None
    position = {key: i for i, key in enumerate(shown)}
    if selected in position:
        return position[selected]
    if selected in reference:
        i = reference.index(selected)
        for key in reference[i + 1:]:
            if key in position:
                return position[key]
        for key in reversed(reference[:i]):
            if key in position:
                return position[key]
    return 0


def describe_due(task: Task, today: date) -> str:
    if task.due is None:
        return "not a YYYY-MM-DD date" if task.due_raw else ""
    if task.status == "done":
        return ""
    days = (task.due - today).days
    if days < 0:
        return f"overdue by {plural(-days, 'day')}"
    if days == 0:
        return "due today"
    if days == 1:
        return "due tomorrow"
    return f"in {days} days"


# --------------------------------------------------------------------------- rendering


@dataclass(frozen=True)
class ColumnPlan:
    id: int
    title: int
    status: int
    assignee: int | None
    due: int

    def headers(self) -> list[tuple[str, Text, int]]:
        cols = [
            ("id", Text("ID", justify="right"), self.id),
            ("title", Text("Title"), self.title),
            ("status", Text("Status"), self.status),
        ]
        if self.assignee is not None:
            cols.append(("assignee", Text("Assignee"), self.assignee))
        cols.append(("due", Text("Due"), self.due))
        return cols


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def plan_columns(tasks: Iterable[Task], width: int) -> ColumnPlan:
    """Column widths from all tasks (not just the filtered ones) so filtering never reflows."""
    tasks = list(tasks)
    id_w = _clamp(max((cell_len(t.id) for t in tasks), default=0), 2, 12)
    status_w = _clamp(max((cell_len(t.status) for t in tasks), default=0), 6, 10)
    due_w = 11  # YYYY-MM-DD plus the overdue "!"
    assignee_w: int | None = None
    if width >= NARROW_WIDTH:
        assignee_w = _clamp(max((cell_len(t.assignee) for t in tasks), default=0), 10, 16)
    columns = 5 if assignee_w is not None else 4
    fixed = id_w + status_w + due_w + (assignee_w or 0)
    chrome = 2 * columns + SCROLLBAR_WIDTH  # DataTable pads each cell by 1 on both sides
    title_w = max(8, width - fixed - chrome)
    return ColumnPlan(id_w, title_w, status_w, assignee_w, due_w)


def fit(value: str, width: int, style: Style | str = "", justify: str = "left") -> Text:
    text = Text(value, style=style, justify=justify, no_wrap=True, overflow="ellipsis")
    if cell_len(value) > width:
        text.truncate(width, overflow="ellipsis")
    return text


def task_cells(task: Task, plan: ColumnPlan, palette: dict[str, Style], today: date) -> list[Text]:
    dim = palette["muted"]
    cells = [
        fit(task.id, plan.id, justify="right"),
        fit(one_line(task.title) or "(untitled)", plan.title, "" if task.title else dim),
        fit(task.status or "(none)", plan.status, palette.get(task.status, palette["unknown"])),
    ]
    if plan.assignee is not None:
        cells.append(fit(task.assignee or "unassigned", plan.assignee, "" if task.assignee else dim))
    if task.is_overdue(today):
        cells.append(fit(f"{task.due_raw}!", plan.due, palette["overdue"]))
    elif task.due_raw:
        cells.append(fit(task.due_raw, plan.due, "" if task.due else palette["unknown"]))
    else:
        cells.append(fit("-", plan.due, dim))
    return cells


def render_details(task: Task, palette: dict[str, Style], today: date) -> Text:
    dim = palette["muted"]
    out = Text()
    out.append(f"#{task.id}  ", style="bold")
    out.append(task.title or "(untitled)", style="bold" if task.title else dim)

    label_w = max([8, *(min(cell_len(k), 16) for k, _ in task.extra)]) + 2

    def field(label: str, value: Text) -> None:
        out.append("\n")
        lab = Text(label, style=dim)
        lab.truncate(label_w - 2, overflow="ellipsis")
        lab.pad_right(label_w - lab.cell_len)
        out.append_text(lab)
        for i, line in enumerate(value.split("\n")):
            if i:
                out.append("\n" + " " * label_w)
            out.append_text(line)

    status = Text(task.status or "(none)", style=palette.get(task.status, palette["unknown"]))
    if task.status not in STATUSES:
        status.append("  unknown status; expected todo, doing or done", style=dim)
    field("Status", status)
    field("Assignee", Text(task.assignee) if task.assignee else Text("unassigned", style=dim))

    due = Text(task.due_raw) if task.due_raw else Text("none", style=dim)
    phrase = describe_due(task, today)
    if phrase:
        due.append(f"  {phrase}", style=palette["overdue"] if task.is_overdue(today) else dim)
    field("Due", due)

    for key, value in task.extra:
        field(key, Text(value))
    return out


# --------------------------------------------------------------------------- UI


class BoardScreen(Screen[None]):
    BINDINGS = [
        Binding("f", "cycle_filter(1)", "Filter"),
        Binding("F,shift+f", "cycle_filter(-1)", "Previous filter", show=False),
        Binding("escape", "clear_filter", "Show all"),
        Binding("r", "reload", "Reload"),
        Binding("w", "show_warnings", "Warnings"),
        Binding("q", "app.quit", "Quit"),
        Binding("j", "move(1)", "Down", show=False),
        Binding("k", "move(-1)", "Up", show=False),
        Binding("g", "jump('top')", "Top", show=False),
        Binding("G,shift+g", "jump('bottom')", "Bottom", show=False),
    ]

    def __init__(self, path: Path, board: Board, sig: tuple[int, int], status_filter: str) -> None:
        super().__init__()
        self._tasks_path = path
        self._board = board
        self._by_key = {t.key: t for t in board.tasks}
        self._sig: tuple[int, int] | None = sig
        self._status_filter = status_filter
        self._shown_keys: list[str] = []
        self._selected_key: str | None = None
        self._load_error: str | None = None
        self._failed_sig: tuple[int, int] | None = None
        self._load_worker: Worker | None = None
        self._reload_pending = False
        self._column_plan: ColumnPlan | None = None
        self._layout_timer: Timer | None = None
        self._today = date.today()
        self._palette: dict[str, Style] = {}

    def compose(self) -> ComposeResult:
        with Horizontal(id="topbar"):
            yield Static(id="source")
            yield Static(id="summary")
        with Vertical(id="main"):
            yield DataTable(id="tasks", cursor_type="row")
            with VerticalScroll(id="details-pane"):
                yield Static(id="details")
        yield Static(id="too-small")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#details-pane").border_title = "Details"
        self._term_size = self.app.size
        self._palette = self._compute_palette()
        try:
            self.app.theme_changed_signal.subscribe(self, self._on_theme_changed)
        except AttributeError:
            pass
        self._apply_size()
        self.set_interval(POLL_SECONDS, self._check_for_changes)
        if self._board.warnings:
            self._notify_warning_summary()

    # ---- size handling

    def on_resize(self, event: events.Resize) -> None:
        self._term_size = event.size
        if self._layout_timer is not None:
            self._layout_timer.stop()
        self._layout_timer = self.set_timer(RESIZE_DEBOUNCE, self._apply_size)

    def _apply_size(self) -> None:
        self._layout_timer = None
        width, height = self._term_size.width, self._term_size.height
        too_small = width < MIN_WIDTH or height < MIN_HEIGHT
        self.query_one("#topbar").display = not too_small
        self.query_one("#main").display = not too_small
        message = self.query_one("#too-small", Static)
        message.display = too_small
        if too_small:
            message.update(
                Text(
                    f"Terminal too small: need at least {MIN_WIDTH}x{MIN_HEIGHT}, "
                    f"now {width}x{height}.\nResize the window, or press q to quit.",
                    justify="center",
                )
            )
            return
        pane = self.query_one("#details-pane")
        pane.styles.height = DETAILS_HEIGHT if height >= 20 else DETAILS_HEIGHT_SHORT
        self._render_table()

    # ---- theme

    def _compute_palette(self) -> dict[str, Style]:
        try:
            variables = self.app.get_css_variables()
        except Exception:
            variables = {}

        def color(token: str, fallback: str):
            try:
                return Color.parse(variables[token]).rich_color
            except Exception:
                return fallback

        palette = {status: Style(color=color(token, fb)) for status, (token, fb) in STATUS_TOKENS.items()}
        error = color("error", "red")
        palette["overdue"] = Style(color=error, bold=True)
        palette["error"] = Style(color=error)
        palette["warning"] = Style(color=color("warning", "yellow"))
        palette["unknown"] = Style(italic=True)
        palette["muted"] = Style(dim=True)
        return palette

    def _on_theme_changed(self, _theme: object) -> None:
        def restyle() -> None:
            self._palette = self._compute_palette()
            self._column_plan = None
            self._render_table()

        self.call_after_refresh(restyle)

    # ---- rendering

    def _render_table(self, reference: list[str] | None = None) -> None:
        table = self.query_one("#tasks", DataTable)
        tasks = self._board.tasks
        if reference is None:
            reference = [t.key for t in tasks]
        shown = filter_tasks(tasks, self._status_filter)
        shown_keys = [t.key for t in shown]
        target = choose_selection(reference, self._selected_key, shown_keys)

        plan = plan_columns(tasks, self._term_size.width)
        if plan != self._column_plan:
            table.clear(columns=True)
            for key, label, width in plan.headers():
                table.add_column(label, width=width, key=key)
            self._column_plan = plan
        else:
            table.clear()
        for task in shown:
            table.add_row(*task_cells(task, plan, self._palette, self._today), key=task.key)

        self._shown_keys = shown_keys
        if target is not None:
            table.move_cursor(row=target, animate=False)
            self._selected_key = shown_keys[target]
        self._show_details()
        self._update_topbar()

    def _show_details(self) -> None:
        details = self.query_one("#details", Static)
        dim = self._palette["muted"]
        if not self._board.tasks:
            details.update(
                Text.assemble(
                    "No tasks in ", (self._tasks_path.name, "bold"), " yet.\n",
                    ("Add tasks to the file; the board reloads on its own.", dim),
                )
            )
        elif not self._shown_keys:
            details.update(
                Text.assemble(
                    f'No tasks with status "{self._status_filter}".\n',
                    ("Press f for the next filter, or esc to show all.", dim),
                )
            )
        else:
            task = self._by_key.get(self._selected_key or "")
            if task is None:
                return
            details.update(render_details(task, self._palette, self._today))
        self.query_one("#details-pane").scroll_home(animate=False)

    def _update_topbar(self) -> None:
        source = Text(self._tasks_path.name, style="bold")
        if self._load_error:
            source.append("  ✗ reload failed, showing last good data (r retry)", style=self._palette["error"])
        self.query_one("#source", Static).update(source)

        summary = Text()
        warnings = self._board.warnings
        if warnings:
            summary.append(f"! {plural(len(warnings), 'warning')} (w)   ", style=self._palette["warning"])
        summary.append("filter ", style=self._palette["muted"])
        summary.append(self._status_filter, style=self._palette.get(self._status_filter, Style(bold=True)))
        total = len(self._board.tasks)
        if self._status_filter == "all":
            summary.append(f"  {plural(total, 'task')}")
        else:
            summary.append(f"  {len(self._shown_keys)} of {total}")
        self.query_one("#summary", Static).update(summary)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        row = event.data_table.cursor_row
        if 0 <= row < len(self._shown_keys):
            self._selected_key = self._shown_keys[row]
            self._show_details()

    # ---- actions

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "clear_filter":
            return self._status_filter != "all"
        if action == "show_warnings":
            return bool(self._board.warnings)
        return True

    def _set_filter(self, value: str) -> None:
        if value == self._status_filter:
            return
        self._status_filter = value
        self._render_table()
        self.refresh_bindings()

    def action_cycle_filter(self, step: int = 1) -> None:
        index = FILTERS.index(self._status_filter)
        self._set_filter(FILTERS[(index + step) % len(FILTERS)])

    def action_clear_filter(self) -> None:
        self._set_filter("all")

    def action_move(self, step: int) -> None:
        table = self.query_one("#tasks", DataTable)
        if table.row_count:
            table.move_cursor(row=_clamp(table.cursor_row + step, 0, table.row_count - 1))

    def action_jump(self, where: str) -> None:
        table = self.query_one("#tasks", DataTable)
        if table.row_count:
            table.move_cursor(row=0 if where == "top" else table.row_count - 1)

    def action_reload(self) -> None:
        self._start_load(manual=True)

    def action_show_warnings(self) -> None:
        self._notify_warning_summary(full=True)

    def _notify_warning_summary(self, full: bool = False) -> None:
        warnings = self._board.warnings
        if not warnings:
            return
        title = f"{self._tasks_path.name}: {plural(len(warnings), 'warning')}"
        if full:
            lines = list(warnings[:8])
            if len(warnings) > 8:
                lines.append(f"and {len(warnings) - 8} more")
            body = "\n".join(lines)
        else:
            body = "Some tasks have problems. Press w to list them."
        self.app.notify(escape(body), title=escape(title), severity="warning", timeout=15 if full else 8)

    # ---- loading (off the UI thread)

    def _check_for_changes(self) -> None:
        today = date.today()
        if today != self._today:  # board left open past midnight: refresh "overdue"
            self._today = today
            self._render_table()
        self._start_load(manual=False)

    def _start_load(self, manual: bool) -> None:
        if self._load_worker is not None:
            if manual:
                self._reload_pending = True
            return
        self._load_worker = self._load_from_disk(manual)

    @work(thread=True, group="load", exit_on_error=False)
    def _load_from_disk(self, manual: bool) -> None:
        worker = get_current_worker()
        try:
            sig = file_signature(self._tasks_path)
        except LoadError as error:
            if not worker.is_cancelled:
                self.app.call_from_thread(self._handle_load_failure, str(error), None, manual)
            return
        if not manual and sig in (self._sig, self._failed_sig):
            return
        try:
            board = load_board(self._tasks_path)
        except LoadError as error:
            if not worker.is_cancelled:
                self.app.call_from_thread(self._handle_load_failure, str(error), sig, manual)
            return
        if not worker.is_cancelled:
            self.app.call_from_thread(self._handle_load_success, board, sig, manual)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is not self._load_worker:
            return
        if event.state is WorkerState.ERROR:
            self._handle_load_failure(f"unexpected error: {event.worker.error}", None, True)
        if event.state in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            self._load_worker = None
            if self._reload_pending:
                self._reload_pending = False
                self._start_load(manual=True)

    def _handle_load_success(self, board: Board, sig: tuple[int, int], manual: bool) -> None:
        reference = [t.key for t in self._board.tasks]
        warnings_changed = board.warnings != self._board.warnings
        recovered = self._load_error is not None
        self._board = board
        self._by_key = {t.key: t for t in board.tasks}
        self._sig, self._failed_sig, self._load_error = sig, None, None
        if self.query_one("#main").display:
            self._render_table(reference)
        self.refresh_bindings()

        name = self._tasks_path.name
        count = plural(len(board.tasks), "task")
        if manual:
            message = f"✓ Reloaded {name}: {count}"
        elif recovered:
            message = f"✓ {name} is readable again: {count}"
        else:
            message = f"✓ {name} changed on disk; reloaded {count}"
        self.app.notify(escape(message), timeout=4)
        if board.warnings and (manual or warnings_changed):
            self._notify_warning_summary()

    def _handle_load_failure(self, message: str, sig: tuple[int, int] | None, manual: bool) -> None:
        repeat = message == self._load_error and not manual
        self._load_error = message
        self._failed_sig = sig
        self._update_topbar()
        if not repeat:
            self.app.notify(
                escape(f"✗ Could not reload: {message}\nShowing the last good data. Fix the file, or press r to retry."),
                severity="error",
                timeout=12,
            )


class TaskBoardApp(App[None]):
    TITLE = "Task board"
    CSS = """
    #topbar { height: 1; padding: 0 1; background: $panel; }
    #source { width: 1fr; height: 1; }
    #summary { width: auto; height: 1; }
    #main { height: 1fr; }
    #tasks { height: 1fr; scrollbar-size-vertical: 1; }
    #details-pane { height: 7; border-top: solid $panel-lighten-2; padding: 0 1; }
    #too-small { display: none; height: 1fr; content-align: center middle; }
    """
    BINDINGS = [
        Binding("ctrl+c", "quit", "Quit", show=False, priority=True),
        Binding("ctrl+z", "suspend_process", "Suspend", show=False),
    ]

    def __init__(self, path: Path, board: Board, sig: tuple[int, int], status_filter: str = "all") -> None:
        super().__init__()
        self._screen_args = (path, board, sig, status_filter)

    def get_default_screen(self) -> Screen:
        return BoardScreen(*self._screen_args)

    def on_mount(self) -> None:
        # SIGTERM -> normal exit path, so the driver restores the terminal.
        try:
            asyncio.get_running_loop().add_signal_handler(
                signal.SIGTERM, lambda: self.exit(return_code=143)
            )
        except (NotImplementedError, RuntimeError, ValueError, AttributeError):
            pass  # Windows or non-main thread


# --------------------------------------------------------------------------- CLI


def write_plain(board: Board, status_filter: str, out: TextIO) -> None:
    out.write("\t".join(KNOWN_FIELDS) + "\n")
    for t in filter_tasks(board.tasks, status_filter):
        out.write("\t".join(one_line(v) for v in (t.id, t.title, t.status, t.assignee, t.due_raw)) + "\n")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Terminal task board for a tasks.json file.")
    parser.add_argument("path", nargs="?", default="tasks.json", help="tasks file (default: tasks.json)")
    parser.add_argument("--status", choices=FILTERS, default="all", help="initial status filter")
    parser.add_argument("--plain", action="store_true",
                        help="print tab-separated tasks instead of the board (default when stdout is not a terminal)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    path = Path(args.path)
    try:
        sig = file_signature(path)
        board = load_board(path)
    except LoadError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    if args.plain or not sys.stdout.isatty():
        for warning in board.warnings:
            print(f"warning: {warning}", file=sys.stderr)
        try:
            write_plain(board, args.status, sys.stdout)
            sys.stdout.flush()
        except BrokenPipeError:
            pass
        return 0

    app = TaskBoardApp(path, board, sig, args.status)
    app.run()
    return app.return_code or 0


if __name__ == "__main__":
    sys.exit(main())
```

File: tests/test_app.py
```python
import json
import os
from datetime import date
from pathlib import Path

import pytest
from textual.widgets import DataTable

from app import (
    Board, LoadError, TaskBoardApp, choose_selection, file_signature, filter_tasks,
    load_board, parse_board, plan_columns,
)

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
def tasks_file(tmp_path: Path) -> Path:
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps(SAMPLE), encoding="utf-8")
    return path


def make_app(path: Path) -> TaskBoardApp:
    return TaskBoardApp(path, load_board(path), file_signature(path))


def test_parse_counts_and_filters():
    board = parse_board(SAMPLE)
    assert len(board.tasks) == 10 and board.warnings == ()
    assert [t.id for t in filter_tasks(board.tasks, "todo")] == ["102", "103", "106", "109"]


def test_bad_entries_become_warnings_not_crashes():
    board = parse_board([{"id": 1, "status": "blocked", "due": "soon"}, "junk", {"id": 1, "title": "a\nb\tc"}])
    assert [t.key for t in board.tasks] == ["1", "1#2"]
    assert len(board.warnings) == 4  # unknown status, bad date, non-object, duplicate id


def test_non_list_is_a_load_error():
    with pytest.raises(LoadError):
        parse_board({"nope": 1})


def test_overdue_ignores_done():
    board = parse_board(SAMPLE)
    today = date(2026, 11, 28)
    assert [t.id for t in board.tasks if t.is_overdue(today)] == []
    assert [t.id for t in board.tasks if t.is_overdue(date(2026, 12, 3))] == ["101", "105", "108"]


def test_selection_falls_to_next_surviving_neighbour():
    reference = ["101", "102", "103", "104", "105", "106"]
    assert choose_selection(reference, "105", ["102", "103", "106"]) == 2
    assert choose_selection(reference, "106", ["102", "103"]) == 1
    assert choose_selection(reference, "103", []) is None


def test_narrow_terminal_drops_assignee():
    tasks = parse_board(SAMPLE).tasks
    assert plan_columns(tasks, 80).assignee is not None
    assert plan_columns(tasks, 60).assignee is None


@pytest.mark.asyncio
async def test_filter_cycle_and_selection(tasks_file):
    app = make_app(tasks_file)
    async with app.run_test(size=(80, 24)) as pilot:
        table = app.screen.query_one(DataTable)
        table.move_cursor(row=4)  # task 105 (doing)
        await pilot.pause()
        await pilot.press("f")  # todo
        assert app.screen._status_filter == "todo"
        assert table.row_count == 4
        assert app.screen._selected_key == "106"
        await pilot.press("escape")
        assert table.row_count == 10


@pytest.mark.asyncio
async def test_too_small_state(tasks_file):
    app = make_app(tasks_file)
    async with app.run_test(size=(30, 10)) as pilot:
        await pilot.pause(0.2)
        assert app.screen.query_one("#too-small").display is True


@pytest.mark.asyncio
async def test_reload_picks_up_changes_and_survives_bad_json(tasks_file):
    app = make_app(tasks_file)
    async with app.run_test(size=(80, 24)) as pilot:
        screen = app.screen
        tasks_file.write_text(json.dumps(SAMPLE + [{"id": 111, "title": "New", "status": "todo"}]))
        screen._start_load(manual=True)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert screen.query_one(DataTable).row_count == 11

        tasks_file.write_text("[{ broken")
        os.utime(tasks_file, None)
        screen._start_load(manual=True)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert screen._load_error is not None
        assert screen.query_one(DataTable).row_count == 11  # last good data kept
```

**To run it:**
```
pip install -r requirements.txt
python app.py tasks.json
```

**To run the tests:**
```
pip install -r requirements-dev.txt
python -m pytest
```

If something fails, it will most likely be at `get_default_screen`, `theme_changed_signal` or `Binding("F,shift+f")`. Those are the calls most likely to have changed across Textual versions. The theme hook is wrapped in a check so it can't crash the app; the other two could.
