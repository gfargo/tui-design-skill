File: requirements.txt
```text
textual>=8.0.0,<9.0.0
```

File: app.py
```python
"""A read-only task board. Run: python app.py tasks.json"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import DataTable, Footer, Header, Static


STATUSES = ("todo", "doing", "done")
FILTERS = ("all", *STATUSES)
STATUS_COLORS = {
    "todo": "bright_yellow",
    "doing": "bright_cyan",
    "done": "bright_green",
}


class TaskFileError(ValueError):
    """An actionable task-file error."""


@dataclass(frozen=True)
class Task:
    id: int
    title: str
    status: str
    assignee: str
    due: str
    data: dict[str, object]


def reject_constant(value: str) -> None:
    raise ValueError(f"{value} is not valid JSON")


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate object field {key!r}")
        result[key] = value
    return result


def load_tasks(path: Path) -> list[Task]:
    """Validate the complete file before returning any tasks."""
    try:
        content = path.read_text(encoding="utf-8")
        records = json.loads(
            content,
            parse_constant=reject_constant,
            object_pairs_hook=unique_object,
        )
    except (OSError, UnicodeError, ValueError, RecursionError) as error:
        raise TaskFileError(f"Cannot load {path}: {error}") from error

    if not isinstance(records, list):
        raise TaskFileError(f"{path}: expected a JSON array of task objects")

    tasks: list[Task] = []
    seen: set[int] = set()
    for index, record in enumerate(records, start=1):
        prefix = f"{path}: task #{index}"
        if not isinstance(record, dict):
            raise TaskFileError(f"{prefix}: expected an object")

        task_id = record.get("id")
        if type(task_id) is not int:
            raise TaskFileError(f"{prefix}: 'id' must be an integer")
        if task_id in seen:
            raise TaskFileError(f"{prefix}: duplicate id {task_id}")
        seen.add(task_id)

        for field in ("title", "status", "assignee", "due"):
            value = record.get(field)
            if not isinstance(value, str) or not value.strip():
                raise TaskFileError(
                    f"{prefix}: '{field}' must be a nonempty string"
                )

        if record["status"] not in STATUSES:
            raise TaskFileError(
                f"{prefix}: 'status' must be todo, doing, or done"
            )

        due = record["due"]
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", due):
                raise ValueError("expected YYYY-MM-DD")
            date.fromisoformat(due)
        except ValueError as error:
            raise TaskFileError(
                f"{prefix}: 'due' must be a valid YYYY-MM-DD date"
            ) from error

        tasks.append(
            Task(
                id=task_id,
                title=record["title"],
                status=record["status"],
                assignee=record["assignee"],
                due=due,
                data=record,
            )
        )
    return tasks


def cell(value: object, style: str = "") -> Text:
    """Render user input literally, keeping each table cell on one line."""
    return Text(" ".join(str(value).split()), style=style)


class TaskBoard(App[None]):
    TITLE = "Team Task Board"

    CSS = """
    Screen {
        layout: vertical;
    }
    #summary {
        height: auto;
        padding: 0 1;
        background: $panel;
    }
    #tasks {
        height: 2fr;
        min-height: 5;
        border: round $primary;
    }
    #detail-scroll {
        height: 1fr;
        min-height: 4;
        border: round $secondary;
        padding: 0 1;
    }
    #details {
        height: auto;
    }
    """

    BINDINGS = [
        Binding("f", "cycle_filter", "Filter status"),
        Binding("r", "reload_tasks", "Reload"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, path: Path, tasks: list[Task]) -> None:
        super().__init__()
        self.path = path
        self.tasks = tasks
        self.filter_status = "all"
        self.visible_tasks: dict[str, Task] = {}
        self.selected_id: int | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("", id="summary")
        yield DataTable(
            id="tasks",
            cursor_type="row",
            zebra_stripes=True,
            show_row_labels=False,
        )
        with VerticalScroll(id="detail-scroll"):
            yield Static("", id="details", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#tasks", DataTable)
        table.add_columns("ID", "Title", "Status", "Assignee", "Due")
        self.query_one("#detail-scroll").border_title = "Full task details"
        self.rebuild_table()
        table.focus()

    def rebuild_table(self) -> None:
        table = self.query_one("#tasks", DataTable)
        previous_id = self.selected_id
        visible = [
            task
            for task in self.tasks
            if self.filter_status == "all"
            or task.status == self.filter_status
        ]
        self.visible_tasks = {str(task.id): task for task in visible}
        table.clear()

        for task in visible:
            table.add_row(
                cell(task.id),
                cell(task.title),
                cell(task.status, STATUS_COLORS[task.status]),
                cell(task.assignee),
                cell(task.due),
                key=str(task.id),
            )

        counts = {
            status: sum(task.status == status for task in self.tasks)
            for status in STATUSES
        }
        summary = Text(
            f"Filter: {self.filter_status}  |  "
            f"Showing {len(visible)} of {len(self.tasks)}  |  "
        )
        for index, status in enumerate(STATUSES):
            if index:
                summary.append("  ")
            summary.append(
                f"{status}: {counts[status]}", STATUS_COLORS[status]
            )
        self.query_one("#summary", Static).update(summary)

        if not visible:
            self.selected_id = None
            message = (
                "No tasks in this file."
                if not self.tasks
                else f"No {self.filter_status} tasks. Press f to change filter."
            )
            self.query_one("#details", Static).update(message)
            return

        selected_row = next(
            (
                index
                for index, task in enumerate(visible)
                if task.id == previous_id
            ),
            0,
        )
        table.move_cursor(row=selected_row, column=0)
        self.show_details(visible[selected_row])

    def show_details(self, task: Task) -> None:
        self.selected_id = task.id
        # JSON preserves every field, including any additional task metadata.
        # Text prevents Rich markup in the file from being interpreted.
        self.query_one("#details", Static).update(
            Text(json.dumps(task.data, ensure_ascii=True, indent=2))
        )
        self.query_one("#detail-scroll", VerticalScroll).scroll_home(
            animate=False
        )

    @on(DataTable.RowHighlighted, "#tasks")
    def highlight_task(self, event: DataTable.RowHighlighted) -> None:
        # Read the current cursor, so events queued before a rebuild cannot
        # restore an obsolete selection.
        table = self.query_one("#tasks", DataTable)
        if not table.row_count:
            return
        key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
        task = self.visible_tasks.get(key.value)
        if task is not None:
            self.show_details(task)

    def action_cycle_filter(self) -> None:
        index = FILTERS.index(self.filter_status)
        self.filter_status = FILTERS[(index + 1) % len(FILTERS)]
        self.rebuild_table()

    def action_reload_tasks(self) -> None:
        try:
            updated_tasks = load_tasks(self.path)
        except TaskFileError as error:
            self.notify(
                Text(str(error)),
                title="Reload failed; keeping current tasks",
                severity="error",
                timeout=10,
            )
            return
        self.tasks = updated_tasks
        self.rebuild_table()
        self.notify("Tasks reloaded")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Browse a JSON task board in the terminal."
    )
    parser.add_argument("tasks_file", type=Path, help="Path to tasks.json")
    args = parser.parse_args()
    path = args.tasks_file.expanduser().resolve()
    try:
        tasks = load_tasks(path)
    except TaskFileError as error:
        parser.exit(2, f"error: {error}\n")
    TaskBoard(path, tasks).run()


if __name__ == "__main__":
    main()
```

