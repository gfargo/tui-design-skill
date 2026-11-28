File: requirements.txt
```text
textual==8.2.8
```

File: app.py
```python
"""Read-only task board for Python 3.14 and Textual 8."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from rich.text import Text
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.widgets import DataTable, Footer, Static


FILTERS = ("all", "todo", "doing", "done")
STATUS_STYLES = {
    "todo": "yellow",
    "doing": "cyan",
    "done": "green",
}
REQUIRED_FIELDS = ("id", "title", "status", "assignee", "due")


class TaskFileError(ValueError):
    """A readable file or schema error."""


@dataclass(frozen=True)
class Task:
    id: int
    title: str
    status: str
    assignee: str
    due: str
    extra: dict[str, Any]


def reject_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON value {value}")


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field {key!r}")
        result[key] = value
    return result


def load_tasks(path: Path) -> list[Task]:
    """Validate the entire file before returning a replacement dataset."""
    try:
        with path.open(encoding="utf-8-sig") as source:
            data = json.load(
                source,
                parse_constant=reject_constant,
                object_pairs_hook=unique_object,
            )
    except json.JSONDecodeError as exc:
        raise TaskFileError(
            f"{path}: invalid JSON at line {exc.lineno}, "
            f"column {exc.colno}: {exc.msg}"
        ) from exc
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise TaskFileError(f"{path}: {exc}") from exc

    if not isinstance(data, list):
        raise TaskFileError(f"{path}: expected a JSON array of task objects")

    tasks: list[Task] = []
    seen: set[int] = set()
    for index, item in enumerate(data, start=1):
        context = f"{path}: task #{index}"
        if not isinstance(item, dict):
            raise TaskFileError(f"{context}: expected an object")

        missing = [field for field in REQUIRED_FIELDS if field not in item]
        if missing:
            raise TaskFileError(f"{context}: missing {', '.join(missing)}")

        task_id = item["id"]
        if type(task_id) is not int:
            raise TaskFileError(f"{context}: id must be an integer")
        if task_id in seen:
            raise TaskFileError(f"{context}: duplicate id {task_id}")
        seen.add(task_id)

        for field in REQUIRED_FIELDS[1:]:
            if not isinstance(item[field], str) or not item[field].strip():
                raise TaskFileError(
                    f"{context}: {field} must be a non-empty string"
                )

        if item["status"] not in STATUS_STYLES:
            raise TaskFileError(
                f"{context}: status must be todo, doing, or done"
            )

        due = item["due"]
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", due):
                raise ValueError
            date.fromisoformat(due)
        except ValueError as exc:
            raise TaskFileError(
                f"{context}: due must be a valid YYYY-MM-DD date"
            ) from exc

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
                    if key not in REQUIRED_FIELDS
                },
            )
        )
    return tasks


def filter_tasks(tasks: list[Task], status: str) -> list[Task]:
    return [
        task for task in tasks
        if status == "all" or task.status == status
    ]


def safe_text(value: str, *, single_line: bool = False) -> str:
    """Expose control characters instead of interpreting them."""
    output: list[str] = []
    for char in value:
        if char in "\n\t" and not single_line:
            output.append(char)
        elif unicodedata.category(char).startswith("C"):
            output.append(f"\\u{ord(char):04x}")
        elif single_line and char.isspace():
            output.append(" ")
        else:
            output.append(char)
    return "".join(output)


def cell(value: str, style: str = "") -> Text:
    return Text(
        safe_text(value, single_line=True),
        style=style,
        no_wrap=True,
        overflow="ellipsis",
    )


def task_details(task: Task, *, color: bool = True) -> Text:
    text = Text()
    text.append(f"Task {task.id}\n", style="bold")
    text.append(safe_text(task.title) + "\n\n")
    text.append("Status: ", style="bold")
    text.append(
        task.status,
        style=STATUS_STYLES[task.status] if color else "",
    )
    text.append("\nAssignee: ", style="bold")
    text.append(safe_text(task.assignee))
    text.append("\nDue: ", style="bold")
    text.append(task.due)

    for key, value in task.extra.items():
        text.append("\n\n" + safe_text(key) + ":\n", style="bold")
        rendered = (
            value if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, indent=2)
        )
        text.append(safe_text(rendered))
    return text


class TaskBoard(App[None]):
    TITLE = "Task Board"
    ENABLE_COMMAND_PALETTE = False

    CSS = """
    Screen {
        layout: vertical;
    }
    #summary {
        height: 2;
        padding: 0 1;
        text-style: bold;
    }
    #board {
        height: 1fr;
    }
    #tasks {
        height: 2fr;
        min-height: 4;
    }
    #details-scroll {
        height: 1fr;
        min-height: 5;
        padding: 1;
        border-top: solid $primary;
    }
    #details-scroll:focus {
        border-top: heavy $accent;
    }
    #details {
        height: auto;
    }
    #notice {
        height: 2;
        padding: 0 1;
    }
    #too-small {
        height: 1fr;
        content-align: center middle;
        padding: 1;
    }
    """

    BINDINGS = [
        Binding("f", "cycle_filter", "Filter", priority=True),
        Binding("r", "reload_tasks", "Reload", priority=True),
        Binding("tab", "focus_next", "Next pane"),
        Binding("q", "quit", "Quit", priority=True),
        Binding("ctrl+c", "quit", show=False, priority=True),
        Binding("ctrl+z", "suspend_process", show=False, priority=True),
    ]

    def __init__(self, path: Path, tasks: list[Task]) -> None:
        super().__init__()
        self.path = path
        self.tasks = tasks
        self.visible_tasks: list[Task] = []
        self.filter_index = 0
        self.selected_id: int | None = None
        self.loading = False
        self.use_color = not bool(os.environ.get("NO_COLOR"))
        self.notice = "Up/Down: select. Tab: switch to scrollable details."

    @property
    def active_filter(self) -> str:
        return FILTERS[self.filter_index]

    def compose(self) -> ComposeResult:
        yield Static(id="summary", markup=False)
        with Vertical(id="board"):
            yield DataTable(
                id="tasks",
                cursor_type="row",
                zebra_stripes=True,
                show_row_labels=False,
            )
            with VerticalScroll(id="details-scroll", can_focus=True):
                yield Static(id="details", markup=False)
        yield Static(
            "Terminal too small.\nResize to at least 60 columns x 16 rows.\n"
            "q or Ctrl+C: quit",
            id="too-small",
            markup=False,
        )
        yield Static(id="notice", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.rebuild_table()
        self.update_layout()
        self.query_one("#tasks", DataTable).focus()

    def on_resize(self, event: events.Resize) -> None:
        if self.is_mounted:
            self.update_layout()

    def update_layout(self) -> None:
        small = self.size.width < 60 or self.size.height < 16
        self.query_one("#board").display = not small
        self.query_one("#too-small").display = small
        if not small:
            table = self.query_one("#tasks", DataTable)
            # Ten cells of padding plus a little scrollbar allowance.
            title_width = max(14, self.size.width - 44)
            if "title" in table.columns:
                table.columns["title"].width = title_width
                table.refresh(layout=True)

    def update_chrome(self) -> None:
        self.query_one("#summary", Static).update(
            f"Task Board | Filter: {self.active_filter} | "
            f"{len(self.visible_tasks)}/{len(self.tasks)} tasks\n"
            f"{safe_text(str(self.path), single_line=True)}"
        )
        prefix = "Reloading... " if self.loading else ""
        self.query_one("#notice", Static).update(prefix + self.notice)

    def rebuild_table(self) -> None:
        previous_id = self.selected_id
        self.visible_tasks = filter_tasks(self.tasks, self.active_filter)
        table = self.query_one("#tasks", DataTable)
        table.clear(columns=True)

        for label, key, width in (
            ("ID", "id", 5),
            ("Title", "title", max(14, self.size.width - 44)),
            ("Status", "status", 7),
            ("Assignee", "assignee", 9),
            ("Due", "due", 10),
        ):
            table.add_column(label, key=key, width=width)

        for task in self.visible_tasks:
            table.add_row(
                cell(str(task.id)),
                cell(task.title),
                cell(
                    task.status,
                    STATUS_STYLES[task.status] if self.use_color else "",
                ),
                cell(task.assignee),
                cell(task.due),
                key=str(task.id),
            )

        index = next(
            (
                index for index, task in enumerate(self.visible_tasks)
                if task.id == previous_id
            ),
            0,
        )
        if self.visible_tasks:
            table.move_cursor(row=index, column=0, animate=False)
        self.show_current_details()
        self.update_chrome()

    def on_data_table_row_highlighted(
        self, event: DataTable.RowHighlighted
    ) -> None:
        # Read the current cursor rather than a possibly queued old row event.
        self.show_current_details()

    def show_current_details(self) -> None:
        table = self.query_one("#tasks", DataTable)
        details = self.query_one("#details", Static)

        if not self.visible_tasks:
            self.selected_id = None
            details.update(
                "No tasks in this file."
                if not self.tasks
                else f"No tasks match '{self.active_filter}'. Press f to cycle."
            )
            return

        index = min(table.cursor_row, len(self.visible_tasks) - 1)
        task = self.visible_tasks[index]
        changed = task.id != self.selected_id
        self.selected_id = task.id
        details.update(task_details(task, color=self.use_color))
        if changed:
            self.query_one("#details-scroll", VerticalScroll).scroll_home(
                animate=False
            )

    def action_cycle_filter(self) -> None:
        self.filter_index = (self.filter_index + 1) % len(FILTERS)
        self.rebuild_table()

    def action_reload_tasks(self) -> None:
        if not self.loading:
            self.loading = True
            self.update_chrome()
            self.reload_file()

    @work
    async def reload_file(self) -> None:
        try:
            tasks = await asyncio.to_thread(load_tasks, self.path)
        except TaskFileError as exc:
            self.notice = (
                "Reload failed; showing last valid data. "
                + safe_text(str(exc), single_line=True)
            )
            self.notify(
                Text(str(exc)),
                title="Reload failed — previous data retained",
                severity="error",
                timeout=12,
            )
        else:
            self.tasks = tasks
            self.notice = "Reloaded successfully. Up/Down: select. Tab: details."
            self.rebuild_table()
        finally:
            self.loading = False
            self.update_chrome()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="JSON task file")
    parser.add_argument(
        "--no-tui",
        action="store_true",
        help="print every task and its complete details as plain text",
    )
    args = parser.parse_args(argv)

    try:
        tasks = load_tasks(args.path)
    except TaskFileError as exc:
        print(f"error: {safe_text(str(exc), single_line=True)}", file=sys.stderr)
        return 1

    if args.no_tui:
        try:
            if not tasks:
                print("No tasks.")
            for index, task in enumerate(tasks):
                if index:
                    print("\n" + "-" * 40)
                print(task_details(task, color=False).plain)
        except BrokenPipeError:
            return 0
        return 0

    if (
        not sys.stdin.isatty()
        or not sys.stdout.isatty()
        or os.environ.get("TERM") == "dumb"
    ):
        print(
            "error: an interactive terminal is required; use --no-tui "
            "for plain output",
            file=sys.stderr,
        )
        return 2

    app = TaskBoard(args.path, tasks)
    app.run()
    return app.return_code


if __name__ == "__main__":
    raise SystemExit(main())
```

