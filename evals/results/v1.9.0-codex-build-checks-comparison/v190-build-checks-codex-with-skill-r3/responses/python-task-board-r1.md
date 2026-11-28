File: requirements.txt
```text
textual==8.2.8
```

File: app.py
```python
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any

from rich.text import Text
from textual import events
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
Task = dict[str, Any]


class TaskFileError(ValueError):
    """An actionable error in the input file."""


def reject_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON value {value}")


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field {key!r}")
        result[key] = value
    return result


def load_tasks(path: Path) -> list[Task]:
    try:
        with path.open(encoding="utf-8-sig") as stream:
            data = json.load(
                stream,
                parse_constant=reject_constant,
                object_pairs_hook=unique_object,
            )
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise TaskFileError(f"Cannot load {path}: {exc}") from exc

    if not isinstance(data, list):
        raise TaskFileError("The JSON root must be an array of tasks.")

    seen: set[int] = set()
    for index, task in enumerate(data, start=1):
        prefix = f"Task #{index}"
        if not isinstance(task, dict):
            raise TaskFileError(f"{prefix} must be an object.")

        task_id = task.get("id")
        if type(task_id) is not int:
            raise TaskFileError(f"{prefix}: id must be an integer.")
        if task_id in seen:
            raise TaskFileError(f"{prefix}: duplicate id {task_id}.")
        seen.add(task_id)

        for field in ("title", "assignee", "due"):
            value = task.get(field)
            if not isinstance(value, str) or not value.strip():
                raise TaskFileError(
                    f"{prefix}: {field} must be a non-empty string."
                )

        status = task.get("status")
        if not isinstance(status, str) or status not in FILTERS[1:]:
            raise TaskFileError(
                f"{prefix}: status must be todo, doing, or done."
            )

        due = task["due"]
        try:
            parsed = date.fromisoformat(due)
        except ValueError:
            parsed = None
        if parsed is None or parsed.isoformat() != due:
            raise TaskFileError(
                f"{prefix}: due must be a valid date in YYYY-MM-DD format."
            )

    return data


def filtered_tasks(tasks: list[Task], status: str) -> list[Task]:
    return [
        task for task in tasks
        if status == "all" or task["status"] == status
    ]


def table_text(value: Any) -> Text:
    # Keep file content literal, single-line, and free of terminal controls.
    text = str(value)
    text = "".join(
        " " if unicodedata.category(char).startswith("C") else char
        for char in text
    )
    return Text(text, no_wrap=True, overflow="ellipsis")


class TaskBoard(App):
    TITLE = "Task board"
    ENABLE_COMMAND_PALETTE = False

    CSS = """
    Screen {
        layout: vertical;
    }
    #heading {
        height: 1;
        padding: 0 1;
        text-style: bold;
        background: $panel;
    }
    #workspace {
        height: 1fr;
    }
    #summary {
        height: 2;
        padding: 0 1;
    }
    #tasks {
        height: 1fr;
    }
    #details-scroll {
        height: 8;
        border: solid $primary;
        padding: 0 1;
    }
    #details-scroll:focus {
        border: heavy $accent;
    }
    #details {
        height: auto;
    }
    #too-small {
        display: none;
        height: 1fr;
        content-align: center middle;
        padding: 1;
    }
    Screen.small #workspace {
        display: none;
    }
    Screen.small #too-small {
        display: block;
    }
    """

    BINDINGS = [
        Binding("f", "cycle_filter", "Filter"),
        Binding("escape", "clear_filter", "All", show=False),
        Binding("r", "reload", "Reload"),
        Binding("tab", "focus_next", "Next pane"),
        Binding("q", "quit", "Quit"),
        Binding("ctrl+c", "quit", show=False, priority=True),
        Binding("ctrl+z", "suspend_process", show=False),
    ]

    def __init__(self, path: Path, tasks: list[Task]) -> None:
        super().__init__()
        self.path = path
        self.tasks = tasks
        self.visible_tasks: list[Task] = []
        self.status_filter = "all"
        self.reload_error = ""
        self.reloading = False
        self.monochrome = "NO_COLOR" in os.environ
        self._ready = False
        self._table_width = 0

    def compose(self) -> ComposeResult:
        yield Static("TASK BOARD", id="heading")
        with Vertical(id="workspace"):
            yield Static(id="summary", markup=False)
            yield DataTable(
                id="tasks",
                cursor_type="row",
                zebra_stripes=True,
                show_row_labels=False,
                cell_padding=1,
            )
            with VerticalScroll(id="details-scroll", can_focus=True):
                yield Static(id="details", markup=False)
        yield Static(
            "Terminal too small.\n"
            "Resize to at least 60 columns × 18 rows.\n"
            "Q or Ctrl+C quits.",
            id="too-small",
        )
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#details-scroll").border_title = "Task details"
        self._ready = True
        self.update_size()
        self.populate()
        self.query_one("#tasks", DataTable).focus()

    def on_resize(self, event: events.Resize) -> None:
        if self._ready:
            previous_width = self._table_width
            self.update_size()
            if previous_width != self._table_width:
                self.populate()

    def update_size(self) -> None:
        self.screen.set_class(
            self.size.width < 60 or self.size.height < 18, "small"
        )
        self._table_width = self.size.width

    def selected_task(self) -> Task | None:
        table = self.query_one("#tasks", DataTable)
        row = table.cursor_row
        if 0 <= row < len(self.visible_tasks):
            return self.visible_tasks[row]
        return None

    def populate(self) -> None:
        table = self.query_one("#tasks", DataTable)
        previous = self.selected_task()
        previous_id = previous["id"] if previous else None
        previous_row = table.cursor_row

        self.visible_tasks = filtered_tasks(self.tasks, self.status_filter)
        table.clear(columns=True)
        title_width = max(12, min(60, self._table_width - 45))
        for label, width in (
            ("ID", 6),
            ("Title", title_width),
            ("Status", 5),
            ("Assignee", 10),
            ("Due", 10),
        ):
            table.add_column(label, width=width)

        for task in self.visible_tasks:
            status = Text(
                task["status"],
                style=None if self.monochrome
                else STATUS_STYLES[task["status"]],
            )
            table.add_row(
                table_text(task["id"]),
                table_text(task["title"]),
                status,
                table_text(task["assignee"]),
                table_text(task["due"]),
                key=str(task["id"]),
            )

        if self.visible_tasks:
            target = next(
                (
                    index for index, task in enumerate(self.visible_tasks)
                    if task["id"] == previous_id
                ),
                min(previous_row, len(self.visible_tasks) - 1),
            )
            table.move_cursor(row=max(0, target), column=0, animate=False)

        self.update_summary()
        self.update_details()

    def update_summary(self) -> None:
        first = (
            f"Filter: {self.status_filter}  |  "
            f"{len(self.visible_tasks)}/{len(self.tasks)} tasks"
        )
        if self.reloading:
            second = "Reloading..."
        elif self.reload_error:
            second = f"STALE: {self.reload_error}  |  R retries"
        else:
            second = "Arrows/PgUp/PgDn: navigate  |  Tab: scroll details"
        self.query_one("#summary", Static).update(Text(f"{first}\n{second}"))

    def update_details(self) -> None:
        task = self.selected_task()
        if task is None:
            message = (
                "No tasks in this file."
                if not self.tasks
                else f"No {self.status_filter} tasks. Press F to change filter."
            )
            content = Text(message)
        else:
            # JSON preserves every field, including additional nested details.
            # Escaped control characters cannot alter the terminal display.
            content = Text(json.dumps(task, indent=2, ensure_ascii=True))
        self.query_one("#details", Static).update(content)
        self.query_one("#details-scroll", VerticalScroll).scroll_home(
            animate=False
        )

    def on_data_table_row_highlighted(
        self, event: DataTable.RowHighlighted
    ) -> None:
        # Read the current cursor: queued events from a rebuild may be stale.
        if self._ready:
            self.update_details()

    def action_cycle_filter(self) -> None:
        index = FILTERS.index(self.status_filter)
        self.status_filter = FILTERS[(index + 1) % len(FILTERS)]
        self.populate()

    def action_clear_filter(self) -> None:
        if self.status_filter != "all":
            self.status_filter = "all"
            self.populate()

    async def action_reload(self) -> None:
        if self.reloading:
            return
        self.reloading = True
        self.update_summary()
        try:
            tasks = await asyncio.to_thread(load_tasks, self.path)
        except TaskFileError as exc:
            self.reload_error = str(exc)
        else:
            self.tasks = tasks
            self.reload_error = ""
            self.populate()
        finally:
            self.reloading = False
            self.update_summary()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Browse a JSON task board. F cycles the status filter."
    )
    parser.add_argument("path", type=Path, help="Path to tasks.json")
    parser.add_argument(
        "--no-tui",
        action="store_true",
        help="Print validated JSON and exit; also used when output is redirected.",
    )
    parser.add_argument(
        "--no-mouse", action="store_true", help="Disable mouse capture."
    )
    args = parser.parse_args()

    try:
        tasks = load_tasks(args.path)
    except TaskFileError as exc:
        parser.error(str(exc))

    if args.no_tui or not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(json.dumps(tasks, indent=2, ensure_ascii=True))
        return 0

    app = TaskBoard(args.path, tasks)
    app.run(mouse=not args.no_mouse)
    return app.return_code


if __name__ == "__main__":
    sys.exit(main())
```

