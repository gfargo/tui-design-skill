I wrote the complete project, but I haven't compiled it or run its tests, because I had no shell in this session. Run `cargo build && cargo test` first. The crate APIs used are listed at the end in case one of them has moved.

**How it works**
- **Screen:** the log takes the full screen, with no borders. One status line at the bottom shows the file name, the minimum level, the match count, which rows you're looking at, and key hints. Over SSH every cell matters, so there's no extra chrome.
- **Narrow terminals:** at 80 columns the status line shows everything. At 60 it drops the file name and some hints but keeps the level, the count and `? help`. Below 30×3 it says the terminal is too small and how big it needs to be, and `q` still quits.
- **Colors:** ERROR is red, WARN yellow, INFO default and DEBUG dim. The level word stays in each line, so the meaning survives `NO_COLOR` (crossterm already drops colors when it's set).
- **Changing the filter** keeps the same log line at the top of the screen. If you were at the bottom, you stay at the bottom.
- **Multi-line entries:** a line with no level, such as an indented stack trace, takes the level of the line above. Stack traces stay with their ERROR when you filter.

**Built for SSH use**
- **Terminal cleanup:** the terminal is restored on every exit path: `q`, Ctrl+C, an error, a panic, or SIGTERM/SIGHUP/SIGINT (so a dropped SSH session doesn't leave the app running). A second signal force-exits. Ctrl+Z suspends and redraws properly after `fg`.
- **Redraws:** the screen only redraws when something changes. Keys that pile up during network lag are handled in one batch.
- **No mouse capture,** so you can still select and copy log text in your terminal.
- **Unsafe log content:** escape sequences and control characters in the log are shown as `^[` and similar instead of being sent to your terminal. Invalid UTF-8 doesn't crash it, and tabs are expanded.
- **Long lines** are cut off at the screen edge rather than wrapped. ←/→ scroll sideways.
- **Pipes and scripts:** if stdout isn't a terminal (or you pass `--plain`), it prints the matching lines instead of opening the viewer, and `| head` exits cleanly. Bad arguments exit with code 2, an unreadable file with code 1.

**Keys:** ↑/↓ or `j`/`k` scroll one line, PgUp/PgDn (or `b`/Space) one page, Ctrl+U/D half a page. Home/End or `g`/`G` jump to the top or bottom, ←/→ scroll sideways and `0` resets. `l`/`L` raise/lower the minimum level and `1`–`4` pick it directly. `?` shows help, `q` or Ctrl+C quits, and Esc only closes help.

**Not included:** the file is read once at startup, so there's no live follow or reload, and a very large file means a short wait before the screen appears. Live follow is the natural next feature if you want it.

File: Cargo.toml
```toml
[package]
name = "logview"
version = "0.1.0"
edition = "2024"
rust-version = "1.86"
description = "A small terminal log viewer with level filtering"

[dependencies]
# Crossterm comes through Ratatui's re-export (`ratatui::crossterm`), so the
# build always has exactly one crossterm version, the one Ratatui uses.
ratatui = "0.30"

[target.'cfg(unix)'.dependencies]
# SIGTERM/SIGHUP/SIGINT -> clean shutdown, and SIGTSTP for Ctrl+Z suspend.
signal-hook = "0.3"

[profile.release]
lto = true
codegen-units = 1
```

File: src/main.rs
```rust
//! logview: a terminal log viewer with level filtering.
//!
//! `logview app.log` opens the full-screen viewer. When stdout is not a
//! terminal (or with `--plain`) it prints the matching lines instead, so it
//! also works in pipes and scripts.

mod app;
mod logfile;
mod tui;
mod ui;

use std::{
    ffi::{OsStr, OsString},
    io::{self, BufWriter, IsTerminal, Write},
    path::PathBuf,
    process::ExitCode,
};

use app::App;
use logfile::{Entry, Level};

const USAGE: &str = "\
logview - view a log file, filtered by level

Usage: logview [OPTIONS] FILE

Options:
  -l, --level LEVEL  minimum level to show: debug, info, warn, error [default: debug]
      --plain        print matching lines to stdout instead of opening the viewer
                     (automatic when stdout is not a terminal)
  -h, --help         show this help
  -V, --version      show the version

Keys in the viewer:
  Up/Down, j/k        scroll one line
  PgUp/PgDn, b/Space  scroll one page
  Ctrl+U / Ctrl+D     scroll half a page
  Home/End, g/G       jump to top / bottom
  Left/Right, 0       pan sideways / reset
  l / L               raise / lower the minimum level
  1 2 3 4             show DEBUG+ / INFO+ / WARN+ / ERROR
  ?                   key help
  Ctrl+Z              suspend
  q, Ctrl+C           quit
";

const SHORT_USAGE: &str =
    "usage: logview [--level LEVEL] [--plain] FILE\nTry 'logview --help' for more information.";

struct Options {
    path: PathBuf,
    level: Level,
    plain: bool,
}

enum Command {
    Run(Options),
    Help,
    Version,
}

fn main() -> ExitCode {
    let options = match parse_args(std::env::args_os().skip(1)) {
        Ok(Command::Run(options)) => options,
        Ok(Command::Help) => {
            print!("{USAGE}");
            return ExitCode::SUCCESS;
        }
        Ok(Command::Version) => {
            println!("logview {}", env!("CARGO_PKG_VERSION"));
            return ExitCode::SUCCESS;
        }
        Err(message) => {
            eprintln!("logview: {message}\n{SHORT_USAGE}");
            return ExitCode::from(2);
        }
    };

    // Read before touching the terminal, so a missing or unreadable file is a
    // plain error message on stderr instead of a flash of the alternate screen.
    let entries = match logfile::read_file(&options.path) {
        Ok(entries) => entries,
        Err(err) => {
            eprintln!("logview: cannot read {}: {err}", options.path.display());
            return ExitCode::from(1);
        }
    };

    if options.plain || !io::stdout().is_terminal() {
        return print_plain(&entries, options.level);
    }

    let source = logfile::sanitize(&options.path.display().to_string());
    match tui::run(App::new(source, entries, options.level)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            eprintln!("logview: terminal error: {err}");
            ExitCode::from(1)
        }
    }
}

/// Linear output for pipes, scripts, and screen readers: matching lines only,
/// no color, no layout.
fn print_plain(entries: &[Entry], level: Level) -> ExitCode {
    let mut out = BufWriter::new(io::stdout().lock());
    let result = logfile::matching(entries, level)
        .into_iter()
        .try_for_each(|i| writeln!(out, "{}", entries[i].text))
        .and_then(|()| out.flush());
    match result {
        Ok(()) => ExitCode::SUCCESS,
        // `logview app.log | head` closes the pipe early; that is not an error.
        Err(err) if err.kind() == io::ErrorKind::BrokenPipe => ExitCode::SUCCESS,
        Err(err) => {
            eprintln!("logview: write failed: {err}");
            ExitCode::from(1)
        }
    }
}

fn parse_args<I: IntoIterator<Item = OsString>>(args: I) -> Result<Command, String> {
    let mut path: Option<PathBuf> = None;
    let mut level = Level::Debug;
    let mut plain = false;
    let mut only_positional = false;
    let mut args = args.into_iter();

    while let Some(arg) = args.next() {
        if !only_positional {
            match arg.to_str() {
                Some("-h" | "--help") => return Ok(Command::Help),
                Some("-V" | "--version") => return Ok(Command::Version),
                Some("--plain") => {
                    plain = true;
                    continue;
                }
                Some("--") => {
                    only_positional = true;
                    continue;
                }
                Some("-l" | "--level") => {
                    let value = args
                        .next()
                        .ok_or("--level needs a value (debug, info, warn, error)")?;
                    level = parse_level(&value)?;
                    continue;
                }
                Some(s) if s.starts_with("--level=") => {
                    level = parse_level(OsStr::new(&s["--level=".len()..]))?;
                    continue;
                }
                Some(s) if s.starts_with('-') && s.len() > 1 => {
                    return Err(format!("unknown option '{s}'"));
                }
                _ => {}
            }
        }
        if path.replace(PathBuf::from(arg)).is_some() {
            return Err("expected exactly one log file".into());
        }
    }

    let path = path.ok_or("missing log file")?;
    Ok(Command::Run(Options { path, level, plain }))
}

fn parse_level(value: &OsStr) -> Result<Level, String> {
    value.to_str().and_then(Level::from_arg).ok_or_else(|| {
        format!(
            "invalid level '{}' (expected debug, info, warn, or error)",
            value.to_string_lossy()
        )
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(args: &[&str]) -> Result<Command, String> {
        parse_args(args.iter().map(OsString::from))
    }

    #[test]
    fn parses_a_single_file() {
        match parse(&["app.log"]) {
            Ok(Command::Run(o)) => {
                assert_eq!(o.path, PathBuf::from("app.log"));
                assert_eq!(o.level, Level::Debug);
                assert!(!o.plain);
            }
            _ => panic!("expected Run"),
        }
    }

    #[test]
    fn parses_level_and_plain() {
        match parse(&["--level", "WARN", "--plain", "app.log"]) {
            Ok(Command::Run(o)) => {
                assert_eq!(o.level, Level::Warn);
                assert!(o.plain);
            }
            _ => panic!("expected Run"),
        }
        match parse(&["--level=error", "app.log"]) {
            Ok(Command::Run(o)) => assert_eq!(o.level, Level::Error),
            _ => panic!("expected Run"),
        }
    }

    #[test]
    fn rejects_bad_input() {
        assert!(parse(&[]).is_err());
        assert!(parse(&["a.log", "b.log"]).is_err());
        assert!(parse(&["--level", "loud", "a.log"]).is_err());
        assert!(parse(&["--level"]).is_err());
        assert!(parse(&["--bogus", "a.log"]).is_err());
    }

    #[test]
    fn double_dash_allows_dash_files() {
        match parse(&["--", "-weird.log"]) {
            Ok(Command::Run(o)) => assert_eq!(o.path, PathBuf::from("-weird.log")),
            _ => panic!("expected Run"),
        }
    }
}
```

File: src/logfile.rs
```rust
//! Reading and classifying log lines. No terminal code lives here.

use std::{
    fs::File,
    io::{self, BufRead, BufReader},
    path::Path,
};

use ratatui::text::Span;

/// Tab stop used when expanding tabs (tabs would otherwise render unpredictably).
const TAB_WIDTH: usize = 4;

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum Level {
    Debug,
    Info,
    Warn,
    Error,
}

impl Level {
    pub const ALL: [Level; 4] = [Level::Debug, Level::Info, Level::Warn, Level::Error];

    pub fn name(self) -> &'static str {
        match self {
            Level::Debug => "DEBUG",
            Level::Info => "INFO",
            Level::Warn => "WARN",
            Level::Error => "ERROR",
        }
    }

    /// Next stricter level, wrapping from ERROR back to DEBUG.
    pub fn next(self) -> Self {
        match self {
            Level::Debug => Level::Info,
            Level::Info => Level::Warn,
            Level::Warn => Level::Error,
            Level::Error => Level::Debug,
        }
    }

    /// Next looser level, wrapping from DEBUG to ERROR.
    pub fn prev(self) -> Self {
        match self {
            Level::Debug => Level::Error,
            Level::Info => Level::Debug,
            Level::Warn => Level::Info,
            Level::Error => Level::Warn,
        }
    }

    /// Command-line spelling, case-insensitive.
    pub fn from_arg(s: &str) -> Option<Self> {
        match s.to_ascii_lowercase().as_str() {
            "debug" | "trace" => Some(Level::Debug),
            "info" => Some(Level::Info),
            "warn" | "warning" => Some(Level::Warn),
            "error" => Some(Level::Error),
            _ => None,
        }
    }

    /// A level word as it appears in a log line: `ERROR`, `[WARN]`, `INFO:`.
    /// Upper case only, to avoid matching ordinary words in messages.
    fn from_token(token: &str) -> Option<Self> {
        let t = token.trim_matches(|c: char| matches!(c, '[' | ']' | '(' | ')' | '<' | '>' | ':'));
        match t {
            "TRACE" | "DEBUG" => Some(Level::Debug),
            "INFO" | "NOTICE" => Some(Level::Info),
            "WARN" | "WARNING" => Some(Level::Warn),
            "ERROR" | "ERR" | "FATAL" | "CRITICAL" | "CRIT" | "PANIC" => Some(Level::Error),
            _ => None,
        }
    }
}

/// One display line of the log.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Entry {
    /// Sanitized text, safe to put on screen.
    pub text: String,
    /// The line's level. Lines without one (stack traces, wrapped messages)
    /// inherit the previous line's level; `None` only before the first
    /// levelled line, and such lines are shown at every filter.
    pub level: Option<Level>,
    /// Width in terminal cells, for horizontal panning limits.
    pub width: usize,
}

/// Finds the level in the first few whitespace-separated tokens
/// (`<timestamp> <LEVEL> ...` and `<LEVEL> ...` both work). Indented lines
/// are continuations of the previous entry and never carry their own level.
pub fn detect_level(line: &str) -> Option<Level> {
    if line.starts_with(char::is_whitespace) {
        return None;
    }
    line.split_whitespace().take(3).find_map(Level::from_token)
}

/// Streaming classifier, so a large file is not held twice in memory.
#[derive(Default)]
struct Parser {
    current: Option<Level>,
    entries: Vec<Entry>,
}

impl Parser {
    fn push(&mut self, line: &str) {
        if let Some(level) = detect_level(line) {
            self.current = Some(level);
        }
        let text = sanitize(line);
        let width = Span::raw(text.as_str()).width();
        self.entries.push(Entry { text, level: self.current, width });
    }
}

pub fn parse<I, S>(lines: I) -> Vec<Entry>
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let mut parser = Parser::default();
    for line in lines {
        parser.push(line.as_ref());
    }
    parser.entries
}

/// Reads the whole file. Invalid UTF-8 is replaced rather than rejected, and
/// both `\n` and `\r\n` line endings are accepted.
pub fn read_file(path: &Path) -> io::Result<Vec<Entry>> {
    let mut reader = BufReader::new(File::open(path)?);
    let mut parser = Parser::default();
    let mut buf = Vec::new();
    loop {
        buf.clear();
        if reader.read_until(b'\n', &mut buf)? == 0 {
            break;
        }
        if buf.last() == Some(&b'\n') {
            buf.pop();
            if buf.last() == Some(&b'\r') {
                buf.pop();
            }
        }
        parser.push(&String::from_utf8_lossy(&buf));
    }
    Ok(parser.entries)
}

/// Makes a line safe to draw: expands tabs and turns control characters
/// (including ESC, so logged ANSI sequences cannot reach the terminal) into
/// visible caret notation like `^[`.
pub fn sanitize(line: &str) -> String {
    let mut out = String::with_capacity(line.len());
    // Column in chars; close enough for tab stops in log output.
    let mut col = 0usize;
    for c in line.chars() {
        match c {
            '\t' => {
                let n = TAB_WIDTH - col % TAB_WIDTH;
                out.extend(std::iter::repeat_n(' ', n));
                col += n;
            }
            '\u{7f}' => {
                out.push_str("^?");
                col += 2;
            }
            c if (c as u32) < 0x20 => {
                out.push('^');
                out.push(char::from(b'@' + c as u8));
                col += 2;
            }
            '\u{80}'..='\u{9f}' => {
                out.push('?');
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

/// Indices of entries at or above `min`.
pub fn matching(entries: &[Entry], min: Level) -> Vec<usize> {
    entries
        .iter()
        .enumerate()
        .filter(|(_, e)| e.level.is_none_or(|l| l >= min))
        .map(|(i, _)| i)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_levels_in_the_sample_format() {
        assert_eq!(detect_level("2026-11-27T09:00:01Z INFO  http: GET /healthz 200 3ms"), Some(Level::Info));
        assert_eq!(detect_level("2026-11-27T09:00:02Z DEBUG cache: warmed"), Some(Level::Debug));
        assert_eq!(detect_level("2026-11-27T09:00:05Z WARN  db: slow query"), Some(Level::Warn));
        assert_eq!(detect_level("2026-11-27T09:00:11Z ERROR payments: timeout"), Some(Level::Error));
        assert_eq!(detect_level("[ERROR] boom"), Some(Level::Error));
        assert_eq!(detect_level("no level here at all"), None);
        assert_eq!(detect_level("    at ERROR handler"), None);
    }

    #[test]
    fn continuation_lines_inherit_the_previous_level() {
        let entries = parse([
            "stray header",
            "t ERROR failed",
            "    at frame one",
            "t INFO ok",
        ]);
        let levels: Vec<_> = entries.iter().map(|e| e.level).collect();
        assert_eq!(levels, [None, Some(Level::Error), Some(Level::Error), Some(Level::Info)]);
    }

    #[test]
    fn filter_keeps_unlevelled_lines() {
        let entries = parse(["header", "t DEBUG a", "t INFO b", "t WARN c", "t ERROR d"]);
        assert_eq!(matching(&entries, Level::Debug), [0, 1, 2, 3, 4]);
        assert_eq!(matching(&entries, Level::Info), [0, 2, 3, 4]);
        assert_eq!(matching(&entries, Level::Warn), [0, 3, 4]);
        assert_eq!(matching(&entries, Level::Error), [0, 4]);
    }

    #[test]
    fn sanitize_neutralizes_control_characters() {
        assert_eq!(sanitize("a\x1b[31mred"), "a^[[31mred");
        assert_eq!(sanitize("x\ry"), "x^My");
        assert_eq!(sanitize("del\x7f"), "del^?");
        assert_eq!(sanitize("a\tb"), "a   b");
        assert_eq!(sanitize("abcd\te"), "abcd    e");
        assert_eq!(sanitize("plain ünïcode 日本"), "plain ünïcode 日本");
    }

    #[test]
    fn width_counts_cells() {
        let entries = parse(["t INFO 日本"]);
        assert_eq!(entries[0].width, "t INFO ".len() + 4);
    }

    #[test]
    fn level_cycles_wrap() {
        assert_eq!(Level::Error.next(), Level::Debug);
        assert_eq!(Level::Debug.prev(), Level::Error);
        assert_eq!(Level::from_arg("Warning"), Some(Level::Warn));
    }
}
```

File: src/app.rs
```rust
//! Viewer state and key handling. Pure: no terminal I/O, so it is unit-tested
//! by feeding synthetic key events.

use ratatui::crossterm::event::{Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers};

use crate::logfile::{self, Entry, Level};

/// Columns moved per Left/Right press.
const PAN_STEP: isize = 8;

pub struct App {
    /// Display name of the file (sanitized).
    pub source: String,
    pub min_level: Level,
    pub show_help: bool,
    pub quit: bool,
    pub suspend_requested: bool,
    entries: Vec<Entry>,
    /// Indices into `entries` that pass the filter.
    visible: Vec<usize>,
    /// Widest visible line, in cells.
    max_width: usize,
    /// Index into `visible` of the top row on screen.
    offset: usize,
    /// Horizontal pan, in cells.
    hscroll: usize,
    /// Body size from the most recent draw.
    page: usize,
    view_width: usize,
}

impl App {
    pub fn new(source: String, entries: Vec<Entry>, min_level: Level) -> Self {
        let mut app = Self {
            source,
            min_level,
            show_help: false,
            quit: false,
            suspend_requested: false,
            entries,
            visible: Vec::new(),
            max_width: 0,
            offset: 0,
            hscroll: 0,
            page: 0,
            view_width: 0,
        };
        app.refilter();
        app
    }

    pub fn total(&self) -> usize {
        self.entries.len()
    }

    pub fn matching(&self) -> usize {
        self.visible.len()
    }

    pub fn hscroll(&self) -> usize {
        self.hscroll
    }

    /// 1-based inclusive range of filtered rows on screen.
    pub fn row_range(&self) -> (usize, usize) {
        let end = (self.offset + self.page.max(1)).min(self.visible.len());
        (self.offset + 1, end)
    }

    /// The entries currently on screen.
    pub fn window(&self) -> impl Iterator<Item = &Entry> + '_ {
        let end = (self.offset + self.page).min(self.visible.len());
        let start = self.offset.min(end);
        self.visible[start..end].iter().map(|&i| &self.entries[i])
    }

    /// Called by the renderer with the body size of this frame.
    pub fn set_viewport(&mut self, width: usize, height: usize) {
        self.view_width = width;
        self.page = height;
        self.clamp();
    }

    pub fn handle_event(&mut self, event: Event) -> bool {
        match event {
            Event::Key(key) => self.handle_key(key),
            Event::Resize(_, _) => true,
            _ => false,
        }
    }

    /// Applies one key press. Returns true when the screen needs a redraw.
    pub fn handle_key(&mut self, key: KeyEvent) -> bool {
        // Windows reports releases too; act on presses only.
        if key.kind != KeyEventKind::Press {
            return false;
        }
        let page = self.page.saturating_sub(1).max(1) as isize; // one row overlap
        let half = (self.page / 2).max(1) as isize;

        if key.modifiers.contains(KeyModifiers::CONTROL) {
            return match key.code {
                // Raw mode delivers Ctrl+C as a key, not SIGINT.
                KeyCode::Char('c') => {
                    self.quit = true;
                    true
                }
                KeyCode::Char('z') => {
                    self.suspend_requested = true;
                    false
                }
                KeyCode::Char('d') => self.scroll(half),
                KeyCode::Char('u') => self.scroll(-half),
                _ => false,
            };
        }
        if key.modifiers.contains(KeyModifiers::ALT) {
            return false;
        }

        if self.show_help {
            // The help overlay traps input; q and Esc close it, never quit.
            return match key.code {
                KeyCode::Esc | KeyCode::Char('?') | KeyCode::Char('q') => {
                    self.show_help = false;
                    true
                }
                _ => false,
            };
        }

        match key.code {
            KeyCode::Char('q') => {
                self.quit = true;
                true
            }
            KeyCode::Char('?') => {
                self.show_help = true;
                true
            }
            KeyCode::Up | KeyCode::Char('k') => self.scroll(-1),
            KeyCode::Down | KeyCode::Char('j') => self.scroll(1),
            KeyCode::PageUp | KeyCode::Char('b') => self.scroll(-page),
            KeyCode::PageDown | KeyCode::Char(' ') => self.scroll(page),
            KeyCode::Home | KeyCode::Char('g') => self.jump(0),
            KeyCode::End | KeyCode::Char('G') => self.jump(usize::MAX),
            KeyCode::Left => self.pan(-PAN_STEP),
            KeyCode::Right => self.pan(PAN_STEP),
            KeyCode::Char('0') => self.pan(isize::MIN),
            KeyCode::Char('l') => self.set_level(self.min_level.next()),
            KeyCode::Char('L') => self.set_level(self.min_level.prev()),
            KeyCode::Char(c @ '1'..='4') => self.set_level(Level::ALL[(c as u8 - b'1') as usize]),
            // Esc at the root does nothing: it never quits.
            _ => false,
        }
    }

    /// Changes the filter while keeping the user's place: the same log line
    /// stays at the top (or the nearest one after it), and a view pinned to
    /// the bottom stays at the bottom.
    pub fn set_level(&mut self, level: Level) -> bool {
        if level == self.min_level {
            return false;
        }
        let at_bottom = self.page > 0 && self.offset > 0 && self.offset >= self.max_offset();
        let anchor = self.visible.get(self.offset).copied();

        self.min_level = level;
        self.refilter();

        self.offset = anchor.map_or(0, |raw| self.visible.partition_point(|&i| i < raw));
        if at_bottom {
            self.offset = self.max_offset();
        }
        self.clamp();
        true
    }

    fn refilter(&mut self) {
        self.visible = logfile::matching(&self.entries, self.min_level);
        self.max_width = self
            .visible
            .iter()
            .map(|&i| self.entries[i].width)
            .max()
            .unwrap_or(0);
    }

    fn max_offset(&self) -> usize {
        self.visible.len().saturating_sub(self.page.max(1))
    }

    fn max_hscroll(&self) -> usize {
        self.max_width
            .saturating_sub(self.view_width)
            .min(u16::MAX as usize)
    }

    fn clamp(&mut self) {
        self.offset = self.offset.min(self.max_offset());
        self.hscroll = self.hscroll.min(self.max_hscroll());
    }

    fn scroll(&mut self, delta: isize) -> bool {
        let before = self.offset;
        self.offset = self.offset.saturating_add_signed(delta).min(self.max_offset());
        self.offset != before
    }

    fn jump(&mut self, target: usize) -> bool {
        let before = self.offset;
        self.offset = target.min(self.max_offset());
        self.offset != before
    }

    fn pan(&mut self, delta: isize) -> bool {
        let before = self.hscroll;
        self.hscroll = self.hscroll.saturating_add_signed(delta).min(self.max_hscroll());
        self.hscroll != before
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> App {
        let entries = logfile::parse([
            "t INFO a",
            "t DEBUG b",
            "t WARN c",
            "  continuation of c",
            "t ERROR d",
            "t INFO e",
        ]);
        App::new("test.log".into(), entries, Level::Debug)
    }

    fn press(app: &mut App, code: KeyCode) -> bool {
        app.handle_key(KeyEvent::new(code, KeyModifiers::NONE))
    }

    fn ctrl(app: &mut App, c: char) -> bool {
        app.handle_key(KeyEvent::new(KeyCode::Char(c), KeyModifiers::CONTROL))
    }

    fn top_text(app: &App) -> String {
        app.window().next().map(|e| e.text.clone()).unwrap_or_default()
    }

    #[test]
    fn l_cycles_the_minimum_level_and_updates_counts() {
        let mut app = fixture();
        assert_eq!(app.matching(), 6);
        press(&mut app, KeyCode::Char('l'));
        assert_eq!((app.min_level, app.matching()), (Level::Info, 5));
        press(&mut app, KeyCode::Char('l'));
        assert_eq!((app.min_level, app.matching()), (Level::Warn, 3));
        press(&mut app, KeyCode::Char('l'));
        assert_eq!((app.min_level, app.matching()), (Level::Error, 1));
        press(&mut app, KeyCode::Char('l'));
        assert_eq!((app.min_level, app.matching()), (Level::Debug, 6));
        press(&mut app, KeyCode::Char('L'));
        assert_eq!(app.min_level, Level::Error);
        press(&mut app, KeyCode::Char('2'));
        assert_eq!(app.min_level, Level::Info);
    }

    #[test]
    fn scrolling_clamps_to_the_content() {
        let mut app = fixture();
        app.set_viewport(80, 2);
        assert!(!press(&mut app, KeyCode::Up));
        press(&mut app, KeyCode::PageDown);
        assert_eq!(top_text(&app), "t DEBUG b");
        press(&mut app, KeyCode::End);
        assert_eq!(app.row_range(), (5, 6));
        assert!(!press(&mut app, KeyCode::Down));
        press(&mut app, KeyCode::Home);
        assert_eq!(app.row_range(), (1, 2));
    }

    #[test]
    fn filter_change_keeps_the_top_line_anchored() {
        let mut app = fixture();
        app.set_viewport(80, 2);
        press(&mut app, KeyCode::Down);
        press(&mut app, KeyCode::Down);
        assert_eq!(top_text(&app), "t WARN c");
        app.set_level(Level::Warn);
        assert_eq!(top_text(&app), "t WARN c");
        app.set_level(Level::Debug);
        assert_eq!(top_text(&app), "t WARN c");
    }

    #[test]
    fn filter_change_keeps_a_bottom_view_at_the_bottom() {
        let mut app = fixture();
        app.set_viewport(80, 2);
        press(&mut app, KeyCode::End);
        app.set_level(Level::Warn);
        // WARN+ is [c, continuation, d]; bottom two rows on screen.
        assert_eq!(app.row_range(), (2, 3));
    }

    #[test]
    fn quit_keys_follow_the_ladder() {
        let mut app = fixture();
        press(&mut app, KeyCode::Esc);
        assert!(!app.quit, "Esc never quits");

        press(&mut app, KeyCode::Char('?'));
        assert!(app.show_help);
        press(&mut app, KeyCode::Char('q'));
        assert!(!app.show_help && !app.quit, "q closes help first");

        press(&mut app, KeyCode::Char('q'));
        assert!(app.quit);

        let mut app = fixture();
        app.show_help = true;
        ctrl(&mut app, 'c');
        assert!(app.quit, "Ctrl+C quits from anywhere");
    }

    #[test]
    fn ctrl_z_requests_suspend() {
        let mut app = fixture();
        ctrl(&mut app, 'z');
        assert!(app.suspend_requested);
    }

    #[test]
    fn panning_stops_at_the_longest_line() {
        let entries = logfile::parse(["t INFO 0123456789012345678901234567890123456789"]);
        let mut app = App::new("x".into(), entries, Level::Debug);
        app.set_viewport(30, 5);
        for _ in 0..10 {
            press(&mut app, KeyCode::Right);
        }
        assert_eq!(app.hscroll(), 47 - 30);
        press(&mut app, KeyCode::Char('0'));
        assert_eq!(app.hscroll(), 0);
    }

    #[test]
    fn empty_file_is_safe_to_navigate() {
        let mut app = App::new("empty.log".into(), Vec::new(), Level::Debug);
        app.set_viewport(80, 10);
        press(&mut app, KeyCode::PageDown);
        press(&mut app, KeyCode::End);
        press(&mut app, KeyCode::Char('l'));
        assert_eq!(app.matching(), 0);
        assert_eq!(app.window().count(), 0);
    }
}
```

File: src/ui.rs
```rust
//! Rendering. Reads `App`, and tells it the viewport size each frame.

use ratatui::{
    Frame,
    layout::{Constraint, Layout, Rect},
    style::{Modifier, Style},
    text::{Line, Span},
    widgets::{Block, Clear, Paragraph, Wrap},
};

use crate::app::App;

/// Smallest terminal the layout supports; below this the too-small state shows.
pub const MIN_WIDTH: u16 = 30;
pub const MIN_HEIGHT: u16 = 3;

const HELP: &[(&str, &str)] = &[
    ("Up/Down  k/j", "scroll one line"),
    ("PgUp/PgDn  b/Space", "scroll one page"),
    ("Ctrl+U / Ctrl+D", "scroll half a page"),
    ("Home/End  g/G", "jump to top / bottom"),
    ("Left/Right  0", "pan sideways / reset"),
    ("l / L", "raise / lower min level"),
    ("1 2 3 4", "DEBUG / INFO / WARN / ERROR"),
    ("Ctrl+Z", "suspend to shell"),
    ("q  Ctrl+C", "quit"),
    ("? / Esc", "close this help"),
];
const HELP_KEY_COL: usize = 20;
const HELP_WIDTH: u16 = 52;

/// Status-line hints, longest first; the renderer picks what fits.
const HINTS: [&str; 4] = [
    "l level | PgUp/PgDn page | ? help | q quit",
    "l level | ? help | q quit",
    "? help | q quit",
    "? help",
];

/// Semantic styles. Colors are the 16 ANSI theme colors so they follow the
/// user's palette; crossterm drops them under NO_COLOR, and the level word in
/// each line still carries the meaning.
mod theme {
    use crate::logfile::Level;
    use ratatui::style::{Color, Modifier, Style};

    pub fn level(level: Option<Level>) -> Style {
        match level {
            Some(Level::Error) => Style::new().fg(Color::Red),
            Some(Level::Warn) => Style::new().fg(Color::Yellow),
            Some(Level::Debug) => Style::new().add_modifier(Modifier::DIM),
            Some(Level::Info) | None => Style::new(),
        }
    }

    pub fn status() -> Style {
        Style::new().add_modifier(Modifier::REVERSED)
    }

    pub fn muted() -> Style {
        Style::new().add_modifier(Modifier::DIM)
    }
}

pub fn draw(app: &mut App, frame: &mut Frame) {
    let area = frame.area();
    if area.width < MIN_WIDTH || area.height < MIN_HEIGHT {
        draw_too_small(frame, area);
        return;
    }

    let [body, status] = Layout::vertical([Constraint::Fill(1), Constraint::Length(1)]).areas(area);
    app.set_viewport(body.width as usize, body.height as usize);

    draw_body(app, frame, body);
    frame.render_widget(
        Paragraph::new(status_text(app, status.width as usize)).style(theme::status()),
        status,
    );

    if app.show_help {
        draw_help(frame, area);
    }
}

fn draw_body(app: &App, frame: &mut Frame, area: Rect) {
    let message = if app.total() == 0 {
        Some(format!("{} is empty.", app.source))
    } else if app.matching() == 0 {
        Some(format!(
            "No lines at {} or above. All {} lines are hidden; press 1 to show every level.",
            app.min_level.name(),
            app.total()
        ))
    } else {
        None
    };

    if let Some(message) = message {
        frame.render_widget(
            Paragraph::new(message).style(theme::muted()).wrap(Wrap { trim: true }),
            area,
        );
        return;
    }

    // Only the rows on screen are built, so file size does not affect frame cost.
    let lines: Vec<Line> = app
        .window()
        .map(|e| Line::styled(e.text.as_str(), theme::level(e.level)))
        .collect();
    // No wrapping: long lines truncate at the edge and pan with Left/Right.
    frame.render_widget(Paragraph::new(lines).scroll((0, app.hscroll() as u16)), area);
}

/// The one-line status bar: what is shown on the left, key hints on the
/// right. Lower-priority pieces drop first as the terminal narrows: long
/// hints, then the file name, then the row position. The level, the match
/// count, and `? help` stay.
pub fn status_text(app: &App, width: usize) -> String {
    let level = format!("level {}+", app.min_level.name());
    let count = format!("{}/{} match", app.matching(), app.total());
    let mut position = Vec::new();
    if app.matching() > 0 {
        let (first, last) = app.row_range();
        position.push(format!("rows {first}-{last}"));
    }
    if app.hscroll() > 0 {
        position.push(format!("col +{}", app.hscroll()));
    }

    let join = |parts: &[&str]| {
        parts
            .iter()
            .filter(|p| !p.is_empty())
            .copied()
            .collect::<Vec<_>>()
            .join(" | ")
    };
    let position = position.join(" ");
    let full = join(&[&app.source, &level, &count, &position]);
    let short = join(&[&level, &count, &position]);
    let minimal = join(&[&level, &count]);

    let candidates = [
        (&full, 0),
        (&short, 0),
        (&full, 1),
        (&short, 1),
        (&full, 2),
        (&short, 2),
        (&minimal, 2),
        (&minimal, 3),
    ];
    for (left, hint) in candidates {
        let right = HINTS[hint];
        let used = 1 + cells(left) + cells(right) + 1;
        if used + 2 <= width {
            let gap = width - used;
            return format!(" {left}{}{right} ", " ".repeat(gap));
        }
    }
    format!(" {minimal}")
}

fn cells(s: &str) -> usize {
    Span::raw(s).width()
}

fn draw_too_small(frame: &mut Frame, area: Rect) {
    let lines = vec![
        Line::from("Terminal too small"),
        Line::from(format!(
            "need {MIN_WIDTH}x{MIN_HEIGHT}, have {}x{}",
            area.width, area.height
        )),
        Line::from("q quit"),
    ];
    frame.render_widget(Paragraph::new(lines).wrap(Wrap { trim: true }), area);
}

fn draw_help(frame: &mut Frame, area: Rect) {
    let width = HELP_WIDTH.min(area.width);
    let height = (HELP.len() as u16 + 2).min(area.height);
    let rect = Rect::new(
        area.x + (area.width - width) / 2,
        area.y + (area.height - height) / 3, // slightly above center
        width,
        height,
    );

    let key_style = Style::new().add_modifier(Modifier::BOLD);
    let lines: Vec<Line> = HELP
        .iter()
        .map(|(key, action)| {
            Line::from(vec![
                Span::styled(format!(" {key:<HELP_KEY_COL$}"), key_style),
                Span::raw(*action),
            ])
        })
        .collect();

    frame.render_widget(Clear, rect);
    frame.render_widget(
        Paragraph::new(lines).block(
            Block::bordered()
                .title(" Keys ")
                .title_bottom(" Esc close "),
        ),
        rect,
    );
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::logfile::{self, Level};
    use ratatui::{Terminal, backend::TestBackend};

    fn fixture() -> App {
        let entries = logfile::parse([
            "t INFO a",
            "t DEBUG b",
            "t WARN c",
            "  continuation of c",
            "t ERROR d",
            "t INFO e",
        ]);
        App::new("test.log".into(), entries, Level::Debug)
    }

    fn render(app: &mut App, width: u16, height: u16) -> Vec<String> {
        let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
        terminal.draw(|f| draw(app, f)).unwrap();
        let buf = terminal.backend().buffer();
        (0..height)
            .map(|y| (0..width).map(|x| buf[(x, y)].symbol()).collect())
            .collect()
    }

    #[test]
    fn renders_lines_and_status_at_80x24() {
        let mut app = fixture();
        let rows = render(&mut app, 80, 24);
        assert!(rows[0].starts_with("t INFO a"));
        assert!(rows[5].starts_with("t INFO e"));
        let status = &rows[23];
        assert!(status.contains("test.log"), "{status}");
        assert!(status.contains("level DEBUG+ | 6/6 match | rows 1-6"), "{status}");
        assert!(status.contains("? help"), "{status}");
    }

    #[test]
    fn status_drops_low_priority_parts_at_60_columns() {
        let mut app = fixture();
        let rows = render(&mut app, 60, 10);
        let status = &rows[9];
        assert!(status.contains("level DEBUG+ | 6/6 match"), "{status}");
        assert!(status.contains("? help"), "{status}");
        assert!(!status.contains("test.log"), "{status}");
    }

    #[test]
    fn status_reflects_the_filter() {
        let mut app = fixture();
        app.set_level(Level::Warn);
        let rows = render(&mut app, 80, 24);
        assert!(rows[0].starts_with("t WARN c"));
        assert!(rows[23].contains("level WARN+ | 3/6 match"), "{}", rows[23]);
    }

    #[test]
    fn too_small_state_names_the_minimum() {
        let mut app = fixture();
        let rows = render(&mut app, 25, 2);
        assert!(rows[0].contains("Terminal too small"), "{rows:?}");
    }

    #[test]
    fn empty_states_explain_themselves() {
        let mut app = App::new("empty.log".into(), Vec::new(), Level::Debug);
        let rows = render(&mut app, 60, 10);
        assert!(rows[0].contains("empty.log is empty."));
        assert!(rows[9].contains("0/0 match"));

        let mut app = App::new("x.log".into(), logfile::parse(["t INFO a"]), Level::Error);
        let rows = render(&mut app, 80, 10);
        assert!(rows[0].contains("No lines at ERROR or above"), "{rows:?}");
    }

    #[test]
    fn help_overlay_lists_keys() {
        let mut app = fixture();
        app.show_help = true;
        let screen = render(&mut app, 80, 24).join("\n");
        assert!(screen.contains("Keys"));
        assert!(screen.contains("raise / lower min level"));
        assert!(screen.contains("suspend to shell"));
    }
}
```

File: src/tui.rs
```rust
//! Terminal lifecycle: setup, the event loop, suspend, and teardown on every
//! exit path (normal quit, error, panic, and termination signals).

use std::{
    io,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::Duration,
};

use ratatui::{
    DefaultTerminal,
    crossterm::{cursor::Show, event, execute},
};

use crate::{app::App, ui};

/// How often the loop wakes without input, to notice termination signals.
/// Nothing is redrawn on these wakeups unless state changed.
const POLL_INTERVAL: Duration = Duration::from_millis(250);

pub fn run(mut app: App) -> io::Result<()> {
    let shutdown = Arc::new(AtomicBool::new(false));
    register_shutdown_signals(&shutdown)?;

    // try_init enables raw mode, enters the alternate screen, and installs a
    // panic hook that restores the terminal. It is not transactional, so
    // restore on failure too.
    let mut terminal = match ratatui::try_init() {
        Ok(terminal) => terminal,
        Err(err) => {
            ratatui::restore();
            return Err(err);
        }
    };
    show_cursor_on_panic();

    let result = match event_loop(&mut terminal, &mut app, &shutdown) {
        // After SIGHUP (SSH dropped) reads and writes fail; that is expected.
        Err(_) if shutdown.load(Ordering::Relaxed) => Ok(()),
        other => other,
    };

    let _ = terminal.show_cursor();
    ratatui::restore();
    result
}

fn event_loop(
    terminal: &mut DefaultTerminal,
    app: &mut App,
    shutdown: &AtomicBool,
) -> io::Result<()> {
    let mut dirty = true;
    while !app.quit {
        if shutdown.load(Ordering::Relaxed) {
            break;
        }
        if std::mem::take(&mut dirty) {
            terminal.draw(|frame| ui::draw(app, frame))?;
        }
        if !event::poll(POLL_INTERVAL)? {
            continue;
        }
        // Handle everything already queued before drawing again, so held
        // keys over a slow SSH link don't make the screen lag behind.
        loop {
            dirty |= app.handle_event(event::read()?);
            if app.quit || app.suspend_requested || !event::poll(Duration::ZERO)? {
                break;
            }
        }
        if std::mem::take(&mut app.suspend_requested) {
            suspend(terminal)?;
            dirty = true;
        }
    }
    Ok(())
}

/// Ratatui's hook restores raw mode and the screen; also bring the cursor back.
fn show_cursor_on_panic() {
    let previous = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        let _ = execute!(io::stdout(), Show);
        previous(info);
    }));
}

/// Ctrl+Z: hand the terminal back to the shell, stop, and redraw on `fg`.
#[cfg(unix)]
fn suspend(terminal: &mut DefaultTerminal) -> io::Result<()> {
    use ratatui::crossterm::terminal::{EnterAlternateScreen, enable_raw_mode};

    let _ = terminal.show_cursor();
    ratatui::restore();
    // Returns once the shell resumes us with SIGCONT.
    signal_hook::low_level::raise(signal_hook::consts::SIGTSTP)?;
    enable_raw_mode()?;
    execute!(io::stdout(), EnterAlternateScreen)?;
    terminal.clear()?; // the next draw repaints every cell
    Ok(())
}

/// Windows has no job control; Ctrl+Z is ignored there.
#[cfg(not(unix))]
fn suspend(_terminal: &mut DefaultTerminal) -> io::Result<()> {
    Ok(())
}

/// SIGTERM, SIGHUP (the SSH session went away), and SIGINT from `kill` set a
/// flag the loop checks, so the app exits through normal teardown. A second
/// signal while the flag is set exits immediately, as an escape hatch.
#[cfg(unix)]
fn register_shutdown_signals(flag: &Arc<AtomicBool>) -> io::Result<()> {
    use signal_hook::consts::{SIGHUP, SIGINT, SIGTERM};
    use signal_hook::flag as sigflag;

    for signal in [SIGTERM, SIGHUP, SIGINT] {
        // Order matters: the conditional exit must be registered first.
        sigflag::register_conditional_shutdown(signal, 1, Arc::clone(flag))?;
        sigflag::register(signal, Arc::clone(flag))?;
    }
    Ok(())
}

#[cfg(not(unix))]
fn register_shutdown_signals(_flag: &Arc<AtomicBool>) -> io::Result<()> {
    Ok(())
}
```

**Running it:** build it, then run `target/debug/logview app.log`. `--level warn` sets the starting level, and `logview app.log | grep db` prints plain filtered lines.

**If the build fails,** these are the 0.30-specific APIs the code relies on, and what to check first:
- `ratatui::try_init` and `ratatui::restore`
- `Layout::areas` and `Constraint::Fill`
- `Block::title_bottom`
- indexing a `Buffer` as `buf[(x, y)]` (only in the tests)
- signal-hook's `register_conditional_shutdown`

It's also worth running `cargo tree -p crossterm` once to confirm the build has only one crossterm version. Crossterm comes in through Ratatui so the two always match.
