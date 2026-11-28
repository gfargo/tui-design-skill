I haven't run this: I had no Python environment here. The code sticks to the core Textual APIs (`DataTable`, `Static`, bindings, `notify`), but check it once against your real `tasks.json` before the team relies on it.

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
    up/down  move between tasks (details shown below the table)
    f        cycle the status filter: all -> todo -> doing -> done
    r        reload the tasks file from disk
    q        quit
"""

from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from dataclasses import dataclass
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
    "todo": "bold dodger_blue1",
    "doing": "bold dark_orange",
    "done": "bold green3",
}
UNKNOWN_STATUS_STYLE = "bold magenta"
OVERDUE_STYLE = "bold red"
MUTED_STYLE = "dim"

KNOWN_FIELDS: tuple[str, ...] = ("id", "title", "status", "assignee", "due")


# --------------------------------------------------------------------------- #
# Data loading
# --------------------------------------------------------------------------- #


class TaskFileError(Exception):
    """Raised when the tasks file can't be read or understood."""


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    status: str
    assignee: str
    due_raw: str
    due: date | None
    extra: tuple[tuple[str, str], ...]

    def is_overdue(self, today: date) -> bool:
        return self.due is not None and self.status != "done" and self.due < today


def _to_str(value: Any) -> str:
    """Convert any JSON value into display text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _clean(text: str, *, multiline: bool = False) -> str:
    """Remove control characters (escape codes, tabs, stray newlines)."""
    chars = []
    for ch in text:
        if ch == "\n" and multiline:
            chars.append(ch)
        elif unicodedata.category(ch) == "Cc":
            chars.append(" ")
        else:
            chars.append(ch)
    cleaned = "".join(chars)
    if not multiline:
        cleaned = " ".join(cleaned.split())
    return cleaned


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


def _parse_task(entry: dict[str, Any]) -> Task:
    due_raw = _clean(_to_str(entry.get("due")))
    extra = tuple(
        (_clean(str(key)), _clean(_to_str(value), multiline=True))
        for key, value in entry.items()
        if key not in KNOWN_FIELDS
    )
    return Task(
        id=_clean(_to_str(entry.get("id"))),
        title=_clean(_to_str(entry.get("title")), multiline=True),
        status=_clean(_to_str(entry.get("status"))).lower(),
        assignee=_clean(_to_str(entry.get("assignee"))),
        due_raw=due_raw,
        due=_parse_due(due_raw),
        extra=extra,
    )


def load_tasks(path: Path) -> tuple[list[Task], int]:
    """Load tasks from *path*. Returns (tasks, number_of_skipped_entries)."""
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise TaskFileError(f"File not found: {path}") from None
    except IsADirectoryError:
        raise TaskFileError(f"Expected a file but found a directory: {path}") from None
    except PermissionError:
        raise TaskFileError(f"Permission denied reading {path}") from None
    except UnicodeDecodeError:
        raise TaskFileError(f"{path} is not valid UTF-8 text") from None
    except OSError as exc:
        raise TaskFileError(f"Could not read {path}: {exc.strerror or exc}") from None

    if not raw.strip():
        return [], 0

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TaskFileError(
            f"{path} is not valid JSON (line {exc.lineno}, column {exc.colno}): {exc.msg}"
        ) from None

    # Also accept a {"tasks": [...]} wrapper.
    if isinstance(data, dict) and isinstance(data.get("tasks"), list):
        data = data["tasks"]

    if not isinstance(data, list):
        raise TaskFileError(f"{path} must contain a JSON array of task objects")

    tasks: list[Task] = []
    skipped = 0
    for entry in data:
        if isinstance(entry, dict):
            tasks.append(_parse_task(entry))
        else:
            skipped += 1
    return tasks, skipped


# --------------------------------------------------------------------------- #
# Rendering helpers
# --------------------------------------------------------------------------- #


def status_style(status: str) -> str:
    return STATUS_STYLES.get(status, UNKNOWN_STATUS_STYLE)


def status_text(status: str) -> Text:
    if not status:
        return Text("—", style=MUTED_STYLE)
    return Text(status, style=status_style(status))


def due_text(task: Task, today: date) -> Text:
    if not task.due_raw:
        return Text("—", style=MUTED_STYLE)
    style = OVERDUE_STYLE if task.is_overdue(today) else ""
    return Text(task.due_raw, style=style)


def plain(value: str) -> Text:
    """Literal text: square brackets in the data are never read as markup."""
    return Text(value) if value else Text("—", style=MUTED_STYLE)


def due_note(task: Task, today: date) -> Text:
    if not task.due_raw:
        return Text("")
    if task.due is None:
        return Text("  (unrecognised date)", style=MUTED_STYLE)
    if task.status == "done":
        return Text("")
    days = (task.due - today).days
    if days < 0:
        n = -days
        return Text(f"  (overdue by {n} day{'s' if n != 1 else ''})", style=OVERDUE_STYLE)
    if days == 0:
        return Text("  (due today)", style="bold yellow")
    return Text(f"  (in {days} day{'s' if days != 1 else ''})", style=MUTED_STYLE)


def render_details(task: Task, today: date) -> Text:
    out = Text()
    out.append(task.title or "(untitled)", style="bold")
    out.append("\n\n")

    def row(label: str, value: Text) -> None:
        out.append(f"{label:<10}", style=MUTED_STYLE)
        out.append_text(value)
        out.append("\n")

    row("ID", plain(task.id))
    row("Status", status_text(task.status))
    row("Assignee", plain(task.assignee))
    due = due_text(task, today)
    due.append_text(due_note(task, today))
    row("Due", due)
    for key, value in task.extra:
        row(key[:9], plain(value))

    out.rstrip()
    return out


# --------------------------------------------------------------------------- #
# App
# --------------------------------------------------------------------------- #


class TaskBoard(App[None]):
    TITLE = "Task Board"

    CSS = """
    #tasks {
        height: 1fr;
    }
    #details-box {
        height: 12;
        border: round $primary;
        padding: 0 1;
    }
    """

    BINDINGS = [
        Binding("f", "cycle_filter", "Filter"),
        Binding("r", "reload", "Reload"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, path: Path, tasks: list[Task], skipped: int) -> None:
        super().__init__()
        self.path = path
        self.tasks = tasks
        self.skipped = skipped
        self.filter_index = 0
        self.rows: list[Task] = []

    # -- layout -------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(id="tasks")
        with VerticalScroll(id="details-box"):
            yield Static(id="details")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#tasks", DataTable)
        table.cursor_type = "row"
        table.zebra_stripes = True
        table.add_column("ID", key="id")
        table.add_column("Title", key="title")
        table.add_column("Status", key="status")
        table.add_column("Assignee", key="assignee")
        table.add_column("Due", key="due")
        self.query_one("#details-box").border_title = "Details"
        self.refresh_table()
        table.focus()
        self._warn_skipped()

    # -- state helpers ------------------------------------------------------

    @property
    def current_filter(self) -> str:
        return FILTERS[self.filter_index]

    def visible_tasks(self) -> list[Task]:
        if self.current_filter == "all":
            return list(self.tasks)
        return [t for t in self.tasks if t.status == self.current_filter]

    def highlighted_task(self) -> Task | None:
        table = self.query_one("#tasks", DataTable)
        if table.row_count == 0:
            return None
        index = table.cursor_row
        if 0 <= index < len(self.rows):
            return self.rows[index]
        return None

    def _warn_skipped(self) -> None:
        if self.skipped:
            self.notify(
                f"Skipped {self.skipped} entr{'y' if self.skipped == 1 else 'ies'} "
                "that were not JSON objects.",
                title="Some tasks ignored",
                severity="warning",
            )

    # -- rendering ----------------------------------------------------------

    def refresh_table(self, keep_id: str | None = None) -> None:
        """Rebuild the table, keeping the highlighted task when possible."""
        table = self.query_one("#tasks", DataTable)
        today = date.today()
        self.rows = self.visible_tasks()

        table.clear()
        for index, task in enumerate(self.rows):
            table.add_row(
                plain(task.id),
                plain(_clean(task.title)),
                status_text(task.status),
                plain(task.assignee),
                due_text(task, today),
                key=str(index),  # positional key: duplicate IDs in the file are fine
            )

        if self.rows:
            target = 0
            if keep_id is not None:
                for index, task in enumerate(self.rows):
                    if task.id == keep_id:
                        target = index
                        break
            table.move_cursor(row=target, animate=False)

        self.sub_title = (
            f"{self.path.name} · filter: {self.current_filter} · "
            f"{len(self.rows)}/{len(self.tasks)} tasks"
        )
        self.update_details()

    def update_details(self) -> None:
        details = self.query_one("#details", Static)
        task = self.highlighted_task()
        if task is not None:
            details.update(render_details(task, date.today()))
        elif not self.tasks:
            details.update(Text(f"{self.path.name} contains no tasks.", style=MUTED_STYLE))
        else:
            details.update(
                Text(
                    f"No tasks with status '{self.current_filter}'. Press f to change the filter.",
                    style=MUTED_STYLE,
                )
            )

    # -- events & actions ---------------------------------------------------

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        # Read the live cursor, not the event, so a delayed event from a
        # previous table build can't show the wrong task.
        self.update_details()

    def action_cycle_filter(self) -> None:
        current = self.highlighted_task()
        self.filter_index = (self.filter_index + 1) % len(FILTERS)
        self.refresh_table(keep_id=current.id if current else None)

    def action_reload(self) -> None:
        current = self.highlighted_task()
        try:
            tasks, skipped = load_tasks(self.path)
        except TaskFileError as exc:
            self.notify(
                f"{exc}\nShowing the previously loaded tasks.",
                title="Reload failed",
                severity="error",
                timeout=8,
            )
            return
        self.tasks, self.skipped = tasks, skipped
        self.refresh_table(keep_id=current.id if current else None)
        self.notify(f"Loaded {len(tasks)} task{'s' if len(tasks) != 1 else ''}.", title="Reloaded")
        self._warn_skipped()


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Terminal task board for a tasks.json file.")
    parser.add_argument(
        "path",
        nargs="?",
        default="tasks.json",
        help="path to the tasks JSON file (default: tasks.json)",
    )
    args = parser.parse_args(argv)
    path = Path(args.path)

    try:
        tasks, skipped = load_tasks(path)
    except TaskFileError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    TaskBoard(path, tasks, skipped).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

**Keys:** ↑/↓ move between tasks, `f` cycles the filter (all → todo → doing → done), `r` reloads the file, `q` quits.

**What makes it solid:**
- **Clear errors:** if the file is missing, unreadable, not valid JSON (the message gives the line and column) or not a list, it prints one line and exits with code 1 instead of crashing.
- **Reload is safe:** if a reload fails, you see an error and the tasks already on screen stay put.
- **Messy entries don't break it:**
  - Missing fields show as "—".
  - Unknown statuses appear in magenta and still show under "all".
  - Entries that aren't objects are skipped, with a warning.
  - Fields not in the five columns appear in the details panel.
  - Duplicate IDs are fine.
  - Status matching ignores case.
- **Brackets in your data are safe:** Textual normally reads text like `[bold]` or `[/]` as formatting, which would garble or crash the table. All values from the file are shown as plain text, so titles with brackets display as written. Stray control characters (newlines, terminal escape codes) are removed too.
- **Keeps your place:** filtering or reloading keeps the same task highlighted if it's still in the list.
- **Due dates:** a task that is past its due date and not done shows in red, and the panel says "overdue by N days", "due today" or "in N days". A date it can't read shows as written, marked "unrecognised date".
- **The header** shows the file name, the current filter and how many tasks are shown out of the total.

The file name argument is optional and defaults to `tasks.json`. `rich` comes with Textual, so `requirements.txt` only needs to list `textual`.