File: tests/test_app.py
```python
import json
import tempfile
import unittest
from pathlib import Path

from textual.widgets import DataTable, Static

from app import TaskBoard, TaskFileError, filtered_tasks, load_tasks


def task(task_id=1, status="todo", **extra):
    return {
        "id": task_id,
        "title": "Ship [literal] 日本語",
        "status": status,
        "assignee": "priya",
        "due": "2026-12-02",
        **extra,
    }


class LoadingTests(unittest.TestCase):
    def load(self, data):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            return load_tasks(path)

    def test_preserves_extra_details(self):
        source = [task(description="Full details", labels=["ops"])]
        self.assertEqual(self.load(source), source)

    def test_empty_file_array(self):
        self.assertEqual(self.load([]), [])

    def test_invalid_inputs(self):
        cases = [
            {},
            [None],
            [task(), task()],
            [task(True)],
            [task(status="blocked")],
            [task(title=" ")],
            [task(assignee=None)],
            [task(due="2026-02-30")],
            [task(due="20261202")],
        ]
        for value in cases:
            with self.subTest(value=value):
                with self.assertRaises(TaskFileError):
                    self.load(value)

    def test_malformed_json_and_duplicate_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            for content in ("[", '[{"id":1,"id":2}]', "[NaN]"):
                path.write_text(content, encoding="utf-8")
                with self.assertRaises(TaskFileError):
                    load_tasks(path)

    def test_filters_keep_file_order(self):
        tasks = [task(3), task(1, "doing"), task(2)]
        self.assertEqual(filtered_tasks(tasks, "todo"), [tasks[0], tasks[2]])
        self.assertEqual(filtered_tasks(tasks, "all"), tasks)


class BoardTests(unittest.IsolatedAsyncioTestCase):
    async def test_navigation_filter_empty_and_resize(self):
        app = TaskBoard(Path("unused.json"), [task(1), task(2, "doing")])
        async with app.run_test(size=(80, 24)) as pilot:
            table = app.query_one("#tasks", DataTable)
            self.assertEqual(table.row_count, 2)
            self.assertEqual(app.selected_task()["id"], 1)

            await pilot.press("down")
            await pilot.pause()
            self.assertEqual(app.selected_task()["id"], 2)
            self.assertIn(
                '"id": 2', str(app.query_one("#details", Static).content)
            )

            await pilot.press("f")
            await pilot.pause()
            self.assertEqual(app.status_filter, "todo")
            self.assertEqual(app.selected_task()["id"], 1)

            await pilot.press("f", "f")
            await pilot.pause()
            self.assertEqual(app.status_filter, "done")
            self.assertEqual(table.row_count, 0)
            self.assertIsNone(app.selected_task())
            self.assertIn(
                "No done tasks", str(app.query_one("#details", Static).content)
            )

            await pilot.press("escape")
            await pilot.pause()
            self.assertEqual(table.row_count, 2)

            await pilot.resize_terminal(60, 24)
            await pilot.pause()
            self.assertFalse(app.screen.has_class("small"))

            await pilot.resize_terminal(59, 17)
            await pilot.pause()
            self.assertTrue(app.screen.has_class("small"))

            await pilot.resize_terminal(80, 24)
            await pilot.pause()
            self.assertFalse(app.screen.has_class("small"))
            self.assertEqual(table.row_count, 2)

    async def test_failed_reload_retains_last_good_tasks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            path.write_text("broken JSON", encoding="utf-8")
            app = TaskBoard(path, [task()])
            async with app.run_test() as pilot:
                await app.action_reload()
                await pilot.pause()
                self.assertTrue(app.reload_error)
                self.assertEqual(app.tasks, [task()])
                self.assertEqual(
                    app.query_one("#tasks", DataTable).row_count, 1
                )

    async def test_ctrl_c_exits(self):
        app = TaskBoard(Path("unused.json"), [])
        async with app.run_test() as pilot:
            await pilot.press("ctrl+c")
            await pilot.pause()
        self.assertEqual(app.return_code, 0)


if __name__ == "__main__":
    unittest.main()
```

