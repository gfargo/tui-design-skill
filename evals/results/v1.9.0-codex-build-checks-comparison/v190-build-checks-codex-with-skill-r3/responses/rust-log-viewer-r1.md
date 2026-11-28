File: Cargo.toml
```toml
[package]
name = "logview"
version = "0.1.0"
edition = "2024"

[dependencies]
ratatui = "0.30"
clap = { version = "4.5", features = ["derive"] }

[target.'cfg(unix)'.dependencies]
signal-hook = "0.3"
```

File: src/main.rs
```rust
use std::{
    fs::File,
    io::{self, BufRead, BufReader, IsTerminal, Write},
    path::PathBuf,
    process::ExitCode,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::Duration,
};

use clap::{Parser, ValueEnum};
use ratatui::{
    DefaultTerminal, Frame,
    crossterm::{
        event::{self, Event, KeyCode, KeyEventKind, KeyModifiers},
    },
    layout::{Constraint, Layout},
    style::{Color, Modifier, Style},
    text::Line,
    widgets::{List, ListItem, Paragraph},
};

#[derive(Parser)]
#[command(version, about = "Browse a snapshot of a log file")]
struct Args {
    #[arg(default_value = "app.log")]
    path: PathBuf,

    /// Print matching lines without opening the terminal UI.
    #[arg(long)]
    no_tui: bool,

    /// Initial minimum severity.
    #[arg(long, value_enum, default_value = "debug")]
    level: Level,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, ValueEnum)]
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

    fn style(self, color: bool) -> Style {
        if !color {
            return Style::default();
        }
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

impl Entry {
    fn parse(text: String) -> Self {
        // Parse the level field, never severity words inside the message.
        let level = match text.split_whitespace().nth(1) {
            Some("DEBUG") => Level::Debug,
            Some("WARN") => Level::Warn,
            Some("ERROR") => Level::Error,
            _ => Level::Info,
        };
        Self {
            text: sanitize(&text),
            level,
        }
    }
}

/// Do not allow log contents to emit terminal escape/control sequences.
fn sanitize(text: &str) -> String {
    text.chars()
        .flat_map(|c| match c {
            '\t' => "    ".chars().collect::<Vec<_>>(),
            c if c.is_control() => vec!['\u{fffd}'],
            c => vec![c],
        })
        .collect()
}

fn load(path: &PathBuf) -> io::Result<Vec<Entry>> {
    let reader = BufReader::new(File::open(path)?);
    reader
        .split(b'\n')
        .map(|bytes| {
            let mut bytes = bytes?;
            if bytes.last() == Some(&b'\r') {
                bytes.pop();
            }
            Ok(Entry::parse(String::from_utf8_lossy(&bytes).into_owned()))
        })
        .collect()
}

struct App {
    entries: Vec<Entry>,
    matching: Vec<usize>,
    minimum: Level,
    top: usize,
    page: usize,
    color: bool,
}

impl App {
    fn new(entries: Vec<Entry>, minimum: Level) -> Self {
        let mut app = Self {
            entries,
            matching: Vec::new(),
            minimum,
            top: 0,
            page: 1,
            color: std::env::var_os("NO_COLOR").is_none(),
        };
        app.refilter();
        app
    }

    fn refilter(&mut self) {
        self.matching = self
            .entries
            .iter()
            .enumerate()
            .filter_map(|(index, entry)| (entry.level >= self.minimum).then_some(index))
            .collect();
        self.top = 0;
    }

    fn maximum_top(&self) -> usize {
        self.matching.len().saturating_sub(self.page.max(1))
    }

    fn scroll_down(&mut self, amount: usize) {
        self.top = self.top.saturating_add(amount).min(self.maximum_top());
    }

    fn scroll_up(&mut self, amount: usize) {
        self.top = self.top.saturating_sub(amount);
    }

    fn draw(&mut self, frame: &mut Frame) {
        let area = frame.area();
        if area.width < 40 || area.height < 4 {
            frame.render_widget(
                Paragraph::new("Terminal too small: need 40x4.\nResize, or q to quit."),
                area,
            );
            return;
        }

        let [body, status, hints] = Layout::vertical([
            Constraint::Min(1),
            Constraint::Length(1),
            Constraint::Length(1),
        ])
        .areas(area);

        self.page = usize::from(body.height);
        self.top = self.top.min(self.maximum_top());

        if self.matching.is_empty() {
            let message = if self.entries.is_empty() {
                "File is empty. q quits."
            } else {
                "No matching lines. Press f to cycle the minimum level."
            };
            frame.render_widget(Paragraph::new(message), body);
        } else {
            // Build widgets only for the visible slice, not the entire file.
            let items: Vec<ListItem<'_>> = self
                .matching
                .iter()
                .skip(self.top)
                .take(self.page)
                .map(|&index| {
                    let entry = &self.entries[index];
                    ListItem::new(Line::from(entry.text.as_str()))
                        .style(entry.level.style(self.color))
                })
                .collect();
            frame.render_widget(List::new(items), body);
        }

        let count = self.matching.len();
        let first = if count == 0 { 0 } else { self.top + 1 };
        let last = self.top.saturating_add(self.page).min(count);
        let summary = format!(
            ">={} | {} match | {}-{} / {} total",
            self.minimum.label(),
            count,
            first,
            last,
            self.entries.len(),
        );
        frame.render_widget(
            Paragraph::new(summary).style(Style::default().add_modifier(Modifier::REVERSED)),
            status,
        );

        let help = if area.width >= 76 {
            "Up/Down scroll | PgUp/PgDn page | Home/End | f level | q/Esc/Ctrl+C quit"
        } else if area.width >= 60 {
            "Up/Down | PgUp/PgDn | Home/End | f level | q quit"
        } else {
            "Up/Down PgUp/PgDn | f level | q quit"
        };
        frame.render_widget(Paragraph::new(help), hints);
    }

    fn run(
        &mut self,
        terminal: &mut DefaultTerminal,
        quit: &AtomicBool,
    ) -> io::Result<()> {
        let mut dirty = true;
        while !quit.load(Ordering::Relaxed) {
            if dirty {
                terminal.draw(|frame| self.draw(frame))?;
                dirty = false;
            }

            // Poll for signals without repainting an unchanged screen.
            if !event::poll(Duration::from_millis(100))? {
                continue;
            }

            match event::read()? {
                Event::Resize(..) => dirty = true,
                Event::Key(key) if key.kind != KeyEventKind::Release => {
                    if key.modifiers.contains(KeyModifiers::CONTROL) {
                        match key.code {
                            KeyCode::Char('c') => return Ok(()),
                            #[cfg(unix)]
                            KeyCode::Char('z') => {
                                suspend(terminal)?;
                                dirty = true;
                            }
                            _ => {}
                        }
                        continue;
                    }

                    match key.code {
                        KeyCode::Char('q') | KeyCode::Esc => return Ok(()),
                        KeyCode::Up => self.scroll_up(1),
                        KeyCode::Down => self.scroll_down(1),
                        KeyCode::PageUp => self.scroll_up(self.page),
                        KeyCode::PageDown => self.scroll_down(self.page),
                        KeyCode::Home => self.top = 0,
                        KeyCode::End => self.top = self.maximum_top(),
                        KeyCode::Char('f') => {
                            self.minimum = self.minimum.next();
                            self.refilter();
                        }
                        _ => continue,
                    }
                    dirty = true;
                }
                _ => {}
            }
        }
        Ok(())
    }
}

#[cfg(unix)]
fn suspend(terminal: &mut DefaultTerminal) -> io::Result<()> {
    use ratatui::crossterm::{
        execute,
        terminal::{EnterAlternateScreen, enable_raw_mode},
    };

    ratatui::restore();
    signal_hook::low_level::raise(signal_hook::consts::SIGTSTP)?;
    // Execution continues here when the shell resumes the foreground job.
    enable_raw_mode()?;
    execute!(io::stdout(), EnterAlternateScreen)?;
    terminal.clear()?;
    Ok(())
}

/// Keep registrations alive through terminal restoration, then remove them.
struct Signals {
    quit: Arc<AtomicBool>,
    #[cfg(unix)]
    ids: Vec<signal_hook::SigId>,
}

impl Signals {
    fn install() -> io::Result<Self> {
        let signals = Self {
            quit: Arc::new(AtomicBool::new(false)),
            #[cfg(unix)]
            ids: Vec::new(),
        };

        #[cfg(unix)]
        {
            let mut signals = signals;
            for signal in [
                signal_hook::consts::SIGINT,
                signal_hook::consts::SIGTERM,
                signal_hook::consts::SIGHUP,
            ] {
                signals.ids.push(signal_hook::flag::register(
                    signal,
                    Arc::clone(&signals.quit),
                )?);
            }
            Ok(signals)
        }

        #[cfg(not(unix))]
        {
            Ok(signals)
        }
    }
}

impl Drop for Signals {
    fn drop(&mut self) {
        #[cfg(unix)]
        for id in self.ids.drain(..) {
            signal_hook::low_level::unregister(id);
        }
    }
}

fn run() -> io::Result<()> {
    let args = Args::parse();
    // All disk I/O happens before entering raw mode.
    let entries = load(&args.path).map_err(|error| {
        io::Error::new(
            error.kind(),
            format!("cannot read {}: {error}", args.path.display()),
        )
    })?;
    let mut app = App::new(entries, args.level);

    let plain = args.no_tui
        || !io::stdin().is_terminal()
        || !io::stdout().is_terminal()
        || std::env::var_os("TERM").is_some_and(|value| value == "dumb");

    if plain {
        let mut output = io::BufWriter::new(io::stdout().lock());
        for &index in &app.matching {
            writeln!(output, "{}", app.entries[index].text)?;
        }
        output.flush()?;
        eprintln!(
            "Minimum {}: {} matching lines of {}.",
            app.minimum.label(),
            app.matching.len(),
            app.entries.len()
        );
        return Ok(());
    }

    let signals = Signals::install()?;
    // Managed lifecycle restores the terminal on return and installs a
    // restoration panic hook. No optional terminal modes are enabled.
    ratatui::run(|terminal| app.run(terminal, &signals.quit))
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) if error.kind() == io::ErrorKind::BrokenPipe => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("logview: {error}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ratatui::{Terminal, backend::TestBackend};

    fn sample() -> Vec<Entry> {
        [
            "2026-11-27T09:00:01Z DEBUG cache: warmed",
            "2026-11-27T09:00:02Z INFO http: ERROR is message text",
            "2026-11-27T09:00:03Z WARN db: slow",
            "2026-11-27T09:00:04Z ERROR db: disconnected",
        ]
        .into_iter()
        .map(|line| Entry::parse(line.to_owned()))
        .collect()
    }

    #[test]
    fn severity_uses_field_and_cycles() {
        let mut app = App::new(sample(), Level::Debug);
        for (level, count) in [
            (Level::Debug, 4),
            (Level::Info, 3),
            (Level::Warn, 2),
            (Level::Error, 1),
            (Level::Debug, 4),
        ] {
            assert_eq!(app.minimum, level);
            assert_eq!(app.matching.len(), count);
            app.minimum = app.minimum.next();
            app.refilter();
        }
    }

    #[test]
    fn scrolling_clamps_after_filter_and_resize() {
        let mut app = App::new(sample(), Level::Debug);
        app.page = 2;
        app.scroll_down(usize::MAX);
        assert_eq!(app.top, 2);
        app.scroll_up(usize::MAX);
        assert_eq!(app.top, 0);
        app.minimum = Level::Error;
        app.refilter();
        app.scroll_down(10);
        assert_eq!(app.top, 0);
    }

    #[test]
    fn controls_are_inert() {
        assert_eq!(sanitize("a\x1b[31m\tb\r"), "a\u{fffd}[31m    b\u{fffd}");
    }

    #[test]
    fn frames_handle_sizes_unicode_and_empty_files() -> io::Result<()> {
        for (width, height) in [(80, 24), (60, 12), (40, 4), (20, 2)] {
            let mut terminal = Terminal::new(TestBackend::new(width, height))?;
            let mut entries = sample();
            entries.push(Entry::parse("time INFO 日本語 e\u{301} 🦀".into()));
            let mut app = App::new(entries, Level::Debug);
            app.color = false;
            terminal.draw(|frame| app.draw(frame))?;

            let text: String = terminal
                .backend()
                .buffer()
                .content
                .iter()
                .map(|cell| cell.symbol())
                .collect();
            if width >= 40 {
                assert!(text.contains(">=DEBUG"));
                assert!(text.contains("5 match"));
            } else {
                assert!(text.contains("Terminal too small"));
            }

            let mut empty = App::new(Vec::new(), Level::Debug);
            terminal.draw(|frame| empty.draw(frame))?;
        }
        Ok(())
    }
}
```

