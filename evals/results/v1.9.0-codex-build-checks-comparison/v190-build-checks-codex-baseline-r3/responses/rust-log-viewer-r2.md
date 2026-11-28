File: Cargo.toml
```toml
[package]
name = "logview"
version = "0.1.0"
edition = "2024"
publish = false

[dependencies]
ratatui = "0.30"
crossterm = "0.29"
ctrlc = { version = "3.4", features = ["termination"] }
```

File: src/main.rs
```rust
use std::{
    env,
    ffi::OsStr,
    fs::File,
    io::{self, BufRead, BufReader, IsTerminal},
    path::Path,
    process::ExitCode,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::Duration,
};

use crossterm::event::{self, Event, KeyCode, KeyEventKind, KeyModifiers};
use ratatui::{
    DefaultTerminal, Frame,
    layout::{Constraint, Layout},
    style::{Color, Modifier, Style},
    widgets::{List, ListItem, Paragraph},
};

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum Level {
    Debug,
    Info,
    Warn,
    Error,
}

impl Level {
    fn parse(line: &str) -> Self {
        // Read the level field, never level-like words in the message.
        match line.split_whitespace().nth(1) {
            Some("DEBUG") => Self::Debug,
            Some("WARN") => Self::Warn,
            Some("ERROR") => Self::Error,
            _ => Self::Info,
        }
    }

    fn next(self) -> Self {
        match self {
            Self::Debug => Self::Info,
            Self::Info => Self::Warn,
            Self::Warn => Self::Error,
            Self::Error => Self::Debug,
        }
    }

    fn label(self) -> &'static str {
        match self {
            Self::Debug => "DEBUG",
            Self::Info => "INFO",
            Self::Warn => "WARN",
            Self::Error => "ERROR",
        }
    }

    fn style(self) -> Style {
        match self {
            Self::Debug => Style::default().add_modifier(Modifier::DIM),
            Self::Info => Style::default(),
            Self::Warn => Style::default().fg(Color::Yellow),
            Self::Error => Style::default().fg(Color::Red),
        }
    }
}

struct Entry {
    text: String,
    level: Level,
}

// Escape terminal control characters rather than allowing log content to
// issue terminal commands. Expand tabs for predictable one-row rendering.
fn display_text(text: &str) -> String {
    let mut output = String::with_capacity(text.len());
    for ch in text.chars() {
        match ch {
            '\t' => output.push_str("    "),
            ch if ch.is_control() => output.extend(ch.escape_default()),
            ch => output.push(ch),
        }
    }
    output
}

fn load(path: &Path) -> io::Result<Vec<Entry>> {
    let mut reader = BufReader::new(File::open(path)?);
    let mut entries = Vec::new();
    let mut bytes = Vec::new();

    loop {
        bytes.clear();
        if reader.read_until(b'\n', &mut bytes)? == 0 {
            break;
        }

        if bytes.last() == Some(&b'\n') {
            bytes.pop();
            if bytes.last() == Some(&b'\r') {
                bytes.pop();
            }
        }

        // A damaged UTF-8 sequence should not make an otherwise useful log
        // impossible to inspect.
        let text = String::from_utf8_lossy(&bytes);
        entries.push(Entry {
            level: Level::parse(&text),
            text: display_text(&text),
        });
    }

    Ok(entries)
}

struct App {
    entries: Vec<Entry>,
    matches: Vec<usize>,
    minimum: Level,
    top: usize,
    rows: usize,
}

impl App {
    fn new(entries: Vec<Entry>) -> Self {
        let matches = (0..entries.len()).collect();
        Self {
            entries,
            matches,
            minimum: Level::Debug,
            top: 0,
            rows: 0,
        }
    }

    fn max_top(&self) -> usize {
        self.matches.len().saturating_sub(self.rows.max(1))
    }

    fn clamp(&mut self) {
        self.top = self.top.min(self.max_top());
    }

    fn cycle_filter(&mut self) {
        self.minimum = self.minimum.next();
        self.matches = self
            .entries
            .iter()
            .enumerate()
            .filter_map(|(index, entry)| {
                (entry.level >= self.minimum).then_some(index)
            })
            .collect();

        // A new filter starts at its first match.
        self.top = 0;
    }

    fn draw(&mut self, frame: &mut Frame) {
        let [body, status] = Layout::vertical([
            Constraint::Min(0),
            Constraint::Length(1),
        ])
        .areas(frame.area());

        self.rows = usize::from(body.height);
        self.clamp();

        if self.matches.is_empty() {
            frame.render_widget(
                Paragraph::new("No matching lines.")
                    .style(Style::default().add_modifier(Modifier::DIM)),
                body,
            );
        } else {
            // Construct widgets only for the visible slice. The offset is
            // usize, so scrolling is not limited to 65,535 lines.
            let items: Vec<ListItem<'_>> = self
                .matches
                .iter()
                .skip(self.top)
                .take(self.rows)
                .map(|&index| {
                    let entry = &self.entries[index];
                    ListItem::new(entry.text.as_str()).style(entry.level.style())
                })
                .collect();
            frame.render_widget(List::new(items), body);
        }

        let (first, last) = if self.matches.is_empty() || self.rows == 0 {
            (0, 0)
        } else {
            (
                self.top + 1,
                self.top.saturating_add(self.rows).min(self.matches.len()),
            )
        };

        let text = format!(
            ">={} | {} matches / {} lines | {}-{} | \
             Up/Down PgUp/PgDn Home/End | f:filter q:quit",
            self.minimum.label(),
            self.matches.len(),
            self.entries.len(),
            first,
            last,
        );
        frame.render_widget(
            Paragraph::new(text)
                .style(Style::default().add_modifier(Modifier::REVERSED)),
            status,
        );
    }

    fn run(
        &mut self,
        terminal: &mut DefaultTerminal,
        stopping: &AtomicBool,
    ) -> io::Result<()> {
        while !stopping.load(Ordering::Relaxed) {
            terminal.draw(|frame| self.draw(frame))?;

            // Block while idle, but periodically check termination signals.
            if !event::poll(Duration::from_millis(200))? {
                continue;
            }

            match event::read()? {
                Event::Key(key)
                    if matches!(
                        key.kind,
                        KeyEventKind::Press | KeyEventKind::Repeat
                    ) =>
                {
                    if key.code == KeyCode::Char('c')
                        && key.modifiers.contains(KeyModifiers::CONTROL)
                    {
                        break;
                    }

                    // Ignore modified navigation/filter commands.
                    if key
                        .modifiers
                        .intersects(KeyModifiers::CONTROL | KeyModifiers::ALT)
                    {
                        continue;
                    }

                    match key.code {
                        KeyCode::Char('q') | KeyCode::Esc => break,
                        KeyCode::Up => self.top = self.top.saturating_sub(1),
                        KeyCode::Down => {
                            self.top = self.top.saturating_add(1);
                        }
                        KeyCode::PageUp => {
                            self.top =
                                self.top.saturating_sub(self.rows.max(1));
                        }
                        KeyCode::PageDown => {
                            self.top =
                                self.top.saturating_add(self.rows.max(1));
                        }
                        KeyCode::Home => self.top = 0,
                        KeyCode::End => self.top = self.max_top(),
                        KeyCode::Char('f') => self.cycle_filter(),
                        _ => {}
                    }
                    self.clamp();
                }
                // The next draw uses the new dimensions and clamps the offset.
                Event::Resize(_, _) => {}
                _ => {}
            }
        }
        Ok(())
    }
}

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = env::args_os().skip(1);
    let Some(path) = args.next() else {
        return Err("usage: logview <log-file>".into());
    };

    if path == OsStr::new("--help") || path == OsStr::new("-h") {
        println!("Usage: logview <log-file>");
        println!("Up/Down, PgUp/PgDn, Home/End: scroll");
        println!("f: cycle minimum level DEBUG -> INFO -> WARN -> ERROR");
        println!("q, Esc, Ctrl-C: quit");
        return Ok(());
    }

    if args.next().is_some() {
        return Err("usage: logview <log-file>".into());
    }

    // Finish argument validation and file I/O before changing terminal modes.
    let path = Path::new(&path);
    let entries = load(path).map_err(|error| {
        io::Error::new(
            error.kind(),
            format!("cannot read {}: {error}", path.display()),
        )
    })?;

    if !io::stdin().is_terminal() || !io::stdout().is_terminal() {
        return Err("logview requires an interactive terminal on stdin and stdout".into());
    }

    let stopping = Arc::new(AtomicBool::new(false));
    let signal_flag = Arc::clone(&stopping);
    ctrlc::set_handler(move || {
        signal_flag.store(true, Ordering::Relaxed);
    })?;

    let mut app = App::new(entries);

    // Ratatui 0.30 restores raw mode, the cursor, and the alternate screen
    // after normal completion, returned errors, and unwinding panics.
    ratatui::run(|mut terminal| app.run(&mut terminal, &stopping))?;
    Ok(())
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("logview: {error}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn level_comes_from_the_level_field() {
        assert_eq!(
            Level::parse("2026-11-27T09:00:01Z INFO message contains ERROR"),
            Level::Info
        );
        assert_eq!(
            Level::parse("2026-11-27T09:00:01Z ERROR failure"),
            Level::Error
        );
        assert_eq!(Level::parse("unstructured message"), Level::Info);
    }

    #[test]
    fn filtering_and_resize_keep_scroll_in_bounds() {
        let entries = [Level::Debug, Level::Info, Level::Warn, Level::Error]
            .into_iter()
            .map(|level| Entry {
                text: String::new(),
                level,
            })
            .collect();

        let mut app = App::new(entries);
        app.rows = 2;
        app.top = usize::MAX;
        app.clamp();
        assert_eq!(app.top, 2);

        app.rows = 20;
        app.clamp();
        assert_eq!(app.top, 0);

        for expected in [3, 2, 1, 4] {
            app.cycle_filter();
            assert_eq!(app.matches.len(), expected);
            assert_eq!(app.top, 0);
        }

        app.matches.clear();
        app.rows = 0;
        app.top = 100;
        app.clamp();
        assert_eq!(app.top, 0);
    }

    #[test]
    fn log_controls_are_escaped() {
        assert_eq!(
            display_text("\x1b[31mhello\tworld\0"),
            "\\u{1b}[31mhello    world\\u{0}"
        );
    }
}
```

