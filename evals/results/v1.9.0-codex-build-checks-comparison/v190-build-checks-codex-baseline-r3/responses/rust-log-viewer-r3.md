File: Cargo.toml
```toml
[package]
name = "log-viewer"
version = "0.1.0"
edition = "2024"

[dependencies]
ratatui = "0.30"
crossterm = "0.29"
```

File: src/main.rs
```rust
use std::{
    env,
    error::Error,
    fs::File,
    io::{self, BufRead, BufReader, IsTerminal, Stdout},
    path::Path,
    process::ExitCode,
};

use crossterm::{
    cursor::Show,
    event::{self, Event, KeyCode, KeyEventKind, KeyModifiers},
    execute,
    terminal::{
        EnterAlternateScreen, LeaveAlternateScreen, disable_raw_mode, enable_raw_mode,
    },
};
use ratatui::{
    Terminal,
    backend::CrosstermBackend,
    layout::{Constraint, Layout},
    style::{Color, Modifier, Style},
    text::Line,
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
    fn next(self) -> Self {
        match self {
            Self::Debug => Self::Info,
            Self::Info => Self::Warn,
            Self::Warn => Self::Error,
            Self::Error => Self::Debug,
        }
    }

    fn name(self) -> &'static str {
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

fn parse_level(line: &str) -> Level {
    // Only inspect the level field, never words inside the message.
    match line.split_whitespace().nth(1) {
        Some("DEBUG") => Level::Debug,
        Some("WARN") => Level::Warn,
        Some("ERROR") => Level::Error,
        // Keep unrecognized or unstructured lines visible as INFO.
        _ => Level::Info,
    }
}

fn sanitize(line: &str) -> String {
    let mut text = String::with_capacity(line.len());
    for ch in line.chars() {
        match ch {
            '\t' => text.push_str("    "),
            // Log contents must not inject terminal control sequences.
            ch if ch.is_control() => text.push('\u{fffd}'),
            ch => text.push(ch),
        }
    }
    text
}

fn load_entries(path: &Path) -> io::Result<Vec<Entry>> {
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

        // Invalid UTF-8 should not make a server log unreadable.
        let line = String::from_utf8_lossy(&bytes);
        entries.push(Entry {
            level: parse_level(&line),
            text: sanitize(&line),
        });
    }

    Ok(entries)
}

struct App {
    entries: Vec<Entry>,
    matches: Vec<usize>,
    minimum: Level,
    top: usize,
}

impl App {
    fn new(entries: Vec<Entry>) -> Self {
        let matches = (0..entries.len()).collect();
        Self {
            entries,
            matches,
            minimum: Level::Debug,
            top: 0,
        }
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
        self.top = 0;
    }

    fn max_top(&self, height: usize) -> usize {
        self.matches.len().saturating_sub(height.max(1))
    }

    fn clamp(&mut self, height: usize) {
        self.top = self.top.min(self.max_top(height));
    }

    fn scroll_down(&mut self, amount: usize, height: usize) {
        self.top = self.top.saturating_add(amount).min(self.max_top(height));
    }
}

fn restore_terminal() {
    // Attempt both operations even if one fails, including after SSH disconnects.
    let _ = disable_raw_mode();
    let _ = execute!(io::stdout(), LeaveAlternateScreen, Show);
}

struct TerminalGuard;

impl TerminalGuard {
    fn enter() -> io::Result<Self> {
        enable_raw_mode()?;
        // Install the guard before any further fallible setup.
        let guard = Self;
        execute!(io::stdout(), EnterAlternateScreen)?;
        Ok(guard)
    }
}

impl Drop for TerminalGuard {
    fn drop(&mut self) {
        restore_terminal();
    }
}

fn run_ui(
    terminal: &mut Terminal<CrosstermBackend<Stdout>>,
    app: &mut App,
) -> io::Result<()> {
    loop {
        let mut viewport_height = 0;

        terminal.draw(|frame| {
            let [header, body, status] = Layout::vertical([
                Constraint::Length(1),
                Constraint::Min(0),
                Constraint::Length(1),
            ])
            .areas(frame.area());

            viewport_height = usize::from(body.height);
            app.clamp(viewport_height);

            frame.render_widget(
                Paragraph::new(
                    "↑/↓ scroll  PgUp/PgDn page  Home/End  f filter  q quit",
                ),
                header,
            );

            // Construct widgets only for visible rows, even for large files.
            let items = app
                .matches
                .iter()
                .skip(app.top)
                .take(viewport_height)
                .map(|&index| {
                    let entry = &app.entries[index];
                    ListItem::new(Line::styled(
                        entry.text.as_str(),
                        entry.level.style(),
                    ))
                });

            frame.render_widget(List::new(items), body);

            let position = if app.matches.is_empty() || viewport_height == 0 {
                "0–0".to_owned()
            } else {
                format!(
                    "{}–{}",
                    app.top + 1,
                    app.top
                        .saturating_add(viewport_height)
                        .min(app.matches.len())
                )
            };

            frame.render_widget(
                Paragraph::new(format!(
                    "Filter: {}+ | {} matching / {} total | rows {}",
                    app.minimum.name(),
                    app.matches.len(),
                    app.entries.len(),
                    position,
                ))
                .style(Style::default().add_modifier(Modifier::REVERSED)),
                status,
            );
        })?;

        match event::read()? {
            Event::Key(key) if key.kind != KeyEventKind::Release => {
                if key.modifiers.contains(KeyModifiers::CONTROL)
                    && matches!(key.code, KeyCode::Char('c' | 'C'))
                {
                    return Ok(());
                }

                let page = viewport_height.max(1);
                match key.code {
                    KeyCode::Char('q' | 'Q') | KeyCode::Esc => return Ok(()),
                    KeyCode::Char('f' | 'F') => app.cycle_filter(),
                    KeyCode::Up => app.top = app.top.saturating_sub(1),
                    KeyCode::Down => app.scroll_down(1, viewport_height),
                    KeyCode::PageUp => app.top = app.top.saturating_sub(page),
                    KeyCode::PageDown => app.scroll_down(page, viewport_height),
                    KeyCode::Home => app.top = 0,
                    KeyCode::End => app.top = app.max_top(viewport_height),
                    _ => {}
                }
            }
            // The next draw recomputes the viewport and clamps the scroll offset.
            Event::Resize(_, _) => {}
            _ => {}
        }
    }
}

fn run() -> Result<(), Box<dyn Error>> {
    let mut args = env::args_os().skip(1);
    let path = args.next().ok_or("usage: log-viewer <log-file>")?;
    if args.next().is_some() {
        return Err("usage: log-viewer <log-file>".into());
    }

    // Read before changing terminal state so file errors remain ordinary errors.
    let entries = load_entries(Path::new(&path))?;

    if !io::stdin().is_terminal() || !io::stdout().is_terminal() {
        return Err("an interactive terminal is required (use ssh -t over SSH)".into());
    }

    let previous_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        restore_terminal();
        previous_hook(info);
    }));

    let _guard = TerminalGuard::enter()?;
    let mut terminal = Terminal::new(CrosstermBackend::new(io::stdout()))?;
    terminal.clear()?;

    run_ui(&mut terminal, &mut App::new(entries))?;
    Ok(())
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("log-viewer: {error}");
            ExitCode::FAILURE
        }
    }
}
```

File: README.md
```markdown
# Log viewer

Build and run from the project root:

    cargo build
    ./target/debug/log-viewer app.log

Requires an interactive terminal. When launching directly through SSH:

    ssh -t server 'cd /path/to/project && ./target/debug/log-viewer app.log'

Controls:

- Up/Down: scroll one line.
- PgUp/PgDn: scroll one screen.
- Home/End: jump to the beginning/end.
- f: cycle minimum level DEBUG → INFO → WARN → ERROR.
- q, Esc, or Ctrl-C: quit.

The initial filter is DEBUG, showing every line. Changing the filter resets
scrolling to the beginning. The status line reports the filter, matching
line count, total line count, and visible row range.

The file is loaded once at startup; this is not a live tail. Long lines
are clipped to the terminal width without wrapping. Terminal resizing
preserves a valid scroll position.

Levels are read from the second whitespace-separated field. Unrecognized
levels and unstructured lines are treated as INFO. Invalid UTF-8 is
replaced, tabs become four spaces, and control characters are replaced
to prevent terminal escape injection.

Terminal state is restored on normal exit, I/O errors, and unwinding
panics. Forced termination such as SIGKILL cannot run cleanup; use
`reset` if your shell is left in an unusable terminal state.
```