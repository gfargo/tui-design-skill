File: requirements.txt
```text
textual==8.2.8
```

File: app.py
```python
"""Read-only task board. Run with: python app.py tasks.json."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import DataTable, Footer, Header, Static


STATUSES = ("todo", "doing", "done")
FILTERS = ("all", *STATUSES)
STATUS_COLORS = {
    "todo": "yellow",
    "doing": "cyan",
    "done": "green",
}


class TaskFileError(ValueError):
    """An actionable task-file error."""


def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise TaskFileError(f"Duplicate JSON field: {key!r}")
        result[key] = value
    return result


def reject_constant(value: str) -> None:
    raise TaskFileError(f"Invalid JSON number: {value}")


def load_tasks(path: Path) -> list[dict[str, Any]]:
    """Load and validate the entire file before returning any tasks."""
    try:
        data = json.loads(
            path.read_text(encoding="utf-8-sig"),
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=reject_constant,
        )
    except json.JSONDecodeError as exc:
        raise TaskFileError(
            f"{path}: invalid JSON at line {exc.lineno}, "
            f"column {exc.colno}: {exc.msg}"
        ) from exc
    except (OSError, UnicodeError) as exc:
        raise TaskFileError(f"Cannot read {path}: {exc}") from exc
    except (ValueError, RecursionError) as exc:
        raise TaskFileError(f"{path}: {exc}") from exc

    if not isinstance(data, list):
        raise TaskFileError(f"{path}: expected a JSON array of task objects")

    seen: set[int] = set()
    for index, task in enumerate(data, start=1):
        location = f"{path}: task #{index}"
        if not isinstance(task, dict):
            raise TaskFileError(f"{location}: expected an object")

        missing = {"id", "title", "status", "assignee", "due"} - task.keys()
        if missing:
            raise TaskFileError(
                f"{location}: missing fields: {', '.join(sorted(missing))}"
            )

        # bool is a subclass of int, so use an exact type check.
        task_id = task["id"]
        if type(task_id) is not int:
            raise TaskFileError(f"{location}: id must be an integer")
        if task_id in seen:
            raise TaskFileError(f"{location}: duplicate id {task_id}")
        seen.add(task_id)

        for field in ("title", "status", "assignee", "due"):
            value = task[field]
            if not isinstance(value, str) or not value.strip():
                raise TaskFileError(
                    f"{location}: {field} must be a nonempty string"
                )

        if task["status"] not in STATUSES:
            raise TaskFileError(
                f"{location}: status must be todo, doing, or done"
            )

        due = task["due"]
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", due):
            raise TaskFileError(f"{location}: due must use YYYY-MM-DD")
        try:
            date.fromisoformat(due)
        except ValueError as exc:
            raise TaskFileError(
                f"{location}: due is not a valid calendar date"
            ) from exc

    return data


def single_line(value: Any) -> Text:
    """Keep table cells on one line and treat input as literal text."""
    return Text(" ".join(str(value).split()))


class TaskBoard(App[None]):
    TITLE = "Team task board"

    CSS = """
    Screen {
        layout: vertical;
    }

    #summary {
        height: auto;
        padding: 0 1;
        background: $boost;
    }

    #tasks {
        height: 2fr;
        min-height: 5;
        border: round $primary;
    }

    #detail-scroll {
        height: 1fr;
        min-height: 5;
        border: round $secondary;
        padding: 0 1;
    }

    #details {
        height: auto;
    }
    """

    BINDINGS = [
        Binding("f", "cycle_filter", "Status filter"),
        Binding("r", "reload_tasks", "Reload"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, path: Path, tasks: list[dict[str, Any]]) -> None:
        super().__init__()
        self.path = path
        self.tasks = tasks
        self.status_filter = "all"
        self.visible_tasks: list[dict[str, Any]] = []
        self.selected_id: int | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(id="summary", markup=False)
        yield DataTable(
            id="tasks",
            cursor_type="row",
            zebra_stripes=True,
        )
        with VerticalScroll(id="detail-scroll"):
            yield Static(id="details", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#tasks", DataTable)
        table.add_columns("ID", "Title", "Status", "Assignee", "Due")
        table.border_title = "Tasks"
        self.query_one("#detail-scroll", VerticalScroll).border_title = (
            "Highlighted task · full JSON"
        )
        self.rebuild_table()
        table.focus()

    def rebuild_table(self) -> None:
        previous_id = self.selected_id
        self.visible_tasks = [
            task
            for task in self.tasks
            if self.status_filter == "all"
            or task["status"] == self.status_filter
        ]

        table = self.query_one("#tasks", DataTable)
        table.clear()
        for task in self.visible_tasks:
            table.add_row(
                single_line(task["id"]),
                single_line(task["title"]),
                Text(task["status"], style=STATUS_COLORS[task["status"]]),
                single_line(task["assignee"]),
                single_line(task["due"]),
                key=str(task["id"]),
            )

        target_row = next(
            (
                index
                for index, task in enumerate(self.visible_tasks)
                if task["id"] == previous_id
            ),
            0,
        )
        if self.visible_tasks:
            table.move_cursor(row=target_row, column=0, animate=False)

        self.query_one("#summary", Static).update(
            Text(
                f"Filter: {self.status_filter}  |  "
                f"{len(self.visible_tasks)} of {len(self.tasks)} tasks  |  "
                "f: cycle all → todo → doing → done  |  r: reload"
            )
        )
        self.update_details()

    def update_details(self) -> None:
        """Read the current cursor, never an obsolete queued event's row."""
        table = self.query_one("#tasks", DataTable)
        row = table.cursor_row
        task = (
            self.visible_tasks[row]
            if 0 <= row < len(self.visible_tasks)
            else None
        )
        current_id = task["id"] if task is not None else None
        changed = current_id != self.selected_id
        self.selected_id = current_id

        if task is None:
            message = (
                "No tasks in this file."
                if not self.tasks
                else f"No tasks with status '{self.status_filter}'."
            )
            content = Text(message)
        else:
            # Include every field, including any additional fields in the file.
            # Text prevents Rich markup in task data from being interpreted.
            content = Text(json.dumps(task, indent=2, ensure_ascii=False))

        self.query_one("#details", Static).update(content)
        if changed:
            self.query_one("#detail-scroll", VerticalScroll).scroll_home(
                animate=False
            )

    @on(DataTable.RowHighlighted, "#tasks")
    def row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self.update_details()

    def action_cycle_filter(self) -> None:
        index = FILTERS.index(self.status_filter)
        self.status_filter = FILTERS[(index + 1) % len(FILTERS)]
        self.rebuild_table()

    def action_reload_tasks(self) -> None:
        try:
            replacement = load_tasks(self.path)
        except TaskFileError as exc:
            self.notify(
                Text(str(exc)),
                title="Reload failed; current tasks retained",
                severity="error",
                timeout=10,
            )
            return

        self.tasks = replacement
        self.rebuild_table()
        self.notify(f"Loaded {len(self.tasks)} tasks", title="Reload complete")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Browse a JSON task file in a terminal."
    )
    parser.add_argument("tasks_file", type=Path, help="Path to tasks.json")
    args = parser.parse_args(argv)

    try:
        tasks = load_tasks(args.tasks_file)
    except TaskFileError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    TaskBoard(args.tasks_file, tasks).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

File: test_app.py
```python
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from textual.widgets import DataTable, Static