File: test_app.py
```python
import json
import tempfile
import unittest
from pathlib import Path

from textual.widgets import DataTable

from app import TaskBoard, TaskFileError, load_tasks


def record(task_id=101, status="todo", **changes):
    task = {
        "id": task_id,
        "title": "[bold]Literal title[/bold]",
        "status": status,
        "assignee": "priya",
        "due": "2026-12-02",
        "description": "Additional details\nwith a second line.",
    }
    task.update(changes)
    return task


class LoaderTests(unittest.TestCase):
    def test_validation(self):
        invalid = [
            {},
            [None],
            [record(id=True)],
            [record(), record()],
            [record(status="blocked")],
            [record(title=" ")],
            [record(assignee=None)],
            [record(due="2026-02-30")],
            [record(due="20261202")],
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            for data in invalid:
                with self.subTest(data=data):
                    path.write_text(json.dumps(data), encoding="utf-8")
                    with self.assertRaises(TaskFileError):
                        load_tasks(path)

    def test_empty_and_extra_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            path.write_text("[]", encoding="utf-8")
            self.assertEqual(load_tasks(path), [])
            path.write_text(json.dumps([record()]), encoding="utf-8")
            task = load_tasks(path)[0]
            self.assertEqual(task.data["description"],
                             record()["description"])

    def test_bad_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            with self.assertRaises(TaskFileError):
                load_tasks(path)
            for content in (
                "{",
                '[{"id": 1, "id": 2}]',
                "[NaN]",
            ):
                with self.subTest(content=content):
                    path.write_text(content, encoding="utf-8")
                    with self.assertRaises(TaskFileError):
                        load_tasks(path)


class BoardTests(unittest.IsolatedAsyncioTestCase):
    async def test_navigation_filter_and_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            records = [record(101), record(102, "doing"), record(103, "done")]
            path.write_text(json.dumps(records), encoding="utf-8")
            app = TaskBoard(path, load_tasks(path))

            async with app.run_test() as pilot:
                table = app.query_one("#tasks", DataTable)
                self.assertEqual(table.row_count, 3)
                self.assertEqual(app.selected_id, 101)

                await pilot.press("down")
                self.assertEqual(app.selected_id, 102)

                await pilot.press("f")
                self.assertEqual(app.filter_status, "todo")
                self.assertEqual(app.selected_id, 101)
                await pilot.press("f")
                self.assertEqual(app.selected_id, 102)
                await pilot.press("f")
                self.assertEqual(app.selected_id, 103)
                await pilot.press("f")
                self.assertEqual(app.filter_status, "all")
                self.assertEqual(app.selected_id, 103)

                # A failed reload retains the last valid data and selection.
                path.write_text("{", encoding="utf-8")
                await pilot.press("r")
                self.assertEqual(table.row_count, 3)
                self.assertEqual(app.selected_id, 103)

                path.write_text("[]", encoding="utf-8")
                await pilot.press("r")
                self.assertEqual(table.row_count, 0)
                self.assertIsNone(app.selected_id)

                # Cycling through empty filters must remain safe.
                await pilot.press("f", "f", "f", "f")
                self.assertIsNone(app.selected_id)

                path.write_text(json.dumps(records), encoding="utf-8")
                await pilot.press("r")
                self.assertEqual(table.row_count, 3)
                self.assertEqual(app.selected_id, 101)


if __name__ == "__main__":
    unittest.main()
```

