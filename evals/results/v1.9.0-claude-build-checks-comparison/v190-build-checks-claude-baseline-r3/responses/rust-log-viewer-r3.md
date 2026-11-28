I haven't built or run this project; I had no way to compile it here.

File: Cargo.toml
```toml
[package]
name = "logview"
version = "0.1.0"
edition = "2024"

[dependencies]
# Ratatui 0.30 re-exports crossterm as `ratatui::crossterm`. Using that
# re-export means the crossterm version always matches Ratatui's backend.
ratatui = "0.30"
```

File: src/main.rs
```rust
//! logview: a small terminal log viewer.
//!
//! Usage: logview <file>

use std::{
    env,
    fs::File,
    io::{self, BufRead, BufReader, IsTerminal},
    path::{Path, PathBuf},
    process::ExitCode,
};

use ratatui::{
    DefaultTerminal, Frame,
    crossterm::event::{self, Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers},
    layout::{Constraint, Layout},
    style::{Color, Modifier, Style},
    text::{Line, Span},
    widgets::Paragraph,
};

/// Columns moved per Left/Right keypress.
const H_STEP: usize = 4;

/// ASCII-only so it renders correctly even when the SSH session's locale
/// isn't UTF-8.
const HELP: &str = " f/Tab level  Up/Dn PgUp/PgDn Home/End  Left/Right  q quit ";

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum Level {
    Debug,
    Info,
    Warn,
    Error,
}

impl Level {
    const ALL: [Level; 4] = [Level::Debug, Level::Info, Level::Warn, Level::Error];

    fn label(self) -> &'static str {
        match self {
            Level::Debug => "DEBUG",
            Level::Info => "INFO",
            Level::Warn => "WARN",
            Level::Error => "ERROR",
        }
    }

    fn next(self) -> Self {
        Self::ALL[(self as usize + 1) % Self::ALL.len()]
    }

    fn prev(self) -> Self {
        Self::ALL[(self as usize + Self::ALL.len() - 1) % Self::ALL.len()]
    }

    /// Basic ANSI colors only. These work in any terminal reached over SSH
    /// and follow the user's color theme.
    fn style(self) -> Style {
        match self {
            Level::Error => Style::new().fg(Color::Red),
            Level::Warn => Style::new().fg(Color::Yellow),
            Level::Info => Style::new(),
            Level::Debug => Style::new().add_modifier(Modifier::DIM),
        }
    }

    /// Recognises a level token such as `INFO`, `[warn]`, or `ERROR:`.
    fn parse(token: &str) -> Option<Self> {
        const NAMES: &[(&str, Level)] = &[
            ("ERROR", Level::Error),
            ("ERR", Level::Error),
            ("FATAL", Level::Error),
            ("CRIT", Level::Error),
            ("CRITICAL", Level::Error),
            ("WARN", Level::Warn),
            ("WARNING", Level::Warn),
            ("INFO", Level::Info),
            ("NOTICE", Level::Info),
            ("DEBUG", Level::Debug),
            ("TRACE", Level::Debug),
        ];
        let t = token.trim_matches(|c: char| !c.is_ascii_alphabetic());
        NAMES
            .iter()
            .find(|(name, _)| name.eq_ignore_ascii_case(t))
            .map(|&(_, level)| level)
    }
}

struct LogLine {
    text: String,
    level: Level,
}

/// The level is the first or second whitespace-separated token
/// (`<timestamp> LEVEL ...` or `LEVEL ...`).
fn detect_level(line: &str) -> Option<Level> {
    line.split_whitespace().take(2).find_map(Level::parse)
}

/// Makes a log line safe to put on screen. Raw control characters, and above
/// all ESC, could otherwise inject terminal escape sequences and corrupt the
/// display. Tabs would also break the column layout.
fn sanitize(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    for c in raw.chars() {
        match c {
            '\t' => out.push_str("    "),
            c if (c as u32) < 0x20 => {
                out.push('^');
                out.push(char::from(b'@' + c as u8));
            }
            '\u{7f}' => out.push_str("^?"),
            c if c.is_control() => out.push('?'), // C1 controls
            c => out.push(c),
        }
    }
    out
}

fn load(path: &Path) -> io::Result<Vec<LogLine>> {
    let mut reader = BufReader::new(File::open(path)?);
    let mut buf = Vec::new();
    let mut lines = Vec::new();
    // Lines with no level of their own (stack traces, wrapped messages)
    // take the level of the line before them.
    let mut current = Level::Info;
    loop {
        buf.clear();
        if reader.read_until(b'\n', &mut buf)? == 0 {
            break;
        }
        if buf.last() == Some(&b'\n') {
            buf.pop();
        }
        if buf.last() == Some(&b'\r') {
            buf.pop();
        }
        // Invalid UTF-8 becomes U+FFFD instead of aborting the load.
        let raw = String::from_utf8_lossy(&buf);
        if let Some(level) = detect_level(&raw) {
            current = level;
        }
        lines.push(LogLine {
            text: sanitize(&raw),
            level: current,
        });
    }
    Ok(lines)
}

struct App {
    name: String,
    lines: Vec<LogLine>,
    min_level: Level,
    /// Indices into `lines` that pass the current filter.
    filtered: Vec<usize>,
    /// Index into `filtered` of the top visible row.
    top: usize,
    /// Horizontal scroll, in columns.
    hscroll: usize,
    /// Height of the log area at the last render.
    viewport: usize,
    quit: bool,
    force_redraw: bool,
}

impl App {
    fn new(name: String, lines: Vec<LogLine>) -> Self {
        let mut app = App {
            name,
            lines,
            min_level: Level::Debug,
            filtered: Vec::new(),
            top: 0,
            hscroll: 0,
            viewport: 1,
            quit: false,
            force_redraw: false,
        };
        app.refilter();
        app
    }

    fn refilter(&mut self) {
        // Keep the view anchored: after the filter changes, the first visible
        // line is the first match at or after the old top line.
        let anchor = self.filtered.get(self.top).copied();
        self.filtered = self
            .lines
            .iter()
            .enumerate()
            .filter(|(_, l)| l.level >= self.min_level)
            .map(|(i, _)| i)
            .collect();
        self.top = anchor
            .map(|a| self.filtered.partition_point(|&i| i < a))
            .unwrap_or(0);
        self.clamp();
    }

    fn set_level(&mut self, level: Level) {
        if level != self.min_level {
            self.min_level = level;
            self.refilter();
        }
    }

    fn max_top(&self) -> usize {
        self.filtered.len().saturating_sub(self.viewport)
    }

    fn clamp(&mut self) {
        self.top = self.top.min(self.max_top());
    }

    fn page(&self) -> usize {
        self.viewport.max(1)
    }

    fn scroll_up(&mut self, n: usize) {
        self.top = self.top.saturating_sub(n);
    }

    fn scroll_down(&mut self, n: usize) {
        self.top = self.top.saturating_add(n).min(self.max_top());
    }

    fn run(&mut self, terminal: &mut DefaultTerminal) -> io::Result<()> {
        while !self.quit {
            if self.force_redraw {
                terminal.clear()?;
                self.force_redraw = false;
            }
            terminal.draw(|frame| self.render(frame))?;
            match event::read()? {
                // Release/repeat events are ignored so each keypress acts once
                // on terminals that report key releases.
                Event::Key(key) if key.kind == KeyEventKind::Press => self.on_key(key),
                // Resize: the next draw() picks up the new size and render()
                // clamps the scroll position.
                _ => {}
            }
        }
        Ok(())
    }

    fn on_key(&mut self, key: KeyEvent) {
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        match key.code {
            // Raw mode turns off the terminal's own handling of Ctrl-C.
            KeyCode::Char('c') | KeyCode::Char('d') if ctrl => self.quit = true,
            // Ctrl-L repaints everything, for when stray output garbles the
            // screen over SSH.
            KeyCode::Char('l') if ctrl => self.force_redraw = true,
            KeyCode::Char('q') | KeyCode::Esc => self.quit = true,

            KeyCode::Up | KeyCode::Char('k') => self.scroll_up(1),
            KeyCode::Down | KeyCode::Char('j') => self.scroll_down(1),
            KeyCode::PageUp | KeyCode::Char('b') => self.scroll_up(self.page()),
            KeyCode::PageDown | KeyCode::Char(' ') => self.scroll_down(self.page()),
            KeyCode::Home | KeyCode::Char('g') => self.top = 0,
            KeyCode::End | KeyCode::Char('G') => self.top = self.max_top(),
            KeyCode::Left | KeyCode::Char('h') => {
                self.hscroll = self.hscroll.saturating_sub(H_STEP)
            }
            KeyCode::Right | KeyCode::Char('l') => {
                self.hscroll = self.hscroll.saturating_add(H_STEP)
            }

            KeyCode::Tab | KeyCode::Char('f') => self.set_level(self.min_level.next()),
            KeyCode::BackTab | KeyCode::Char('F') => self.set_level(self.min_level.prev()),
            KeyCode::Char('1') => self.set_level(Level::Debug),
            KeyCode::Char('2') => self.set_level(Level::Info),
            KeyCode::Char('3') => self.set_level(Level::Warn),
            KeyCode::Char('4') => self.set_level(Level::Error),
            _ => {}
        }
    }

    fn render(&mut self, frame: &mut Frame) {
        let [log_area, status_area] =
            Layout::vertical([Constraint::Min(0), Constraint::Length(1)]).areas(frame.area());

        self.viewport = log_area.height as usize;
        self.clamp();

        let end = (self.top + self.viewport).min(self.filtered.len());

        if self.filtered.is_empty() {
            let msg = if self.lines.is_empty() {
                "(file is empty)".to_string()
            } else {
                format!("(no lines at level {} or above)", self.min_level.label())
            };
            frame.render_widget(
                Paragraph::new(msg).style(Style::new().add_modifier(Modifier::DIM)),
                log_area,
            );
        } else {
            // Only the visible rows are built, so large files stay responsive.
            let visible: Vec<Line> = self.filtered[self.top..end]
                .iter()
                .map(|&i| {
                    let l = &self.lines[i];
                    Line::styled(l.text.as_str(), l.level.style())
                })
                .collect();

            // Stop horizontal scrolling once the widest visible line is
            // fully on screen.
            let widest = visible.iter().map(Line::width).max().unwrap_or(0);
            self.hscroll = self
                .hscroll
                .min(widest.saturating_sub(log_area.width as usize));
            let x = self.hscroll.min(u16::MAX as usize) as u16;

            frame.render_widget(Paragraph::new(visible).scroll((0, x)), log_area);
        }

        // Status line.
        let bar = Style::new().add_modifier(Modifier::REVERSED);
        let view = if self.filtered.is_empty() {
            "-".to_string()
        } else {
            format!("{}-{}", self.top + 1, end)
        };
        let mut spans = vec![
            Span::raw(format!(" {} ", self.name)),
            Span::raw(" level >= "),
            Span::styled(
                self.min_level.label(),
                Style::new().add_modifier(Modifier::BOLD),
            ),
            Span::raw(format!(
                "  {} of {} lines match  view {} ",
                self.filtered.len(),
                self.lines.len(),
                view
            )),
        ];
        if self.hscroll > 0 {
            spans.push(Span::raw(format!(" col +{} ", self.hscroll)));
        }
        let status = Line::from(spans);

        let status_w = status.width();
        let help_w = HELP.len();
        if status_area.width as usize >= status_w + help_w {
            let [left, right] =
                Layout::horizontal([Constraint::Min(0), Constraint::Length(help_w as u16)])
                    .areas(status_area);
            frame.render_widget(Paragraph::new(status).style(bar), left);
            frame.render_widget(Paragraph::new(HELP).style(bar), right);
        } else {
            // Narrow terminal: the filter and count matter more than the help.
            frame.render_widget(Paragraph::new(status).style(bar), status_area);
        }
    }
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    if args.len() != 1 {
        eprintln!("usage: logview <file>");
        return ExitCode::from(2);
    }
    let path = PathBuf::from(&args[0]);

    // All of these checks run before the terminal enters raw mode, so their
    // errors print normally.
    let lines = match load(&path) {
        Ok(lines) => lines,
        Err(e) => {
            eprintln!("logview: cannot read {}: {e}", path.display());
            return ExitCode::FAILURE;
        }
    };
    if !io::stdout().is_terminal() || !io::stdin().is_terminal() {
        eprintln!("logview: stdin and stdout must be a terminal");
        return ExitCode::FAILURE;
    }

    let mut app = App::new(sanitize(&path.display().to_string()), lines);

    // try_init installs a panic hook that restores the terminal, so even a
    // panic won't leave the SSH session in raw mode on the alternate screen.
    let mut terminal = match ratatui::try_init() {
        Ok(t) => t,
        Err(e) => {
            ratatui::restore();
            eprintln!("logview: failed to initialise terminal: {e}");
            return ExitCode::FAILURE;
        }
    };
    let result = app.run(&mut terminal);
    ratatui::restore();

    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("logview: {e}");
            ExitCode::FAILURE
        }
    }
}
```