from app import TaskBoard, TaskFileError, load_tasks


def task(task_id=1, status="todo", **changes):
    result = {
        "id": task_id,
        "title": f"Task {task_id}",
        "status": status,
        "assignee": "priya",
        "due": "2026-12-02",
    }
    result.update(changes)
    return result


class LoaderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "tasks.json"

    def write(self, value):
        self.path.write_text(json.dumps(value), encoding="utf-8")

    def test_valid_tasks_preserve_extra_fields(self):
        expected = [task(description="Full details", title="[bold]literal")]
        self.write(expected)
        self.assertEqual(load_tasks(self.path), expected)

    def test_empty_array(self):
        self.write([])
        self.assertEqual(load_tasks(self.path), [])

    def test_invalid_inputs(self):
        cases = [
            {},
            [None],
            [{}],
            [task(task_id=True)],
            [task(), task()],
            [task(status="blocked")],
            [task(title=" ")],
            [task(assignee=None)],
            [task(due="2026-02-30")],
            [task(due="20261202")],
        ]
        for value in cases:
            with self.subTest(value=value):
                self.write(value)
                with self.assertRaises(TaskFileError):
                    load_tasks(self.path)

    def test_malformed_json(self):
        self.path.write_text("[\n invalid", encoding="utf-8")
        with self.assertRaisesRegex(TaskFileError, "line 2"):
            load_tasks(self.path)

    def test_duplicate_fields(self):
        self.path.write_text('[{"id": 1, "id": 2}]', encoding="utf-8")
        with self.assertRaisesRegex(TaskFileError, "Duplicate JSON field"):
            load_tasks(self.path)

    def test_missing_file(self):
        with self.assertRaises(TaskFileError):
            load_tasks(self.path)


