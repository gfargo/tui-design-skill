I wrote the complete project below, but I had no shell here, so I couldn't run `cargo build` or `cargo test`. I checked the code by hand against the Ratatui 0.30 / crossterm 0.29 APIs. If the build fails, paste me the error and I'll fix it.

## How it's laid out

It's a full-screen app with one pane and no borders. Every row is log data except one status line at the bottom.

```
80 columns
2026-11-27T09:00:05Z WARN  db: slow query on orders_by_customer took 912ms
2026-11-27T09:00:11Z ERROR payments: card processor timeout after 30s (order 8813)   <- cursor row (reversed)
...
 level>=WARN  9/28 lines  line 7             PgUp/PgDn page  f level  ? help  q quit

60 columns (tmux split)
2026-11-27T09:00:11Z ERROR payments: card processor timeo>
 level>=WARN  9/28 lines  line 7    f level  ? help  q quit
```

**Keys**
- **Scrolling:** `↑↓`/`j k`, `PgUp`/`PgDn`/`Space`, `Ctrl+U`/`Ctrl+D` (half page), `Home`/`End`/`g G`, `←→` to pan long lines sideways.
- **Level filter:** `f` cycles DEBUG → INFO → WARN → ERROR. `1`–`4` jump straight to one.
- **Other:** `?` shows help, `q` or `Ctrl+C` quits, `Ctrl+Z` suspends.
- `Esc` never quits.

**How it behaves**
- **Status line:** shows the current minimum level, how many lines match out of the total, and the file line number under the cursor.
- **Changing the filter:** the cursor stays on the same line, or the nearest one that's still shown, at the same height on screen.
- **Lines without a level** (stack traces, continuation lines) take the level of the line above. So an ERROR's stack trace stays with it under the ERROR filter.
- **Narrow terminals:** key hints drop from the right to fit the width, and `? help` stays as long as there's room for it. Lines wider than the screen end in `>`.
- **Too small:** below 30×3 it shows a "terminal too small" message instead of a broken layout.
- **Every state has a message:** loading, empty file, no lines matching the filter, and read errors. A read error keeps the lines already loaded and shows `! read error` on the status line.

## What makes it hold up over SSH

