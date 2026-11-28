I've written the project below but haven't compiled or run it. This session had no shell, so I couldn't run `cargo build` or `cargo test`. If anything doesn't compile, paste me the error and I'll fix it.

## Layout

It's a single full-screen pane with no borders. Two rows at the bottom are the only chrome: a status line in reverse video, then a row of key hints. Everything else is log lines.

```
80×24                                                          
2026-11-27T09:00:01Z INFO  http: GET /healthz 200 3ms                         
2026-11-27T09:00:02Z DEBUG cache: warmed 1200 keys from snapshot       (dim)  
2026-11-27T09:00:05Z WARN  db: slow query on orders_by_customer took 912ms     (yellow)
2026-11-27T09:00:11Z ERROR payments: card processor timeout after 30s (or…    (bold red)
…                                                                             
 app.log ⋅ level DEBUG+ ⋅ 28 of 28 lines                          1-22 ⋅ Top 
 Up/Down scroll ⋅ PgUp/PgDn page ⋅ l level ⋅ g/G top/end ⋅ ? help ⋅ q quit    

60 columns (tmux split)
2026-11-27T09:00:33Z INFO  worker: exported daily report to>
 app.log ⋅ level DEBUG+ ⋅ 28 of 28 lines        1-22 ⋅ Top 
 Up/Down scroll ⋅ PgUp/PgDn page ⋅ l level ⋅ ? help ⋅ q quit
```

- **Narrow terminals:** lines are cut off, not wrapped. A `>` at the right edge means the line continues, and ←/→ scroll sideways (a `<` appears on the left). The status line and hints drop their least important parts first, so the filter, the match count, `? help` and `q quit` always stay visible.
- **Too small:** below 30×4 the screen shows `Terminal too small: need 30x4, have WxH`. `q` and Ctrl+C still work.
- **Colour isn't needed:** the level word is in every line, and ERROR is bold as well as red. Status messages start with `✓`, `✗` or `!`. Under `NO_COLOR` (crossterm drops the colours) the meaning survives.

## Choices for running over SSH
- **Safe terminal handling:**
  - The terminal is restored on normal exit, on errors and on panics.
  - SIGTERM, SIGHUP and SIGINT make it exit cleanly instead of leaving a tmux pane stuck in raw mode. A second signal force-exits.
  - Ctrl+Z suspends properly, and `fg` brings it back.
- **Never freezes:** the file is read on a background thread and shown as it arrives. A slow disk, a FIFO or `/dev/zero` can't hang the screen.
- **Bounded memory:**
  - Files over 256 MiB load only the newest 256 MiB, and the status line says so.
  - Lines over 16 KiB are cut and marked `[line truncated]`.
- **Log content can't break the terminal:** escape characters in a line are shown as text (`^[`), so a log line can't change colours, move the cursor or hide text. Invalid UTF-8 is replaced rather than crashing.
- **Little traffic over SSH:** it only redraws when something changes, and a burst of held-down keys costs one redraw. Mouse capture is off, so you can still select and copy lines with the mouse.
- **Lines with no level:** stack traces and other continuation lines take the level of the line above. Under ERROR you see the whole trace, not just its first line.
- **Changing the level keeps your place:** the top line stays put, or moves to the nearest line still shown.

Keys: ↑/↓ (or j/k) scroll one line, PgUp/PgDn (or b/Space) one page, Ctrl+U/D half a page, Home/End (or g/G) top and bottom. `l` and `L` cycle the minimum level forward and back (DEBUG→INFO→WARN→ERROR, wrapping round), Esc goes back to all levels, `r` reloads the file, `?` lists every key, and `q` or Ctrl+C quits.

File: Cargo.toml
```toml
[package]
name = "logview"
version = "0.1.0"
edition = "2021"
description = "A small, SSH-friendly terminal log viewer"
publish = false

[dependencies]
ratatui = "0.30"
unicode-segmentation = "1"
unicode-width = "0.2"

[target.'cfg(unix)'.dependencies]
signal-hook = "0.3"
```

