Here's the project: two files. I haven't run it, because I couldn't install Textual 8 here. Please launch it once when you set it up.

File: requirements.txt
```text
textual>=8.0,<9.0
```

File: app.py
```python
"""Task board: a Textual TUI for browsing a tasks.json file.

Usage:
    python app.py [tasks.json]

Keys:
    up/down  move between tasks      f  cycle status filter (all/todo/doing/done)
    r        reload the file         q  quit
The file is also re-read automatically when it changes on disk.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import DataTable, Footer, Header, Static

FILTERS = ("all", "todo", "doing", "done")
KNOWN_STATUSES = ("todo", "doing", "done")
STATUS_STYLES = {
    "todo": "bold yellow",
    "doing": "bold cyan",
    "done": "bold green",
}
UNKNOWN_STATUS_STYLE = "bold magenta"
CORE_FIELDS = ("id", "title", "status", "assignee", "due")
POLL_SECONDS = 2.0
MAX_WARNINGS_SHOWN = 5
PLACEHOLDER = "—"


# --------------------------------------------------------------------------
# Loading and validation
# --------------------------------------------------------------------------


class TaskFileError(Exception):
    """The task file can't be used at all (missing, unreadable, bad JSON, wrong shape)."""


def _as_text(value: Any) -> str:
    """Render any JSON value as a display string."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False, default=str)


def _one_line(value: str) -> str:
    """Collapse newlines/tabs so a value fits in a single table row."""
    return " ".join(value.split())


def _parse_due(raw: str) -> date | None:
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


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    status: str
    assignee: str
    due_raw: str
    due: date | None
    extra: dict[str, Any] = field(default_factory=dict)

    # --- table cells -------------------------------------------------------

    def status_text(self) -> Text:
        if not self.status:
            return Text(PLACEHOLDER, style="dim")
        return Text(self.status, style=STATUS_STYLES.get(self.status, UNKNOWN_STATUS_STYLE))

    def due_text(self, today: date) -> Text:
        if not self.due_raw:
            return Text(PLACEHOLDER, style="dim")
        if self.due is None:
            return Text(_one_line(self.due_raw), style="italic magenta")
        label = self.due.isoformat()
        if self.status == "done":
            return Text(label, style="dim")
        if self.due < today:
            return Text(f"{label} overdue", style="bold red")
        if self.due == today:
            return Text(f"{label} today", style="bold yellow")
        return Text(label)

    def cells(self, today: date) -> tuple[Text, ...]:
        return (
            Text(_one_line(self.id) or PLACEHOLDER, justify="right"),
            Text(_one_line(self.title)) if self.title else Text("(untitled)", style="dim italic"),
            self.status_text(),
            Text(_one_line(self.assignee)) if self.assignee else Text(PLACEHOLDER, style="dim"),
            self.due_text(today),
        )

    # --- details panel -----------------------------------------------------

    def due_description(self, today: date) -> tuple[str, str]:
        """Return (description, style) for the due date relative to today."""
        if self.due is None:
            return ("not a valid YYYY-MM-DD date", "italic magenta") if self.due_raw else ("", "")
        days = (self.due - today).days
        if self.status == "done":
            return ("completed", "dim")
        if days < 0:
            return (f"overdue by {_plural(-days, 'day')}", "bold red")
        if days == 0:
            return ("due today", "bold yellow")
        if days == 1:
            return ("due tomorrow", "yellow")
        return (f"in {_plural(days, 'day')}", "dim")

    def details(self, today: date) -> Text:
        out = Text()
        if self.title:
            out.append(self.title, style="bold")
        else:
            out.append("(untitled)", style="bold dim italic")
        out.append("\n\n")

        labels = ["ID", "Status", "Assignee", "Due", *self.extra.keys()]
        width = max(len(label) for label in labels) + 2

        def line(label: str, value: Text | str) -> None:
            out.append(f"{label}:".ljust(width), style="dim")
            out.append(value)
            out.append("\n")

        line("ID", self.id or Text(PLACEHOLDER, style="dim"))
        line("Status", self.status_text())
        line("Assignee", self.assignee or Text(PLACEHOLDER, style="dim"))

        due = Text(self.due_raw) if self.due_raw else Text(PLACEHOLDER, style="dim")
        description, style = self.due_description(today)
        if description:
            due.append(f"  ({description})", style=style)
        line("Due", due)

        for key, value in self.extra.items():
            line(key, _as_text(value) or Text(PLACEHOLDER, style="dim"))

        out.rstrip()
        return out


def parse_task(item: dict[str, Any], position: int, warnings: list[str]) -> Task:
    task_id = _as_text(item.get("id"))
    label = f"task {task_id}" if task_id else f"entry {position}"
    if not task_id:
        warnings.append(f"entry {position}: missing id")

    title = _as_text(item.get("title"))
    if not title:
        warnings.append(f"{label}: missing title")

    status = _as_text(item.get("status")).lower()
    if not status:
        warnings.append(f"{label}: missing status")
    elif status not in KNOWN_STATUSES:
        warnings.append(f"{label}: unknown status {status!r}")

    due_raw = _as_text(item.get("due"))
    due = _parse_due(due_raw)
    if due_raw and due is None:
        warnings.append(f"{label}: due {due_raw!r} is not a YYYY-MM-DD date")

    return Task(
        id=task_id,
        title=title,
        status=status,
        assignee=_as_text(item.get("assignee")),
        due_raw=due_raw,
        due=due,
        extra={k: v for k, v in item.items() if k not in CORE_FIELDS},
    )


def load_tasks(path: Path) -> tuple[list[Task], list[str]]:
    """Load and validate tasks. Raises TaskFileError if the file is unusable.

    Problems with individual tasks don't stop loading. They come back as warnings.
    """
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise TaskFileError(f"{path}: file not found") from None
    except IsADirectoryError:
        raise TaskFileError(f"{path}: is a directory, not a file") from None
    except UnicodeDecodeError as exc:
        raise TaskFileError(f"{path}: not valid UTF-8 ({exc.reason})") from None
    except OSError as exc:
        raise TaskFileError(f"{path}: cannot read file ({exc.strerror or exc})") from None

    if not raw.strip():
        raise TaskFileError(f"{path}: file is empty")

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TaskFileError(
            f"{path}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from None

    if not isinstance(data, list):
        raise TaskFileError(
            f"{path}: expected a JSON array of tasks, got {type(data).__name__}"
        )

    tasks: list[Task] = []
    warnings: list[str] = []
    seen_ids: set[str] = set()
    for position, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            warnings.append(f"entry {position}: not a JSON object, skipped")
            continue
        task = parse_task(item, position, warnings)
        if task.id:
            if task.id in seen_ids:
                warnings.append(f"task {task.id}: duplicate id")
            seen_ids.add(task.id)
        tasks.append(task)
    return tasks, warnings


def file_signature(path: Path) -> tuple[int, int] | None:
    """Cheap change detection: (mtime_ns, size), or None if the file can't be stat'd."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


# --------------------------------------------------------------------------
# UI
# --------------------------------------------------------------------------


class TaskBoard(App[None]):
    TITLE = "Task Board"

    CSS = """
    #tasks {
        height: 1fr;
        border: round $primary;
    }
    #details-box {
        height: auto;
        min-height: 5;
        max-height: 45%;
        border: round $secondary;
        padding: 0 1;
    }
    """

    BINDINGS = [
        Binding("f", "cycle_filter", "Filter"),
        Binding("r", "reload", "Reload"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, task_file: Path, tasks: list[Task], warnings: list[str],
                 signature: tuple[int, int] | None) -> None:
        super().__init__()
        self.task_file = task_file
        self.all_tasks = tasks
        self.visible_tasks: list[Task] = []
        self.filter_index = 0
        self.startup_warnings = warnings
        self.file_sig = signature

    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(id="tasks", cursor_type="row", zebra_stripes=True)
        with VerticalScroll(id="details-box"):
            yield Static(id="details")
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = str(self.task_file)
        table = self.query_one("#tasks", DataTable)
        table.add_column("ID", key="id")
        table.add_column("Title", key="title")
        table.add_column("Status", key="status")
        table.add_column("Assignee", key="assignee")
        table.add_column("Due", key="due")
        self.refresh_table()
        table.focus()
        self.report_warnings(self.startup_warnings)
        self.set_interval(POLL_SECONDS, self.check_for_changes)

    # --- rendering ---------------------------------------------------------

    @property
    def current_filter(self) -> str:
        return FILTERS[self.filter_index]

    def current_task(self) -> Task | None:
        row = self.query_one("#tasks", DataTable).cursor_row
        if 0 <= row < len(self.visible_tasks):
            return self.visible_tasks[row]
        return None

    def refresh_table(self) -> None:
        """Rebuild the table and keep the highlighted task highlighted if possible."""
        table = self.query_one("#tasks", DataTable)
        previous = self.current_task()
        previous_row = table.cursor_row

        status = self.current_filter
        self.visible_tasks = [
            t for t in self.all_tasks if status == "all" or t.status == status
        ]

        today = date.today()
        table.clear()
        for index, task in enumerate(self.visible_tasks):
            table.add_row(*task.cells(today), key=str(index))

        if self.visible_tasks:
            target = max(0, min(previous_row, len(self.visible_tasks) - 1))
            if previous is not None and previous.id:
                for index, task in enumerate(self.visible_tasks):
                    if task.id == previous.id:
                        target = index
                        break
            table.move_cursor(row=target)

        table.border_title = (
            f"Tasks · filter: {status} · {len(self.visible_tasks)} of {len(self.all_tasks)}"
        )
        self.update_details()

    def update_details(self) -> None:
        details = self.query_one("#details", Static)
        box = self.query_one("#details-box", VerticalScroll)
        task = self.current_task()
        if task is None:
            box.border_title = "Details"
            if not self.all_tasks:
                message = f"{self.task_file.name} contains no tasks."
            else:
                message = f"No tasks with status '{self.current_filter}'. Press f to change the filter."
            details.update(Text(message, style="dim italic"))
            return
        box.border_title = f"Task {task.id}" if task.id else "Task"
        details.update(task.details(date.today()))
        box.scroll_home(animate=False)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        # Read the table's current cursor rather than the event's row key, so
        # events left over from before a rebuild still show the right task.
        self.update_details()

    # --- actions -----------------------------------------------------------

    def action_cycle_filter(self) -> None:
        self.filter_index = (self.filter_index + 1) % len(FILTERS)
        self.refresh_table()

    def action_reload(self) -> None:
        self.reload_tasks(announce="Reloaded")

    def check_for_changes(self) -> None:
        signature = file_signature(self.task_file)
        if signature is None or signature == self.file_sig:
            return  # file missing mid-save, or unchanged
        self.reload_tasks(announce="File changed, reloaded")

    def reload_tasks(self, announce: str) -> None:
        # Record the signature first so a broken file is reported once, not every poll.
        self.file_sig = file_signature(self.task_file)
        try:
            tasks, warnings = load_tasks(self.task_file)
        except TaskFileError as exc:
            self.notify(
                f"{exc}\nShowing the last good version.",
                title="Reload failed",
                severity="error",
                timeout=8,
                markup=False,
            )
            return
        self.all_tasks = tasks
        self.refresh_table()
        self.notify(f"{announce}: {_plural(len(tasks), 'task')}", timeout=3, markup=False)
        self.report_warnings(warnings)

    def report_warnings(self, warnings: list[str]) -> None:
        if not warnings:
            return
        shown = warnings[:MAX_WARNINGS_SHOWN]
        if len(warnings) > MAX_WARNINGS_SHOWN:
            shown.append(f"…and {len(warnings) - MAX_WARNINGS_SHOWN} more")
        self.notify(
            "\n".join(shown),
            title=f"{self.task_file.name}: {_plural(len(warnings), 'problem')}",
            severity="warning",
            timeout=10,
            markup=False,
        )


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Browse tasks from a JSON file.")
    parser.add_argument(
        "file", nargs="?", default="tasks.json", type=Path,
        help="path to the tasks JSON file (default: tasks.json)",
    )
    args = parser.parse_args(argv)

    signature = file_signature(args.file)
    try:
        tasks, warnings = load_tasks(args.file)
    except TaskFileError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    TaskBoard(args.file, tasks, warnings, signature).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

**Keys:** up/down move through the tasks, `f` cycles the filter (all → todo → doing → done), `r` reloads the file, and `q` quits.

**Statuses and dates**
- **Colors:** todo is yellow, doing is cyan and done is green. Any other status still shows under "all", in magenta.
- **Due dates:** a task that isn't done is marked red when it's overdue and yellow when it's due today. The details panel spells it out, like "overdue by 3 days".

**How it handles problems**
- **Startup:** if `tasks.json` is missing, isn't valid JSON or isn't an array, the app prints the error and exits with code 1. It doesn't crash with a traceback.
- **Problem tasks:** a task with a missing field, a bad date, an unknown status or a duplicate id still loads. A warning lists what's wrong, and an entry that isn't a JSON object is skipped.
- **Text in the data:** titles and other values are shown exactly as written. Brackets or newlines can't break the display.

**Auto-reload**
- **Watching the file:** the app checks `tasks.json` every 2 seconds and reloads when it changes, so edits show up without a restart.
- **During reloads:** if a reload hits broken JSON (for example, mid-save), the board keeps the last good version and shows the error once. After a reload or a filter change, the same task stays highlighted when it's still visible.

**Details panel:** fields beyond the five standard ones (such as a `description`) also appear there.
