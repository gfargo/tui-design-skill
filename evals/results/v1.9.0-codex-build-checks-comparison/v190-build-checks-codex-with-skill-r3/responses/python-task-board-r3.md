File: requirements.txt
```text
textual==8.2.8
```

File: app.py
```python
"""A read-only task board for Python 3.14 and Textual 8."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.widgets import DataTable, Footer, Header, Static


STATUSES = ("todo", "doing", "done")
FILTERS = ("all", *STATUSES)
STATUS_STYLES = {
    "todo": "yellow",
    "doing": "cyan",
    "done": "green",
}
REQUIRED_FIELDS = ("id", "title", "status", "assignee", "due")
MIN_WIDTH = 60
MIN_HEIGHT = 18


class TaskFileError(ValueError):
    """An actionable input error that is safe to show to the user."""


def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise TaskFileError(f"Duplicate JSON property: {key!r}.")
        result[key] = value
    return result


def reject_constant(value: str) -> None:
    raise TaskFileError(f"{value} is not a valid JSON value.")


@dataclass(frozen=True)
class Task:
    id: int
    title: str
    status: str
    assignee: str
    due: str
    fields: dict[str, Any]


def parse_tasks(source: str) -> list[Task]:
    try:
        data = json.loads(
            source,
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=reject_constant,
        )
    except json.JSONDecodeError as exc:
        raise TaskFileError(
            f"Invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}."
        ) from exc
    except RecursionError as exc:
        raise TaskFileError("JSON nesting is too deep.") from exc

    if not isinstance(data, list):
        raise TaskFileError("The top-level JSON value must be an array of tasks.")

    tasks: list[Task] = []
    seen: set[int] = set()
    for index, item in enumerate(data, start=1):
        prefix = f"Task {index}"
        if not isinstance(item, dict):
            raise TaskFileError(f"{prefix} must be a JSON object.")

        missing = [field for field in REQUIRED_FIELDS if field not in item]
        if missing:
            raise TaskFileError(f"{prefix} is missing: {', '.join(missing)}.")

        # bool is an int subclass, but true/false are not valid task IDs.
        if type(item["id"]) is not int:
            raise TaskFileError(f"{prefix}: id must be an integer.")
        if item["id"] in seen:
            raise TaskFileError(f"{prefix}: duplicate id {item['id']}.")
        seen.add(item["id"])

        for field in ("title", "status", "assignee", "due"):
            value = item[field]
            if not isinstance(value, str) or not value.strip():
                raise TaskFileError(
                    f"{prefix}: {field} must be a nonempty string."
                )

        if item["status"] not in STATUSES:
            raise TaskFileError(
                f"{prefix}: status must be todo, doing, or done."
            )

        try:
            parsed_due = date.fromisoformat(item["due"])
        except ValueError as exc:
            raise TaskFileError(
                f"{prefix}: due must be a real date in YYYY-MM-DD format."
            ) from exc
        if parsed_due.isoformat() != item["due"]:
            raise TaskFileError(
                f"{prefix}: due must use YYYY-MM-DD format."
            )

        tasks.append(
            Task(
                id=item["id"],
                title=item["title"],
                status=item["status"],
                assignee=item["assignee"],
                due=item["due"],
                fields=dict(item),
            )
        )
    return tasks


def load_tasks(path: Path) -> list[Task]:
    try:
        source = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise TaskFileError(f"Cannot read {path}: {exc}") from exc
    return parse_tasks(source)


def safe_text(value: str, *, multiline: bool = False) -> str:
    """Make terminal controls visible without interpreting markup or escapes."""
    result: list[str] = []
    for char in value:
        if multiline and char == "\n":
            result.append(char)
        elif (
            unicodedata.category(char) in {"Cc", "Cs"}
            or unicodedata.bidirectional(char)
            in {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}
        ):
            result.append(f"\\u{ord(char):04x}")
        else:
            result.append(char)
    return "".join(result)


@dataclass
class BoardState:
    tasks: list[Task]
    status_filter: str = "all"
    selected_id: int | None = None

    @property
    def visible_tasks(self) -> list[Task]:
        return [
            task
            for task in self.tasks
            if self.status_filter == "all" or task.status == self.status_filter
        ]

    def reconcile_selection(self) -> list[Task]:
        visible = self.visible_tasks
        if not any(task.id == self.selected_id for task in visible):
            self.selected_id = visible[0].id if visible else None
        return visible

    def cycle_filter(self) -> None:
        index = FILTERS.index(self.status_filter)
        self.status_filter = FILTERS[(index + 1) % len(FILTERS)]
        self.reconcile_selection()

    def replace_tasks(self, tasks: list[Task]) -> None:
        self.tasks = tasks
        self.reconcile_selection()


class DetailsPane(VerticalScroll):
    can_focus = True


class TaskBoard(App[None]):
    TITLE = "Task board"
    ENABLE_COMMAND_PALETTE = False

    BINDINGS = [
        Binding("f", "cycle_filter", "Filter"),
        Binding("r", "reload_tasks", "Reload"),
        Binding("q", "quit", "Quit"),
        Binding("ctrl+c", "quit", show=False, priority=True),
        Binding("ctrl+z", "suspend_process", show=False, priority=True),
    ]

    CSS = """
    Screen {
        layout: vertical;
    }

    #workspace {
        height: 1fr;
    }

    #summary {
        height: 2;
        padding: 0 1;
        background: $panel;
    }

    #tasks {
        height: 1fr;
        min-height: 5;
    }

    #empty {
        display: none;
        height: 1fr;
        padding: 1 2;
        color: $text-muted;
    }

    #details {
        height: 40%;
        min-height: 6;
        padding: 0 1;
        border-top: solid $primary;
    }

    #details:focus {
        border-top: solid $accent;
    }

    #details-heading {
        height: 1;
        text-style: bold;
        color: $text-muted;
    }

    #detail-text {
        height: auto;
    }

    #small {
        display: none;
        height: 1fr;
        padding: 1 2;
    }

    Screen.too-small #workspace {
        display: none;
    }

    Screen.too-small #small {
        display: block;
    }
    """

    def __init__(self, path: Path, tasks: list[Task]) -> None:
        super().__init__()
        self.path = path
        self.state = BoardState(tasks)
        self.rows_by_key: dict[str, Task] = {}
        self.reloading = False
        self.reload_failed = False
        if os.environ.get("NO_COLOR"):
            self.console.no_color = True

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        with Vertical(id="workspace"):
            yield Static(id="summary", markup=False)
            yield DataTable(
                id="tasks",
                cursor_type="row",
                zebra_stripes=True,
                show_row_labels=False,
            )
            yield Static(id="empty", markup=False)
            with DetailsPane(id="details"):
                yield Static(
                    "TASK DETAILS  |  Tab to focus; arrows/PgUp/PgDn to scroll",
                    id="details-heading",
                    markup=False,
                )
                yield Static(id="detail-text", markup=False)
        yield Static(
            "Terminal too small.\n"
            "Use at least 60 columns x 18 rows.\n"
            "f: filter   r: reload   q / Ctrl+C: quit",
            id="small",
            markup=False,
        )
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#tasks", DataTable)
        # Bounded column widths keep huge titles from expanding the table.
        # Textual measures cell widths and provides horizontal scrolling.
        for label, width in (
            ("ID", 8),
            ("Title", 38),
            ("Status", 7),
            ("Assignee", 14),
            ("Due", 10),
        ):
            table.add_column(label, width=width)
        self.refresh_board()
        self.apply_size(self.size.width, self.size.height)
        table.focus()

    def on_resize(self, event: events.Resize) -> None:
        self.apply_size(event.size.width, event.size.height)

    def apply_size(self, width: int, height: int) -> None:
        self.screen.set_class(
            width < MIN_WIDTH or height < MIN_HEIGHT, "too-small"
        )

    def status_text(self, status: str) -> Text:
        return Text(status, style=STATUS_STYLES[status])

    def update_summary(self) -> None:
        count = len(self.rows_by_key)
        suffix = ""
        if self.reloading:
            suffix = " | Reloading..."
        elif self.reload_failed:
            suffix = " | Reload failed; previous data retained. r retries."

        summary = Text(
            f"Filter: {self.state.status_filter} | "
            f"{count}/{len(self.state.tasks)} tasks{suffix}\n"
            f"{safe_text(str(self.path))}",
            no_wrap=True,
            overflow="ellipsis",
        )
        self.query_one("#summary", Static).update(summary)

    def refresh_board(self) -> None:
        visible = self.state.reconcile_selection()
        self.rows_by_key = {str(task.id): task for task in visible}
        table = self.query_one("#tasks", DataTable)

        # Prevent programmatic cursor changes from replacing the preserved
        # selection with a transient row while the table is being rebuilt.
        with table.prevent(DataTable.RowHighlighted):
            table.clear()
            for task in visible:
                table.add_row(
                    Text(str(task.id)),
                    Text(safe_text(task.title), no_wrap=True, overflow="ellipsis"),
                    self.status_text(task.status),
                    Text(
                        safe_text(task.assignee),
                        no_wrap=True,
                        overflow="ellipsis",
                    ),
                    Text(task.due),
                    key=str(task.id),
                )
            if visible:
                row = next(
                    index
                    for index, task in enumerate(visible)
                    if task.id == self.state.selected_id
                )
                table.move_cursor(row=row, column=0, animate=False)

        empty = self.query_one("#empty", Static)
        empty.display = not visible
        table.display = bool(visible)
        empty.update(
            "No tasks in this file. Edit the JSON file, then press r to reload."
            if not self.state.tasks
            else f"No {self.state.status_filter} tasks. Press f to change filter."
        )

        if not visible and self.focused is table:
            self.query_one("#details", DetailsPane).focus()
        elif visible and self.focused is None:
            table.focus()

        self.update_summary()
        self.show_details()

    def show_details(self) -> None:
        task = self.rows_by_key.get(str(self.state.selected_id))
        if task is None:
            detail = Text("No task selected.")
        else:
            detail = Text()
            for label, value in (
                ("ID", str(task.id)),
                ("Title", safe_text(task.title)),
                ("Status", task.status),
                ("Assignee", safe_text(task.assignee)),
                ("Due", task.due),
            ):
                detail.append(f"{label}: ", style="bold")
                if label == "Status":
                    detail.append(self.status_text(value))
                else:
                    detail.append(value)
                detail.append("\n")

            extras = {
                key: value
                for key, value in task.fields.items()
                if key not in REQUIRED_FIELDS
            }
            if extras:
                detail.append("\nAdditional fields\n", style="bold")
                detail.append(
                    safe_text(
                        json.dumps(extras, ensure_ascii=False, indent=2),
                        multiline=True,
                    )
                )

        self.query_one("#detail-text", Static).update(detail)
        self.query_one("#details", DetailsPane).scroll_home(animate=False)

    def on_data_table_row_highlighted(
        self, event: DataTable.RowHighlighted
    ) -> None:
        task = self.rows_by_key.get(event.row_key.value)
        if task is not None:
            self.state.selected_id = task.id
            self.show_details()

    def action_cycle_filter(self) -> None:
        self.state.cycle_filter()
        self.refresh_board()

    async def action_reload_tasks(self) -> None:
        if self.reloading:
            return

        self.reloading = True
        self.update_summary()
        try:
            # File I/O and JSON validation run outside the UI event loop.
            tasks = await asyncio.to_thread(load_tasks, self.path)
        except TaskFileError as exc:
            self.reload_failed = True
            self.notify(
                Text(safe_text(str(exc))),
                title="Reload failed",
                severity="error",
                timeout=10,
            )
        else:
            self.reload_failed = False
            self.state.replace_tasks(tasks)
            self.refresh_board()
        finally:
            self.reloading = False
            self.update_summary()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Browse a JSON task file in a read-only task board.",
        allow_abbrev=False,
    )
    parser.add_argument("tasks", type=Path, help="Path to the task JSON file")
    parser.add_argument(
        "--no-tui",
        action="store_true",
        help="Print validated tasks as JSON without opening the terminal UI",
    )
    args = parser.parse_args(argv)

    try:
        tasks = load_tasks(args.tasks)
    except TaskFileError as exc:
        print(f"error: {safe_text(str(exc))}", file=sys.stderr)
        return 1

    plain = (
        args.no_tui
        or not sys.stdin.isatty()
        or not sys.stdout.isatty()
        or os.environ.get("TERM") == "dumb"
    )
    if plain:
        try:
            # ASCII escaping makes this safe for redirected streams and
            # terminals with limited encodings, while retaining all values.
            print(json.dumps([task.fields for task in tasks], indent=2))
        except BrokenPipeError:
            # Avoid another BrokenPipeError during interpreter shutdown.
            sys.stdout = open(os.devnull, "w")
        return 0

    app = TaskBoard(args.tasks, tasks)
    app.run()
    return app.return_code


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

from app import BoardState, TaskBoard, TaskFileError, parse_tasks, safe_text


def task(task_id=101, status="todo", **extra):
    return {
        "id": task_id,
        "title": f"Task {task_id}",
        "status": status,
        "assignee": "priya",
        "due": "2026-12-02",
        **extra,
    }


def parsed(*items):
    return parse_tasks(json.dumps(items))


class ValidationTests(unittest.TestCase):
    def test_preserves_unicode_literal_markup_and_extra_fields(self):
        item = task(
            title="[bold]修复 e\u0301 👩‍💻[/bold]",
            description="First line\nSecond line",
            metadata={"priority": 1},
        )
        result = parsed(item)[0]
        self.assertEqual(result.title, item["title"])
        self.assertEqual(result.fields, item)

    def test_invalid_documents(self):
        valid = task()
        cases = [
            "{}",
            "[null]",
            json.dumps([{**valid, "id": True}]),
            json.dumps([{**valid, "status": "blocked"}]),
            json.dumps([{**valid, "due": "2026-02-30"}]),
            json.dumps([{**valid, "due": "20261202"}]),
            json.dumps([{**valid, "title": ""}]),
            json.dumps([{**valid, "assignee": None}]),
            json.dumps([{k: v for k, v in valid.items() if k != "due"}]),
            json.dumps([valid, valid]),
            '[{"id": 1, "id": 2}]',
            '[{"extra": NaN}]',
            "[",
        ]
        for source in cases:
            with self.subTest(source=source):
                with self.assertRaises(TaskFileError):
                    parse_tasks(source)

    def test_empty_file_contents_array(self):
        self.assertEqual(parse_tasks("[]"), [])

    def test_terminal_controls_are_visible(self):
        self.assertEqual(safe_text("\x1b[31m\n"), "\\u001b[31m\\u000a")


class StateTests(unittest.TestCase):
    def test_filter_cycle_and_selection(self):
        state = BoardState(
            parsed(task(1, "todo"), task(2, "doing"), task(3, "done")),
            selected_id=2,
        )
        state.cycle_filter()
        self.assertEqual(state.status_filter, "todo")
        self.assertEqual(state.selected_id, 1)

        state.cycle_filter()
        self.assertEqual(state.selected_id, 2)
        state.cycle_filter()
        self.assertEqual(state.selected_id, 3)
        state.cycle_filter()
        self.assertEqual(state.status_filter, "all")
        self.assertEqual(state.selected_id, 3)

    def test_reload_preserves_id_after_reordering(self):
        state = BoardState(parsed(task(1), task(2)), selected_id=2)
        state.replace_tasks(parsed(task(2), task(1)))
        self.assertEqual(state.selected_id, 2)
        state.replace_tasks(parsed(task(1)))
        self.assertEqual(state.selected_id, 1)
        state.replace_tasks([])
        self.assertIsNone(state.selected_id)


class BoardTests(unittest.IsolatedAsyncioTestCase):
    async def test_navigation_filter_empty_and_resize(self):
        app = TaskBoard(
            Path("tasks.json"),
            parsed(
                task(1, "todo", title="[bold]Literal 修复[/bold]"),
                task(2, "doing"),
            ),
        )
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            table = app.query_one("#tasks", DataTable)
            self.assertEqual(table.row_count, 2)
            self.assertEqual(app.state.selected_id, 1)
            details = app.query_one("#detail-text", Static)
            self.assertIn("[bold]Literal 修复[/bold]", str(details.content))

            await pilot.press("down")
            await pilot.pause()
            self.assertEqual(app.state.selected_id, 2)

            await pilot.press("f")
            await pilot.pause()
            self.assertEqual(app.state.status_filter, "todo")
            self.assertEqual(app.state.selected_id, 1)
            self.assertEqual(table.row_count, 1)

            await pilot.press("f", "f")
            await pilot.pause()
            self.assertEqual(app.state.status_filter, "done")
            self.assertEqual(table.row_count, 0)
            self.assertIsNone(app.state.selected_id)
            self.assertEqual(str(details.content), "No task selected.")

            await pilot.resize_terminal(60, 24)
            await pilot.pause()
            self.assertFalse(app.screen.has_class("too-small"))
            await pilot.resize_terminal(59, 17)
            await pilot.pause()
            self.assertTrue(app.screen.has_class("too-small"))
            await pilot.resize_terminal(80, 24)
            await pilot.press("f")
            await pilot.pause()
            self.assertEqual(table.row_count, 2)

            await pilot.press("ctrl+c")

    async def test_reload_failure_retains_data_then_recovers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            initial = parsed(task(1), task(2))
            app = TaskBoard(path, initial)

            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.press("down")
                await pilot.pause()
                self.assertEqual(app.state.selected_id, 2)

                path.write_text("{broken", encoding="utf-8")
                await app.action_reload_tasks()
                await pilot.pause()
                self.assertTrue(app.reload_failed)
                self.assertEqual(app.state.tasks, initial)
                self.assertEqual(app.state.selected_id, 2)

                path.write_text(
                    json.dumps([task(2, title="Updated"), task(1)]),
                    encoding="utf-8",
                )
                await app.action_reload_tasks()
                await pilot.pause()
                self.assertFalse(app.reload_failed)
                self.assertEqual(app.state.selected_id, 2)
                self.assertIn(
                    "Updated",
                    str(app.query_one("#detail-text", Static).content),
                )

    async def test_empty_dataset(self):
        app = TaskBoard(Path("tasks.json"), [])
        async with app.run_test(size=(60, 18)) as pilot:
            await pilot.pause()
            self.assertEqual(app.query_one("#tasks", DataTable).row_count, 0)
            self.assertTrue(app.query_one("#empty", Static).display)
            await pilot.press("f", "f", "f", "f")
            await pilot.pause()
            self.assertEqual(app.state.status_filter, "all")
            self.assertIsNone(app.state.selected_id)


if __name__ == "__main__":
    unittest.main()
```