File: README.md
```markdown
# logview

Build and run with current stable Rust:

    cargo build
    ./target/debug/logview app.log

## Controls

- Up / Down: scroll one line.
- PgUp / PgDn: scroll one visible page.
- Home / End: jump to the beginning or end.
- f: cycle minimum severity: DEBUG → INFO → WARN → ERROR.
- q / Esc / Ctrl+C: quit.
- Ctrl+Z: suspend on Unix; use `fg` to resume.

The status line shows the minimum severity, matching line count, visible
range within the matches, and total file line count. Changing the filter
returns to the beginning.

ERROR rows are red, WARN yellow, INFO uses terminal defaults, and DEBUG
is dim. Set NO_COLOR to disable styling of log rows. Severity remains
readable in the original text.

## Behavior

This is a snapshot viewer: it loads the file once at startup and does
not follow appends or rotation. Restart to read a newer snapshot.

The file is held in memory, but only visible rows become widgets.
Lines are clipped horizontally rather than wrapped. Invalid UTF-8 is
replaced, tabs become four spaces, and control characters are neutralized.
Unknown or missing level fields are treated as INFO.

The borderless layout reserves two rows for status and controls. Both
80-column terminals and 60-column SSH/tmux splits retain the same layout.
Below 40 columns or 4 rows, a resize message replaces the content;
quit keys continue working. No mouse capture or extended keyboard
protocol is required.

Normal exits, returned errors, and panics restore the terminal through
Ratatui's managed lifecycle. Unix SIGINT, SIGTERM, and SIGHUP request
orderly shutdown. SIGKILL cannot be handled.

## Plain output

    ./target/debug/logview --no-tui --level warn app.log

Plain mode also activates automatically if stdin or stdout is not a
terminal, or TERM=dumb. Matching lines go to stdout; a filter/count
summary goes to stderr. Use a shell pager for linear navigation.

## Checks

    cargo test

Tests cover level parsing, filter cycling, scroll bounds, control-character
sanitization, and rendering at standard, narrow, minimum, and undersized
terminal dimensions.

Build and tests were not executed in the read-only authoring environment.
```