class BoardTests(unittest.IsolatedAsyncioTestCase):
    async def test_navigation_filters_and_literal_details(self):
        tasks = [
            task(1, "todo", title="[red]Literal[/red]", description="Extra"),
            task(2, "doing"),
            task(3, "done"),
        ]
        board = TaskBoard(Path("unused.json"), tasks)

        async with board.run_test(size=(100, 35)) as pilot:
            table = board.query_one("#tasks", DataTable)
            self.assertEqual(table.row_count, 3)
            self.assertEqual(board.selected_id, 1)

            details = board.query_one("#details", Static).render()
            self.assertIn("[red]Literal[/red]", str(details))
            self.assertIn("Extra", str(details))

            await pilot.press("down")
            self.assertEqual(board.selected_id, 2)

            expected = [
                ("todo", 1),
                ("doing", 2),
                ("done", 3),
                ("all", 3),
            ]
            for status, selected_id in expected:
                await pilot.press("f")
                self.assertEqual(board.status_filter, status)
                self.assertEqual(board.selected_id, selected_id)

    async def test_empty_filter_and_rapid_changes(self):
        board = TaskBoard(Path("unused.json"), [task(1, "done")])

        async with board.run_test() as pilot:
            await pilot.press("f")
            self.assertEqual(board.selected_id, None)
            self.assertEqual(board.query_one(DataTable).row_count, 0)
            details = str(board.query_one("#details", Static).render())
            self.assertIn("No tasks with status 'todo'", details)

            # Rebuild repeatedly without yielding between changes.
            for _ in range(11):
                board.action_cycle_filter()
            await pilot.pause()

            self.assertEqual(board.status_filter, "all")
            self.assertEqual(board.selected_id, 1)

    async def test_reload_failure_retains_data_then_valid_reload_replaces_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            original = [task()]
            path.write_text(json.dumps(original), encoding="utf-8")
            board = TaskBoard(path, load_tasks(path))

            async with board.run_test() as pilot:
                path.write_text("{", encoding="utf-8")
                await pilot.press("r")
                self.assertEqual(board.tasks, original)
                self.assertEqual(board.selected_id, 1)

                path.write_text("[]", encoding="utf-8")
                await pilot.press("r")
                self.assertEqual(board.tasks, [])
                self.assertIsNone(board.selected_id)
                self.assertEqual(board.query_one(DataTable).row_count, 0)


if __name__ == "__main__":
    unittest.main()
```

File: README.md
```markdown
# Terminal task board

Requires Python 3.14.

## Install and run

From the project root:

    python -m venv .venv
    source .venv/bin/activate
    python -m pip install -r requirements.txt
    python app.py tasks.json

On Windows, activate with `.venv\Scripts\activate`.

Supply your own tasks.json. The board never modifies it.

## Controls

- Up/Down, Page Up/Page Down, Home/End: navigate tasks.
- Mouse click: highlight a task.
- F: cycle all → todo → doing → done → all.
- R: reload the file.
- Tab/Shift+Tab: move focus between the table and scrollable details.
- Q or Ctrl+C: quit.

Status colors are yellow for todo, cyan for doing, and green for done.
Status names remain visible alongside their colors.

The lower panel displays every field of the highlighted task as full JSON,
including additional fields. Long details wrap and can be scrolled.

Filtering and reloading preserve the highlighted task when it remains
visible; otherwise the first matching task is highlighted. Empty files
and filters display an explicit message.

Reload validates the whole file before replacing the current board.
A failed reload displays an error and retains the existing tasks.
Save your editor's changes before reloading.

## File format

The top level must be an array. Every task must have:

- id: a unique JSON integer.
- title: a nonempty string.
- status: exactly todo, doing, or done.
- assignee: a nonempty string.
- due: a valid calendar date written as YYYY-MM-DD.

Additional fields are preserved and shown in the details panel.
Duplicate JSON fields and nonstandard numeric constants are rejected.
Files must use UTF-8; a UTF-8 byte order mark is accepted.

Invalid startup input produces an error on stderr and exit status 2.

## Tests

    python -m unittest -v

Tests cover validation, navigation, filtering, literal task text,
queued selection events, empty results, and reload behavior.

The tests were not executed in the authoring environment, which lacked
Textual and permitted only filesystem reads.
```