File: README.md
```markdown
# Task board

Requires Python 3.14 and a terminal.

## Run

```sh
python -m pip install -r requirements.txt
python app.py tasks.json
```

The board reads the supplied file without modifying it.

## Controls

- Up/Down or mouse: highlight a task and display its complete JSON details.
- F: cycle through all → todo → doing → done.
- R: reload the file, preserving the selected task when possible.
- Tab/Shift+Tab: move focus between the table and details.
- Scroll in the details panel to read longer records.
- Q or Ctrl+C: quit.

Todo is yellow, doing is cyan, and done is green. Status labels remain
visible regardless of terminal color support.

## Input

The file must contain a JSON array. Every task requires:

- `id`: a unique integer.
- `title`: a nonempty string.
- `status`: exactly `todo`, `doing`, or `done`.
- `assignee`: a nonempty string.
- `due`: a valid date formatted as `YYYY-MM-DD`.

Additional fields appear in the details panel. File order is preserved.
An empty array is supported. Duplicate object fields are rejected.

Invalid startup data produces an error and exit code 2. If a reload fails,
the board displays an error notification and retains the last valid data.
When updating the file from another process, prefer an atomic replacement.

## Tests

```sh
python -m unittest -v
```

Tests cover input validation, navigation, filtering, selection preservation,
reload failures, and empty results.

The tests were not executed in the authoring environment, which had no
`python` executable available.
```