Build with `cargo build`, then run `./target/debug/logview app.log`.

**Keys**
- **Scrolling:** Up/Down (or `k`/`j`) and PgUp/PgDn (or `b`/Space). Home/End (or `g`/`G`) jump to the top or bottom, and Left/Right (or `h`/`l`) scroll sideways for long lines.
- **Level filter:** `f` or Tab cycles DEBUG → INFO → WARN → ERROR, and Shift-Tab or `F` goes back. `1` to `4` pick a level directly.
- **Other:** `q`, Esc or Ctrl-C quits. Ctrl-L repaints the screen.

**What makes it solid over SSH**
- **Terminal is always restored:** it's put back to normal on exit, on errors, and on panics. Ctrl-C works even though raw mode is on.
- **Errors before the screen changes:** a missing file or a non-terminal stdin/stdout gives a plain error message and a non-zero exit code before the viewer starts.
- **Safe log content:** control characters such as ESC show up as `^[` instead of being sent to your terminal, so a log line can't corrupt your SSH session. Tabs become spaces, CRLF line endings are handled, and invalid UTF-8 shows a replacement character instead of crashing.
- **Display:**
  - It uses only the basic red and yellow ANSI colors and dim text, so it follows your terminal theme.
  - The status bar is plain ASCII, so it displays correctly even without a UTF-8 locale.
  - Resizing the window clamps the scroll position correctly.
  - On a narrow window, the status bar drops the key help but keeps the filter and the match count.
- **Big files:** only the lines on screen are drawn each frame. The whole file is still read into memory at startup, which is fine up to a few hundred MB.

**Choices you might want changed**
- **Lines without a level** (stack traces, wrapped messages) take the level of the line before them. That way they show and hide together with the line they belong to.
- **Level matching** looks at the first two words of each line, ignores case and brackets, and accepts aliases: TRACE counts as DEBUG, WARNING as WARN, and FATAL/CRIT as ERROR.
- **Changing the filter keeps your place:** the view stays at the same point in the file instead of jumping back to the top.
