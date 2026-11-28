File: Cargo.toml
```toml
[package]
name = "logview"
version = "0.1.0"
edition = "2024"

[dependencies]
ratatui = "0.30"

[target.'cfg(unix)'.dependencies]
signal-hook = "0.3"
```

File: src/main.rs
```rust
use std::{
    env,
    ffi::OsString,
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

use ratatui::{
    DefaultTerminal, Frame,
    crossterm::{
        cursor::Show,
        event::{self, Event, KeyCode, KeyEventKind, KeyModifiers},
        execute,
        terminal::{EnterAlternateScreen, LeaveAlternateScreen, disable_raw_mode, enable_raw_mode},
    },
    layout::{Constraint, Layout},
    style::{Color, Modifier, Style},
    widgets::Paragraph,
};

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum Level {
    Debug,
    Info,
    Warn,
    Error,
}

impl Level {
    fn parse(s: &str) -> Option<Self> {
        match s {
            "DEBUG" => Some(Self::Debug),
            "INFO" => Some(Self::Info),
            "WARN" => Some(Self::Warn),
            "ERROR" => Some(Self::Error),
            _ => None,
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

    fn next(self) -> Self {
        match self {
            Self::Debug => Self::Info,
            Self::Info => Self::Warn,
            Self::Warn => Self::Error,
            Self::Error => Self::Debug,
        }
    }

    fn style(self, color: bool) -> Style {
        match self {
            Self::Error if color => Style::default().fg(Color::Red),
            Self::Warn if color => Style::default().fg(Color::Yellow),
            Self::Debug => Style::default().add_modifier(Modifier::DIM),
            _ => Style::default(),
        }
    }
}

struct Entry {
    text: String,
    level: Option<Level>,
}

// Never pass log-supplied terminal controls to the renderer.
fn sanitize(text: &str) -> String {
    let mut result = String::with_capacity(text.len());
    for ch in text.chars() {
        match ch {
            '\t' => result.push_str("    "),
            ch if ch.is_control() => {
                result.extend(ch.escape_default());
            }
            ch => result.push(ch),
        }
    }
    result
}

fn read_entries(path: &PathBuf) -> io::Result<Vec<Entry>> {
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
        // The format is: timestamp LEVEL message. Message words never
        // determine severity. Unknown/malformed lines remain visible.
        let level = text.split_whitespace().nth(1).and_then(Level::parse);
        entries.push(Entry {
            text: sanitize(&text),
            level,
        });
    }
    Ok(entries)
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
            color: env::var_os("NO_COLOR").is_none_or(|s| s.is_empty()),
        };
        app.refilter();
        app
    }

    fn refilter(&mut self) {
        self.matching = self.entries.iter().enumerate()
            .filter(|(_, entry)| entry.level.is_none_or(|level| level >= self.minimum))
            .map(|(index, _)| index)
            .collect();
        self.top = 0;
    }

    fn max_top(&self) -> usize {
        self.matching.len().saturating_sub(self.page)
    }

    fn scroll_down(&mut self, amount: usize) {
        self.top = self.top.saturating_add(amount).min(self.max_top());
    }

    fn scroll_up(&mut self, amount: usize) {
        self.top = self.top.saturating_sub(amount);
    }

    fn draw(&mut self, frame: &mut Frame) {
        let area = frame.area();
        if area.width < 40 || area.height < 4 {
            self.page = 1;
            self.top = self.top.min(self.max_top());
            frame.render_widget(
                Paragraph::new("Need 40x4 terminal.\nResize, or q to quit."),
                area,
            );
            return;
        }

        let [body, status, help] = Layout::vertical([
            Constraint::Min(1),
            Constraint::Length(1),
            Constraint::Length(1),
        ]).areas(area);

        self.page = usize::from(body.height).max(1);
        self.top = self.top.min(self.max_top());

        if self.matching.is_empty() {
            let message = if self.entries.is_empty() {
                "File is empty. q quits."
            } else {
                "No matching lines. f changes minimum level."
            };
            frame.render_widget(Paragraph::new(message), body);
        } else {
            // Only construct widgets for rows that fit in the viewport.
            for (row, index) in self.matching.iter()
                .skip(self.top)
                .take(self.page)
                .enumerate()
            {
                let entry = &self.entries[*index];
                let mut rect = body;
                rect.y += row as u16;
                rect.height = 1;
                let style = entry.level
                    .map_or(Style::default(), |level| level.style(self.color));
                frame.render_widget(
                    Paragraph::new(entry.text.as_str()).style(style),
                    rect,
                );
            }
        }

        let count = self.matching.len();
        let start = if count == 0 { 0 } else { self.top + 1 };
        let end = self.top.saturating_add(self.page).min(count);
        frame.render_widget(
            Paragraph::new(format!(
                ">={} | {} match | {}-{}",
                self.minimum.name(), count, start, end
            )).style(Style::default().add_modifier(Modifier::REVERSED)),
            status,
        );

        let hints = if area.width >= 60 {
            "Up/Down scroll | PgUp/PgDn page | f level | q quit"
        } else {
            "Up/Dn PgUp/PgDn | f level | q quit"
        };
        frame.render_widget(Paragraph::new(hints), help);
    }

    fn run(
        &mut self,
        terminal: &mut DefaultTerminal,
        stopping: &AtomicBool,
    ) -> io::Result<()> {
        let mut dirty = true;
        while !stopping.load(Ordering::Relaxed) {
            if dirty {
                terminal.draw(|frame| self.draw(frame))?;
                dirty = false;
            }

            // Bounded polling permits signal-driven shutdown without
            // continuously rebuilding or transmitting unchanged frames.
            if !event::poll(Duration::from_millis(100))? {
                continue;
            }

            match event::read()? {
                Event::Resize(_, _) => dirty = true,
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
                        KeyCode::Up | KeyCode::Char('k') => self.scroll_up(1),
                        KeyCode::Down | KeyCode::Char('j') => self.scroll_down(1),
                        KeyCode::PageUp => self.scroll_up(self.page),
                        KeyCode::PageDown => self.scroll_down(self.page),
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
        Ok(())
    }
}

// Each cleanup operation runs independently, even if an earlier one fails.
fn cleanup() {
    let _ = disable_raw_mode();
    let _ = execute!(io::stdout(), LeaveAlternateScreen);
    let _ = execute!(io::stdout(), Show);
}

struct TerminalCleanup;

impl Drop for TerminalCleanup {
    fn drop(&mut self) {
        cleanup();
    }
}

#[cfg(unix)]
fn suspend(terminal: &mut DefaultTerminal) -> io::Result<()> {
    cleanup();
    signal_hook::low_level::raise(signal_hook::consts::SIGTSTP)?;
    // Execution resumes here after the shell's `fg`.
    enable_raw_mode()?;
    execute!(io::stdout(), EnterAlternateScreen)?;
    terminal.clear()?;
    Ok(())
}

fn install_shutdown_signals(stopping: &Arc<AtomicBool>) -> io::Result<()> {
    #[cfg(unix)]
    for signal in [
        signal_hook::consts::SIGTERM,
        signal_hook::consts::SIGHUP,
        signal_hook::consts::SIGINT,
    ] {
        signal_hook::flag::register(signal, Arc::clone(stopping))?;
    }
    #[cfg(not(unix))]
    let _ = stopping;
    Ok(())
}

fn usage() {
    println!(
        "Usage: logview [--no-tui] [--min DEBUG|INFO|WARN|ERROR] [--] FILE\n\
         \n\
         Keys: Up/Down (j/k), PgUp/PgDn, Home/End, f cycles level,\n\
         q/Esc/Ctrl+C quits. Unix: Ctrl+Z suspends; fg resumes.\n\
         \n\
         Reads a snapshot; does not follow file changes.\n\
         Non-terminal output uses plain mode automatically."
    );
}

fn run() -> io::Result<()> {
    let mut args = env::args_os().skip(1);
    let mut path = None;
    let mut plain = false;
    let mut minimum = Level::Debug;
    let mut positional_only = false;

    while let Some(arg) = args.next() {
        if !positional_only && (arg == "-h" || arg == "--help") {
            usage();
            return Ok(());
        } else if !positional_only && arg == "--" {
            positional_only = true;
        } else if !positional_only && arg == "--no-tui" {
            plain = true;
        } else if !positional_only && arg == "--min" {
            minimum = args.next()
                .and_then(|value| value.to_str().and_then(Level::parse))
                .ok_or_else(|| io::Error::other(
                    "--min requires DEBUG, INFO, WARN, or ERROR"
                ))?;
        } else if !positional_only && arg.to_string_lossy().starts_with('-') {
            return Err(io::Error::other(format!(
                "unknown option {}; use --help", arg.to_string_lossy()
            )));
        } else if path.replace(PathBuf::from(arg)).is_some() {
            return Err(io::Error::other("expected one file; use --help"));
        }
    }

    let path = path.ok_or_else(|| io::Error::other(
        "missing file; usage: logview app.log"
    ))?;

    // All file I/O happens before entering raw mode or the alternate screen.
    let entries = read_entries(&path).map_err(|error| {
        io::Error::new(error.kind(), format!("cannot read {}: {error}", path.display()))
    })?;
    let mut app = App::new(entries, minimum);

    plain |= !io::stdout().is_terminal()
        || !io::stdin().is_terminal()
        || env::var_os("TERM") == Some(OsString::from("dumb"));

    if plain {
        let mut out = io::BufWriter::new(io::stdout().lock());
        for index in &app.matching {
            writeln!(out, "{}", app.entries[*index].text)?;
        }
        out.flush()?;
        eprintln!(
            "Minimum: {}; matching lines: {}",
            minimum.name(), app.matching.len()
        );
        return Ok(());
    }

    let stopping = Arc::new(AtomicBool::new(false));
    install_shutdown_signals(&stopping)?;

    // Install before initialization so partial setup failures also clean up.
    let _cleanup = TerminalCleanup;
    let previous_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        cleanup();
        previous_hook(info);
    }));

    // Ratatui installs its own restoration hook around the hook above.
    let mut terminal = ratatui::try_init()?;
    app.run(&mut terminal, &stopping)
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

    fn sample() -> App {
        App::new(
            vec![
                Entry { text: "t DEBUG cache".into(), level: Some(Level::Debug) },
                Entry { text: "t INFO ERROR in message".into(), level: Some(Level::Info) },
                Entry { text: "t WARN slow".into(), level: Some(Level::Warn) },
                Entry { text: "t ERROR failed".into(), level: Some(Level::Error) },
                Entry { text: "unstructured".into(), level: None },
            ],
            Level::Debug,
        )
    }

    #[test]
    fn minimum_filter_cycles_and_keeps_unknown_lines() {
        let mut app = sample();
        for (level, expected) in [
            (Level::Info, vec![1, 2, 3, 4]),
            (Level::Warn, vec![2, 3, 4]),
            (Level::Error, vec![3, 4]),
            (Level::Debug, vec![0, 1, 2, 3, 4]),
        ] {
            app.minimum = app.minimum.next();
            app.refilter();
            assert_eq!(app.minimum, level);
            assert_eq!(app.matching, expected);
            assert_eq!(app.top, 0);
        }
    }

    #[test]
    fn scroll_saturates_and_resize_clamps() {
        let mut app = sample();
        app.page = 2;
        app.scroll_down(usize::MAX);
        assert_eq!(app.top, 3);
        app.scroll_up(usize::MAX);
        assert_eq!(app.top, 0);

        app.scroll_down(100);
        let mut terminal = Terminal::new(TestBackend::new(80, 24)).unwrap();
        terminal.draw(|frame| app.draw(frame)).unwrap();
        assert_eq!(app.top, 0);
    }

    #[test]
    fn control_sequences_are_inert() {
        let cleaned = sanitize("\x1b[2J\tA\rB\u{009b}");
        assert!(!cleaned.chars().any(char::is_control));
        assert!(cleaned.contains("    A"));
    }

    #[test]
    fn renders_normal_narrow_minimum_and_empty_frames() {
        for (width, height) in [(80, 24), (60, 12), (40, 4), (20, 2), (1, 1)] {
            let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
            for mut app in [sample(), App::new(Vec::new(), Level::Debug)] {
                terminal.draw(|frame| app.draw(frame)).unwrap();
                let text: String = terminal.backend().buffer().content()
                    .iter().map(|cell| cell.symbol()).collect();
                if width >= 40 && height >= 4 {
                    assert!(text.contains(">=DEBUG"));
                    assert!(text.contains("q quit"));
                } else if width >= 20 {
                    assert!(text.contains("Need 40x4"));
                }
            }
        }
    }
}
```