File: README.md
```markdown
# Task board

Requires Python 3.14.

    python -m pip install -r requirements.txt
    python app.py tasks.json

The board reads your file without modifying it. Tasks retain their file order.
Additional JSON fields appear in the details panel.

## Controls

- Up/Down, PageUp/PageDown, Home/End: navigate the table.
- F: cycle all → todo → doing → done → all.
- Escape: return to all tasks.
- Tab / Shift+Tab: move between the table and scrollable details.
- Arrow keys and PageUp/PageDown scroll details when that panel has focus.
- R: reload the file.
- Q or Ctrl+C: quit.
- Ctrl+Z: suspend on supported Unix terminals.

Reload preserves the highlighted task by ID when possible. If loading fails,
the last successful data remains visible with a persistent STALE message.
Fix the file and press R again.

## Input

The root must be an array. Each task requires:

- A unique integer `id`.
- Non-empty string `title` and `assignee`.
- A `status` of `todo`, `doing`, or `done`.
- A valid `due` date formatted as `YYYY-MM-DD`.

Invalid input produces a diagnostic on stderr and exit status 2 before
the full-screen interface opens. Duplicate JSON fields are rejected.

## Terminal behavior

At 80×24 and 60×24, the table stays above the details panel. Long table
values truncate; the details panel contains every field without truncation.
The minimum terminal size is 60×18. Smaller terminals show a resize message.

The layout uses one border around details, no nested borders, and no repeated
row markers. Status text carries meaning alongside yellow, cyan, and green.
Set `NO_COLOR=1` to disable the added status colors.

For linear output suitable for scripts or accessibility tools:

    python app.py tasks.json --no-tui

This prints all validated tasks as JSON and exits. Redirected output or
non-interactive input selects this mode automatically.

Use `--no-mouse` to disable mouse capture and allow ordinary terminal selection.

## Tests

    python -m unittest discover -s tests -v

Tests cover validation, filtering, navigation, details synchronization,
empty results, resizing, failed reloads, and Ctrl+C.

The tests have not been executed in the read-only authoring environment.
```
