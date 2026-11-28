I've written the project below, but I haven't compiled or run it. Please run `cargo build` before you deploy it.

The project uses the crossterm that Ratatui re-exports (`ratatui::crossterm`) rather than listing crossterm separately in `Cargo.toml`. If you add your own crossterm version and it differs from Ratatui's, you can end up with two copies that don't share terminal state, which leads to broken raw mode and missing key events.

File: Cargo.toml
```toml
[package]
name = "logview"
version = "0.1.0"
edition = "2024"
rust-version = "1.86"
description = "Terminal log viewer with level filtering"

[[bin]]
name = "logview"
path = "src/main.rs"

[dependencies]
# Ratatui's default features include the crossterm backend; crossterm is used
# through the `ratatui::crossterm` re-export so the versions always match.
ratatui = "0.30"

[profile.release]
opt-level = 3
lto = "thin"
```

File: src/main.rs
```rust
//! logview — a small, robust terminal log viewer.
//!
//! Usage: logview <logfile>
//!
//! Keys:
//!   Up/Down, j/k        move one line
//!   PgUp/PgDn           move one page
//!   Home/End, g/G       jump to first/last line
//!   Left/Right, h/l     scroll horizontally
//!   f / Tab             cycle minimum level forward (DEBUG -> INFO -> WARN -> ERROR)
//!   F / Shift-Tab       cycle minimum level backward
//!   1-4                 set minimum level directly (1=DEBUG .. 4=ERROR)
//!   q / Esc / Ctrl-C    quit

use std::{
    env,
    ffi::OsString,
    fs,
    io::{self, IsTerminal},
    path::Path,
    process::ExitCode,
    time::Duration,
};

use ratatui::{
    DefaultTerminal, Frame,
    crossterm::event::{self, Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers},
    layout::{Constraint, Layout, Rect},
    style::{Color, Modifier, Style},
    text::Line,
    widgets::Paragraph,
};

/// Lines longer than this (in chars) are cut so one pathological line
/// (e.g. a minified JSON blob) can't make every frame slow.
const MAX_LINE_CHARS: usize = 32_768;
/// Columns moved per Left/Right press.
const HSCROLL_STEP: usize = 8;

// ---------------------------------------------------------------------------
// Levels
// ---------------------------------------------------------------------------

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

    fn style(self) -> Style {
        // Plain 16-color ANSI attributes only: these render correctly on
        // practically every terminal you might SSH from.
        match self {
            Level::Debug => Style::new().add_modifier(Modifier::DIM),
            Level::Info => Style::new(),
            Level::Warn => Style::new().fg(Color::Yellow),
            Level::Error => Style::new().fg(Color::Red),
        }
    }

    fn index(self) -> usize {
        self as usize
    }

    fn next(self) -> Level {
        Level::ALL[(self.index() + 1) % Level::ALL.len()]
    }

    fn prev(self) -> Level {
        Level::ALL[(self.index() + Level::ALL.len() - 1) % Level::ALL.len()]
    }

    fn from_token(token: &str) -> Option<Level> {
        let t = token.trim_matches(|c: char| matches!(c, '[' | ']' | '(' | ')' | '<' | '>' | ':' | ','));
        match t {
            "TRACE" | "DEBUG" => Some(Level::Debug),
            "INFO" | "NOTICE" => Some(Level::Info),
            "WARN" | "WARNING" => Some(Level::Warn),
            "ERROR" | "ERR" | "FATAL" | "CRITICAL" | "CRIT" | "PANIC" => Some(Level::Error),
            _ => None,
        }
    }
}

/// Finds the level among the first few whitespace-separated tokens, e.g.
/// `2026-11-27T09:00:01Z INFO  http: ...`. Returns `None` for lines that
/// carry no level (stack traces, wrapped output, blank lines).
fn parse_level(line: &str) -> Option<Level> {
    line.split_whitespace().take(3).find_map(Level::from_token)
}

// ---------------------------------------------------------------------------
// Loading
// ---------------------------------------------------------------------------

struct Entry {
    /// Sanitized, display-safe text.
    text: String,
    level: Level,
    /// Display width in terminal columns.
    width: usize,
}

/// Makes arbitrary log content safe to put on a terminal: expands tabs and
/// replaces control characters (including ESC, so log content can never
/// inject escape sequences into your terminal) with visible placeholders.
fn sanitize(s: &str) -> String {
    let mut out = String::with_capacity(s.len().min(MAX_LINE_CHARS));
    let mut col = 0usize;
    for (n, c) in s.chars().enumerate() {
        if n >= MAX_LINE_CHARS {
            out.push_str(" [... line truncated]");
            break;
        }
        match c {
            '\t' => {
                let spaces = 8 - col % 8;
                out.extend(std::iter::repeat_n(' ', spaces));
                col += spaces;
            }
            // C0 controls and DEL -> caret notation (^[ for ESC, ^? for DEL).
            c if (c as u32) < 0x20 || c == '\u{7f}' => {
                out.push('^');
                out.push(char::from((c as u8) ^ 0x40));
                col += 2;
            }
            // C1 controls and any other control chars.
            c if c.is_control() => {
                out.push('\u{FFFD}');
                col += 1;
            }
            c => {
                out.push(c);
                col += 1;
            }
        }
    }
    out
}

fn load(path: &Path) -> io::Result<Vec<Entry>> {
    let bytes = fs::read(path)?;
    if bytes.is_empty() {
        return Ok(Vec::new());
    }
    let body = bytes.strip_suffix(b"\n").unwrap_or(&bytes);

    let mut entries = Vec::new();
    // Lines without a level (e.g. stack-trace continuation lines) inherit the
    // level of the record above them, so filtering to ERROR keeps the whole
    // trace. Leading level-less lines count as INFO.
    let mut current = Level::Info;
    for raw in body.split(|&b| b == b'\n') {
        let raw = raw.strip_suffix(b"\r").unwrap_or(raw); // CRLF files
        // Invalid UTF-8 becomes U+FFFD instead of aborting the load.
        let text = sanitize(&String::from_utf8_lossy(raw));
        let level = match parse_level(&text) {
            Some(l) => {
                current = l;
                l
            }
            None => current,
        };
        let width = Line::raw(text.as_str()).width();
        entries.push(Entry { text, level, width });
    }
    Ok(entries)
}

// ---------------------------------------------------------------------------
// App state
// ---------------------------------------------------------------------------

struct App {
    name: String,
    entries: Vec<Entry>,
    min_level: Level,
    /// Indices into `entries` that pass the current filter.
    filtered: Vec<usize>,
    /// Index into `filtered` of the highlighted line.
    selected: usize,
    /// Index into `filtered` of the first visible line.
    offset: usize,
    /// Horizontal scroll in columns.
    hscroll: usize,
    /// Widest line among `filtered`, in columns.
    max_width: usize,
    /// List area size from the last frame (used for paging/clamping).
    view_height: usize,
    view_width: usize,
    quit: bool,
}

impl App {
    fn new(name: String, entries: Vec<Entry>) -> Self {
        let mut app = App {
            name,
            entries,
            min_level: Level::Debug,
            filtered: Vec::new(),
            selected: 0,
            offset: 0,
            hscroll: 0,
            max_width: 0,
            view_height: 0,
            view_width: 0,
            quit: false,
        };
        app.refilter();
        app
    }

    fn set_level(&mut self, level: Level) {
        if level != self.min_level {
            self.min_level = level;
            self.refilter();
        }
    }

    /// Rebuilds the filtered view, keeping the highlight on (or just above)
    /// the line that was highlighted before.
    fn refilter(&mut self) {
        let anchor = self.filtered.get(self.selected).copied();
        let min = self.min_level;
        self.filtered = self
            .entries
            .iter()
            .enumerate()
            .filter(|(_, e)| e.level >= min)
            .map(|(i, _)| i)
            .collect();
        self.max_width = self
            .filtered
            .iter()
            .map(|&i| self.entries[i].width)
            .max()
            .unwrap_or(0);
        self.selected = match anchor {
            Some(a) => self.filtered.partition_point(|&i| i <= a).saturating_sub(1),
            None => 0,
        };
        self.hscroll = self.hscroll.min(self.max_hscroll());
    }

    fn last_index(&self) -> usize {
        self.filtered.len().saturating_sub(1)
    }

    fn page(&self) -> usize {
        self.view_height.saturating_sub(1).max(1)
    }

    fn max_hscroll(&self) -> usize {
        self.max_width
            .saturating_sub(self.view_width)
            .min(u16::MAX as usize)
    }

    fn up(&mut self, n: usize) {
        self.selected = self.selected.saturating_sub(n);
    }

    fn down(&mut self, n: usize) {
        self.selected = self.selected.saturating_add(n).min(self.last_index());
    }

    fn handle(&mut self, ev: Event) {
        // Resize and other events need no state change; the loop redraws.
        if let Event::Key(key) = ev {
            // Ignore key releases (sent by some terminals/platforms).
            if key.kind != KeyEventKind::Release {
                self.handle_key(key);
            }
        }
    }

    fn handle_key(&mut self, key: KeyEvent) {
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        match key.code {
            KeyCode::Char('c') if ctrl => self.quit = true,
            KeyCode::Char('q') | KeyCode::Esc => self.quit = true,

            KeyCode::Up | KeyCode::Char('k') => self.up(1),
            KeyCode::Down | KeyCode::Char('j') => self.down(1),
            KeyCode::PageUp => self.up(self.page()),
            KeyCode::PageDown => self.down(self.page()),
            KeyCode::Home | KeyCode::Char('g') => self.selected = 0,
            KeyCode::End | KeyCode::Char('G') => self.selected = self.last_index(),

            KeyCode::Left | KeyCode::Char('h') => {
                self.hscroll = self.hscroll.saturating_sub(HSCROLL_STEP);
            }
            KeyCode::Right | KeyCode::Char('l') => {
                self.hscroll = (self.hscroll + HSCROLL_STEP).min(self.max_hscroll());
            }

            KeyCode::Char('f') | KeyCode::Tab => self.set_level(self.min_level.next()),
            KeyCode::Char('F') | KeyCode::BackTab => self.set_level(self.min_level.prev()),
            KeyCode::Char(c @ '1'..='4') => {
                self.set_level(Level::ALL[(c as u8 - b'1') as usize]);
            }
            _ => {}
        }
    }

    // -----------------------------------------------------------------------
    // Rendering
    // -----------------------------------------------------------------------

    fn render(&mut self, frame: &mut Frame) {
        let [list_area, status_area] =
            Layout::vertical([Constraint::Min(0), Constraint::Length(1)]).areas(frame.area());

        self.view_height = list_area.height as usize;
        self.view_width = list_area.width as usize;
        self.hscroll = self.hscroll.min(self.max_hscroll());
        self.selected = self.selected.min(self.last_index());

        // Keep the highlighted line on screen.
        if self.selected < self.offset {
            self.offset = self.selected;
        } else if self.view_height > 0 && self.selected >= self.offset + self.view_height {
            self.offset = self.selected + 1 - self.view_height;
        }
        // Don't leave blank space at the bottom (e.g. after a resize).
        self.offset = self
            .offset
            .min(self.filtered.len().saturating_sub(self.view_height));

        self.render_list(frame, list_area);
        self.render_status(frame, status_area);
    }

    fn render_list(&self, frame: &mut Frame, area: Rect) {
        if area.height == 0 || area.width == 0 {
            return;
        }

        if self.filtered.is_empty() {
            let msg = if self.entries.is_empty() {
                "(file is empty)".to_string()
            } else {
                format!("(no lines at level {} or above)", self.min_level.label())
            };
            frame.render_widget(
                Paragraph::new(Line::styled(msg, Style::new().add_modifier(Modifier::DIM))),
                area,
            );
            return;
        }

        // Only build widgets for the visible lines, so large files stay fast.
        let end = (self.offset + self.view_height).min(self.filtered.len());
        let lines: Vec<Line> = self.filtered[self.offset..end]
            .iter()
            .map(|&i| {
                let e = &self.entries[i];
                Line::styled(e.text.as_str(), e.level.style())
            })
            .collect();

        let hscroll = self.hscroll.min(u16::MAX as usize) as u16;
        frame.render_widget(Paragraph::new(lines).scroll((0, hscroll)), area);

        // Highlight the selected row across the full width.
        let row = self.selected - self.offset;
        if row < area.height as usize {
            let row_rect = Rect::new(area.x, area.y + row as u16, area.width, 1);
            frame
                .buffer_mut()
                .set_style(row_rect, Style::new().add_modifier(Modifier::REVERSED));
        }
    }

    fn render_status(&self, frame: &mut Frame, area: Rect) {
        if area.height == 0 || area.width == 0 {
            return;
        }
        let bar = Style::new().add_modifier(Modifier::REVERSED);

        let pos = if self.filtered.is_empty() { 0 } else { self.selected + 1 };
        let mut left = format!(
            " {} | level >= {} | {} of {} lines match | line {}/{}",
            self.name,
            self.min_level.label(),
            self.filtered.len(),
            self.entries.len(),
            pos,
            self.filtered.len(),
        );
        if self.hscroll > 0 {
            left.push_str(&format!(" | col +{}", self.hscroll));
        }
        left.push(' ');

        let left_line = Line::raw(left);
        let left_width = left_line.width();
        frame.render_widget(Paragraph::new(left_line).style(bar), area);

        // Key help on the right, only if it fits without overlapping.
        let help = Line::raw(" f:level  arrows/PgUp/PgDn:scroll  q:quit ");
        let help_width = help.width();
        if left_width + help_width < area.width as usize {
            let w = help_width as u16;
            let help_area = Rect::new(area.right() - w, area.y, w, 1);
            frame.render_widget(Paragraph::new(help).style(bar), help_area);
        }
    }
}

// ---------------------------------------------------------------------------
// Main loop
// ---------------------------------------------------------------------------

fn run(terminal: &mut DefaultTerminal, app: &mut App) -> io::Result<()> {
    while !app.quit {
        terminal.draw(|frame| app.render(frame))?;

        // Block until something happens, then drain anything already queued
        // before redrawing. Over a slow SSH link, held-down keys arrive in
        // bursts; handling them all and drawing once keeps the UI responsive.
        app.handle(event::read()?);
        while !app.quit && event::poll(Duration::ZERO)? {
            app.handle(event::read()?);
        }
    }
    Ok(())
}

fn usage(prog: &str) -> String {
    format!(
        "usage: {prog} <logfile>\n\n\
         keys: Up/Down PgUp/PgDn Home/End scroll, Left/Right pan,\n      \
         f/Tab cycle minimum level, 1-4 set level, q quit"
    )
}

fn main() -> ExitCode {
    let args: Vec<OsString> = env::args_os().collect();
    let prog = args
        .first()
        .map(|a| a.to_string_lossy().into_owned())
        .unwrap_or_else(|| "logview".into());

    if args.len() != 2 {
        eprintln!("{}", usage(&prog));
        return ExitCode::from(2);
    }
    if args[1] == "-h" || args[1] == "--help" {
        println!("{}", usage(&prog));
        return ExitCode::SUCCESS;
    }

    let path = Path::new(&args[1]);

    // Load everything before touching the terminal so errors print normally.
    let entries = match load(path) {
        Ok(e) => e,
        Err(e) => {
            eprintln!("{prog}: cannot read {}: {e}", path.display());
            return ExitCode::FAILURE;
        }
    };

    if !io::stdout().is_terminal() {
        eprintln!("{prog}: stdout is not a terminal");
        return ExitCode::FAILURE;
    }

    let name = sanitize(&path.display().to_string());
    let mut app = App::new(name, entries);

    // try_init enables raw mode + alternate screen and installs a panic hook
    // that restores the terminal, so a crash never leaves your SSH session
    // in a broken state.
    let mut terminal = match ratatui::try_init() {
        Ok(t) => t,
        Err(e) => {
            ratatui::restore();
            eprintln!("{prog}: failed to initialize terminal: {e}");
            return ExitCode::FAILURE;
        }
    };

    let result = run(&mut terminal, &mut app);
    ratatui::restore();

    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{prog}: {e}");
            ExitCode::FAILURE
        }
    }
}
```