File: README.md
```markdown
# Task board

A read-only Python 3.14 application using Textual 8. Tasks stay in file order.
The application never modifies your JSON file.

## Install and run

From the project root:

    python -m venv .venv

Activate the environment:

    source .venv/bin/activate

On Windows:

    .venv\Scripts\activate

Then:

    python -m pip install -r requirements.txt
    python app.py tasks.json

## Controls

| Key | Action |
| --- | --- |
| Up / Down | Highlight a task |
| Left / Right | Scroll the table horizontally |
| Page Up / Page Down | Move through the focused table or details pane |
| Tab / Shift+Tab | Move focus between table and details |
| f | Cycle all → todo → doing → done → all |
| r | Reload tasks from disk |
| q / Ctrl+C | Quit |
| Ctrl+Z | Suspend on supported Unix terminals |

Mouse selection and scrolling are supported.

Status text is yellow for todo, cyan for doing, and green for done.
The text labels also identify statuses without color. Set NO_COLOR=1
to suppress colors.

Full field values appear below the table. Additional JSON properties are
included in the details pane. Markup in task text is displayed literally;
terminal control characters are shown as escaped text.

Selection is preserved by task ID across filtering and reloads when that
task remains visible. Otherwise, the first visible task is selected.
An empty result clears the details.

Reloads run outside the UI event loop. An invalid replacement file leaves
the previous tasks visible and displays an error. Fix the file and press r
again. Reloading is manual.

## Input contract

The file must be UTF-8 JSON containing an array of objects. A UTF-8 BOM is
accepted. Each task requires:

- id: a unique integer
- title: a nonempty string
- status: exactly todo, doing, or done
- assignee: a nonempty string
- due: a real calendar date formatted YYYY-MM-DD

Additional fields are preserved. Duplicate JSON properties, duplicate IDs,
missing fields, and invalid values are rejected. An empty array is valid.

Startup input failures print an error to stderr and exit with code 1.
Argument errors exit with code 2. Successful runs exit with code 0.

## Plain output

For scripts, redirected output, or a linear accessible view:

    python app.py tasks.json --no-tui

This prints all validated tasks as JSON, including additional fields.
Plain output is automatic when stdin or stdout is not a terminal, or when
TERM=dumb. It contains no terminal escape sequences.

## Layout

At 80×24 and wider, the table occupies the upper area and the scrollable
details pane sits below it:

    Task board
    Filter: all | 10/10 tasks
    tasks.json
    ID       Title                    Status  Assignee   Due
    101      Rotate staging TLS...    doing   priya      ...
    ...
    --------------------------------------------------------
    TASK DETAILS
    ID: 101
    Title: Rotate staging TLS certificates
    Status: doing
    Assignee: priya
    Due: 2026-12-02
    f Filter   r Reload   q Quit

At 60 columns, the same stacked layout remains:

    Task board
    Filter: all | 10/10 tasks
    tasks.json
    ID       Title                         Status ...
    101      Rotate staging TLS...         doing  ...
    < horizontally scroll for assignee and due >
    --------------------------------------------------
    TASK DETAILS
    ID: 101
    Title: Rotate staging TLS certificates
    ...
    f Filter   r Reload   q Quit

Columns have bounded widths; long values are truncated in the table and
wrap in details. Horizontal scrolling exposes columns outside the viewport.
There is one separator between table and details, with no nested borders
or repeated row markers.

Below 60 columns or 18 rows, an explicit terminal-too-small message replaces
the content. Filter, reload, and quit remain available. Resizing restores
the board without discarding its state.

## Tests

The tests use unittest and Textual's headless Pilot harness; no additional
test dependencies are required:

    python -m unittest -v

They cover validation, Unicode and literal markup, filter transitions,
selection preservation, keyboard navigation, empty states, resizing, and
reload failure/recovery.

The tests have not been executed in the authoring environment: it lacks
Textual and Python 3.14, and filesystem access is read-only.
```