File: src/main.rs
```rust
//! logview: browse a log file in the terminal, colored and filtered by level.

mod app;
mod loader;
mod text;
mod ui;

use std::{
    ffi::OsString,
    fs,
    io::{self, IsTerminal, Write},
    path::{Path, PathBuf},
    process::ExitCode,
    sync::{
        atomic::{AtomicBool, AtomicUsize, Ordering},
        Arc,
    },
    time::Duration,
};

use ratatui::{crossterm::event, DefaultTerminal};

use app::App;

/// How long to wait for input when idle. Bounds how quickly a termination
/// signal or an expiring status notice is noticed; nothing is redrawn unless
/// something changed.
const IDLE_POLL: Duration = Duration::from_millis(250);
/// Shorter wait while the file is still streaming in.
const LOADING_POLL: Duration = Duration::from_millis(15);

const USAGE: &str = "\
Usage: logview <FILE>

Browse a log file in the terminal, colored by level.

Keys: Up/Down scroll, PgUp/PgDn page, l/L raise/lower the minimum level,
      g/G top/end, r reload, ? all keys, q quit.

Options:
  -h, --help     Print this help
  -V, --version  Print the version
";

enum Command {
    Run(PathBuf),
    Help,
    Version,
}

fn main() -> ExitCode {
    let path = match parse_args(std::env::args_os().skip(1)) {
        Ok(Command::Run(path)) => path,
        Ok(Command::Help) => {
            print!("{USAGE}");
            return ExitCode::SUCCESS;
        }
        Ok(Command::Version) => {
            println!("logview {}", env!("CARGO_PKG_VERSION"));
            return ExitCode::SUCCESS;
        }
        Err(msg) => {
            let _ = write!(io::stderr(), "logview: {msg}\n\n{USAGE}");
            return ExitCode::from(2);
        }
    };

    // Fail before touching the terminal, so errors land in the shell as plain text.
    if let Err(msg) = check_readable(&path) {
        let _ = writeln!(io::stderr(), "logview: {msg}");
        return ExitCode::from(1);
    }
    if !io::stdout().is_terminal() {
        let _ = writeln!(
            io::stderr(),
            "logview: stdout is not a terminal; for non-interactive filtering use e.g. \
             grep -E ' (WARN|ERROR) ' {}",
            path.display()
        );
        return ExitCode::from(2);
    }

    let shutdown = match Shutdown::install() {
        Ok(shutdown) => shutdown,
        Err(err) => {
            let _ = writeln!(io::stderr(), "logview: cannot install signal handlers: {err}");
            return ExitCode::from(1);
        }
    };

    // try_init enables raw mode + the alternate screen and installs a panic
    // hook that restores the terminal before the panic message prints.
    let mut terminal = match ratatui::try_init() {
        Ok(terminal) => terminal,
        Err(err) => {
            let _ = ratatui::try_restore(); // setup is not transactional; undo what we can
            let _ = writeln!(io::stderr(), "logview: cannot initialize the terminal: {err}");
            return ExitCode::from(1);
        }
    };

    let mut app = App::new(path);
    let result = run(&mut terminal, &mut app, &shutdown);

    // Same teardown on every path. Errors are ignored: after a hangup the tty
    // is gone and there is nothing left to restore.
    let _ = terminal.show_cursor();
    let _ = ratatui::try_restore();
    drop(terminal);

    if let Err(err) = result {
        let _ = writeln!(io::stderr(), "logview: {err}");
        return ExitCode::from(1);
    }
    match shutdown.exit_code() {
        Some(code) => ExitCode::from(code),
        None => ExitCode::SUCCESS,
    }
}

fn run(terminal: &mut DefaultTerminal, app: &mut App, shutdown: &Shutdown) -> io::Result<()> {
    let mut dirty = true;
    while !app.should_quit && !shutdown.requested() {
        dirty |= app.pump_loader();
        dirty |= app.expire_notice();
        if dirty {
            terminal.draw(|frame| ui::draw(frame, app))?;
            dirty = false;
        }

        let timeout = if app.is_loading() { LOADING_POLL } else { IDLE_POLL };
        if event::poll(timeout)? {
            // Drain everything already queued so a burst of key repeats
            // (common over SSH) costs one redraw instead of many.
            loop {
                dirty |= app.handle_event(event::read()?);
                if app.should_quit || app.suspend_requested || !event::poll(Duration::ZERO)? {
                    break;
                }
            }
        }

        if std::mem::take(&mut app.suspend_requested) {
            suspend(terminal, app)?;
            dirty = true;
        }
    }
    Ok(())
}

/// Ctrl+Z: in raw mode it is just a key, so restore the shell's terminal,
/// stop ourselves, and rebuild the screen after `fg`.
#[cfg(unix)]
fn suspend(terminal: &mut DefaultTerminal, _app: &mut App) -> io::Result<()> {
    use ratatui::crossterm::{
        execute,
        terminal::{enable_raw_mode, EnterAlternateScreen},
    };
    use signal_hook::{consts::SIGTSTP, low_level};

    terminal.show_cursor()?;
    ratatui::try_restore()?;
    low_level::raise(SIGTSTP)?; // returns once the shell sends SIGCONT
    enable_raw_mode()?;
    execute!(io::stdout(), EnterAlternateScreen)?;
    terminal.clear() // the next draw repaints every cell
}

#[cfg(not(unix))]
fn suspend(_terminal: &mut DefaultTerminal, app: &mut App) -> io::Result<()> {
    app.notify("! suspend is not available on this platform".to_string());
    Ok(())
}

/// Termination signals become a flag the event loop checks, so `kill`,
/// a dropped SSH session, or tmux killing the pane all exit through the
/// normal teardown. A second signal exits immediately as a last resort.
struct Shutdown {
    requested: Arc<AtomicBool>,
    signal: Arc<AtomicUsize>,
}

impl Shutdown {
    fn install() -> io::Result<Self> {
        let shutdown = Shutdown {
            requested: Arc::new(AtomicBool::new(false)),
            signal: Arc::new(AtomicUsize::new(0)),
        };
        #[cfg(unix)]
        {
            use signal_hook::{
                consts::{SIGHUP, SIGINT, SIGQUIT, SIGTERM},
                flag,
            };
            for sig in [SIGTERM, SIGINT, SIGHUP, SIGQUIT] {
                // Registered first, so it only fires if the flag is already set.
                flag::register_conditional_shutdown(sig, 128 + sig, Arc::clone(&shutdown.requested))?;
                flag::register_usize(sig, Arc::clone(&shutdown.signal), sig as usize)?;
                flag::register(sig, Arc::clone(&shutdown.requested))?;
            }
        }
        Ok(shutdown)
    }

    fn requested(&self) -> bool {
        self.requested.load(Ordering::Relaxed)
    }

    /// Conventional 128 + signal number when a signal ended the session.
    fn exit_code(&self) -> Option<u8> {
        match self.signal.load(Ordering::Relaxed) {
            0 => None,
            sig => Some(128u8.saturating_add(sig.min(127) as u8)),
        }
    }
}

fn parse_args(args: impl Iterator<Item = OsString>) -> Result<Command, String> {
    let mut path: Option<PathBuf> = None;
    let mut only_paths = false;
    for arg in args {
        if !only_paths {
            match arg.to_str() {
                Some("-h") | Some("--help") => return Ok(Command::Help),
                Some("-V") | Some("--version") => return Ok(Command::Version),
                Some("--") => {
                    only_paths = true;
                    continue;
                }
                Some("-") => return Err("reading from stdin is not supported; pass a file path".into()),
                Some(s) if s.starts_with('-') => return Err(format!("unknown option '{s}'")),
                _ => {}
            }
        }
        if path.is_some() {
            return Err("expected exactly one FILE".into());
        }
        path = Some(PathBuf::from(arg));
    }
    path.map(Command::Run).ok_or_else(|| "missing FILE argument".into())
}

fn check_readable(path: &Path) -> Result<(), String> {
    let meta = fs::metadata(path).map_err(|err| format!("cannot open {}: {err}", path.display()))?;
    if meta.is_dir() {
        return Err(format!("{} is a directory", path.display()));
    }
    fs::File::open(path).map_err(|err| format!("cannot open {}: {err}", path.display()))?;
    Ok(())
}
```

