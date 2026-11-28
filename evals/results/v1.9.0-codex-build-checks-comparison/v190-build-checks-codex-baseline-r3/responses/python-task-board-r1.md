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
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import DataTable, Footer, Header, Static


FILTERS = ("all", "todo", "doing", "done")
STATUS_COLORS = {
    "todo": "bright_yellow",
    "doing": "bright_cyan",
    "done": "bright_green",
}
REQUIRED = ("id", "title", "status", "assignee", "due")


class TaskFileError(ValueError):
    """A task file cannot be read or does not match the expected schema."""


@dataclass(frozen=True)
class Task:
    id: int
    title: str
    status: str
    assignee: str
    due: str
    extra: dict[str, object] = field(default_factory=dict)


def reject_constant(value: str) -> None:
    raise ValueError(f"{value} is not valid JSON")


def load_tasks(path: Path) -> list[Task]:
    """Validate the entire file before returning any tasks."""
    try:
        data = json.loads(
            path.read_text(encoding="utf-8-sig"),
            parse_constant=reject_constant,
        )
    except (OSError, UnicodeError, ValueError, RecursionError) as error:
        raise TaskFileError(f"Cannot load {path}: {error}") from error

    if not isinstance(data, list):
        raise TaskFileError("The JSON root must be an array of task objects.")

    tasks: list[Task] = []
    seen: set[int] = set()

    for index, item in enumerate(data, start=1):
        prefix = f"Task {index}"
        if not isinstance(item, dict):
            raise TaskFileError(f"{prefix}: expected an object.")

        missing = [name for name in REQUIRED if name not in item]
        if missing:
            raise TaskFileError(
                f"{prefix}: missing required fields: {', '.join(missing)}."
            )

        task_id = item["id"]
        if type(task_id) is not int:
            raise TaskFileError(f"{prefix}: id must be an integer.")
        if task_id in seen:
            raise TaskFileError(f"{prefix}: duplicate id {task_id}.")

        for name in REQUIRED[1:]:
            value = item[name]
            if not isinstance(value, str) or not value.strip():
                raise TaskFileError(
                    f"{prefix}: {name} must be a nonempty string."
                )

        if item["status"] not in STATUS_COLORS:
            raise TaskFileError(
                f"{prefix}: status must be todo, doing, or done."
            )

        due = item["due"]
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", due):
            raise TaskFileError(f"{prefix}: due must use YYYY-MM-DD.")
        try:
            date.fromisoformat(due)
        except ValueError as error:
            raise TaskFileError(
                f"{prefix}: due is not a valid calendar date."
            ) from error

        seen.add(task_id)
        tasks.append(
            Task(
                id=task_id,
                title=item["title"],
                status=item["status"],
                assignee=item["assignee"],
                due=due,
                extra={
                    key: value
                    for key, value in item.items()
                    if key not in REQUIRED
                },
            )
        )

    return tasks


def cell(value: object, style: str = "") -> Text:
    """Keep table rows single-line and treat task content as literal text."""
    return Text(" ".join(str(value).split()), style=style)


def task_details(task: Task) -> Text:
    details = Text()
    for label, value in (
        ("ID", str(task.id)),
        ("Title", task.title),
        ("Status", task.status),
        ("Assignee", task.assignee),
        ("Due", task.due),
    ):
        details.append(f"{label}: ", style="bold")
        details.append(
            value,
            style=STATUS_COLORS[task.status] if label == "Status" else "",
        )
        details.append("\n")

    if task.extra:
        details.append("\nAdditional fields\n", style="bold")
        details.append(
            json.dumps(task.extra, ensure_ascii=False, indent=2)
        )
    return details


