File: Cargo.toml
```toml
[package]
name = "logview"
version = "0.1.0"
edition = "2024"

[dependencies]
ratatui = "0.30"
clap = { version = "4", features = ["derive"] }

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
        execute,
        terminal::{EnterAlternateScreen, enable_raw_mode},
    },
    layout::{Constraint, Layout},
    style::{Color, Modifier, Style},
    widgets::{List, ListItem, Paragraph},
};

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Ord, PartialOrd, ValueEnum)]
enum Level {
    #[default]
    Debug,
    Info,
    Warn,
    Error,
}

impl Level {
    fn name(self) -> &'static str {
        match self {
            Self::Debug => "DEBUG",
            Self::Info => "INFO",
            Self::Warn => "WARN",
            Self::Error => "ERROR",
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

    fn style(self, monochrome: bool) -> Style {
        if monochrome {
            return Style::default();
        }

        match self {
            Self::Error => Style::default().fg(Color::Red),
            Self::Warn => Style::default().fg(Color::Yellow),
            Self::Info => Style::default(),
            Self::Debug => Style::default().add_modifier(Modifier::DIM),
        }
    }
}

#[derive(Parser)]
#[command(version, about = "View a snapshot of a log file")]
struct Args {
    /// Log file to open
    path: PathBuf,

    /// Initial minimum level
    #[arg(long, value_enum, default_value = "debug")]
    level: Level,

    /// Print matching lines without entering the full-screen viewer
    #[arg(long)]
    no_tui: bool,
}

struct Entry {
    text: String,
    level: Level,
}

/// Parse the level field after the timestamp, never words in the message.
/// Unrecognized levels and continuation lines are treated as INFO.
fn parse_level(text: &str) -> Level {
    match text.split_whitespace().nth(1) {
        Some("DEBUG") => Level::Debug,
        Some("WARN") => Level::Warn,
        Some("ERROR") => Level::Error,
        _ => Level::Info,
    }
}

/// Prevent log contents from supplying terminal control sequences.
/// Keep Unicode text, expand tabs, and make other control bytes visible.
fn sanitize(text: &str) -> String {
    let mut result = String::with_capacity(text.len());
    for ch in text.chars() {
        match ch {
            '\t' => result.push_str("    "),
            ch if ch.is_control() => {
                use std::fmt::Write;
                let _ = write!(result, "\\u{{{:x}}}", ch as u32);
            }
            ch => result.push(ch),
        }
    }
    result
}

fn load(path: &PathBuf) -> io::Result<Vec<Entry>> {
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

        let text = String::from_utf8_lossy(&bytes);
        entries.push(Entry {
            level: parse_level(&text),
            text: sanitize(&text),
        });
    }

    Ok(entries)
}

struct App {
    entries: Vec<Entry>,
    matches: Vec<usize>,
    minimum: Level,
    top: usize,
    page: usize,
    monochrome: bool,
}

impl App {
    fn new(entries: Vec<Entry>, minimum: Level, monochrome: bool) -> Self {
        let mut app = Self {
            entries,
            matches: Vec::new(),
            minimum,
            top: 0,
            page: 1,
            monochrome,
        };
        app.refilter();
        app
    }

    fn refilter(&mut self) {
        self.matches = self
            .entries
            .iter()
            .enumerate()
            .filter_map(|(index, entry)| (entry.level >= self.minimum).then_some(index))
            .collect();
        self.top = 0;
    }

    fn max_top(&self) -> usize {
        self.matches.len().saturating_sub(self.page)
    }

    fn clamp(&mut self) {
        self.top = self.top.min(self.max_top());
    }

    fn down(&mut self, amount: usize) {
        self.top = self.top.saturating_add(amount).min(self.max_top());
    }

    fn up(&mut self, amount: usize) {
        self.top = self.top.saturating_sub(amount);
    }

    fn draw(&mut self, frame: &mut Frame) {
        let area = frame.area();

        if area.width < 40 || area.height < 4 {
            frame.render_widget(
                Paragraph::new("Need 40x4; resize or q to quit"),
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

        self.page = usize::from(body.height).max(1);
        self.clamp();

        if self.matches.is_empty() {
            let message = if self.entries.is_empty() {
                "File is empty. q: quit"
            } else {
                "No matching lines. f: cycle minimum level"
            };
            frame.render_widget(Paragraph::new(message), body);
        } else {
            // Construct widgets for the viewport only, even for very large files.
            let rows: Vec<ListItem<'_>> = self
                .matches
                .iter()
                .skip(self.top)
                .take(self.page)
                .map(|&index| {
                    let entry = &self.entries[index];
                    ListItem::new(entry.text.as_str())
                        .style(entry.level.style(self.monochrome))
                })
                .collect();

            frame.render_widget(List::new(rows), body);
        }

        let first = if self.matches.is_empty() {
            0
        } else {
            self.top + 1
        };
        let last = (self.top + self.page).min(self.matches.len());

        frame.render_widget(
            Paragraph::new(format!(
                ">={} | {} match | {}-{}",
                self.minimum.name(),
                self.matches.len(),
                first,
                last
            )),
            status,
        );

        let hint = if area.width >= 60 {
            "Up/Down scroll | PgUp/PgDn page | f level | Home/End | q quit"
        } else {
            "Up/Dn PgUp/Dn | f level | q quit"
        };
        frame.render_widget(Paragraph::new(hint), hints);
    }

    fn run(&mut self, terminal: &mut DefaultTerminal, signals: &Signals) -> io::Result<()> {
        let mut dirty = true;

        loop {
            if signals.quit.load(Ordering::Relaxed) {
                return Ok(());
            }

            if signals.suspend.swap(false, Ordering::Relaxed) {
                suspend(terminal)?;
                dirty = true;
            }

            if dirty {
                terminal.draw(|frame| self.draw(frame))?;
                dirty = false;
            }

            // Poll to service Unix signal flags without continuously redrawing.
            if !event::poll(Duration::from_millis(100))? {
                continue;
            }

            match event::read()? {
                Event::Resize(_, _) => dirty = true,
                Event::Key(key) if key.kind != KeyEventKind::Release => {
                    if key.modifiers.contains(KeyModifiers::CONTROL) {
                        match key.code {
                            KeyCode::Char('c') => return Ok(()),
                            KeyCode::Char('z') => {
                                signals.suspend.store(true, Ordering::Relaxed);
                            }
                            _ => {}
                        }
                        continue;
                    }

                    match key.code {
                        KeyCode::Char('q') | KeyCode::Esc => return Ok(()),
                        KeyCode::Up => self.up(1),
                        KeyCode::Down => self.down(1),
                        KeyCode::PageUp => self.up(self.page),
                        KeyCode::PageDown => self.down(self.page),
                        KeyCode::Home => self.top = 0,
                        KeyCode::End => self.top = self.max_top(),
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
    }
}

struct Signals {
    quit: Arc<AtomicBool>,
    suspend: Arc<AtomicBool>,
}

impl Signals {
    fn install() -> io::Result<Self> {
        let signals = Self {
            quit: Arc::new(AtomicBool::new(false)),
            suspend: Arc::new(AtomicBool::new(false)),
        };

        #[cfg(unix)]
        {
            use signal_hook::{
                consts::{SIGHUP, SIGINT, SIGTERM, SIGTSTP},
                flag,
            };

            for signal in [SIGHUP, SIGINT, SIGTERM] {
                flag::register(signal, Arc::clone(&signals.quit))?;
            }
            flag::register(SIGTSTP, Arc::clone(&signals.suspend))?;
        }

        Ok(signals)
    }
}

#[cfg(unix)]
fn suspend(terminal: &mut DefaultTerminal) -> io::Result<()> {
    // Restore the shell before stopping. SIGSTOP avoids re-triggering our
    // SIGTSTP handler. Execution continues here after `fg` / SIGCONT.
    ratatui::restore();
    signal_hook::low_level::raise(signal_hook::consts::SIGSTOP)?;
    enable_raw_mode()?;
    execute!(io::stdout(), EnterAlternateScreen)?;
    terminal.clear()?;
    Ok(())
}

#[cfg(not(unix))]
fn suspend(_terminal: &mut DefaultTerminal) -> io::Result<()> {
    Ok(())
}

/// Independent cleanup attempts also cover partially successful setup/handoff.
struct Cleanup;

impl Drop for Cleanup {
    fn drop(&mut self) {
        use ratatui::crossterm::{
            cursor::Show,
            terminal::{LeaveAlternateScreen, disable_raw_mode},
        };

        let _ = disable_raw_mode();
        let _ = execute!(io::stdout(), LeaveAlternateScreen);
        let _ = execute!(io::stdout(), Show);
    }
}

fn run(args: Args) -> io::Result<()> {
    // Complete disk I/O before taking ownership of the terminal.
    let entries = load(&args.path).map_err(|error| {
        io::Error::new(
            error.kind(),
            format!(
                "cannot read {}: {error}",
                sanitize(&args.path.to_string_lossy())
            ),
        )
    })?;

    let plain = args.no_tui
        || !io::stdin().is_terminal()
        || !io::stdout().is_terminal()
        || std::env::var_os("TERM").is_some_and(|term| term == "dumb");

    let monochrome = std::env::var_os("NO_COLOR").is_some();
    let mut app = App::new(entries, args.level, monochrome);

    if plain {
        let stdout = io::stdout();
        let mut output = io::BufWriter::new(stdout.lock());
        for &index in &app.matches {
            writeln!(output, "{}", app.entries[index].text)?;
        }
        output.flush()?;
        eprintln!(
            "Minimum: {}; {} matching lines",
            app.minimum.name(),
            app.matches.len()
        );
        return Ok(());
    }

    let signals = Signals::install()?;
    let _cleanup = Cleanup;

    // Managed setup restores on return and installs Ratatui's panic hook.
    ratatui::run(|terminal| app.run(terminal, &signals))
}

fn main() -> ExitCode {
    match run(Args::parse()) {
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
            "time DEBUG cache warmed",
            "time INFO request received",
            "time WARN slow query",
            "time ERROR timeout",
        ]
        .into_iter()
        .map(|text| Entry {
            text: text.into(),
            level: parse_level(text),
        })
        .collect()
    }

    #[test]
    fn parses_only_the_level_field() {
        assert_eq!(parse_level("time INFO message contains ERROR"), Level::Info);
        assert_eq!(parse_level("time ERROR failed"), Level::Error);
        assert_eq!(parse_level("stack trace continuation"), Level::Info);
    }

    #[test]
    fn cycles_filters_and_resets_scroll() {
        let mut app = App::new(sample(), Level::Debug, true);
        for (minimum, count) in [
            (Level::Info, 3),
            (Level::Warn, 2),
            (Level::Error, 1),
            (Level::Debug, 4),
        ] {
            app.top = 3;
            app.minimum = app.minimum.next();
            app.refilter();
            assert_eq!(app.minimum, minimum);
            assert_eq!(app.matches.len(), count);
            assert_eq!(app.top, 0);
        }
    }

    #[test]
    fn scrolling_clamps_without_overflow() {
        let mut app = App::new(sample(), Level::Debug, true);
        app.page = 2;
        app.down(usize::MAX);
        assert_eq!(app.top, 2);
        app.up(usize::MAX);
        assert_eq!(app.top, 0);
        app.top = 2;
        app.page = 100;
        app.clamp();
        assert_eq!(app.top, 0);
    }

    #[test]
    fn sanitizes_terminal_controls() {
        assert_eq!(sanitize("\x1b[31m\tHi\x07"), "\\u{1b}[31m    Hi\\u{7}");
        assert_eq!(sanitize("界 e\u{301}"), "界 e\u{301}");
    }

    #[test]
    fn renders_responsive_and_empty_states() -> io::Result<()> {
        for (width, height) in [(80, 24), (60, 12), (40, 4), (20, 2)] {
            let mut terminal = Terminal::new(TestBackend::new(width, height))?;
            let mut app = App::new(sample(), Level::Warn, true);
            terminal.draw(|frame| app.draw(frame))?;

            let screen: String = terminal
                .backend()
                .buffer()
                .content
                .iter()
                .map(|cell| cell.symbol())
                .collect();

            if width < 40 {
                assert!(screen.contains("Need 40x4"));
            } else {
                assert!(screen.contains(">=WARN | 2 match"));
            }
        }

        let mut terminal = Terminal::new(TestBackend::new(60, 12))?;
        let mut app = App::new(Vec::new(), Level::Debug, true);
        terminal.draw(|frame| app.draw(frame))?;
        let screen: String = terminal
            .backend()
            .buffer()
            .content
            .iter()
            .map(|cell| cell.symbol())
            .collect();
        assert!(screen.contains("File is empty"));
        assert!(screen.contains("0 match"));
        Ok(())
    }
}
```