File: src/loader.rs
```rust
//! Reads the log file on a background thread, in batches, so the UI never
//! blocks on disk I/O. Each line is parsed for its level and sanitized here.

use std::{
    fs::File,
    io::{self, BufRead, BufReader, Seek, SeekFrom},
    path::{Path, PathBuf},
    sync::mpsc::{self, Receiver, SyncSender},
    thread,
};

use crate::text::sanitize;

/// Files larger than this are read from the tail: only the newest
/// `MAX_BYTES` are loaded, so a huge log can't exhaust a server's memory.
pub const MAX_BYTES: u64 = 256 * 1024 * 1024;
/// Longer lines are cut (and marked) so one pathological line can't either.
pub const MAX_LINE_BYTES: usize = 16 * 1024;
const BATCH_LINES: usize = 4096;
const CHANNEL_DEPTH: usize = 64;
const READ_BUFFER: usize = 256 * 1024;

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Level {
    Debug,
    Info,
    Warn,
    Error,
}

impl Level {
    pub fn label(self) -> &'static str {
        match self {
            Level::Debug => "DEBUG",
            Level::Info => "INFO",
            Level::Warn => "WARN",
            Level::Error => "ERROR",
        }
    }

    pub fn next(self) -> Self {
        match self {
            Level::Debug => Level::Info,
            Level::Info => Level::Warn,
            Level::Warn => Level::Error,
            Level::Error => Level::Debug,
        }
    }

    pub fn prev(self) -> Self {
        match self {
            Level::Debug => Level::Error,
            Level::Info => Level::Debug,
            Level::Warn => Level::Info,
            Level::Error => Level::Warn,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LogLine {
    pub level: Level,
    /// Sanitized display text: no control characters, tabs expanded.
    pub text: String,
}

pub enum LoadMsg {
    /// Sent first; `skipped` > 0 means the head of a huge file was not read.
    Started { skipped: u64 },
    Batch(Vec<LogLine>),
    Done,
    Failed(String),
}

pub fn spawn(path: PathBuf) -> io::Result<Receiver<LoadMsg>> {
    let (tx, rx) = mpsc::sync_channel(CHANNEL_DEPTH);
    thread::Builder::new()
        .name("logview-reader".into())
        .spawn(move || {
            if let Err(err) = read_file(&path, &tx) {
                let _ = tx.send(LoadMsg::Failed(err.to_string()));
            }
        })?;
    Ok(rx)
}

/// A failed `send` means the viewer dropped the receiver (quit or reload):
/// stop quietly.
fn read_file(path: &Path, tx: &SyncSender<LoadMsg>) -> io::Result<()> {
    let mut file = File::open(path)?;
    let total = file.metadata()?.len();
    let skipped = total.saturating_sub(MAX_BYTES);
    if skipped > 0 {
        file.seek(SeekFrom::Start(skipped))?;
    }
    let mut reader = BufReader::with_capacity(READ_BUFFER, file);
    let mut buf = Vec::new();
    if skipped > 0 {
        // We almost certainly landed mid-line; drop the fragment.
        read_line_capped(&mut reader, &mut buf, 0)?;
    }
    if tx.send(LoadMsg::Started { skipped }).is_err() {
        return Ok(());
    }

    let mut last = Level::Info;
    let mut batch = Vec::with_capacity(BATCH_LINES);
    loop {
        match read_line_capped(&mut reader, &mut buf, MAX_LINE_BYTES) {
            Ok(Some(truncated)) => {
                batch.push(parse_line(&buf, truncated, &mut last));
                if batch.len() == BATCH_LINES {
                    let full = std::mem::replace(&mut batch, Vec::with_capacity(BATCH_LINES));
                    if tx.send(LoadMsg::Batch(full)).is_err() {
                        return Ok(());
                    }
                }
            }
            Ok(None) => break,
            Err(err) => {
                // Keep what was read before the failure visible.
                if !batch.is_empty() {
                    let _ = tx.send(LoadMsg::Batch(batch));
                }
                return Err(err);
            }
        }
    }
    if !batch.is_empty() && tx.send(LoadMsg::Batch(batch)).is_err() {
        return Ok(());
    }
    let _ = tx.send(LoadMsg::Done);
    Ok(())
}

/// Lines without a recognizable level (stack traces, wrapped messages)
/// inherit the previous line's level, so filtering keeps them together.
pub fn parse_line(bytes: &[u8], truncated: bool, last: &mut Level) -> LogLine {
    let cow = String::from_utf8_lossy(bytes);
    let raw: &str = cow.strip_suffix('\r').unwrap_or(&*cow);
    let level = parse_level(raw).unwrap_or(*last);
    *last = level;
    let mut text = sanitize(raw);
    if truncated {
        text.push_str(" [line truncated]");
    }
    LogLine { level, text }
}

/// Looks for a level word among the first few whitespace-separated tokens:
/// `TS INFO msg`, `[TS] [ERROR] msg`, `ts=… level=warn msg=…`.
pub fn parse_level(line: &str) -> Option<Level> {
    line.split_whitespace().take(4).find_map(level_word)
}

fn level_word(token: &str) -> Option<Level> {
    let token = token.trim_matches(|c: char| !c.is_ascii_alphanumeric() && c != '=');
    let upper;
    let word = match token.split_once('=') {
        Some((key, value))
            if ["level", "lvl", "severity"].iter().any(|k| key.eq_ignore_ascii_case(k)) =>
        {
            upper = value.trim_matches(|c: char| !c.is_ascii_alphanumeric()).to_ascii_uppercase();
            upper.as_str()
        }
        Some(_) => return None,
        // Bare words must be uppercase, so "error" inside a message isn't a level.
        None => token,
    };
    match word {
        "ERROR" | "ERR" | "FATAL" | "CRIT" | "CRITICAL" | "PANIC" => Some(Level::Error),
        "WARN" | "WARNING" => Some(Level::Warn),
        "INFO" | "NOTICE" => Some(Level::Info),
        "DEBUG" | "TRACE" => Some(Level::Debug),
        _ => None,
    }
}

/// Reads one `\n`-terminated line into `out`, keeping at most `cap` bytes and
/// discarding the rest of an over-long line without buffering it.
/// Returns `Ok(None)` at EOF, otherwise `Ok(Some(truncated))`.
pub fn read_line_capped<R: BufRead>(
    reader: &mut R,
    out: &mut Vec<u8>,
    cap: usize,
) -> io::Result<Option<bool>> {
    out.clear();
    let mut truncated = false;
    let mut read_any = false;
    loop {
        let available = match reader.fill_buf() {
            Ok(buf) => buf,
            Err(err) if err.kind() == io::ErrorKind::Interrupted => continue,
            Err(err) => return Err(err),
        };
        if available.is_empty() {
            return Ok(read_any.then_some(truncated));
        }
        read_any = true;
        let (chunk, consumed, done) = match available.iter().position(|&b| b == b'\n') {
            Some(i) => (&available[..i], i + 1, true),
            None => (available, available.len(), false),
        };
        let take = cap.saturating_sub(out.len()).min(chunk.len());
        out.extend_from_slice(&chunk[..take]);
        truncated |= take < chunk.len();
        reader.consume(consumed);
        if done {
            return Ok(Some(truncated));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    #[test]
    fn parses_common_level_formats() {
        assert_eq!(parse_level("2026-11-27T09:00:01Z INFO  http: GET /healthz"), Some(Level::Info));
        assert_eq!(parse_level("2026-11-27T09:00:05Z WARN  db: slow"), Some(Level::Warn));
        assert_eq!(parse_level("[2026-11-27 09:00:11] [ERROR] payments"), Some(Level::Error));
        assert_eq!(parse_level("ts=1 level=debug msg=hi"), Some(Level::Debug));
        assert_eq!(parse_level("    at com.example.Foo(Foo.java:12)"), None);
        assert_eq!(parse_level("2026 http: error in body"), None);
    }

    #[test]
    fn continuation_lines_inherit_level() {
        let mut last = Level::Info;
        let first = parse_line(b"2026 ERROR boom", false, &mut last);
        let trace = parse_line(b"    at main()", false, &mut last);
        assert_eq!(first.level, Level::Error);
        assert_eq!(trace.level, Level::Error);
    }

    #[test]
    fn strips_crlf_and_marks_truncation() {
        let mut last = Level::Info;
        let line = parse_line(b"2026 WARN x\r", true, &mut last);
        assert_eq!(line.text, "2026 WARN x [line truncated]");
    }

    #[test]
    fn reads_capped_lines() {
        let mut reader = Cursor::new(&b"ab\ncdef\n\nxyz"[..]);
        let mut buf = Vec::new();
        assert_eq!(read_line_capped(&mut reader, &mut buf, 3).unwrap(), Some(false));
        assert_eq!(buf, b"ab");
        assert_eq!(read_line_capped(&mut reader, &mut buf, 3).unwrap(), Some(true));
        assert_eq!(buf, b"cde");
        assert_eq!(read_line_capped(&mut reader, &mut buf, 3).unwrap(), Some(false));
        assert!(buf.is_empty());
        assert_eq!(read_line_capped(&mut reader, &mut buf, 3).unwrap(), Some(false));
        assert_eq!(buf, b"xyz");
        assert_eq!(read_line_capped(&mut reader, &mut buf, 3).unwrap(), None);
    }

    #[test]
    fn level_cycle_wraps_both_ways() {
        assert_eq!(Level::Error.next(), Level::Debug);
        assert_eq!(Level::Debug.prev(), Level::Error);
    }
}
```