class TaskBoard(App):
    TITLE = "Team task board"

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
        height: 3fr;
        min-height: 5;
        border: round $primary;
    }

    #details-panel {
        height: 2fr;
        min-height: 5;
        border: round $secondary;
        padding: 0 1;
    }

    #details {
        height: auto;
    }

    #message {
        height: auto;
        max-height: 4;
        padding: 0 1;
    }

    #message.error {
        color: $error;
    }
    """

    BINDINGS = [
        Binding("f", "cycle_filter", "Filter"),
        Binding("r", "reload", "Reload"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, path: Path, tasks: list[Task]) -> None:
        super().__init__()
        self.path = path
        self.tasks = tasks
        self.filter_index = 0
        self.visible_tasks: list[Task] = []

    @property
    def status_filter(self) -> str:
        return FILTERS[self.filter_index]

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(id="summary", markup=False)
        yield DataTable(
            id="tasks",
            cursor_type="row",
            zebra_stripes=True,
        )
        with VerticalScroll(id="details-panel"):
            yield Static(id="details", markup=False)
        yield Static(id="message", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#tasks", DataTable)
        table.add_columns("ID", "Title", "Status", "Assignee", "Due")
        self.query_one("#details-panel").border_title = "Task details"
        self.rebuild_table()
        table.focus()

    def selected_task(self) -> Task | None:
        table = self.query_one("#tasks", DataTable)
        row = table.cursor_row
        if 0 <= row < len(self.visible_tasks):
            return self.visible_tasks[row]
        return None

    def rebuild_table(self, preferred_id: int | None = None) -> None:
        table = self.query_one("#tasks", DataTable)
        self.visible_tasks = [
            task
            for task in self.tasks
            if self.status_filter == "all"
            or task.status == self.status_filter
        ]

        table.clear()
        for task in self.visible_tasks:
            table.add_row(
                cell(task.id),
                cell(task.title),
                cell(task.status, STATUS_COLORS[task.status]),
                cell(task.assignee),
                cell(task.due),
                key=str(task.id),
            )

        if self.visible_tasks:
            row = next(
                (
                    index
                    for index, task in enumerate(self.visible_tasks)
                    if task.id == preferred_id
                ),
                0,
            )
            table.move_cursor(row=row, column=0, animate=False)

        self.query_one("#summary", Static).update(
            Text(
                f"Filter: {self.status_filter}  |  "
                f"{len(self.visible_tasks)} / {len(self.tasks)} tasks  |  "
                f"{self.path}"
            )
        )
        self.update_details()

    def update_details(self) -> None:
        task = self.selected_task()
        if task is not None:
            content = task_details(task)
        elif not self.tasks:
            content = Text("No tasks in this file. Press r to reload.")
        else:
            content = Text(
                f"No tasks with status '{self.status_filter}'. "
                "Press f to change the filter."
            )
        self.query_one("#details", Static).update(content)
        self.query_one("#details-panel").scroll_home(animate=False)

    def on_data_table_row_highlighted(
        self, event: DataTable.RowHighlighted
    ) -> None:
        # Read the current cursor rather than a potentially queued old row key.
        self.update_details()

    def action_cycle_filter(self) -> None:
        selected = self.selected_task()
        self.filter_index = (self.filter_index + 1) % len(FILTERS)
        self.rebuild_table(selected.id if selected else None)

    def action_reload(self) -> None:
        message = self.query_one("#message", Static)
        try:
            replacement = load_tasks(self.path)
        except TaskFileError as error:
            message.add_class("error")
            message.update(Text(f"Reload failed; keeping current tasks. {error}"))
            self.notify(
                "Reload failed. Current tasks were kept.",
                severity="error",
            )
            return

        selected = self.selected_task()
        self.tasks = replacement
        self.rebuild_table(selected.id if selected else None)
        message.remove_class("error")
        message.update(Text(f"Reloaded {len(self.tasks)} tasks."))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tasks_file", type=Path, help="Path to tasks.json")
    args = parser.parse_args()

    path = args.tasks_file.expanduser().absolute()
    try:
        tasks = load_tasks(path)
    except TaskFileError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    TaskBoard(path, tasks).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

File: test_app.py
```python
import json
import tempfile
import unittest
from pathlib import Path

from textual.widgets import DataTable, Static

from app import TaskBoard, TaskFileError, load_tasks


def sample(task_id=101, status="todo", **changes):
    return {
        "id": task_id,
        "title": "Rotate [bold]TLS[/bold] certificates",
        "status": status,
        "assignee": "priya",
        "due": "2026-12-02",
        **changes,
    }


class LoaderTests(unittest.TestCase):
    def test_valid_and_empty_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            path.write_text(
                json.dumps([sample(description="Full task notes")]),
                encoding="utf-8",
            )
            tasks = load_tasks(path)
            self.assertEqual(tasks[0].id, 101)
            self.assertEqual(tasks[0].extra["description"], "Full task notes")
            path.write_text("[]", encoding="utf-8")
            self.assertEqual(load_tasks(path), [])

    def test_invalid_data(self):
        invalid_cases = [
            "{}",
            "[",
            json.dumps([sample(), sample()]),
            json.dumps([sample(task_id=True)]),
            json.dumps([sample(status="blocked")]),
            json.dumps([sample(due="2026-02-30")]),
            json.dumps([sample(due="20261202")]),
            json.dumps([sample(title=" ")]),
            json.dumps([{"id": 1}]),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            for content in invalid_cases:
                with self.subTest(content=content):
                    path.write_text(content, encoding="utf-8")
                    with self.assertRaises(TaskFileError):
                        load_tasks(path)

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(TaskFileError):
                load_tasks(Path(directory) / "missing.json")


class BoardTests(unittest.IsolatedAsyncioTestCase):
    async def test_navigation_filtering_and_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            path.write_text(
                json.dumps([sample(), sample(102, "doing")]),
                encoding="utf-8",
            )
            app = TaskBoard(path, load_tasks(path))

            async with app.run_test(size=(100, 35)) as pilot:
                table = app.query_one("#tasks", DataTable)
                self.assertEqual(table.row_count, 2)
                self.assertEqual(app.selected_task().id, 101)

                await pilot.press("down")
                self.assertEqual(app.selected_task().id, 102)

                await pilot.press("f")
                self.assertEqual(app.status_filter, "todo")
                self.assertEqual(app.selected_task().id, 101)

                await pilot.press("f")
                self.assertEqual(app.status_filter, "doing")
                self.assertEqual(app.selected_task().id, 102)

                await pilot.press("f")
                self.assertEqual(app.status_filter, "done")
                self.assertEqual(table.row_count, 0)
                self.assertIsNone(app.selected_task())
                self.assertIn(
                    "No tasks with status",
                    str(app.query_one("#details", Static).render()),
                )

                await pilot.press("f")
                self.assertEqual(table.row_count, 2)

                path.write_text("{broken", encoding="utf-8")
                await pilot.press("r")
                self.assertEqual(table.row_count, 2)
                self.assertTrue(
                    app.query_one("#message", Static).has_class("error")
                )

                path.write_text("[]", encoding="utf-8")
                await pilot.press("r")
                self.assertEqual(table.row_count, 0)
                self.assertIsNone(app.selected_task())
                self.assertFalse(
                    app.query_one("#message", Static).has_class("error")
                )

    async def test_reload_preserves_selection_by_id(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            path.write_text(
                json.dumps([sample(), sample(102)]),
                encoding="utf-8",
            )
            app = TaskBoard(path, load_tasks(path))

            async with app.run_test() as pilot:
                await pilot.press("down")
                path.write_text(
                    json.dumps([sample(102, title="Updated"), sample()]),
                    encoding="utf-8",
                )
                await pilot.press("r")
                self.assertEqual(app.selected_task().id, 102)
                self.assertEqual(app.selected_task().title, "Updated")


if __name__ == "__main__":
    unittest.main()
```

File: README.md
```markdown
# Task board

Requires Python 3.14 and a terminal supporting interactive applications.

## Run

Create and activate a virtual environment, then:

    pip install -r requirements.txt
    python app.py tasks.json

The board reads the file without modifying it.

## Controls

- Up/Down: highlight a task and display its complete details.
- Left/Right: scroll the table horizontally when needed.
- Tab/Shift+Tab: move focus between the table and scrollable details.
- f: cycle all → todo → doing → done → all.
- r: reload tasks.json.
- q or Ctrl+C: quit.

Statuses have distinct colors: todo is yellow, doing is cyan, and done
is green. Status names remain visible for accessibility.

Filtering preserves the highlighted task when it remains visible;
otherwise the first matching task is highlighted. Empty filters clear
the details panel. Reloading preserves selection by task ID.

## File format

Use a UTF-8 JSON array. Each task requires:

- id: a unique integer.
- title: a nonempty string.
- status: exactly todo, doing, or done.
- assignee: a nonempty string.
- due: a valid calendar date formatted YYYY-MM-DD.

Additional fields, such as description, appear in the details panel.
Task text is rendered literally, including Rich markup-like text.

Invalid startup input produces an error on stderr and exit status 1.
An invalid reload leaves the last successfully loaded tasks visible
and displays an error. After fixing the file, press r again.

## Tests

    python -m unittest -v

Tests cover validation, keyboard navigation, filters with no matching
tasks, reload failures, and selection preservation.

The tests were not executed in the authoring environment because
Textual was not installed there.
```