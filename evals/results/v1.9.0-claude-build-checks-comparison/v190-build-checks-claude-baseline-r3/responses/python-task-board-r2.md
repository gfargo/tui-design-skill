I couldn't run or test anything here, so this code has not been run. It sticks to Textual APIs that have stayed the same across many releases, but run it once before the team starts using it.

File: requirements.txt
```text
textual>=8.0,<9.0
```

File: app.py
```python
"""Task board TUI.

Usage:
    python app.py [tasks.json]

Keys:
    up/down  move between tasks
    f        cycle status filter (all -> todo -> doing -> done)
    r        reload the tasks file from disk
    q        quit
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

FILTERS: tuple[str, ...] = ("all", "todo", "doing", "done")

STATUS_STYLES: dict[str, str] = {
    "todo": "bold yellow",
    "doing": "bold dodger_blue1",
    "done": "bold green",
}
UNKNOWN_STATUS_STYLE = "bold magenta"
OVERDUE_STYLE = "bold red"

CORE_FIELDS = ("id", "title", "status", "assignee", "due")


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------


class TaskFileError(Exception):
    """The tasks file could not be read or is not usable at all."""


@dataclass(frozen=True)
class Task:
    key: str  # unique row key, independent of the (possibly duplicated) id
    id: str
    title: str
    status: str  # normalised: stripped + lower-case
    assignee: str
    due: str
    due_date: date | None
    extra: dict[str, Any] = field(default_factory=dict)

    def is_overdue(self, today: date) -> bool:
        return (
            self.due_date is not None
            and self.due_date < today
            and self.status != "done"
        )


def _as_text(value: Any) -> str:
    """Turn any JSON value into a single display string."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _one_line(value: str) -> str:
    return " ".join(value.split())


def _parse_due(value: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(value).date()
    except ValueError:
        return None


def load_tasks(path: Path) -> tuple[list[Task], list[str]]:
    """Load tasks from *path*.

    Raises TaskFileError if the file is unreadable or not a JSON list.
    Individual bad entries are skipped and reported in the warnings list.
    """
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise TaskFileError(f"file not found: {path}") from None
    except IsADirectoryError:
        raise TaskFileError(f"{path} is a directory, not a file") from None
    except UnicodeDecodeError:
        raise TaskFileError(f"{path} is not valid UTF-8 text") from None
    except OSError as exc:
        raise TaskFileError(f"cannot read {path}: {exc.strerror or exc}") from None

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TaskFileError(
            f"{path} is not valid JSON "
            f"(line {exc.lineno}, column {exc.colno}): {exc.msg}"
        ) from None

    if not isinstance(data, list):
        raise TaskFileError(
            f"{path} must contain a JSON list of tasks, "
            f"got {type(data).__name__}"
        )

    tasks: list[Task] = []
    warnings: list[str] = []
    seen_ids: set[str] = set()

    for index, entry in enumerate(data):
        position = index + 1
        if not isinstance(entry, dict):
            warnings.append(f"Entry #{position} is not an object; skipped.")
            continue

        task_id = _as_text(entry.get("id"))
        if not task_id:
            warnings.append(f"Entry #{position} has no id.")
        elif task_id in seen_ids:
            warnings.append(f"Duplicate task id {task_id} (entry #{position}).")
        seen_ids.add(task_id)

        status = _as_text(entry.get("status")).lower()
        if status and status not in STATUS_STYLES:
            warnings.append(
                f"Task {task_id or '#' + str(position)} has unknown status "
                f"{status!r}."
            )

        due = _as_text(entry.get("due"))
        tasks.append(
            Task(
                key=f"row-{index}",
                id=task_id,
                title=_as_text(entry.get("title")),
                status=status,
                assignee=_as_text(entry.get("assignee")),
                due=due,
                due_date=_parse_due(due),
                extra={k: v for k, v in entry.items() if k not in CORE_FIELDS},
            )
        )

    return tasks, warnings


# --------------------------------------------------------------------------
# Rendering helpers
# --------------------------------------------------------------------------


def status_text(status: str) -> Text:
    if not status:
        return Text("—", style="dim")
    return Text(status, style=STATUS_STYLES.get(status, UNKNOWN_STATUS_STYLE))


def due_text(task: Task, today: date) -> Text:
    if not task.due:
        return Text("—", style="dim")
    if task.is_overdue(today):
        return Text(_one_line(task.due), style=OVERDUE_STYLE)
    return Text(_one_line(task.due))


def plain_or_dash(value: str) -> Text:
    return Text(_one_line(value)) if value else Text("—", style="dim")


def details_text(task: Task, today: date) -> Text:
    label_width = 10

    def label(name: str) -> Text:
        return Text(f"{name:<{label_width}}", style="dim")

    out = Text()
    out.append(f"#{task.id or '?'}  ", style="bold")
    out.append(task.title or "(untitled)", style="bold")
    out.append("\n\n")

    out.append_text(label("Status"))
    out.append_text(status_text(task.status))
    if task.status and task.status not in STATUS_STYLES:
        out.append("  (unknown status)", style="dim italic")
    out.append("\n")

    out.append_text(label("Assignee"))
    out.append_text(Text(task.assignee) if task.assignee else Text("unassigned", style="dim"))
    out.append("\n")

    out.append_text(label("Due"))
    out.append_text(due_text(task, today))
    if task.due and task.due_date is None:
        out.append("  (not a valid date)", style="dim italic")
    elif task.due_date is not None:
        delta = (task.due_date - today).days
        if task.status == "done":
            pass
        elif delta < 0:
            days = -delta
            out.append(
                f"  overdue by {days} day{'s' if days != 1 else ''}",
                style=OVERDUE_STYLE,
            )
        elif delta == 0:
            out.append("  due today", style="bold yellow")
        else:
            out.append(f"  in {delta} day{'s' if delta != 1 else ''}", style="dim")

    for name, value in task.extra.items():
        out.append("\n")
        out.append_text(label(_one_line(str(name))[:label_width - 1]))
        out.append(_as_text(value))

    return out


# --------------------------------------------------------------------------
# App
# --------------------------------------------------------------------------


class TaskBoard(App[None]):
    TITLE = "Task Board"

    CSS = """
    #tasks {
        height: 1fr;
    }
    #details {
        height: 12;
        border: round $accent;
        padding: 0 1;
    }
    """

    BINDINGS = [
        Binding("f", "cycle_filter", "Filter"),
        Binding("r", "reload", "Reload"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, path: Path, tasks: list[Task], warnings: list[str]) -> None:
        super().__init__()
        self._path = path
        self._tasks = tasks
        self._initial_warnings = warnings
        self._filter_index = 0
        self._visible_keys: list[str] = []
        self._visible: dict[str, Task] = {}

    # -- layout ---------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(id="tasks", cursor_type="row", zebra_stripes=True)
        with VerticalScroll(id="details"):
            yield Static("", id="details-body")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#tasks", DataTable)
        table.add_column("ID", key="id")
        table.add_column("Title", key="title")
        table.add_column("Status", key="status")
        table.add_column("Assignee", key="assignee")
        table.add_column("Due", key="due")
        self.query_one("#details", VerticalScroll).border_title = "Details"

        self._refresh_table(prefer=None)
        table.focus()
        self._report_warnings(self._initial_warnings)

    # -- helpers --------------------------------------------------------

    @property
    def _filter(self) -> str:
        return FILTERS[self._filter_index]

    def _current_task(self) -> Task | None:
        table = self.query_one("#tasks", DataTable)
        row = table.cursor_row
        if 0 <= row < len(self._visible_keys):
            return self._visible[self._visible_keys[row]]
        return None

    def _refresh_table(self, prefer: Task | None) -> None:
        """Rebuild the rows for the current filter, keeping the cursor on
        *prefer* if it is still visible."""
        table = self.query_one("#tasks", DataTable)
        today = date.today()
        active = self._filter

        table.clear()
        self._visible_keys = []
        self._visible = {}

        for task in self._tasks:
            if active != "all" and task.status != active:
                continue
            self._visible_keys.append(task.key)
            self._visible[task.key] = task
            table.add_row(
                Text(_one_line(task.id) or "?", justify="right"),
                plain_or_dash(task.title),
                status_text(task.status),
                plain_or_dash(task.assignee),
                due_text(task, today),
                key=task.key,
            )

        target_row = 0
        if prefer is not None:
            same = [
                i for i, k in enumerate(self._visible_keys)
                if k == prefer.key and self._visible[k].id == prefer.id
            ]
            by_id = [
                i for i, k in enumerate(self._visible_keys)
                if self._visible[k].id == prefer.id
            ]
            if same:
                target_row = same[0]
            elif by_id:
                target_row = by_id[0]

        if self._visible_keys:
            table.move_cursor(row=target_row)

        self._update_details()
        self._update_subtitle()

    def _update_details(self) -> None:
        body = self.query_one("#details-body", Static)
        task = self._current_task()
        if task is not None:
            body.update(details_text(task, date.today()))
        elif not self._tasks:
            body.update(Text(f"{self._path.name} contains no tasks.", style="dim"))
        else:
            body.update(
                Text(f"No tasks with status '{self._filter}'.", style="dim")
            )

    def _update_subtitle(self) -> None:
        self.sub_title = (
            f"{self._path.name} · filter: {self._filter} · "
            f"{len(self._visible_keys)} of {len(self._tasks)} tasks"
        )

    def _report_warnings(self, warnings: list[str]) -> None:
        if not warnings:
            return
        shown = warnings[:5]
        more = len(warnings) - len(shown)
        message = "\n".join(shown)
        if more:
            message += f"\n…and {more} more."
        self.notify(message, title="Problems in tasks file", severity="warning", timeout=10)

    # -- events & actions -----------------------------------------------

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self._update_details()

    def action_cycle_filter(self) -> None:
        current = self._current_task()
        self._filter_index = (self._filter_index + 1) % len(FILTERS)
        self._refresh_table(prefer=current)

    def action_reload(self) -> None:
        current = self._current_task()
        try:
            tasks, warnings = load_tasks(self._path)
        except TaskFileError as exc:
            self.notify(
                f"{exc}\nKeeping the previously loaded tasks.",
                title="Reload failed",
                severity="error",
                timeout=10,
            )
            return
        self._tasks = tasks
        self._refresh_table(prefer=current)
        self.notify(f"Loaded {len(tasks)} tasks.", title="Reloaded", timeout=3)
        self._report_warnings(warnings)


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Terminal task board.")
    parser.add_argument(
        "path",
        nargs="?",
        default="tasks.json",
        type=Path,
        help="path to the tasks JSON file (default: tasks.json)",
    )
    args = parser.parse_args(argv)

    try:
        tasks, warnings = load_tasks(args.path)
    except TaskFileError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    TaskBoard(args.path, tasks, warnings).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

**Keys:**
- **↑/↓** move between tasks, and the panel below shows the highlighted task.
- **f** cycles the filter: all → todo → doing → done.
- **r** reloads the file.
- **q** quits.

**Colors:**
- **Status:** todo is yellow, doing is blue and done is green. A status outside those three still shows up, in magenta.
- **Due date:** in red when it has passed and the task isn't done. The panel also says how many days are left or how many days overdue.

**Handling bad data:**
- **The whole file is bad:** if it's missing, unreadable or isn't a JSON list, the app prints one clear error and exits with code 1. No traceback.
- **Single bad entries:** non-objects, missing or duplicate ids and unknown statuses show up as a warning. Only entries that aren't objects at all get skipped. Everything else is shown.
- **Reload with a broken file:** if someone is halfway through editing the file when you press **r**, you get an error message and the tasks you already had stay on screen.
- **Text in the data:** titles and other text are shown exactly as written. Brackets in a title won't be read as styling, and line breaks are flattened in the table.
- **Rows stay put:** after a filter change or reload, the same task stays highlighted if it's still visible. Duplicate ids don't crash the table.
- **Extra fields:** any extra fields on a task (like `description` or `tags`) appear in the details panel.