- **Stays responsive:** the file is read on a background thread, so a large log doesn't freeze the screen. Keys pressed while waiting are handled together before one redraw, so holding an arrow key doesn't pile up redraws.
- **Little traffic:** it only redraws when something changed, and each frame is wrapped in synchronized output (terminals that don't support it ignore it).
- **No terminal queries, no mouse capture:** nothing waits on a network round trip, and normal text selection still works. It uses only the 16 basic colors.
- **Safe log contents:** control characters and escape sequences in the log are shown as `^[`, so a log line can't take over your terminal. Tabs are expanded, invalid UTF-8 and bidi controls become `?`, and very long lines are cut at 8K characters.
- **Clean exits:**
  - The terminal is restored on `q`, `Ctrl+C`, errors and panics.
  - `kill` (SIGTERM) or SIGINT triggers a clean shutdown.
  - `Ctrl+Z` restores the terminal before suspending, and redraws everything after `fg`.
  - If the SSH connection drops, the default hangup behavior ends the process, since there's no terminal left to restore.
- **Works without a terminal:** if stdout isn't a terminal, or you pass `--plain`, it prints the matching lines instead, e.g. `logview --level warn app.log | grep db`.
- **Exit codes:** 1 if the file can't be opened (the message goes to stderr, before the screen changes), 2 for bad arguments.
- **Colors without color:** the level word is in every line, ERROR is also bold and DEBUG dim, so `NO_COLOR` loses nothing.

Not included: following a file as it grows (`tail -f`), and search. Both would fit into the current structure.

There are unit tests for level detection, filtering, the cursor staying put, scrolling and cleaning up log text, plus screen tests at 80×24, 60 columns and below the minimum size. Run them with `cargo test`.

File: Cargo.toml
```toml
[package]
name = "logview"
version = "0.1.0"
edition = "2021"
rust-version = "1.86"
description = "A terminal log viewer with level coloring and filtering"

[[bin]]
name = "logview"
path = "src/main.rs"

[dependencies]
# Crossterm is used through ratatui's re-export (ratatui::crossterm) so there is
# exactly one crossterm version in the build.
ratatui = "0.30"

[target.'cfg(unix)'.dependencies]
signal-hook = "0.3"

[profile.release]
lto = true
codegen-units = 1
```

File: src/main.rs
```rust
//! logview: view a log file in the terminal, colored and filtered by level.

mod app;
mod logfile;
mod ui;

use std::ffi::{OsStr, OsString};
use std::fs::File;
use std::io::{self, BufRead, BufReader, BufWriter, IsTerminal, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver};
use std::sync::Arc;
use std::time::Duration;

use ratatui::crossterm::event;
use ratatui::crossterm::execute;
use ratatui::crossterm::terminal::{BeginSynchronizedUpdate, EndSynchronizedUpdate};
use ratatui::DefaultTerminal;

use crate::app::App;
use crate::logfile::{Level, LoadMsg};

const USAGE: &str = "\
Usage: logview [OPTIONS] <FILE>

View a log file in the terminal, colored and filtered by level.

Options:
  -l, --level <LEVEL>  Initial minimum level: debug, info, warn, error [default: debug]
      --plain          Print matching lines to stdout instead of opening the viewer
                       (automatic when stdout is not a terminal)
  -h, --help           Show this help
  -V, --version        Show the version

Keys:
  Up/Down, j/k     scroll one line       PgUp/PgDn, Space  scroll one page
  Home/End, g/G    first/last line       Left/Right        pan long lines
  f                cycle minimum level   1-4               DEBUG/INFO/WARN/ERROR
  ?                help                  q, Ctrl+C         quit
";

/// Poll interval while idle; bounds how long a SIGTERM waits to be noticed.
const IDLE_POLL: Duration = Duration::from_millis(250);
/// Poll interval while the file is still loading, so new lines show promptly.
const LOADING_POLL: Duration = Duration::from_millis(30);

struct Options {
    path: PathBuf,
    min_level: Level,
    plain: bool,
}

enum Command {
    Run(Options),
    Help,
    Version,
}

fn main() -> ExitCode {
    let opts = match parse_args(std::env::args_os().skip(1)) {
        Ok(Command::Run(opts)) => opts,
        Ok(Command::Help) => {
            let _ = io::stdout().write_all(USAGE.as_bytes());
            return ExitCode::SUCCESS;
        }
        Ok(Command::Version) => {
            let _ = writeln!(io::stdout(), "logview {}", env!("CARGO_PKG_VERSION"));
            return ExitCode::SUCCESS;
        }
        Err(msg) => {
            report(&format!("{msg}\nTry 'logview --help' for usage."));
            return ExitCode::from(2);
        }
    };

    // Open before touching the terminal, so a bad path is a plain stderr error.
    let file = match open_log(&opts.path) {
        Ok(file) => file,
        Err(err) => {
            report(&format!("cannot open {}: {err}", opts.path.display()));
            return ExitCode::from(1);
        }
    };

    let result = if opts.plain || !io::stdout().is_terminal() {
        run_plain(file, opts.min_level)
    } else {
        run_tui(file, &opts)
    };

    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) if err.kind() == io::ErrorKind::BrokenPipe => ExitCode::SUCCESS,
        Err(err) => {
            report(&err.to_string());
            ExitCode::from(1)
        }
    }
}

/// Write a diagnostic without panicking if stderr is gone.
fn report(msg: &str) {
    let _ = writeln!(io::stderr(), "logview: {msg}");
}

fn parse_args(args: impl IntoIterator<Item = OsString>) -> Result<Command, String> {
    let mut path: Option<PathBuf> = None;
    let mut min_level = Level::Debug;
    let mut plain = false;
    let mut only_paths = false;
    let mut args = args.into_iter();

    while let Some(arg) = args.next() {
        if !only_paths {
            match arg.to_str() {
                Some("-h" | "--help") => return Ok(Command::Help),
                Some("-V" | "--version") => return Ok(Command::Version),
                Some("--plain") => {
                    plain = true;
                    continue;
                }
                Some("--") => {
                    only_paths = true;
                    continue;
                }
                Some("-l" | "--level") => {
                    let value = args
                        .next()
                        .ok_or("--level needs a value: debug, info, warn, or error")?;
                    min_level = parse_level_arg(&value)?;
                    continue;
                }
                Some(s) if s.starts_with("--level=") => {
                    min_level = parse_level_arg(OsStr::new(&s["--level=".len()..]))?;
                    continue;
                }
                Some(s) if s.starts_with('-') && s.len() > 1 => {
                    return Err(format!("unknown option '{s}'"));
                }
                _ => {}
            }
        }
        if path.replace(PathBuf::from(arg)).is_some() {
            return Err("expected exactly one log file".to_string());
        }
    }

    let path = path.ok_or("missing the log file argument")?;
    Ok(Command::Run(Options { path, min_level, plain }))
}

fn parse_level_arg(value: &OsStr) -> Result<Level, String> {
    value.to_str().and_then(Level::from_name).ok_or_else(|| {
        format!(
            "invalid level '{}' (expected debug, info, warn, or error)",
            value.to_string_lossy()
        )
    })
}

fn open_log(path: &Path) -> io::Result<File> {
    let file = File::open(path)?;
    if file.metadata()?.is_dir() {
        return Err(io::Error::other("is a directory"));
    }
    Ok(file)
}

/// Linear output for pipes, scripts, and screen readers.
fn run_plain(file: File, min_level: Level) -> io::Result<()> {
    let to_terminal = io::stdout().is_terminal();
    let mut reader = BufReader::new(file);
    let mut out = BufWriter::new(io::stdout().lock());
    let mut raw = Vec::new();
    let mut prev = Level::Info;
    loop {
        raw.clear();
        if reader.read_until(b'\n', &mut raw)? == 0 {
            break;
        }
        let line = logfile::parse_line(&raw, prev);
        prev = line.level;
        if line.level < min_level {
            continue;
        }
        if to_terminal {
            // Never replay escape sequences from a log into a live terminal.
            out.write_all(line.text.as_bytes())?;
        } else {
            out.write_all(logfile::strip_eol(&raw))?;
        }
        out.write_all(b"\n")?;
    }
    out.flush()
}

fn run_tui(file: File, opts: &Options) -> io::Result<()> {
    let quit = Arc::new(AtomicBool::new(false));
    register_quit_signals(&quit)?;

    let (tx, rx) = mpsc::sync_channel(8);
    logfile::spawn_loader(file, tx)?;

    let name = logfile::sanitize(&opts.path.display().to_string()).into_string();
    let mut app = App::new(name, opts.min_level);

    // run() enters raw mode + the alternate screen, installs a panic hook that
    // restores the terminal, and restores it again when the closure returns.
    ratatui::run(|terminal| event_loop(terminal, &mut app, &rx, &quit))
}

/// SIGTERM / SIGINT become a normal quit so the terminal is restored.
/// SIGHUP keeps its default action: the terminal is already gone.
#[cfg(unix)]
fn register_quit_signals(flag: &Arc<AtomicBool>) -> io::Result<()> {
    use signal_hook::consts::{SIGINT, SIGTERM};
    for signal in [SIGTERM, SIGINT] {
        signal_hook::flag::register(signal, Arc::clone(flag))?;
    }
    Ok(())
}

#[cfg(not(unix))]
fn register_quit_signals(_flag: &Arc<AtomicBool>) -> io::Result<()> {
    Ok(())
}

fn event_loop(
    terminal: &mut DefaultTerminal,
    app: &mut App,
    rx: &Receiver<LoadMsg>,
    quit: &AtomicBool,
) -> io::Result<()> {
    let mut dirty = true;
    loop {
        if app.pump(rx) {
            dirty = true;
        }
        if dirty {
            draw(terminal, app)?;
            dirty = false;
        }
        if app.should_quit || quit.load(Ordering::Relaxed) {
            return Ok(());
        }

        let timeout = if app.is_loading() { LOADING_POLL } else { IDLE_POLL };
        if event::poll(timeout)? {
            // Drain everything already queued, then draw once. Over a slow link
            // this keeps key repeat from queueing a redraw per keystroke.
            loop {
                if app.handle_event(event::read()?) {
                    dirty = true;
                }
                if app.should_quit || app.suspend_requested {
                    break;
                }
                if !event::poll(Duration::ZERO)? {
                    break;
                }
            }
        }

        if std::mem::take(&mut app.suspend_requested) {
            suspend(terminal)?;
            dirty = true;
        }
    }
}

/// One frame, wrapped in synchronized output so it appears atomically.
/// Terminals that don't know mode 2026 ignore it.
fn draw(terminal: &mut DefaultTerminal, app: &mut App) -> io::Result<()> {
    execute!(io::stdout(), BeginSynchronizedUpdate)?;
    let drawn = terminal.draw(|frame| ui::render(app, frame)).map(|_| ());
    // Always end the update, even if the draw failed.
    let ended = execute!(io::stdout(), EndSynchronizedUpdate);
    drawn.and(ended)
}

/// Ctrl+Z: hand the terminal back to the shell, stop, and repaint on `fg`.
#[cfg(unix)]
fn suspend(terminal: &mut DefaultTerminal) -> io::Result<()> {
    use ratatui::crossterm::terminal::{enable_raw_mode, EnterAlternateScreen};

    terminal.show_cursor()?;
    ratatui::restore();
    signal_hook::low_level::raise(signal_hook::consts::SIGTSTP)?; // returns after SIGCONT
    enable_raw_mode()?;
    execute!(io::stdout(), EnterAlternateScreen)?;
    terminal.clear()?; // forces the next draw to repaint every cell
    Ok(())
}

#[cfg(not(unix))]
fn suspend(_terminal: &mut DefaultTerminal) -> io::Result<()> {
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(list: &[&str]) -> Vec<OsString> {
        list.iter().map(OsString::from).collect()
    }

    #[test]
    fn parses_file_and_level() {
        match parse_args(args(&["--level", "warn", "app.log"])) {
            Ok(Command::Run(opts)) => {
                assert_eq!(opts.path, PathBuf::from("app.log"));
                assert_eq!(opts.min_level, Level::Warn);
                assert!(!opts.plain);
            }
            _ => panic!("expected Run"),
        }
        match parse_args(args(&["--level=ERROR", "--plain", "app.log"])) {
            Ok(Command::Run(opts)) => {
                assert_eq!(opts.min_level, Level::Error);
                assert!(opts.plain);
            }
            _ => panic!("expected Run"),
        }
    }

    #[test]
    fn rejects_bad_arguments() {
        assert!(parse_args(args(&[])).is_err());
        assert!(parse_args(args(&["a.log", "b.log"])).is_err());
        assert!(parse_args(args(&["--level", "loud", "a.log"])).is_err());
        assert!(parse_args(args(&["--bogus", "a.log"])).is_err());
    }

    #[test]
    fn double_dash_allows_dash_paths() {
        match parse_args(args(&["--", "-weird.log"])) {
            Ok(Command::Run(opts)) => assert_eq!(opts.path, PathBuf::from("-weird.log")),
            _ => panic!("expected Run"),
        }
    }
}
```

File: src/logfile.rs
```rust
//! Reading and classifying log lines. No terminal code lives here.

use std::fs::File;
use std::io::{self, BufRead, BufReader};
use std::sync::mpsc::SyncSender;
use std::thread;
use std::time::{Duration, Instant};

/// Longer lines are cut so one runaway line can't stall rendering.
pub const MAX_LINE_CHARS: usize = 8 * 1024;
const TAB_WIDTH: usize = 8;
const BATCH_LINES: usize = 4096;
const FLUSH_EVERY: Duration = Duration::from_millis(50);
const TRUNCATED_NOTE: &str = " [truncated]";

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Level {
    Debug,
    Info,
    Warn,
    Error,
}

impl Level {
    pub const ALL: [Level; 4] = [Level::Debug, Level::Info, Level::Warn, Level::Error];

    pub fn label(self) -> &'static str {
        match self {
            Level::Debug => "DEBUG",
            Level::Info => "INFO",
            Level::Warn => "WARN",
            Level::Error => "ERROR",
        }
    }

    /// The cycle order for the filter key: DEBUG -> INFO -> WARN -> ERROR -> DEBUG.
    pub fn next(self) -> Level {
        match self {
            Level::Debug => Level::Info,
            Level::Info => Level::Warn,
            Level::Warn => Level::Error,
            Level::Error => Level::Debug,
        }
    }

    /// Parse a user-supplied level name (command line), case-insensitively.
    pub fn from_name(name: &str) -> Option<Level> {
        match name.to_ascii_lowercase().as_str() {
            "debug" | "trace" => Some(Level::Debug),
            "info" => Some(Level::Info),
            "warn" | "warning" => Some(Level::Warn),
            "error" => Some(Level::Error),
            _ => None,
        }
    }

    /// Level keywords as they appear in log lines. Uppercase only, so a word
    /// like "error" inside a message is not mistaken for a level.
    fn from_token(token: &str) -> Option<Level> {
        match token {
            "TRACE" | "DEBUG" | "DBG" => Some(Level::Debug),
            "INFO" | "NOTICE" => Some(Level::Info),
            "WARN" | "WARNING" => Some(Level::Warn),
            "ERROR" | "ERR" | "FATAL" | "CRIT" | "CRITICAL" | "PANIC" => Some(Level::Error),
            _ => None,
        }
    }
}

#[derive(Clone, Debug)]
pub struct LogLine {
    pub level: Level,
    /// Display-safe text: no control characters, tabs expanded.
    pub text: Box<str>,
}

/// Find the level keyword among the first few fields, e.g.
/// `2026-11-27T09:00:01Z INFO  http: ...` or `[ERROR] ...`.
pub fn detect_level(line: &str) -> Option<Level> {
    line.split_whitespace().take(3).find_map(|token| {
        let token = token.trim_matches(|c: char| {
            matches!(c, '[' | ']' | '(' | ')' | '<' | '>' | ':' | ',' | '|')
        });
        Level::from_token(token)
    })
}

/// Classify one raw line. Lines without a level (stack traces, wrapped
/// messages) inherit `prev`, so they stay with their parent when filtering.
pub fn parse_line(raw: &[u8], prev: Level) -> LogLine {
    let text = String::from_utf8_lossy(strip_eol(raw));
    let level = detect_level(&text).unwrap_or(prev);
    LogLine {
        level,
        text: sanitize(&text),
    }
}

pub fn strip_eol(raw: &[u8]) -> &[u8] {
    let raw = raw.strip_suffix(b"\n").unwrap_or(raw);
    raw.strip_suffix(b"\r").unwrap_or(raw)
}

/// Make text safe to put on screen: control characters become caret notation
/// (`ESC` -> `^[`) so a log line can never drive the terminal, tabs expand to
/// spaces, C1 controls, bidi overrides and invalid UTF-8 become `?`, and very
/// long lines are cut.
pub fn sanitize(s: &str) -> Box<str> {
    if s.len() <= MAX_LINE_CHARS && !s.chars().any(needs_escape) {
        return s.into();
    }
    let mut out = String::with_capacity(s.len().min(MAX_LINE_CHARS + 32));
    let mut col = 0usize;
    for (n, c) in s.chars().enumerate() {
        if n >= MAX_LINE_CHARS {
            out.push_str(TRUNCATED_NOTE);
            break;
        }
        match c {
            '\t' => {
                let pad = TAB_WIDTH - col % TAB_WIDTH;
                out.extend(std::iter::repeat(' ').take(pad));
                col += pad;
            }
            c if c.is_ascii_control() => {
                out.push('^');
                out.push(char::from(c as u8 ^ 0x40));
                col += 2;
            }
            c if is_unsafe_unicode(c) => {
                out.push('?');
                col += 1;
            }
            c => {
                out.push(c);
                col += 1;
            }
        }
    }
    out.into_boxed_str()
}

fn needs_escape(c: char) -> bool {
    c.is_ascii_control() || is_unsafe_unicode(c)
}

fn is_unsafe_unicode(c: char) -> bool {
    matches!(
        c,
        '\u{80}'..='\u{9f}'            // C1 controls
            | '\u{200e}' | '\u{200f}'  // LRM / RLM
            | '\u{202a}'..='\u{202e}'  // bidi embeddings and overrides
            | '\u{2066}'..='\u{2069}'  // bidi isolates
            | '\u{fffd}'               // replacement char from invalid UTF-8
    )
}

pub enum LoadMsg {
    Lines(Vec<LogLine>),
    Done,
    Failed(String),
}

/// Read the file on a background thread so the UI never blocks on disk.
pub fn spawn_loader(file: File, tx: SyncSender<LoadMsg>) -> io::Result<()> {
    thread::Builder::new()
        .name("logview-loader".to_string())
        .spawn(move || load(file, &tx))
        .map(|_| ())
}

fn load(file: File, tx: &SyncSender<LoadMsg>) {
    let mut reader = BufReader::with_capacity(1 << 16, file);
    let mut raw = Vec::with_capacity(256);
    let mut batch = Vec::with_capacity(BATCH_LINES);
    let mut prev = Level::Info;
    let mut last_flush = Instant::now();

    let outcome = loop {
        raw.clear();
        match reader.read_until(b'\n', &mut raw) {
            Ok(0) => break LoadMsg::Done,
            Ok(_) => {
                let line = parse_line(&raw, prev);
                prev = line.level;
                batch.push(line);
                let full = batch.len() >= BATCH_LINES;
                let stale = batch.len() % 256 == 0 && last_flush.elapsed() >= FLUSH_EVERY;
                if full || stale {
                    if tx.send(LoadMsg::Lines(std::mem::take(&mut batch))).is_err() {
                        return; // UI has gone away
                    }
                    last_flush = Instant::now();
                }
            }
            Err(err) if err.kind() == io::ErrorKind::Interrupted => continue,
            Err(err) => break LoadMsg::Failed(err.to_string()),
        }
    };

    if !batch.is_empty() && tx.send(LoadMsg::Lines(batch)).is_err() {
        return;
    }
    let _ = tx.send(outcome);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_levels_in_sample_format() {
        let cases = [
            ("2026-11-27T09:00:01Z INFO  http: GET /healthz 200 3ms", Level::Info),
            ("2026-11-27T09:00:02Z DEBUG cache: warmed 1200 keys", Level::Debug),
            ("2026-11-27T09:00:05Z WARN  db: slow query", Level::Warn),
            ("2026-11-27T09:00:11Z ERROR payments: timeout", Level::Error),
            ("[WARNING] disk almost full", Level::Warn),
        ];
        for (line, level) in cases {
            assert_eq!(detect_level(line), Some(level), "{line}");
        }
    }

    #[test]
    fn lowercase_words_in_messages_are_not_levels() {
        assert_eq!(detect_level("worker: error count reset"), None);
    }

    #[test]
    fn unleveled_lines_inherit_previous_level() {
        let line = parse_line(b"    at payments::charge (src/pay.rs:42)\n", Level::Error);
        assert_eq!(line.level, Level::Error);
    }

    #[test]
    fn strips_crlf() {
        let line = parse_line(b"2026 INFO ok\r\n", Level::Debug);
        assert_eq!(&*line.text, "2026 INFO ok");
        assert_eq!(line.level, Level::Info);
    }

    #[test]
    fn escapes_control_sequences() {
        assert_eq!(&*sanitize("a\x1b[31mred\x07"), "a^[[31mred^G");
        assert_eq!(&*sanitize("del\x7f"), "del^?");
    }

    #[test]
    fn expands_tabs_to_stops() {
        assert_eq!(&*sanitize("a\tb"), "a       b");
        assert_eq!(&*sanitize("\tx"), "        x");
    }

    #[test]
    fn replaces_invalid_utf8_and_bidi() {
        let line = parse_line(b"2026 INFO bad \xff byte", Level::Info);
        assert_eq!(&*line.text, "2026 INFO bad ? byte");
        assert_eq!(&*sanitize("x\u{202e}y"), "x?y");
    }

    #[test]
    fn truncates_runaway_lines() {
        let long = "a".repeat(MAX_LINE_CHARS + 10);
        let out = sanitize(&long);
        assert!(out.ends_with(TRUNCATED_NOTE));
        assert_eq!(out.chars().count(), MAX_LINE_CHARS + TRUNCATED_NOTE.len());
    }

    #[test]
    fn level_cycle_wraps() {
        assert_eq!(Level::Debug.next(), Level::Info);
        assert_eq!(Level::Error.next(), Level::Debug);
    }
}
```

File: src/app.rs
```rust
//! Application state and key handling. Independent of any real terminal.

use std::sync::mpsc::{Receiver, TryRecvError};

use ratatui::crossterm::event::{Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers};
use ratatui::text::Line;

use crate::logfile::{Level, LoadMsg, LogLine};

/// Upper bound on loader batches applied per loop turn, so input stays live.
const MAX_BATCHES_PER_PUMP: usize = 32;
const HSCROLL_STEP: usize = 8;

#[derive(Debug, PartialEq, Eq)]
pub enum LoadState {
    Loading,
    Done,
    Failed(String),
}

pub struct App {
    /// Display-safe file name.
    pub name: String,
    pub lines: Vec<LogLine>,
    /// Indices into `lines` that pass the level filter, in file order.
    pub visible: Vec<usize>,
    pub min_level: Level,
    /// Cursor position, as an index into `visible`.
    pub cursor: usize,
    /// First row shown, as an index into `visible`.
    pub offset: usize,
    /// Horizontal pan, in cells.
    pub hscroll: usize,
    /// Rows available for log lines; set by the renderer each frame.
    pub page: usize,
    pub load: LoadState,
    pub show_help: bool,
    pub should_quit: bool,
    pub suspend_requested: bool,
}

impl App {
    pub fn new(name: String, min_level: Level) -> Self {
        Self {
            name,
            lines: Vec::new(),
            visible: Vec::new(),
            min_level,
            cursor: 0,
            offset: 0,
            hscroll: 0,
            page: 1,
            load: LoadState::Loading,
            show_help: false,
            should_quit: false,
            suspend_requested: false,
        }
    }

    pub fn is_loading(&self) -> bool {
        self.load == LoadState::Loading
    }

    /// Apply whatever the loader has sent. Returns true if anything changed.
    pub fn pump(&mut self, rx: &Receiver<LoadMsg>) -> bool {
        let mut changed = false;
        for _ in 0..MAX_BATCHES_PER_PUMP {
            match rx.try_recv() {
                Ok(LoadMsg::Lines(batch)) => {
                    self.append(batch);
                    changed = true;
                }
                Ok(LoadMsg::Done) => {
                    self.load = LoadState::Done;
                    changed = true;
                }
                Ok(LoadMsg::Failed(err)) => {
                    self.load = LoadState::Failed(err);
                    changed = true;
                }
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => {
                    if self.is_loading() {
                        self.load = LoadState::Failed("reader stopped unexpectedly".to_string());
                        changed = true;
                    }
                    break;
                }
            }
        }
        changed
    }

    pub fn append(&mut self, batch: Vec<LogLine>) {
        let start = self.lines.len();
        for (i, line) in batch.iter().enumerate() {
            if line.level >= self.min_level {
                self.visible.push(start + i);
            }
        }
        self.lines.extend(batch);
    }

    /// Change the filter, keeping the cursor on the same file line (or its
    /// nearest surviving neighbor) at the same screen row.
    pub fn set_min_level(&mut self, level: Level) {
        if level == self.min_level {
            return;
        }
        let anchor = self.visible.get(self.cursor).copied();
        let screen_row = self.cursor.saturating_sub(self.offset);

        self.min_level = level;
        self.visible = self
            .lines
            .iter()
            .enumerate()
            .filter(|(_, line)| line.level >= level)
            .map(|(i, _)| i)
            .collect();

        self.cursor = match anchor {
            // First surviving line at or after the anchor, else the last one.
            Some(anchor) => self
                .visible
                .partition_point(|&i| i < anchor)
                .min(self.visible.len().saturating_sub(1)),
            None => 0,
        };
        self.offset = self.cursor.saturating_sub(screen_row);
        self.clamp();
    }

    /// Keep cursor and offset valid, with a few rows of context around the cursor.
    pub fn clamp(&mut self) {
        let n = self.visible.len();
        let height = self.page.max(1);
        if n == 0 {
            self.cursor = 0;
            self.offset = 0;
            return;
        }
        self.cursor = self.cursor.min(n - 1);
        let pad = (if height < 12 { 1 } else { 3 }).min((height - 1) / 2);
        if self.cursor < self.offset + pad {
            self.offset = self.cursor.saturating_sub(pad);
        }
        if self.cursor + pad + 1 > self.offset + height {
            self.offset = self.cursor + pad + 1 - height;
        }
        self.offset = self.offset.min(n.saturating_sub(height));
    }

    pub fn handle_event(&mut self, event: Event) -> bool {
        match event {
            Event::Key(key) if key.kind != KeyEventKind::Release => {
                self.handle_key(key);
                true
            }
            Event::Resize(_, _) => true,
            _ => false,
        }
    }

    pub fn handle_key(&mut self, key: KeyEvent) {
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);

        // Reserved keys work from anywhere.
        match key.code {
            KeyCode::Char('c') if ctrl => {
                self.should_quit = true;
                return;
            }
            KeyCode::Char('z') if ctrl => {
                self.suspend_requested = cfg!(unix);
                return;
            }
            _ => {}
        }

        if self.show_help {
            if matches!(
                key.code,
                KeyCode::Esc | KeyCode::Enter | KeyCode::Char('?') | KeyCode::Char('q')
            ) {
                self.show_help = false;
            }
            return;
        }

        if ctrl {
            match key.code {
                KeyCode::Char('u') => self.scroll(false, self.page / 2),
                KeyCode::Char('d') => self.scroll(true, self.page / 2),
                _ => {}
            }
            return;
        }

        match key.code {
            KeyCode::Char('q') => self.should_quit = true,
            KeyCode::Char('?') => self.show_help = true,
            KeyCode::Up | KeyCode::Char('k') => self.move_cursor(-1),
            KeyCode::Down | KeyCode::Char('j') => self.move_cursor(1),
            KeyCode::PageUp => self.scroll(false, self.page.saturating_sub(1)),
            KeyCode::PageDown | KeyCode::Char(' ') => self.scroll(true, self.page.saturating_sub(1)),
            KeyCode::Home | KeyCode::Char('g') => {
                self.cursor = 0;
                self.clamp();
            }
            KeyCode::End | KeyCode::Char('G') => {
                self.cursor = self.visible.len().saturating_sub(1);
                self.clamp();
            }
            KeyCode::Left => self.hscroll = self.hscroll.saturating_sub(HSCROLL_STEP),
            KeyCode::Right => self.pan_right(),
            KeyCode::Char('f') => self.set_min_level(self.min_level.next()),
            KeyCode::Char(c @ '1'..='4') => {
                self.set_min_level(Level::ALL[c as usize - '1' as usize]);
            }
            _ => {}
        }
    }

    fn move_cursor(&mut self, delta: isize) {
        let n = self.visible.len();
        if n == 0 {
            return;
        }
        let target = self.cursor as isize + delta;
        self.cursor = target.clamp(0, n as isize - 1) as usize;
        self.clamp();
    }

    /// Move viewport and cursor together, like a pager.
    fn scroll(&mut self, down: bool, step: usize) {
        let n = self.visible.len();
        if n == 0 {
            return;
        }
        let step = step.max(1);
        if down {
            self.offset = (self.offset + step).min(n.saturating_sub(self.page));
            self.cursor = (self.cursor + step).min(n - 1);
        } else {
            self.offset = self.offset.saturating_sub(step);
            self.cursor = self.cursor.saturating_sub(step);
        }
        self.clamp();
    }

    /// Pan right only while some on-screen line still has content further right.
    fn pan_right(&mut self) {
        let end = (self.offset + self.page).min(self.visible.len());
        let start = self.offset.min(end);
        let widest = self.visible[start..end]
            .iter()
            .map(|&i| Line::raw(&*self.lines[i].text).width())
            .max()
            .unwrap_or(0);
        let next = self.hscroll + HSCROLL_STEP;
        if next < widest {
            self.hscroll = next;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn app_with(levels: &[Level]) -> App {
        let mut app = App::new("test.log".to_string(), Level::Debug);
        app.page = 10;
        app.append(
            levels
                .iter()
                .enumerate()
                .map(|(i, &level)| LogLine {
                    level,
                    text: format!("line {i}").into(),
                })
                .collect(),
        );
        app.load = LoadState::Done;
        app
    }

    fn press(app: &mut App, code: KeyCode) {
        app.handle_key(KeyEvent::new(code, KeyModifiers::NONE));
    }

    fn ctrl(app: &mut App, c: char) {
        app.handle_key(KeyEvent::new(KeyCode::Char(c), KeyModifiers::CONTROL));
    }

    #[test]
    fn filter_keeps_only_matching_levels() {
        let mut app = app_with(&[Level::Debug, Level::Info, Level::Warn, Level::Error, Level::Info]);
        app.set_min_level(Level::Warn);
        assert_eq!(app.visible, vec![2, 3]);
        app.set_min_level(Level::Info);
        assert_eq!(app.visible, vec![1, 2, 3, 4]);
    }

    #[test]
    fn f_cycles_through_levels() {
        let mut app = app_with(&[Level::Info]);
        let mut seen = Vec::new();
        for _ in 0..4 {
            press(&mut app, KeyCode::Char('f'));
            seen.push(app.min_level);
        }
        assert_eq!(seen, vec![Level::Info, Level::Warn, Level::Error, Level::Debug]);
    }

    #[test]
    fn number_keys_pick_level() {
        let mut app = app_with(&[Level::Info]);
        press(&mut app, KeyCode::Char('4'));
        assert_eq!(app.min_level, Level::Error);
        press(&mut app, KeyCode::Char('1'));
        assert_eq!(app.min_level, Level::Debug);
    }

    #[test]
    fn filter_keeps_cursor_on_nearest_line() {
        let mut app = app_with(&[Level::Info, Level::Debug, Level::Info, Level::Warn, Level::Error]);
        press(&mut app, KeyCode::Down);
        press(&mut app, KeyCode::Down);
        assert_eq!(app.visible[app.cursor], 2);

        app.set_min_level(Level::Warn); // line 2 hidden; next survivor is 3
        assert_eq!(app.visible[app.cursor], 3);

        app.set_min_level(Level::Debug); // stays on line 3
        assert_eq!(app.visible[app.cursor], 3);
    }

    #[test]
    fn filter_falls_back_to_previous_line() {
        let mut app = app_with(&[Level::Warn, Level::Debug, Level::Debug]);
        press(&mut app, KeyCode::End);
        app.set_min_level(Level::Warn);
        assert_eq!(app.visible[app.cursor], 0);
    }

    #[test]
    fn cursor_keeps_context_rows() {
        let mut app = app_with(&[Level::Info; 100]);
        app.page = 20;
        for _ in 0..20 {
            press(&mut app, KeyCode::Down);
        }
        assert_eq!(app.cursor, 20);
        assert_eq!(app.offset, 4); // 3 rows of context below the cursor
    }

    #[test]
    fn paging_and_jumps() {
        let mut app = app_with(&[Level::Info; 100]);
        press(&mut app, KeyCode::PageDown);
        assert_eq!(app.cursor, 9);
        press(&mut app, KeyCode::End);
        assert_eq!((app.cursor, app.offset), (99, 90));
        press(&mut app, KeyCode::PageUp);
        assert_eq!(app.cursor, 90);
        press(&mut app, KeyCode::Home);
        assert_eq!((app.cursor, app.offset), (0, 0));
    }

    #[test]
    fn keys_on_empty_list_do_not_panic() {
        let mut app = app_with(&[]);
        for code in [KeyCode::Down, KeyCode::Up, KeyCode::PageDown, KeyCode::End, KeyCode::Right] {
            press(&mut app, code);
        }
        press(&mut app, KeyCode::Char('f'));
        assert_eq!((app.cursor, app.offset), (0, 0));
    }

    #[test]
    fn q_closes_help_before_quitting() {
        let mut app = app_with(&[Level::Info]);
        press(&mut app, KeyCode::Char('?'));
        assert!(app.show_help);
        press(&mut app, KeyCode::Char('q'));
        assert!(!app.show_help);
        assert!(!app.should_quit);
        press(&mut app, KeyCode::Char('q'));
        assert!(app.should_quit);
    }

    #[test]
    fn esc_never_quits() {
        let mut app = app_with(&[Level::Info]);
        press(&mut app, KeyCode::Esc);
        assert!(!app.should_quit);
    }

    #[test]
    fn ctrl_c_quits_from_help() {
        let mut app = app_with(&[Level::Info]);
        press(&mut app, KeyCode::Char('?'));
        ctrl(&mut app, 'c');
        assert!(app.should_quit);
    }
}
```

File: src/ui.rs
```rust
//! Rendering: UI = f(state). Only visible rows are built each frame.

use ratatui::layout::{Constraint, Layout, Rect};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Block, Clear, Paragraph, Wrap};
use ratatui::Frame;

use crate::app::{App, LoadState};

/// Smallest terminal the layout supports (one log row plus the status line).
pub const MIN_WIDTH: u16 = 30;
pub const MIN_HEIGHT: u16 = 3;

/// Footer hints, longest first; the first that fits is shown. ASCII only.
const HINTS: &[&str] = &[
    "PgUp/PgDn page  f level  ? help  q quit",
    "f level  ? help  q quit",
    "? help  q quit",
    "? help",
];

const HELP: &[(&str, &str)] = &[
    ("Up / k", "previous line"),
    ("Down / j", "next line"),
    ("PgUp / PgDn", "previous / next page"),
    ("Space", "next page"),
    ("Ctrl+U / Ctrl+D", "half page up / down"),
    ("Home / g", "first line"),
    ("End / G", "last line"),
    ("Left / Right", "pan long lines sideways"),
    ("f", "cycle minimum level"),
    ("1 2 3 4", "DEBUG / INFO / WARN / ERROR and up"),
    ("Ctrl+Z", "suspend (resume with fg)"),
    ("?", "toggle this help"),
    ("q / Ctrl+C", "quit"),
];

/// Semantic style tokens. Only the 16 ANSI colors, which survive any SSH
/// session; crossterm drops the colors under NO_COLOR, and the level word in
/// each line (plus bold/dim) still carries the meaning.
mod theme {
    use crate::logfile::Level;
    use ratatui::style::{Color, Modifier, Style};

    pub const ERROR: Style = Style::new().fg(Color::Red).add_modifier(Modifier::BOLD);
    pub const WARN: Style = Style::new().fg(Color::Yellow);
    pub const INFO: Style = Style::new();
    pub const DEBUG: Style = Style::new().add_modifier(Modifier::DIM);
    pub const CURSOR: Style = Style::new().add_modifier(Modifier::REVERSED);
    pub const STATUS: Style = Style::new().add_modifier(Modifier::REVERSED);
    pub const STATUS_ERROR: Style = Style::new().fg(Color::Red).add_modifier(Modifier::BOLD);
    pub const MUTED: Style = Style::new().add_modifier(Modifier::DIM);
    pub const OVERFLOW: Style = Style::new().add_modifier(Modifier::BOLD);
    pub const KEY: Style = Style::new().add_modifier(Modifier::BOLD);

    pub fn level(level: Level) -> Style {
        match level {
            Level::Error => ERROR,
            Level::Warn => WARN,
            Level::Info => INFO,
            Level::Debug => DEBUG,
        }
    }

    pub fn badge(level: Level) -> Style {
        let base = Style::new().add_modifier(Modifier::BOLD);
        match level {
            Level::Error => base.fg(Color::Red),
            Level::Warn => base.fg(Color::Yellow),
            Level::Info | Level::Debug => base,
        }
    }
}

pub fn render(app: &mut App, frame: &mut Frame) {
    let area = frame.area();
    if area.width < MIN_WIDTH || area.height < MIN_HEIGHT {
        render_too_small(frame, area);
        return;
    }
    let [body, status] = Layout::vertical([Constraint::Min(1), Constraint::Length(1)]).areas(area);
    app.page = usize::from(body.height);
    app.clamp();

    render_body(app, frame, body);
    render_status(app, frame, status);
    if app.show_help {
        render_help(frame, area);
    }
}

fn render_body(app: &App, frame: &mut Frame, area: Rect) {
    if app.visible.is_empty() {
        let inset = Rect {
            x: area.x + 1,
            width: area.width.saturating_sub(2),
            ..area
        };
        let msg = Paragraph::new(Line::styled(empty_message(app), theme::MUTED))
            .wrap(Wrap { trim: true });
        frame.render_widget(msg, inset);
        return;
    }

    let end = (app.offset + usize::from(area.height)).min(app.visible.len());
    let rows = &app.visible[app.offset..end];
    let lines: Vec<Line> = rows
        .iter()
        .map(|&i| {
            let line = &app.lines[i];
            Line::styled(&*line.text, theme::level(line.level))
        })
        .collect();
    let pan = app.hscroll.min(usize::from(u16::MAX)) as u16;
    frame.render_widget(Paragraph::new(lines).scroll((0, pan)), area);

    let buf = frame.buffer_mut();

    // Mark lines that continue past the right edge.
    let right = area.right() - 1;
    for (row, &i) in rows.iter().enumerate() {
        let width = Line::raw(&*app.lines[i].text).width();
        if width <= app.hscroll + usize::from(area.width) {
            continue;
        }
        let y = area.y + row as u16;
        // Don't leave half of a wide character behind the marker.
        if let Some(prev) = buf.cell_mut((right - 1, y)) {
            let wide = Line::raw(prev.symbol()).width() > 1;
            if wide {
                prev.set_symbol(" ");
            }
        }
        if let Some(cell) = buf.cell_mut((right, y)) {
            cell.set_symbol(">").set_style(theme::OVERFLOW);
        }
    }

    // Full-width cursor row; reverse video survives monochrome.
    let cursor_row = app.cursor.saturating_sub(app.offset);
    if cursor_row < rows.len() {
        let row = Rect {
            y: area.y + cursor_row as u16,
            height: 1,
            ..area
        };
        buf.set_style(row, theme::CURSOR);
    }
}

fn empty_message(app: &App) -> String {
    let name = &app.name;
    if app.lines.is_empty() {
        return match &app.load {
            LoadState::Loading => format!("Loading {name}..."),
            LoadState::Done => format!("{name} is empty."),
            LoadState::Failed(err) => format!("Could not read {name}: {err}"),
        };
    }
    let more = if app.is_loading() { " yet" } else { "" };
    format!(
        "No {}-or-higher lines{more}. {} lines are hidden; press f or 1 to show more.",
        app.min_level.label(),
        app.lines.len()
    )
}

fn render_status(app: &App, frame: &mut Frame, area: Rect) {
    frame.buffer_mut().set_style(area, theme::STATUS);

    // Left side, highest priority first: it truncates from the right.
    let mut spans = vec![
        Span::styled(
            format!(" level>={} ", app.min_level.label()),
            theme::badge(app.min_level),
        ),
        Span::raw(format!(" {}/{} lines", app.visible.len(), app.lines.len())),
    ];
    match &app.load {
        LoadState::Loading => spans.push(Span::raw("  loading...")),
        LoadState::Failed(err) => {
            spans.push(Span::styled(format!("  ! read error: {err}"), theme::STATUS_ERROR));
        }
        LoadState::Done => {}
    }
    if let Some(&idx) = app.visible.get(app.cursor) {
        spans.push(Span::raw(format!("  line {}", idx + 1)));
    }
    if app.hscroll > 0 {
        spans.push(Span::raw(format!("  col {}", app.hscroll + 1)));
    }
    let left = Line::from(spans);
    let used = left.width() + 2;
    frame.render_widget(left, area);

    // Right side: the longest hint set that fits without touching the left.
    let room = usize::from(area.width).saturating_sub(used);
    if let Some(hint) = HINTS.iter().find(|hint| hint.len() + 1 <= room) {
        let width = hint.len() as u16 + 1;
        let rect = Rect {
            x: area.right() - width,
            width,
            ..area
        };
        frame.render_widget(Line::raw(format!("{hint} ")), rect);
    }
}

fn render_help(frame: &mut Frame, area: Rect) {
    let lines: Vec<Line> = HELP
        .iter()
        .map(|(keys, action)| {
            Line::from(vec![
                Span::styled(format!(" {keys:<16} "), theme::KEY),
                Span::raw(*action),
            ])
        })
        .collect();
    let width = 56.min(area.width);
    let height = (lines.len() as u16 + 2).min(area.height);
    let rect = Rect::new(
        area.x + (area.width - width) / 2,
        area.y + (area.height - height) / 2,
        width,
        height,
    );
    let block = Block::bordered()
        .title(" Keys ")
        .title_bottom(" ? or Esc to close ");
    frame.render_widget(Clear, rect);
    frame.render_widget(Paragraph::new(lines).block(block), rect);
}

fn render_too_small(frame: &mut Frame, area: Rect) {
    let msg = format!(
        "Terminal too small: {}x{}. Need at least {}x{}.",
        area.width, area.height, MIN_WIDTH, MIN_HEIGHT
    );
    frame.render_widget(Paragraph::new(msg).wrap(Wrap { trim: true }), area);
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::logfile::{parse_line, Level};
    use ratatui::backend::TestBackend;
    use ratatui::Terminal;

    const SAMPLE: &str = "\
2026-11-27T09:00:01Z INFO  http: GET /healthz 200 3ms
2026-11-27T09:00:02Z DEBUG cache: warmed 1200 keys from snapshot
2026-11-27T09:00:11Z ERROR payments: card processor timeout after 30s (order 8813)
2026-11-27T09:00:19Z WARN  http: client 10.0.4.17 exceeded rate limit (120/min)
";

    fn sample_app() -> App {
        let mut prev = Level::Info;
        let lines = SAMPLE
            .lines()
            .map(|l| {
                let line = parse_line(l.as_bytes(), prev);
                prev = line.level;
                line
            })
            .collect();
        let mut app = App::new("app.log".to_string(), Level::Debug);
        app.append(lines);
        app.load = LoadState::Done;
        app
    }

    fn render_rows(app: &mut App, width: u16, height: u16) -> Vec<String> {
        let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
        terminal.draw(|frame| render(app, frame)).unwrap();
        let buf = terminal.backend().buffer();
        (0..height)
            .map(|y| (0..width).map(|x| buf[(x, y)].symbol()).collect::<String>())
            .collect()
    }

    #[test]
    fn renders_at_80x24() {
        let mut app = sample_app();
        let rows = render_rows(&mut app, 80, 24);
        assert!(rows[0].starts_with("2026-11-27T09:00:01Z INFO  http"));
        assert!(rows[2].contains("ERROR payments"));
        let status = &rows[23];
        assert!(status.contains("level>=DEBUG"), "{status}");
        assert!(status.contains("4/4 lines"), "{status}");
        assert!(status.contains("line 1"), "{status}");
        assert!(status.contains("q quit"), "{status}");
    }

    #[test]
    fn filtered_at_60_columns() {
        let mut app = sample_app();
        app.set_min_level(Level::Warn);
        let rows = render_rows(&mut app, 60, 10);
        assert!(rows[0].contains("ERROR payments"));
        assert!(rows[0].ends_with('>'), "long line should be marked: {}", rows[0]);
        assert!(rows[1].contains("WARN  http"));
        let status = &rows[9];
        assert!(status.contains("level>=WARN"), "{status}");
        assert!(status.contains("2/4 lines"), "{status}");
        assert!(status.contains("? help"), "{status}");
    }

    #[test]
    fn too_small_says_so() {
        let mut app = sample_app();
        let rows = render_rows(&mut app, 20, 5);
        assert!(rows.concat().contains("too small"));
    }

    #[test]
    fn empty_file_state() {
        let mut app = App::new("app.log".to_string(), Level::Debug);
        app.load = LoadState::Done;
        let rows = render_rows(&mut app, 80, 24);
        assert!(rows[0].contains("app.log is empty."));
        assert!(rows[23].contains("0/0 lines"));
    }

    #[test]
    fn nothing_matches_state() {
        let mut app = sample_app();
        app.lines.retain(|l| l.level != Level::Error);
        app.visible.clear();
        app.set_min_level(Level::Error);
        let rows = render_rows(&mut app, 80, 24);
        assert!(rows[0].contains("No ERROR-or-higher lines"));
    }

    #[test]
    fn help_overlay_lists_keys() {
        let mut app = sample_app();
        app.show_help = true;
        let rows = render_rows(&mut app, 80, 24);
        assert!(rows.concat().contains("cycle minimum level"));
    }
}
```

**To run:**
```sh
cargo build
./target/debug/logview app.log
./target/debug/logview --level warn app.log    # start at WARN
./target/debug/logview app.log | less          # not a terminal, so it prints lines instead
```