File: src/text.rs
```rust
//! Width-aware text helpers. Widths are measured in terminal cells per
//! grapheme, the same way Ratatui lays out the buffer.

use unicode_segmentation::UnicodeSegmentation;
use unicode_width::UnicodeWidthStr;

const TAB_WIDTH: usize = 4;

/// Makes untrusted log text safe to draw: control characters (including ESC,
/// which could otherwise inject terminal escape sequences) become caret
/// notation, C1 controls and bidi overrides become `?`, tabs become spaces.
pub fn sanitize(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    let mut col = 0usize;
    for ch in raw.chars() {
        match ch {
            '\t' => {
                let n = TAB_WIDTH - col % TAB_WIDTH;
                out.extend(std::iter::repeat(' ').take(n));
                col += n;
            }
            '\u{7f}' => {
                out.push_str("^?");
                col += 2;
            }
            c if (c as u32) < 0x20 => {
                out.push('^');
                out.push(((c as u8) ^ 0x40) as char);
                col += 2;
            }
            '\u{80}'..='\u{9f}'
            | '\u{061c}'
            | '\u{200e}'
            | '\u{200f}'
            | '\u{202a}'..='\u{202e}'
            | '\u{2066}'..='\u{2069}' => {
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

pub fn text_width(s: &str) -> usize {
    s.graphemes(true).map(|g| g.width()).sum()
}

/// Returns the part of `text` from cell `skip` that fits in `width` cells,
/// and how many cells it uses. A wide character cut by the left edge is
/// shown as blanks so columns stay aligned.
pub fn clip(text: &str, skip: usize, width: usize) -> (String, usize) {
    let mut out = String::new();
    let mut col = 0;
    let mut used = 0;
    for g in text.graphemes(true) {
        let w = g.width();
        if col < skip {
            col += w;
            if col > skip {
                let pad = (col - skip).min(width - used);
                out.extend(std::iter::repeat(' ').take(pad));
                used += pad;
            }
            continue;
        }
        if used + w > width {
            break;
        }
        out.push_str(g);
        used += w;
        col += w;
    }
    (out, used)
}

/// Tail-truncates to `width` cells with an ASCII `...` (no ambiguous-width glyphs).
pub fn truncate_end(s: &str, width: usize) -> String {
    if text_width(s) <= width {
        return s.to_string();
    }
    if width <= 3 {
        return clip(s, 0, width).0;
    }
    let (mut out, _) = clip(s, 0, width - 3);
    out.push_str("...");
    out
}

pub fn group_digits(n: usize) -> String {
    let digits = n.to_string();
    let mut out = String::with_capacity(digits.len() + digits.len() / 3);
    for (i, ch) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    out
}

pub fn human_bytes(bytes: u64) -> String {
    const UNITS: [&str; 5] = ["B", "KiB", "MiB", "GiB", "TiB"];
    let mut value = bytes as f64;
    let mut unit = 0;
    while value >= 1024.0 && unit < UNITS.len() - 1 {
        value /= 1024.0;
        unit += 1;
    }
    if unit == 0 {
        format!("{bytes} B")
    } else if value >= 10.0 {
        format!("{value:.0} {}", UNITS[unit])
    } else {
        format!("{value:.1} {}", UNITS[unit])
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn neutralizes_escape_sequences() {
        assert_eq!(sanitize("a\x1b[31mb\x07"), "a^[[31mb^G");
        assert_eq!(sanitize("x\u{202e}y"), "x?y");
        assert_eq!(sanitize("a\tb"), "a   b");
    }

    #[test]
    fn clips_by_cells_not_bytes() {
        assert_eq!(clip("日本語", 0, 4), ("日本".to_string(), 4));
        assert_eq!(clip("日本語", 1, 4), (" 本".to_string(), 3));
        assert_eq!(clip("héllo", 1, 3), ("éll".to_string(), 3));
        assert_eq!(text_width("e\u{301}"), 1);
    }

    #[test]
    fn truncates_and_groups() {
        assert_eq!(truncate_end("abcdefgh", 6), "abc...");
        assert_eq!(group_digits(1_234_567), "1,234,567");
        assert_eq!(group_digits(28), "28");
        assert_eq!(human_bytes(256 * 1024 * 1024), "256 MiB");
    }
}
```