File: tests/test_app.py
```python
import json
import tempfile
import unittest
from pathlib import Path

from textual.widgets import DataTable, Static

from app import TaskBoard, TaskFileError, load_tasks, task_details


def task(task_id=101, status="todo", **extra):
    return {
        "id": task_id,
        "title": "Investigate [red]literal markup[/red] 漢字",
        "status": status,
        "assignee": "priya",
        "due": "2026-12-02",
        **extra,
    }


class FileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "tasks.json"

    def write(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def test_valid_data_and_complete_details(self):
        self.write([task(description="Long\nmultiline detail")])
        tasks = load_tasks(self.path)
        details = task_details(tasks[0]).plain
        self.assertIn("[red]literal markup[/red]", details)
        self.assertIn("Long\nmultiline detail", details)

    def test_invalid_inputs_are_rejected(self):
        cases = [
            {},
            [None],
            [task(id=True)],
            [task(), task()],
            [task(status="blocked")],
            [task(due="2026-02-30")],
            [task(title=" ")],
            [{"id": 1}],
        ]
        for data in cases:
            with self.subTest(data=data):
                self.write(data)
                with self.assertRaises(TaskFileError):
                    load_tasks(self.path)

    def test_invalid_json_and_missing_file(self):
        self.path.write_text('{"broken":', encoding="utf-8")
        with self.assertRaises(TaskFileError):
            load_tasks(self.path)
        self.path.unlink()
        with self.assertRaises(TaskFileError):
            load_tasks(self.path)

    def test_empty_array_is_valid(self):
        self.write([])
        self.assertEqual(load_tasks(self.path), [])

    def test_duplicate_json_fields_are_rejected(self):
        self.path.write_text('[{"id":1,"id":2}]', encoding="utf-8")
        with self.assertRaises(TaskFileError):
            load_tasks(self.path)


class BoardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "tasks.json"
        self.write([task(101), task(102, "doing"), task(103, "done")])

    def write(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def board(self):
        return TaskBoard(self.path, load_tasks(self.path))

    async def test_navigation_filter_cycle_and_empty_filter(self):
        app = self.board()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            self.assertEqual(app.selected_id, 101)
            await pilot.press("down")
            self.assertEqual(app.selected_id, 102)

            for expected, selected in (
                ("todo", 101),
                ("doing", 102),
                ("done", 103),
                ("all", 103),
            ):
                await pilot.press("f")
                self.assertEqual(app.active_filter, expected)
                self.assertEqual(app.selected_id, selected)

            app.tasks = []
            app.rebuild_table()
            await pilot.pause()
            self.assertIsNone(app.selected_id)
            self.assertEqual(app.query_one(DataTable).row_count, 0)
            self.assertIn(
                "No tasks", str(app.query_one("#details", Static).content)
            )

    async def test_reload_preserves_selection_and_failed_reload_keeps_data(self):
        app = self.board()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("down")
            self.write([task(102, "doing", description="Updated")])
            await pilot.press("r")
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual(app.selected_id, 102)
            self.assertIn(
                "Updated", app.query_one("#details", Static).content.plain
            )

            self.path.write_text("invalid JSON", encoding="utf-8")
            await pilot.press("r")
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual([item.id for item in app.tasks], [102])
            self.assertIn("Reload failed", app.notice)

    async def test_responsive_floor(self):
        app = self.board()
        async with app.run_test(size=(80, 24)) as pilot:
            for size, too_small in (
                ((60, 24), False),
                ((60, 16), False),
                ((59, 16), True),
                ((80, 15), True),
                ((120, 40), False),
            ):
                await pilot.resize_terminal(*size)
                await pilot.pause()
                self.assertEqual(
                    app.query_one("#too-small").display, too_small
                )
                self.assertEqual(
                    app.query_one("#board").display, not too_small
                )

    async def test_quit(self):
        app = self.board()
        async with app.run_test() as pilot:
            await pilot.press("q")
            self.assertFalse(app.is_running)


if __name__ == "__main__":
    unittest.main()
```

