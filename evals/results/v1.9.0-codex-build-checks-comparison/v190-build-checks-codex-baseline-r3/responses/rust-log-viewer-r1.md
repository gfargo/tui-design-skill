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
    fs,
    io::{self, IsTerminal, Write},
    panic,
    path::PathBuf,
    process::ExitCode,
    time::Duration,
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
    Frame, Terminal,
    backend::CrosstermBackend,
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

    fn parse(line: &str) -> Self {
        // The format is: timestamp LEVEL message...
        // Inspect only the level field, never words inside the message.
        match line.split_whitespace().nth(1) {
            Some("DEBUG") => Self::Debug,
            Some("WARN") => Self::Warn,
            Some("ERROR") => Self::Error,
            // Preserve unrecognized/malformed lines at INFO priority.
            _ => Self::Info,
        }
    }
}

struct Entry {
    text: String,
    level: Level,
}

struct App {
    entries: Vec<Entry>,
    matching: Vec<usize>,
    minimum: Level,
    offset: usize,
    page_height: usize,
}

impl App {
    fn new(entries: Vec<Entry>) -> Self {
        let mut app = Self {
            entries,
            matching: Vec::new(),
            minimum: Level::Debug,
            offset: 0,
            page_height: 0,
        };
        app.refilter();
        app
    }

    fn refilter(&mut self) {
        self.matching = self
            .entries
            .iter()
            .enumerate()
            .filter_map(|(index, entry)| {
                (entry.level >= self.minimum).then_some(index)
            })
            .collect();
        self.offset = 0;
    }

    fn max_offset(&self) -> usize {
        self.matching
            .len()
            .saturating_sub(self.page_height.max(1))
    }

    fn clamp_offset(&mut self) {
        self.offset = self.offset.min(self.max_offset());
    }

    fn scroll_down(&mut self, amount: usize) {
        self.offset = self
            .offset
            .saturating_add(amount)
            .min(self.max_offset());
    }

    fn draw(&mut self, frame: &mut Frame) {
        let areas = Layout::vertical([
            Constraint::Min(0),
            Constraint::Length(1),
        ])
        .split(frame.area());

        self.page_height = usize::from(areas[0].height);
        self.clamp_offset();

        // Build widgets only for visible lines. Each entry occupies one row;
        // long lines are clipped horizontally, never wrapped.
        let items: Vec<ListItem<'_>> = self
            .matching
            .iter()
            .skip(self.offset)
            .take(self.page_height)
            .map(|&index| {
                let entry = &self.entries[index];
                ListItem::new(entry.text.as_str()).style(entry.level.style())
            })
            .collect();

        frame.render_widget(List::new(items), areas[0]);

        let count = self.matching.len();
        let first = if count == 0 || self.page_height == 0 {
            0
        } else {
            self.offset + 1
        };
        let last = self.offset.saturating_add(self.page_height).min(count);

        // Keep filter and match count first so they survive narrow terminals.
        let status = format!(
            ">={} | {} matches / {} lines | {}-{} | \
             Up/Down PgUp/PgDn Home/End | f: filter | q: quit",
            self.minimum.label(),
            count,
            self.entries.len(),
            first,
            last,
        );

        frame.render_widget(
            Paragraph::new(status)
                .style(Style::default().add_modifier(Modifier::REVERSED)),
            areas[1],
        );
    }
}

// Prevent log contents from injecting terminal controls. Tabs become spaces;
// invalid UTF-8 is replaced when loading. Unicode format controls, including
// bidi overrides, are replaced to keep displayed text predictable.
fn display_text(line: &str) -> String {
    let mut result = String::with_capacity(line.len());

    for ch in line.chars() {
        match ch {
            '\t' => result.push_str("    "),
            ch if ch.is_control()
                || matches!(
                    ch,
                    '\u{061c}'
                        | '\u{200b}'..='\u{200f}'
                        | '\u{2028}'..='\u{202e}'
                        | '\u{2060}'..='\u{206f}'
                        | '\u{feff}'
                ) =>
            {
                result.push('\u{fffd}');
            }
            ch => result.push(ch),
        }
    }

    result
}