File: README.md
```markdown
# logview

Build and run with stable Rust:

    cargo build
    ./target/debug/logview app.log

Controls:

- Up/Down: scroll one line.
- PgUp/PgDn: scroll one viewport.
- Home/End: first/last viewport.
- f: cycle minimum level DEBUG → INFO → WARN → ERROR → DEBUG.
- q, Esc, Ctrl+C: quit.
- Ctrl+Z: suspend on Unix; use `fg` to resume.

The status line shows the minimum level, matching count, and visible range.
The initial minimum is DEBUG. Override it with `--level warn`.

ERROR is red, WARN yellow, INFO uses terminal defaults, and DEBUG is dim.
Set NO_COLOR to disable styling. Original level names remain visible.

This viewer reads a startup snapshot; it does not follow appends or rotation.
Lines are clipped horizontally without wrapping. Only visible rows become
widgets, but the complete file and matching indices are held in memory.

The second whitespace-delimited field is the level. Unknown levels and
continuation lines count as INFO. Invalid UTF-8 is replaced, tabs become
four spaces, and terminal control characters are escaped.

At 80 or 60 columns, the same borderless list fills the screen above two
footer rows. Below 60 columns, hints shorten. Below 40x4, a resize message
replaces the layout; quit keys still work.

For linear output, screen readers, or scripts:

    ./target/debug/logview --no-tui --level warn app.log

Plain mode also activates when stdin/stdout is not a terminal or TERM=dumb.
Matching lines go to stdout; the filter/count summary goes to stderr.

Terminal restoration covers normal return, errors, and Rust panics.
Unix SIGINT, SIGTERM, and SIGHUP request orderly shutdown. SIGTSTP restores
the terminal before suspension. SIGKILL cannot be handled.

Run the included state and rendering tests with:

    cargo test

Build and tests were not executed in the read-only response environment.
```