File: README.md
```markdown
# Task Board

Requires Python 3.14.

## Run

    python -m pip install -r requirements.txt
    python app.py tasks.json

The board reads the file without modifying it.

## Controls

- Up/Down, Page Up/Page Down, Home/End: navigate the table.
- f: cycle all → todo → doing → done → all.
- r: reload tasks.json.
- Tab / Shift+Tab: move between the table and details.
- Arrow and paging keys scroll details when that panel has focus.
- q or Ctrl+C: quit.
- Ctrl+Z: suspend on supported Unix terminals.

Selection survives filtering and reloads when the selected ID remains
visible. Otherwise, the first matching task is selected.

A failed reload retains the last valid dataset and displays an error.
Fix the file and press r again.

## Data

The file must contain an array of objects with these required fields:

- id: unique integer.
- title: non-empty string.
- status: todo, doing, or done.
- assignee: non-empty string.
- due: valid date in YYYY-MM-DD format.

Additional fields appear in the details panel. File order is preserved.
Duplicate IDs, duplicate JSON fields, and invalid records reject the whole
load, preventing silent omissions. An empty array is valid.

## Terminal behavior

All five columns remain available at 80×24 and in a 60-column split.
Long table values truncate; complete values appear in the scrollable
details panel below. Below 60×16, a resize message replaces the board.

The table has no surrounding border. A single separator identifies the
details panel. Status uses text plus color: yellow todo, cyan doing,
green done. There are no repeated status icons.

Set NO_COLOR=1 to remove status colors. Status text remains explicit.
The interface requires no special fonts.

For linear, uncolored output, screen readers, or redirected output:

    python app.py tasks.json --no-tui

Startup errors go to stderr and return exit code 1. An unsuitable terminal
returns 2 with instructions to use --no-tui.

## Tests

No additional test dependencies are required:

    python -m unittest discover -s tests -v

Tests cover validation, literal markup, Unicode, navigation, filter cycling,
empty data, reload preservation, failed reloads, resizing, and quitting.

These tests were not executed in the authoring environment because Textual
was unavailable and the workspace was read-only.
```