Run it with `cargo run --release -- app.log`, or build it and run `target/debug/logview app.log`.

**Keys:**

| Key | Action |
|---|---|
| ↑/↓ or `j`/`k` | Move one line |
| PgUp/PgDn | Move one page |
| Home/End or `g`/`G` | Jump to first/last line |
| ←/→ or `h`/`l` | Scroll long lines sideways |
| `f` or Tab | Cycle the minimum level (DEBUG → INFO → WARN → ERROR) |
| `F` or Shift-Tab | Cycle the level backwards |
| `1`–`4` | Set the level directly |
| `q`, Esc or Ctrl-C | Quit |

The status bar shows the file name, the current level, how many lines match out of the total, and which line is highlighted.

**For use over SSH:**
- **Terminal cleanup:** the terminal is restored if the program panics or hits an error, so your session isn't left in a broken state.
- **Safe log content:** ANSI escape codes and other control characters in the log are shown as visible placeholders like `^[` instead of being sent to your terminal. Tabs are turned into spaces, invalid UTF-8 doesn't stop the file loading, and Windows line endings are handled.
- **Errors before the screen switches:** a missing or unreadable file, a wrong number of arguments, or output that isn't a terminal gives a normal error message and a non-zero exit code.
- **Speed:** only the lines on screen are drawn each frame. Keypresses that arrive in a burst over a slow link are all handled before one redraw. Resizing the window redraws correctly, including very small windows.
- **Colors:** only the basic 16 terminal colors and the dim attribute are used, so it looks right on almost any terminal.

**Behavior choices you may want to know about:**
- **Lines without a level** (stack traces, wrapped output) take the level of the line above. Filtering to ERROR then keeps the whole stack trace with its error.
- **Level names:** TRACE counts as DEBUG, WARNING as WARN, and FATAL or CRITICAL as ERROR.
- **Changing the filter** keeps the highlight on the same log line, or the nearest one above it.
- **Long lines** are cut at 32K characters.
- **No live updates:** the file is read once when the program starts and doesn't follow new lines as they're written.