File: src/app.rs
```rust
//! Application state and key handling. Nothing here touches the terminal,
//! so behavior is unit-testable with synthetic key events.

use std::{
    path::PathBuf,
    sync::mpsc::{Receiver, TryRecvError},
    time::{Duration, Instant},
};

use ratatui::crossterm::event::{Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers};

use crate::loader::{self, Level, LoadMsg, LogLine};
use crate::text::{group_digits, sanitize, text_width};

const PAN_STEP: usize = 8;
const NOTICE_TTL: Duration = Duration::from_secs(4);
/// Max time per loop iteration spent ingesting batches, so input stays responsive.
const PUMP_BUDGET: Duration = Duration::from_millis(12);

/// A footer hint. Lower `rank` is shown first; `pinned` hints (`?`, `q`)
/// always stay at the end of the footer.
pub struct Hint {
    pub key: &'static str,
    pub label: &'static str,
    pub rank: u8,
    pub pinned: bool,
}

pub struct Binding {
    pub keys: &'static str,
    pub help: &'static str,
    pub hint: Option<Hint>,
}

const fn hint(key: &'static str, label: &'static str, rank: u8) -> Option<Hint> {
    Some(Hint { key, label, rank, pinned: false })
}

const fn pinned(key: &'static str, label: &'static str, rank: u8) -> Option<Hint> {
    Some(Hint { key, label, rank, pinned: true })
}

/// The single source for the help screen and the footer hints.
/// Keep in sync with `App::handle_key`.
pub const BINDINGS: &[Binding] = &[
    Binding { keys: "Up/Down  k/j", help: "scroll one line", hint: hint("Up/Down", "scroll", 0) },
    Binding { keys: "PgUp/PgDn  b/Space", help: "scroll one page", hint: hint("PgUp/PgDn", "page", 1) },
    Binding { keys: "Ctrl+U/Ctrl+D", help: "scroll half a page", hint: None },
    Binding { keys: "Home/End  g/G", help: "jump to the first / last line", hint: hint("g/G", "top/end", 3) },
    Binding { keys: "Left/Right", help: "pan long lines sideways", hint: hint("Left/Right", "pan", 5) },
    Binding { keys: "l / L", help: "raise / lower the minimum level", hint: hint("l", "level", 2) },
    Binding { keys: "Esc", help: "show all levels again", hint: None },
    Binding { keys: "r", help: "reload the file from disk", hint: hint("r", "reload", 4) },
    Binding { keys: "Ctrl+Z", help: "suspend (resume with fg)", hint: None },
    Binding { keys: "?", help: "show / hide this help", hint: pinned("?", "help", 0) },
    Binding { keys: "q  Ctrl+C", help: "quit", hint: pinned("q", "quit", 1) },
];

pub enum LoadState {
    Loading,
    Ready,
    Failed(String),
}

pub struct App {
    pub path: PathBuf,
    /// Sanitized path for display.
    pub name: String,
    pub lines: Vec<LogLine>,
    /// Indices into `lines` that pass the level filter.
    pub visible: Vec<usize>,
    pub min_level: Level,
    /// Index into `visible` of the top row.
    pub offset: usize,
    pub hscroll: usize,
    /// Rows in the log area, updated on every draw.
    pub rows: usize,
    /// Set by End/G: stay on the last line as more lines load.
    pub stick_bottom: bool,
    pub load: LoadState,
    pub skipped_bytes: u64,
    pub notice: Option<(String, Instant)>,
    pub show_help: bool,
    pub should_quit: bool,
    pub suspend_requested: bool,
    rx: Option<Receiver<LoadMsg>>,
    /// During a reload, new lines collect here while the old ones stay visible.
    staging: Option<(Vec<LogLine>, u64)>,
}

impl App {
    pub fn new(path: PathBuf) -> Self {
        let mut app = Self::blank(path);
        app.start_load(false);
        app
    }

    fn blank(path: PathBuf) -> Self {
        let name = sanitize(&path.display().to_string());
        Self {
            path,
            name,
            lines: Vec::new(),
            visible: Vec::new(),
            min_level: Level::Debug,
            offset: 0,
            hscroll: 0,
            rows: 0,
            stick_bottom: false,
            load: LoadState::Loading,
            skipped_bytes: 0,
            notice: None,
            show_help: false,
            should_quit: false,
            suspend_requested: false,
            rx: None,
            staging: None,
        }
    }

    pub fn is_loading(&self) -> bool {
        matches!(self.load, LoadState::Loading)
    }

    pub fn notify(&mut self, text: String) {
        self.notice = Some((text, Instant::now()));
    }

    pub fn expire_notice(&mut self) -> bool {
        match &self.notice {
            Some((_, at)) if at.elapsed() >= NOTICE_TTL => {
                self.notice = None;
                true
            }
            _ => false,
        }
    }

    pub fn set_viewport(&mut self, rows: usize) {
        self.rows = rows;
        self.clamp();
    }

    // ---- loading ---------------------------------------------------------

    fn start_load(&mut self, staged: bool) {
        match loader::spawn(self.path.clone()) {
            Ok(rx) => {
                self.rx = Some(rx);
                self.staging = staged.then(|| (Vec::new(), 0));
                self.load = LoadState::Loading;
            }
            Err(err) => self.load = LoadState::Failed(format!("cannot start reader: {err}")),
        }
    }

    /// Moves loaded batches into the model. Returns true if anything changed.
    pub fn pump_loader(&mut self) -> bool {
        let Some(rx) = self.rx.take() else { return false };
        let deadline = Instant::now() + PUMP_BUDGET;
        let mut changed = false;
        loop {
            match rx.try_recv() {
                Ok(LoadMsg::Started { skipped }) => {
                    match &mut self.staging {
                        Some((_, staged_skip)) => *staged_skip = skipped,
                        None => self.skipped_bytes = skipped,
                    }
                    changed = true;
                }
                Ok(LoadMsg::Batch(batch)) => {
                    self.ingest(batch);
                    changed = true;
                }
                Ok(LoadMsg::Done) => {
                    self.finish_load();
                    return true;
                }
                Ok(LoadMsg::Failed(err)) => {
                    self.fail_load(err);
                    return true;
                }
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => {
                    self.fail_load("reader stopped unexpectedly".to_string());
                    return true;
                }
            }
            if Instant::now() >= deadline {
                break;
            }
        }
        self.rx = Some(rx);
        changed
    }

    fn ingest(&mut self, batch: Vec<LogLine>) {
        if let Some((staged, _)) = &mut self.staging {
            staged.extend(batch);
            return;
        }
        let start = self.lines.len();
        let min = self.min_level;
        self.visible.extend(
            batch.iter().enumerate().filter(|(_, line)| line.level >= min).map(|(i, _)| start + i),
        );
        self.lines.extend(batch);
        self.clamp();
    }

    fn finish_load(&mut self) {
        self.load = LoadState::Ready;
        let Some((lines, skipped)) = self.staging.take() else { return };
        let anchor = self.visible.get(self.offset).copied();
        let before = self.lines.len();
        self.lines = lines;
        self.skipped_bytes = skipped;
        self.rebuild_visible(anchor);
        let after = self.lines.len();
        let text = if after > before {
            format!("✓ reloaded, {} new lines", group_digits(after - before))
        } else {
            format!("✓ reloaded, {} lines", group_digits(after))
        };
        self.notify(text);
    }

    /// Keeps whatever was loaded; the error stays on the status line until a
    /// reload succeeds.
    fn fail_load(&mut self, err: String) {
        self.staging = None;
        self.load = LoadState::Failed(sanitize(&err));
    }

    fn reload(&mut self) {
        if self.is_loading() {
            self.notify("! still loading".to_string());
            return;
        }
        self.start_load(true);
    }

    // ---- filtering & scrolling ------------------------------------------

    fn rebuild_visible(&mut self, anchor: Option<usize>) {
        let min = self.min_level;
        self.visible = self
            .lines
            .iter()
            .enumerate()
            .filter(|(_, line)| line.level >= min)
            .map(|(i, _)| i)
            .collect();
        // Keep the same top line, or the next one that survived the filter.
        self.offset = anchor.map_or(0, |a| self.visible.partition_point(|&i| i < a));
        self.clamp();
    }

    pub fn set_min_level(&mut self, level: Level) {
        if level == self.min_level {
            return;
        }
        let anchor = self.visible.get(self.offset).copied();
        self.min_level = level;
        self.rebuild_visible(anchor);
    }

    fn max_offset(&self) -> usize {
        self.visible.len().saturating_sub(self.rows.max(1))
    }

    fn clamp(&mut self) {
        let max = self.max_offset();
        if self.stick_bottom || self.offset > max {
            self.offset = max;
        }
    }

    fn page(&self) -> usize {
        self.rows.saturating_sub(1).max(1) // one row of overlap
    }

    fn half_page(&self) -> usize {
        (self.rows / 2).max(1)
    }

    fn scroll_up(&mut self, n: usize) {
        self.stick_bottom = false;
        self.offset = self.offset.saturating_sub(n);
    }

    fn scroll_down(&mut self, n: usize) {
        self.offset = (self.offset + n).min(self.max_offset());
    }

    fn to_top(&mut self) {
        self.stick_bottom = false;
        self.offset = 0;
    }

    fn to_bottom(&mut self) {
        self.stick_bottom = true;
        self.offset = self.max_offset();
    }

    fn pan_left(&mut self) {
        self.hscroll = self.hscroll.saturating_sub(PAN_STEP);
    }

    fn pan_right(&mut self) {
        let widest = self
            .visible
            .iter()
            .skip(self.offset)
            .take(self.rows.max(1))
            .map(|&i| text_width(&self.lines[i].text))
            .max()
            .unwrap_or(0);
        let next = self.hscroll + PAN_STEP;
        if next < widest {
            self.hscroll = next;
        }
    }

    // ---- input -----------------------------------------------------------

    /// Returns true when the screen needs a redraw.
    pub fn handle_event(&mut self, event: Event) -> bool {
        match event {
            Event::Key(key) => self.handle_key(key),
            Event::Resize(_, _) | Event::FocusGained => true,
            _ => false,
        }
    }

    pub fn handle_key(&mut self, key: KeyEvent) -> bool {
        // Windows and the kitty protocol also report releases.
        if !matches!(key.kind, KeyEventKind::Press | KeyEventKind::Repeat) {
            return false;
        }
        // AltGr arrives as Ctrl+Alt on Windows; don't treat it as Ctrl.
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL)
            && !key.modifiers.contains(KeyModifiers::ALT);
        if ctrl {
            match key.code {
                KeyCode::Char('c') | KeyCode::Char('C') => self.should_quit = true,
                KeyCode::Char('z') | KeyCode::Char('Z') => self.suspend_requested = true,
                KeyCode::Char('d') if !self.show_help => self.scroll_down(self.half_page()),
                KeyCode::Char('u') if !self.show_help => self.scroll_up(self.half_page()),
                _ => return false,
            }
            return true;
        }

        if self.show_help {
            if matches!(
                key.code,
                KeyCode::Esc | KeyCode::Char('?') | KeyCode::Char('q') | KeyCode::Enter
            ) {
                self.show_help = false;
                return true;
            }
            return false;
        }

        match key.code {
            KeyCode::Char('q') => self.should_quit = true,
            KeyCode::Char('?') => self.show_help = true,
            // Esc clears the filter; it never quits.
            KeyCode::Esc if self.min_level != Level::Debug => self.set_min_level(Level::Debug),
            KeyCode::Up | KeyCode::Char('k') => self.scroll_up(1),
            KeyCode::Down | KeyCode::Char('j') => self.scroll_down(1),
            KeyCode::PageUp | KeyCode::Char('b') => self.scroll_up(self.page()),
            KeyCode::PageDown | KeyCode::Char(' ') => self.scroll_down(self.page()),
            KeyCode::Home | KeyCode::Char('g') => self.to_top(),
            KeyCode::End | KeyCode::Char('G') => self.to_bottom(),
            KeyCode::Left => self.pan_left(),
            KeyCode::Right => self.pan_right(),
            KeyCode::Char('l') => self.set_min_level(self.min_level.next()),
            KeyCode::Char('L') => self.set_min_level(self.min_level.prev()),
            KeyCode::Char('r') => self.reload(),
            _ => return false,
        }
        true
    }

    #[cfg(test)]
    pub(crate) fn from_lines(lines: Vec<LogLine>) -> Self {
        let mut app = Self::blank(PathBuf::from("test.log"));
        app.ingest(lines);
        app.load = LoadState::Ready;
        app
    }
}

#[cfg(test)]
pub(crate) const SAMPLE: &str = "\
2026-11-27T09:00:01Z INFO  http: GET /healthz 200 3ms
2026-11-27T09:00:02Z DEBUG cache: warmed 1200 keys from snapshot
2026-11-27T09:00:04Z INFO  http: POST /v1/orders 201 48ms
2026-11-27T09:00:05Z WARN  db: slow query on orders_by_customer took 912ms
2026-11-27T09:00:07Z INFO  http: GET /v1/orders/8812 200 12ms
2026-11-27T09:00:08Z DEBUG auth: token refreshed for client mobile-ios
2026-11-27T09:00:11Z ERROR payments: card processor timeout after 30s (order 8813)
2026-11-27T09:00:12Z INFO  queue: retry scheduled for order 8813 in 60s
2026-11-27T09:00:15Z INFO  http: GET /v1/catalog?page=2 200 31ms
2026-11-27T09:00:16Z DEBUG gc: pause 4ms, heap 212MB
2026-11-27T09:00:19Z WARN  http: client 10.0.4.17 exceeded rate limit (120/min)
2026-11-27T09:00:21Z INFO  http: DELETE /v1/carts/551 204 9ms
2026-11-27T09:00:24Z ERROR db: connection reset by peer (pool replica-2)
2026-11-27T09:00:24Z INFO  db: reconnected to replica-2 after 1 attempt
2026-11-27T09:00:27Z DEBUG cache: evicted 87 keys (lru)
2026-11-27T09:00:30Z INFO  http: GET /healthz 200 2ms
2026-11-27T09:00:33Z INFO  worker: exported daily report to s3://reports/2026-11-26.csv
2026-11-27T09:00:35Z WARN  disk: /var/lib/app at 86% capacity
2026-11-27T09:00:38Z INFO  http: POST /v1/orders 201 52ms
2026-11-27T09:00:40Z DEBUG auth: session 3f9a expired
2026-11-27T09:00:43Z ERROR mailer: template order_shipped missing variable tracking_url
2026-11-27T09:00:45Z INFO  http: GET /v1/orders/8814 200 14ms
2026-11-27T09:00:48Z INFO  queue: processed 340 jobs in the last minute
2026-11-27T09:00:50Z WARN  db: replication lag 4.2s on replica-1
2026-11-27T09:00:53Z INFO  http: PUT /v1/profile 200 22ms
2026-11-27T09:00:55Z DEBUG cache: hit ratio 0.94
2026-11-27T09:00:58Z INFO  payments: retry for order 8813 succeeded
2026-11-27T09:01:00Z INFO  http: GET /healthz 200 3ms";

#[cfg(test)]
pub(crate) fn sample_app() -> App {
    let mut last = Level::Info;
    let lines = SAMPLE
        .lines()
        .map(|l| loader::parse_line(l.as_bytes(), false, &mut last))
        .collect();
    App::from_lines(lines)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn press(app: &mut App, code: KeyCode) {
        app.handle_key(KeyEvent::new(code, KeyModifiers::NONE));
    }

    #[test]
    fn level_key_cycles_and_counts_match() {
        let mut app = sample_app();
        assert_eq!(app.visible.len(), 28);
        press(&mut app, KeyCode::Char('l'));
        assert_eq!((app.min_level, app.visible.len()), (Level::Info, 22));
        press(&mut app, KeyCode::Char('l'));
        assert_eq!((app.min_level, app.visible.len()), (Level::Warn, 7));
        press(&mut app, KeyCode::Char('l'));
        assert_eq!((app.min_level, app.visible.len()), (Level::Error, 3));
        press(&mut app, KeyCode::Char('l'));
        assert_eq!((app.min_level, app.visible.len()), (Level::Debug, 28));
    }

    #[test]
    fn filter_change_keeps_top_line() {
        let mut app = sample_app();
        app.set_viewport(5);
        app.offset = 3; // the first WARN line
        app.set_min_level(Level::Warn);
        assert_eq!(app.visible[app.offset], 3);
        app.set_min_level(Level::Error);
        assert_eq!(app.visible[app.offset], 6); // next surviving line
        app.set_min_level(Level::Debug);
        assert_eq!(app.offset, 6);
    }

    #[test]
    fn scrolling_is_clamped() {
        let mut app = sample_app();
        app.set_viewport(10);
        press(&mut app, KeyCode::Up);
        assert_eq!(app.offset, 0);
        press(&mut app, KeyCode::PageDown);
        assert_eq!(app.offset, 9);
        press(&mut app, KeyCode::End);
        assert_eq!(app.offset, 18);
        press(&mut app, KeyCode::Down);
        assert_eq!(app.offset, 18);
    }

    #[test]
    fn esc_clears_filter_and_never_quits() {
        let mut app = sample_app();
        press(&mut app, KeyCode::Char('L'));
        assert_eq!(app.min_level, Level::Error);
        press(&mut app, KeyCode::Esc);
        assert_eq!(app.min_level, Level::Debug);
        press(&mut app, KeyCode::Esc);
        assert!(!app.should_quit);
        app.handle_key(KeyEvent::new(KeyCode::Char('c'), KeyModifiers::CONTROL));
        assert!(app.should_quit);
    }

    #[test]
    fn q_closes_help_before_quitting() {
        let mut app = sample_app();
        press(&mut app, KeyCode::Char('?'));
        press(&mut app, KeyCode::Char('q'));
        assert!(!app.show_help && !app.should_quit);
        press(&mut app, KeyCode::Char('q'));
        assert!(app.should_quit);
    }
}
```