File: README.md
```markdown
# logview

A single-binary Rust log viewer using Ratatui 0.30 and crossterm.

## Build and run

    cargo build
    ./target/debug/logview app.log

For an optimized binary:

    cargo build --release
    ./target/release/logview app.log

Over SSH, allocate a terminal, for example with `ssh -t`.

## Controls

| Key | Action |
| --- | --- |
| Up / Down | Scroll one line |
| PgUp / PgDn | Scroll one viewport |
| Home / End | Jump to first / last page |
| f | Cycle minimum level: DEBUG, INFO, WARN, ERROR |
| q / Esc / Ctrl-C | Quit |

The initial minimum level is DEBUG. Filtering includes every level at or
above the selected minimum and resets scrolling to the first match.

ERROR lines are red, WARN lines yellow, INFO lines use terminal defaults,
and DEBUG lines are dim. The status line shows the minimum level, matching
line count, total line count, and visible range.

## Behavior

- Reads a snapshot at startup; reopen the viewer to see appended lines.
- Keeps the snapshot and a matching-line index in memory.
- Renders only visible lines; long lines are clipped without wrapping.
- Handles terminal resizing, empty files, and filters with no matches.
- Parses the second whitespace-separated field as the level. Unknown or
  missing levels are treated as INFO.
- Accepts LF and CRLF files and a final line without a newline.
- Replaces invalid UTF-8 with replacement characters.
- Escapes control characters in log content and expands tabs to four spaces.
- Restores the terminal on normal exit, returned errors, and panics.
- Handles SIGINT and, on Unix, SIGTERM and SIGHUP through graceful shutdown.
  SIGKILL cannot be handled.

Run the included unit tests with:

    cargo test

Build and tests were not executed in the read-only authoring environment.
```