File: README.md
```markdown
# logview

Build and run:

    cargo build
    ./target/debug/logview app.log

Run tests:

    cargo test

Controls:

- Up/Down or j/k: scroll one line.
- PgUp/PgDn: scroll one visible page.
- Home/End: jump to the beginning/end.
- f: cycle minimum severity DEBUG → INFO → WARN → ERROR.
- q, Esc, Ctrl+C: quit.
- Unix Ctrl+Z: suspend; use fg to resume.

The initial filter is DEBUG. The status line shows the minimum level,
matching line count, and visible range. Changing the filter returns to
the beginning.

ERROR is red, WARN yellow, INFO uses the terminal default, and DEBUG
is dim. NO_COLOR disables level colors. Original severity text remains
visible without color.

The viewer reads a snapshot before entering the terminal UI. It does
not follow appended data. Memory use scales with file size; rendering
scales with viewport height. Long lines are clipped without wrapping.
Ratatui handles Unicode cell widths.

Unrecognized severity fields and unstructured lines remain visible
under every filter. Invalid UTF-8 is replaced lossily. Terminal control
characters are displayed as escaped text, and tabs become four spaces.

The borderless layout reserves two rows for status and controls at
80x24 and in a 60-column SSH/tmux split. Below 40x4 it displays a resize
message; quit keys continue working. No special fonts, mouse protocol,
or extended keyboard protocol are required.

Normal exit, returned errors, and unwinding panics restore terminal
state. Unix SIGTERM, SIGHUP, and SIGINT request orderly shutdown.
SIGKILL cannot be handled.

Plain output works without terminal escape sequences:

    ./target/debug/logview --no-tui --min WARN app.log

Plain mode also activates automatically when stdin/stdout is not a
terminal or TERM=dumb. Matching lines go to stdout and the filter/count
summary goes to stderr. Use shell paging or redirection for navigation:

    ./target/debug/logview --no-tui app.log | less
    ./target/debug/logview --no-tui --min ERROR app.log > errors.txt

Use -- before a filename beginning with a dash.

Build and tests were not executed in the read-only authoring workspace.
```