File: src/ui.rs
```rust
//! Rendering. Pure function of `App` state (plus recording the viewport height).

use ratatui::{
    layout::{Constraint, Layout, Rect},
    style::Style,
    text::{Line, Span},
    widgets::{Block, Clear, Padding, Paragraph, Wrap},
    Frame,
};

use crate::app::{App, LoadState, BINDINGS};
use crate::loader::MAX_BYTES;
use crate::text::{clip, group_digits, human_bytes, text_width, truncate_end};

pub const MIN_WIDTH: u16 = 30;
pub const MIN_HEIGHT: u16 = 4;
/// U+22C5 is narrow in every width table (the middle dot `·` is ambiguous).
const SEP: &str = " ⋅ ";

/// Semantic styles. The 16 ANSI colors follow the user's terminal theme,
/// and crossterm drops colors under NO_COLOR, so every meaning is also
/// carried by text (the level word itself) or by bold/dim/reverse.
mod theme {
    use crate::loader::Level;
    use ratatui::style::{Color, Modifier, Style};

    pub fn level(level: Level) -> Style {
        match level {
            Level::Error => Style::new().fg(Color::Red).add_modifier(Modifier::BOLD),
            Level::Warn => Style::new().fg(Color::Yellow),
            Level::Info => Style::new(),
            Level::Debug => Style::new().add_modifier(Modifier::DIM),
        }
    }
    pub fn marker() -> Style {
        Style::new().add_modifier(Modifier::REVERSED)
    }
    pub fn status() -> Style {
        Style::new().add_modifier(Modifier::REVERSED)
    }
    pub fn key() -> Style {
        Style::new().add_modifier(Modifier::BOLD)
    }
    pub fn muted() -> Style {
        Style::new().add_modifier(Modifier::DIM)
    }
    pub fn error() -> Style {
        Style::new().fg(Color::Red).add_modifier(Modifier::BOLD)
    }
}

pub fn draw(frame: &mut Frame, app: &mut App) {
    let area = frame.area();
    if area.width < MIN_WIDTH || area.height < MIN_HEIGHT {
        draw_too_small(frame, area);
        return;
    }
    let [body, status, footer] =
        Layout::vertical([Constraint::Fill(1), Constraint::Length(1), Constraint::Length(1)])
            .areas(area);
    app.set_viewport(usize::from(body.height));

    draw_body(frame, body, app);
    draw_status(frame, status, app);
    draw_footer(frame, footer, app);
    if app.show_help {
        draw_help(frame, area);
    }
}

fn draw_too_small(frame: &mut Frame, area: Rect) {
    let msg = format!(
        "Terminal too small: need {MIN_WIDTH}x{MIN_HEIGHT}, have {}x{}. Resize, or press q to quit.",
        area.width, area.height
    );
    frame.render_widget(Paragraph::new(msg).wrap(Wrap { trim: true }), area);
}

/// Only the rows on screen are built, so a million-line file costs the same
/// per frame as a ten-line one.
fn draw_body(frame: &mut Frame, area: Rect, app: &App) {
    if app.visible.is_empty() {
        draw_empty(frame, area, app);
        return;
    }
    let width = usize::from(area.width);
    let rows: Vec<Line<'static>> = app
        .visible
        .get(app.offset..)
        .unwrap_or(&[])
        .iter()
        .take(usize::from(area.height))
        .map(|&i| {
            let line = &app.lines[i];
            row_line(&line.text, app.hscroll, width, theme::level(line.level))
        })
        .collect();
    frame.render_widget(Paragraph::new(rows), area);
}

/// One log row, clipped to the width: `<` marks text hidden to the left,
/// `>` text hidden to the right (ASCII so ambiguous-width settings can't
/// shift the edge).
fn row_line(text: &str, skip: usize, width: usize, style: Style) -> Line<'static> {
    let total = text_width(text);
    let mut avail = width;
    let mut spans = Vec::with_capacity(4);

    let cut_left = skip > 0 && total > 0 && avail >= 2;
    if cut_left {
        avail -= 1;
        spans.push(Span::styled("<", theme::marker()));
    }
    let cut_right = total > skip + avail && avail >= 2;
    if cut_right {
        avail -= 1;
    }
    let (shown, used) = clip(text, skip, avail);
    spans.push(Span::styled(shown, style));
    if cut_right {
        if used < avail {
            spans.push(Span::raw(" ".repeat(avail - used)));
        }
        spans.push(Span::styled(">", theme::marker()));
    }
    Line::from(spans)
}

fn draw_empty(frame: &mut Frame, area: Rect, app: &App) {
    let name = &app.name;
    let lines: Vec<Line<'static>> = match (&app.load, app.lines.is_empty()) {
        (LoadState::Loading, true) => {
            vec![Line::styled(format!("Loading {name}..."), theme::muted())]
        }
        (LoadState::Failed(err), true) => vec![
            Line::styled(format!("✗ Could not read {name}: {err}"), theme::error()),
            Line::raw(""),
            hint_line(&[("r", "retry"), ("q", "quit")]),
        ],
        (_, true) => vec![
            Line::raw(format!("{name} is empty.")),
            Line::raw(""),
            hint_line(&[("r", "reload"), ("q", "quit")]),
        ],
        (load, false) => {
            let still = if matches!(load, LoadState::Loading) { " Still loading..." } else { "" };
            vec![
                Line::raw(format!(
                    "No lines at {} or above; {} lower-level lines hidden.{still}",
                    app.min_level.label(),
                    group_digits(app.lines.len())
                )),
                Line::raw(""),
                hint_line(&[("L", "lower the level"), ("Esc", "show all")]),
            ]
        }
    };
    let inner = Rect::new(area.x + 1, area.y, area.width.saturating_sub(2), area.height);
    frame.render_widget(Paragraph::new(lines).wrap(Wrap { trim: false }), inner);
}

fn draw_status(frame: &mut Frame, area: Rect, app: &App) {
    let (left, right) = status_text(app, usize::from(area.width));
    let right_width = u16::try_from(text_width(&right)).unwrap_or(u16::MAX);
    let [left_area, right_area] =
        Layout::horizontal([Constraint::Fill(1), Constraint::Length(right_width)]).areas(area);
    frame.render_widget(Paragraph::new(left).style(theme::status()), left_area);
    frame.render_widget(Paragraph::new(right).style(theme::status()), right_area);
}

/// Picks the most informative status line that fits. The filter and match
/// count survive at every width; the filename and position go first.
fn status_text(app: &App, width: usize) -> (String, String) {
    let level_s = format!("level {}+", app.min_level.label());
    let counts_s = format!(
        "{} of {} lines",
        group_digits(app.visible.len()),
        group_digits(app.lines.len())
    );
    let state_s = match &app.load {
        LoadState::Loading => Some("loading...".to_string()),
        LoadState::Failed(err) => Some(format!("✗ {err} (r retry)")),
        LoadState::Ready => None,
    };
    let skipped_s =
        (app.skipped_bytes > 0).then(|| format!("! newest {} only", human_bytes(MAX_BYTES)));

    let level = level_s.as_str();
    let counts = counts_s.as_str();
    let state = state_s.as_deref();
    let notice = app.notice.as_ref().map(|(text, _)| text.as_str());
    let skipped = skipped_s.as_deref();

    let (right_long, right_short) = match position(app) {
        Some((range, tag)) => {
            let col = if app.hscroll > 0 {
                format!("col {}{SEP}", app.hscroll + 1)
            } else {
                String::new()
            };
            (format!("{col}{range}{SEP}{tag} "), format!("{tag} "))
        }
        None => (String::new(), String::new()),
    };

    let candidates = [
        (join(&[Some(app.name.as_str()), Some(level), Some(counts), state, notice, skipped]), &right_long),
        (join(&[Some(level), Some(counts), state, notice, skipped]), &right_long),
        (join(&[Some(level), Some(counts), state]), &right_long),
        (join(&[Some(level), Some(counts), state]), &right_short),
    ];
    for (left, right) in &candidates {
        if text_width(left) + text_width(right) + 1 <= width {
            return (left.clone(), (*right).clone());
        }
    }

    let state_short = match &app.load {
        LoadState::Loading => " ...",
        LoadState::Failed(_) => " ✗ error",
        LoadState::Ready => "",
    };
    let terse = format!(
        " {}+ {}/{}{state_short}",
        app.min_level.label(),
        group_digits(app.visible.len()),
        group_digits(app.lines.len())
    );
    let right = if text_width(&terse) + text_width(&right_short) + 1 <= width {
        right_short
    } else {
        String::new()
    };
    let room = width.saturating_sub(text_width(&right));
    (truncate_end(&terse, room), right)
}

fn join(parts: &[Option<&str>]) -> String {
    let parts: Vec<&str> = parts.iter().flatten().copied().collect();
    format!(" {}", parts.join(SEP))
}

/// (`first-last`, `Top`/`Bot`/`All`/`NN%`) for the rows on screen.
fn position(app: &App) -> Option<(String, String)> {
    let len = app.visible.len();
    if len == 0 {
        return None;
    }
    let rows = app.rows.max(1);
    let first = app.offset + 1;
    let last = (app.offset + rows).min(len);
    let tag = if len <= rows {
        "All".to_string()
    } else if app.offset == 0 {
        "Top".to_string()
    } else if last >= len {
        "Bot".to_string()
    } else {
        format!("{}%", last * 100 / len)
    };
    Some((format!("{}-{}", group_digits(first), group_digits(last)), tag))
}

fn draw_footer(frame: &mut Frame, area: Rect, app: &App) {
    let line = if app.show_help {
        hint_line(&[("Esc", "close help"), ("Ctrl+C", "quit")])
    } else {
        hint_line(&footer_hints(usize::from(area.width)))
    };
    frame.render_widget(Paragraph::new(line), area);
}

/// Most useful hints that fit, always ending with `? help` and `q quit`.
fn footer_hints(width: usize) -> Vec<(&'static str, &'static str)> {
    let mut optional: Vec<_> = BINDINGS.iter().filter_map(|b| b.hint.as_ref()).filter(|h| !h.pinned).collect();
    optional.sort_by_key(|h| h.rank);
    let mut pinned: Vec<_> = BINDINGS.iter().filter_map(|b| b.hint.as_ref()).filter(|h| h.pinned).collect();
    pinned.sort_by_key(|h| h.rank);
    let pinned: Vec<(&'static str, &'static str)> = pinned.iter().map(|h| (h.key, h.label)).collect();

    let mut chosen: Vec<(&'static str, &'static str)> = Vec::new();
    for h in optional {
        let mut trial = chosen.clone();
        trial.push((h.key, h.label));
        trial.extend(pinned.iter().copied());
        if hints_width(&trial) > width {
            break;
        }
        chosen.push((h.key, h.label));
    }
    chosen.extend(pinned);
    while chosen.len() > 1 && hints_width(&chosen) > width {
        chosen.remove(0); // `q quit` is the last to go
    }
    chosen
}

fn hints_width(hints: &[(&str, &str)]) -> usize {
    if hints.is_empty() {
        return 0;
    }
    let items: usize = hints.iter().map(|(k, a)| text_width(k) + 1 + text_width(a)).sum();
    1 + items + text_width(SEP) * (hints.len() - 1)
}

fn hint_line(hints: &[(&'static str, &'static str)]) -> Line<'static> {
    let mut spans = vec![Span::raw(" ")];
    for (i, (key, action)) in hints.iter().enumerate() {
        if i > 0 {
            spans.push(Span::styled(SEP, theme::muted()));
        }
        spans.push(Span::styled(*key, theme::key()));
        spans.push(Span::raw(" "));
        spans.push(Span::raw(*action));
    }
    Line::from(spans)
}

fn draw_help(frame: &mut Frame, area: Rect) {
    let key_width = BINDINGS.iter().map(|b| text_width(b.keys)).max().unwrap_or(0);
    let help_width = BINDINGS.iter().map(|b| text_width(b.help)).max().unwrap_or(0);
    let lines: Vec<Line<'static>> = BINDINGS
        .iter()
        .map(|b| {
            Line::from(vec![
                Span::styled(format!("{:<key_width$}", b.keys), theme::key()),
                Span::raw("  "),
                Span::raw(b.help),
            ])
        })
        .collect();

    let want_w = u16::try_from(key_width + 2 + help_width + 4).unwrap_or(u16::MAX);
    let want_h = u16::try_from(lines.len() + 2).unwrap_or(u16::MAX);
    let w = want_w.min(area.width);
    let h = want_h.min(area.height);
    let popup = Rect::new(area.x + (area.width - w) / 2, area.y + (area.height - h) / 2, w, h);

    frame.render_widget(Clear, popup);
    let block = Block::bordered()
        .title(" Keys ")
        .title_bottom(" Esc close ")
        .padding(Padding::horizontal(1));
    frame.render_widget(Paragraph::new(lines).block(block), popup);
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::app::sample_app;
    use ratatui::{backend::TestBackend, Terminal};

    fn render(app: &mut App, w: u16, h: u16) -> Vec<String> {
        let mut terminal = Terminal::new(TestBackend::new(w, h)).unwrap();
        terminal.draw(|f| draw(f, app)).unwrap();
        let buf = terminal.backend().buffer().clone();
        (0..h)
            .map(|y| (0..w).map(|x| buf[(x, y)].symbol().to_string()).collect())
            .collect()
    }

    #[test]
    fn renders_80x24() {
        let mut app = sample_app();
        let rows = render(&mut app, 80, 24);
        assert!(rows[0].starts_with("2026-11-27T09:00:01Z INFO  http: GET /healthz"));
        assert!(rows[22].contains("level DEBUG+"), "{}", rows[22]);
        assert!(rows[22].contains("28 of 28 lines"));
        assert!(rows[22].contains("Top"));
        assert!(rows[23].contains("q quit"));
        assert!(rows[23].contains("? help"));
    }

    #[test]
    fn renders_60_columns_with_overflow_marker() {
        let mut app = sample_app();
        let rows = render(&mut app, 60, 24);
        // "…exported daily report to s3://…" is longer than 60 cells.
        assert!(rows[16].ends_with('>'), "{}", rows[16]);
        assert!(!rows[0].ends_with('>'));
        assert!(rows[22].contains("28 of 28 lines"));
        assert!(rows[23].contains("q quit"));
    }

    #[test]
    fn status_reflects_filter() {
        let mut app = sample_app();
        app.set_min_level(crate::loader::Level::Error);
        let rows = render(&mut app, 80, 24);
        assert!(rows[22].contains("level ERROR+"));
        assert!(rows[22].contains("3 of 28 lines"));
        assert!(rows[0].contains("ERROR payments"));
    }

    #[test]
    fn too_small_says_so() {
        let mut app = sample_app();
        let text = render(&mut app, 20, 3).concat();
        assert!(text.contains("too small"), "{text}");
    }
}
```

## Things to know
- **Tests:** `cargo test` covers parsing, cleaning up control characters, cutting lines to width, filtering, scrolling, and screens rendered at 80×24, 60 columns and below the minimum.
- **Not a live tail:** it shows the file as it was when opened. Press `r` to reload. The old lines stay on screen while the reload runs, and your position is kept. `G` (or End) pressed during a load keeps you on the last line as more lines come in.
- **Error handling:** problems with the arguments or the file are reported in the shell, before the screen is taken over. The exit code is 2 for usage errors or a non-terminal stdout, 1 for file errors, and 128 + the signal number if a signal ended it.
