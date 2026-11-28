I haven't compiled or run this here, so the first `cargo build` on your side will be its first build. If it reports any API errors, send me the output and I'll fix them.

File: Cargo.toml
```toml
[package]
name = "logview"
version = "0.1.0"
edition = "2024"

[dependencies]
# The default features include the crossterm backend. Crossterm is used
# through `ratatui::crossterm`, so its version always matches what ratatui uses.
ratatui = "0.30"
```

File: src/main.rs
```rust
use std::{
    env, fs,
    io::{self, IsTerminal},
    path::Path,
    process::ExitCode,
};

use ratatui::{
    DefaultTerminal, Frame,
    crossterm::event::{self, Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers},
    layout::{Alignment, Constraint, Layout},
    style::{Color, Modifier, Style},
    text::{Line, Span},
    widgets::Paragraph,
};

/// Columns moved per Left/Right key press.
const HSCROLL_STEP: usize = 8;

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum Level {
    Debug,
    Info,
    Warn,
    Error,
}

impl Level {
    fn label(self) -> &'static str {
        match self {
            Level::Debug => "DEBUG",
            Level::Info => "INFO",
            Level::Warn => "WARN",
            Level::Error => "ERROR",
        }
    }

    fn next(self) -> Level {
        match self {
            Level::Debug => Level::Info,
            Level::Info => Level::Warn,
            Level::Warn => Level::Error,
            Level::Error => Level::Debug,
        }
    }

    fn style(self) -> Style {
        match self {
            Level::Error => Style::new().fg(Color::Red),
            Level::Warn => Style::new().fg(Color::Yellow),
            Level::Info => Style::new(),
            Level::Debug => Style::new().add_modifier(Modifier::DIM),
        }
    }

    /// Parses a level token, tolerating case and decorations like `[WARN]` or `ERROR:`.
    fn parse_token(token: &str) -> Option<Level> {
        let word = token.trim_matches(|c: char| !c.is_ascii_alphabetic());
        match word.to_ascii_uppercase().as_str() {
            "TRACE" | "DEBUG" => Some(Level::Debug),
            "INFO" | "NOTICE" => Some(Level::Info),
            "WARN" | "WARNING" => Some(Level::Warn),
            "ERROR" | "ERR" | "FATAL" | "CRIT" | "CRITICAL" => Some(Level::Error),
            _ => None,
        }
    }

    /// Expected format: `<timestamp> <LEVEL> <message>`. Also accepts a line that
    /// starts with the level. Only the first two tokens are checked, so words in
    /// the message such as "error" don't change the level.
    fn detect(line: &str) -> Option<Level> {
        let mut tokens = line.split_whitespace();
        let first = tokens.next()?;
        tokens
            .next()
            .and_then(Level::parse_token)
            .or_else(|| Level::parse_token(first))
    }
}

struct LogLine {
    text: String,
    level: Level,
}

/// Makes text safe to print: strips ANSI CSI sequences (colored logs), expands
/// tabs, and replaces other control characters. A raw ESC or C1 byte in a log
/// line could otherwise move the cursor or change terminal state.
fn sanitize(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut chars = s.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '\u{1b}' if chars.peek() == Some(&'[') => {
                chars.next();
                // Skip parameter/intermediate bytes up to and including the final byte.
                for n in chars.by_ref() {
                    if ('\u{40}'..='\u{7e}').contains(&n) {
                        break;
                    }
                }
            }
            '\t' => out.push_str("    "),
            c if c.is_control() => out.push('\u{FFFD}'),
            c => out.push(c),
        }
    }
    out
}

struct App {
    name: String,
    lines: Vec<LogLine>,
    /// Indices into `lines` of entries at or above `min_level`.
    filtered: Vec<usize>,
    min_level: Level,
    /// Index into `filtered` of the top visible row.
    offset: usize,
    /// Horizontal scroll in columns.
    hscroll: usize,
    /// Widest line in columns.
    max_width: usize,
    /// Size of the log area at the last draw.
    view_height: usize,
    view_width: usize,
    quit: bool,
}

impl App {
    fn load(path: &Path) -> io::Result<App> {
        let bytes = fs::read(path)?;
        // Invalid UTF-8 must not stop the viewer from opening the file.
        let content = String::from_utf8_lossy(&bytes);

        let mut lines = Vec::new();
        // A line without a level (for example a stack-trace line) takes the level
        // of the entry before it.
        let mut last = Level::Info;
        for raw in content.lines() {
            let text = sanitize(raw);
            let level = Level::detect(&text).unwrap_or(last);
            last = level;
            lines.push(LogLine { text, level });
        }

        let max_width = lines
            .iter()
            .map(|l| Span::raw(l.text.as_str()).width())
            .max()
            .unwrap_or(0);

        let mut app = App {
            name: sanitize(&path.display().to_string()),
            lines,
            filtered: Vec::new(),
            min_level: Level::Debug,
            offset: 0,
            hscroll: 0,
            max_width,
            view_height: 0,
            view_width: 0,
            quit: false,
        };
        app.refilter();
        Ok(app)
    }

    fn refilter(&mut self) {
        let min = self.min_level;
        self.filtered = self
            .lines
            .iter()
            .enumerate()
            .filter(|(_, l)| l.level >= min)
            .map(|(i, _)| i)
            .collect();
    }

    /// Changes the filter. The view stays at the same place in the file: the new
    /// top row is the first matching line at or after the old top line.
    fn set_min_level(&mut self, level: Level) {
        let anchor = self.filtered.get(self.offset).copied();
        self.min_level = level;
        self.refilter();
        self.offset = match anchor {
            Some(a) => self.filtered.partition_point(|&i| i < a),
            None => 0,
        };
        self.clamp();
    }

    fn page(&self) -> usize {
        self.view_height.max(1)
    }

    fn max_offset(&self) -> usize {
        self.filtered.len().saturating_sub(self.page())
    }

    fn max_hscroll(&self) -> usize {
        self.max_width.saturating_sub(self.view_width.max(1))
    }

    fn clamp(&mut self) {
        self.offset = self.offset.min(self.max_offset());
        self.hscroll = self.hscroll.min(self.max_hscroll());
    }

    fn scroll_up(&mut self, n: usize) {
        self.offset = self.offset.saturating_sub(n);
    }

    fn scroll_down(&mut self, n: usize) {
        self.offset = self.offset.saturating_add(n);
        self.clamp();
    }

    fn on_key(&mut self, key: KeyEvent) {
        if key.modifiers.contains(KeyModifiers::CONTROL) && key.code == KeyCode::Char('c') {
            self.quit = true;
            return;
        }
        match key.code {
            KeyCode::Char('q') | KeyCode::Esc => self.quit = true,
            KeyCode::Up | KeyCode::Char('k') => self.scroll_up(1),
            KeyCode::Down | KeyCode::Char('j') => self.scroll_down(1),
            KeyCode::PageUp | KeyCode::Char('b') => self.scroll_up(self.page()),
            KeyCode::PageDown | KeyCode::Char(' ') => self.scroll_down(self.page()),
            KeyCode::Home | KeyCode::Char('g') => self.offset = 0,
            KeyCode::End | KeyCode::Char('G') => self.offset = self.max_offset(),
            KeyCode::Left | KeyCode::Char('h') => {
                self.hscroll = self.hscroll.saturating_sub(HSCROLL_STEP);
            }
            KeyCode::Right => {
                self.hscroll = self.hscroll.saturating_add(HSCROLL_STEP);
                self.clamp();
            }
            KeyCode::Char('l') | KeyCode::Tab => self.set_min_level(self.min_level.next()),
            _ => {}
        }
    }

    fn render(&mut self, frame: &mut Frame) {
        let [log_area, status_area] =
            Layout::vertical([Constraint::Min(0), Constraint::Length(1)]).areas(frame.area());

        // The terminal may have been resized, so update the view size and clamp.
        self.view_height = log_area.height as usize;
        self.view_width = log_area.width as usize;
        self.clamp();

        let total = self.filtered.len();
        let end = (self.offset + self.view_height).min(total);

        if total == 0 {
            let msg = if self.lines.is_empty() {
                format!("{} is empty", self.name)
            } else {
                format!("No lines at level {} or above", self.min_level.label())
            };
            frame.render_widget(
                Paragraph::new(msg)
                    .alignment(Alignment::Center)
                    .style(Style::new().add_modifier(Modifier::DIM)),
                log_area,
            );
        } else {
            // Build only the visible rows, so large files stay fast.
            let rows: Vec<Line> = self.filtered[self.offset..end]
                .iter()
                .map(|&i| {
                    let l = &self.lines[i];
                    Line::styled(l.text.as_str(), l.level.style())
                })
                .collect();
            let x = self.hscroll.min(u16::MAX as usize) as u16;
            frame.render_widget(Paragraph::new(rows).scroll((0, x)), log_area);
        }

        // The status line is ASCII-only, so it renders on any terminal or locale over SSH.
        let position = if total == 0 {
            "no matches".to_string()
        } else {
            format!("rows {}-{}", self.offset + 1, end)
        };
        let col = if self.hscroll > 0 {
            format!(" | col +{}", self.hscroll)
        } else {
            String::new()
        };
        let status = format!(
            " {} | level >= {} | {} of {} lines match | {}{} | l: level  arrows/PgUp/PgDn/Home/End: scroll  q: quit",
            self.name,
            self.min_level.label(),
            total,
            self.lines.len(),
            position,
            col,
        );
        frame.render_widget(
            Paragraph::new(status).style(Style::new().add_modifier(Modifier::REVERSED)),
            status_area,
        );
    }
}

fn run(terminal: &mut DefaultTerminal, app: &mut App) -> io::Result<()> {
    while !app.quit {
        terminal.draw(|frame| app.render(frame))?;
        match event::read()? {
            // Ignore key releases (reported on some platforms). Resize and other
            // events just trigger a redraw.
            Event::Key(key) if key.kind != KeyEventKind::Release => app.on_key(key),
            _ => {}
        }
    }
    Ok(())
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().collect();
    if args.len() != 2 {
        eprintln!("usage: logview <logfile>");
        return ExitCode::from(2);
    }
    let path = Path::new(&args[1]);

    // Check everything that can fail before switching the terminal into raw mode,
    // so errors print normally.
    let mut app = match App::load(path) {
        Ok(app) => app,
        Err(e) => {
            eprintln!("logview: cannot read {}: {e}", path.display());
            return ExitCode::FAILURE;
        }
    };
    if !io::stdout().is_terminal() {
        eprintln!("logview: stdout is not a terminal");
        return ExitCode::FAILURE;
    }

    // try_init also installs a panic hook that restores the terminal.
    let result = ratatui::try_init().and_then(|mut terminal| run(&mut terminal, &mut app));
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

After `cargo build`, run it as `target/debug/logview app.log`.

**Keys:**
- **Scrolling:** ↑/↓ scroll one line, PgUp/PgDn scroll one screen, and Home/End jump to the start and end. The keys j/k, Space/b and g/G do the same.
- **Long lines:** ←/→ scroll sideways, 8 columns at a time. Long lines are cut off at the edge, not wrapped.
- **Filter:** `l` (or Tab) cycles the minimum level DEBUG → INFO → WARN → ERROR. The view stays at the same place in the file when you change it.
- **Quit:** `q`, Esc or Ctrl-C.

**What makes it hold up over SSH:**
- **Terminal always restored:** this happens on normal exit, on errors and on panics. A missing file or bad arguments give a plain error message before the terminal changes mode.
- **Safe to display:** color codes in the log are removed, tabs become spaces, and other control characters show as `�`. A log line can't change your terminal's state. Invalid UTF-8 is shown with `�` instead of stopping the program.
- **Resizing:** the view redraws and stays within bounds when the window changes size.
- **Large files:** only the visible rows are drawn, so big files scroll smoothly. The whole file is still loaded into memory.
- **Plain status line:** it uses only ASCII characters, so it displays correctly whatever the server's locale is.
- **No mouse capture:** you can still select and copy text in your terminal.

**Level detection:**
- The level is read from the second word (after the timestamp), or from the first word if there's no timestamp.
- Case doesn't matter, and forms like `[WARN]` and `WARNING` also count.
- A line with no level, such as a stack-trace line, takes the level of the line before it. It stays with its entry when you filter.

The file is read once at startup, so restart the viewer to see new lines.