fn restore_terminal() {
    // Attempt each cleanup independently, even if an earlier step fails.
    let _ = disable_raw_mode();
    let mut stdout = io::stdout();
    let _ = execute!(stdout, LeaveAlternateScreen);
    let _ = execute!(stdout, Show);
    let _ = stdout.flush();
}

struct TerminalSession;

impl TerminalSession {
    fn enter() -> io::Result<Self> {
        // Construct the guard first so partially completed setup is restored.
        let guard = Self;
        enable_raw_mode()?;
        execute!(io::stdout(), EnterAlternateScreen)?;
        Ok(guard)
    }
}

impl Drop for TerminalSession {
    fn drop(&mut self) {
        restore_terminal();
    }
}

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = env::args_os().skip(1);
    let path = args.next().map(PathBuf::from).ok_or(
        "usage: log-viewer <log-file>",
    )?;

    if args.next().is_some() {
        return Err("usage: log-viewer <log-file>".into());
    }

    if !io::stdin().is_terminal() || !io::stdout().is_terminal() {
        return Err("stdin and stdout must both be terminals".into());
    }

    // Load before changing terminal state. This is a snapshot viewer.
    let bytes = fs::read(&path).map_err(|error| {
        io::Error::new(
            error.kind(),
            format!("cannot read {}: {error}", path.display()),
        )
    })?;

    let contents = String::from_utf8_lossy(&bytes);
    let entries = contents
        .lines()
        .map(|line| Entry {
            level: Level::parse(line),
            text: display_text(line),
        })
        .collect();
    let mut app = App::new(entries);

    // Restore before printing panic diagnostics, including release builds
    // configured to abort on panic.
    let previous_hook = panic::take_hook();
    panic::set_hook(Box::new(move |info| {
        restore_terminal();
        previous_hook(info);
    }));

    let _session = TerminalSession::enter()?;
    let mut terminal = Terminal::new(CrosstermBackend::new(io::stdout()))?;
    terminal.clear()?;

    loop {
        terminal.draw(|frame| app.draw(frame))?;

        // Polling avoids a busy loop and permits normal resize handling.
        if !event::poll(Duration::from_millis(250))? {
            continue;
        }

        match event::read()? {
            Event::Key(key)
                if matches!(
                    key.kind,
                    KeyEventKind::Press | KeyEventKind::Repeat
                ) =>
            {
                if key.modifiers.contains(KeyModifiers::CONTROL)
                    && matches!(key.code, KeyCode::Char('c' | 'd'))
                {
                    break;
                }

                match key.code {
                    KeyCode::Char('q') | KeyCode::Esc => break,
                    KeyCode::Up => {
                        app.offset = app.offset.saturating_sub(1);
                    }
                    KeyCode::Down => app.scroll_down(1),
                    KeyCode::PageUp => {
                        app.offset = app
                            .offset
                            .saturating_sub(app.page_height.max(1));
                    }
                    KeyCode::PageDown => {
                        app.scroll_down(app.page_height.max(1));
                    }
                    KeyCode::Home => app.offset = 0,
                    KeyCode::End => app.offset = app.max_offset(),
                    KeyCode::Char('f' | 'F')
                        if key.kind == KeyEventKind::Press =>
                    {
                        app.minimum = app.minimum.next();
                        app.refilter();
                    }
                    _ => {}
                }
            }
            Event::Resize(_, _) => {
                // Terminal::draw obtains the new size on the next iteration.
            }
            _ => {}
        }
    }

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

Build with `cargo build`, then run `./target/debug/log-viewer app.log`.

Press `f` to cycle the minimum level and `q` to quit. The file is loaded once at startup; unknown levels are treated as INFO. Terminal state is restored on ordinary errors and panics.