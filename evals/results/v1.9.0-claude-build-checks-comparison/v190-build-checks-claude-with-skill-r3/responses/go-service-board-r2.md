I've built the project below: `svcdash`, a two-pane services dashboard on Bubble Tea v2 and Lip Gloss v2. I couldn't compile or run anything here because I had no shell, so `go build` and `go test` haven't been run yet. I checked every API call against the skill's Go v2 reference, but please run `go mod tidy && go build && go test ./...` before you share it.

**Layout.** It switches automatically based on terminal width.

```
80×24 and wider (72 cols or more): list and details side by side
 Services 3/8  services.json              5 up  2 degraded  1 down

 api-gateway             up       │  billing-worker
 auth-service            up       │
 billing-worker          degraded │  Status       degraded
 search-indexer          up       │  Region       eu-west-1
 notifications           down     │  Latency      870 ms
 …                                │  Version      3.2.7
                                  │  Last deploy  2026-11-25 22:15 UTC
                                  │               2d ago
 ↑/↓ move  r reload  q quit

60 columns (40–71): one pane; Enter opens the details, Esc goes back
 Services 3/8                      5 up  2 degraded  1 down

 billing-worker                                  degraded
 ↑/↓ move  enter details  r reload  q quit
```

- **Very small terminals:** below 40×10 it shows `terminal too small: need 40x10, have W x H`, and `q` and Ctrl+C still work.
- **What gets dropped first:** the file name in the header goes first, then the per-status counts. Footer hints are dropped from the end, but `q quit` always stays.
- **Status display:** each status is shown as a word and a color (green `up`, yellow `degraded`, red `down`), so it still reads correctly in monochrome or with `NO_COLOR`.
- **Selection:** the selected row uses reverse video.
- **Borders:** there are no boxes. One faint `│` separates the two panes.

**What makes it solid:**
- **Bad input fails clearly at startup.** It gives a clear message with the line and column of a JSON error, and exits with code 1 for file errors and 2 for usage errors.
- **Odd entries still show up.** An unknown status shows as `unknown`, and missing fields show as `n/a`.
- **Untrusted text is cleaned.** Control characters and escape sequences in names are stripped, so a bad `services.json` can't take over the terminal.
- **`r` reloads the file without freezing the UI.** The selection stays on the same service, chosen by name. If the reload fails, the old data stays on screen, marked `! stale`, with the error in the footer.
- **Pipes and scripts get plain text.** `--plain`, or output that isn't a terminal (`svcdash services.json | grep down`), prints `Field: value` lines instead of starting the dashboard.
- **The terminal is always restored.** Bubble Tea handles cleanup on quit, Ctrl+C, errors and crashes. Ctrl+Z suspends, and the file is reloaded when you come back.

**Two notes:**
- **`go.mod` lists only the two Charm modules.** `go mod tidy` adds `github.com/charmbracelet/x/ansi` (used for width-aware truncation; it's already a Lip Gloss dependency) and the indirect requirements, and writes `go.sum`.
- **The "2d ago" age only updates when the screen redraws.** It isn't on a timer, which is fine at day-level precision.

File: go.mod
```go
module svcdash

go 1.26

require (
	charm.land/bubbletea/v2 v2.1.0
	charm.land/lipgloss/v2 v2.1.1
)
```

File: main.go
```go
// Command svcdash is a terminal dashboard for the services listed in a JSON file.
package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"time"

	tea "charm.land/bubbletea/v2"
)

var version = "dev"

const usageText = `usage: svcdash [--plain] [--ascii] <services.json>

Shows the services in services.json: a list on the left, details of the
selected service on the right. When stdout is not a terminal, or with
--plain, it prints the services as plain "Field: value" lines instead.

Keys:
  up/down, k/j     move the selection
  pgup/pgdown      move a page
  home/end, g/G    first / last service
  enter, right     open details (narrow terminals)
  esc, left        back / dismiss an error
  r                reload the file
  q, ctrl+c        quit
  ctrl+z           suspend (the file is reloaded on resume)

Environment:
  NO_COLOR=1       disable color
  SVCDASH_PLAIN=1  same as --plain
  SVCDASH_ASCII=1  same as --ascii (no Unicode symbols)

Flags:
`

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

func run(args []string, stdout, stderr io.Writer) int {
	fs := flag.NewFlagSet("svcdash", flag.ContinueOnError)
	fs.SetOutput(stderr)
	plain := fs.Bool("plain", false, "print services as plain text instead of starting the dashboard")
	ascii := fs.Bool("ascii", false, "use ASCII symbols only")
	showVersion := fs.Bool("version", false, "print the version and exit")
	fs.Usage = func() {
		fmt.Fprint(fs.Output(), usageText)
		fs.PrintDefaults()
	}

	// Allow flags before or after the file argument.
	var positional []string
	for {
		if err := fs.Parse(args); err != nil {
			if errors.Is(err, flag.ErrHelp) {
				return 0
			}
			return 2
		}
		args = fs.Args()
		if len(args) == 0 {
			break
		}
		positional = append(positional, args[0])
		args = args[1:]
	}

	if *showVersion {
		fmt.Fprintln(stdout, "svcdash", version)
		return 0
	}
	if len(positional) != 1 {
		fmt.Fprintln(stderr, "svcdash: expected exactly one argument, the path to services.json")
		fmt.Fprintln(stderr, "usage: svcdash [--plain] [--ascii] <services.json>   (svcdash --help for more)")
		return 2
	}
	path := positional[0]

	services, err := loadServices(path)
	if err != nil {
		fmt.Fprintf(stderr, "svcdash: %v\n", err)
		return 1
	}

	if *plain || os.Getenv("SVCDASH_PLAIN") != "" || !isTerminal(os.Stdout) {
		if err := writePlain(stdout, services); err != nil {
			fmt.Fprintf(stderr, "svcdash: writing output: %v\n", err)
			return 1
		}
		return 0
	}

	g := unicodeGlyphs
	if *ascii || os.Getenv("SVCDASH_ASCII") != "" {
		g = asciiGlyphs
	}

	// Program.Run restores the terminal on normal exit, errors, and panics,
	// and turns SIGINT/SIGTERM into a clean shutdown.
	p := tea.NewProgram(newModel(path, services, time.Now, g))
	if _, err := p.Run(); err != nil {
		fmt.Fprintf(stderr, "svcdash: %v\n", err)
		return 1
	}
	return 0
}

func isTerminal(f *os.File) bool {
	fi, err := f.Stat()
	return err == nil && fi.Mode()&os.ModeCharDevice != 0
}
```

File: services.go
```go
package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"time"
	"unicode"
)

// maxFileSize guards against accidentally pointing the tool at a huge file.
const maxFileSize = 32 << 20

type Status int

const (
	StatusUnknown Status = iota
	StatusUp
	StatusDegraded
	StatusDown
	statusCount
)

func parseStatus(s string) Status {
	switch strings.ToLower(strings.TrimSpace(s)) {
	case "up":
		return StatusUp
	case "degraded":
		return StatusDegraded
	case "down":
		return StatusDown
	default:
		return StatusUnknown
	}
}

func (s Status) String() string {
	switch s {
	case StatusUp:
		return "up"
	case StatusDegraded:
		return "degraded"
	case StatusDown:
		return "down"
	default:
		return "unknown"
	}
}

// Service is a validated, display-safe service entry.
type Service struct {
	Name          string
	Status        Status
	RawStatus     string
	Region        string
	Version       string
	Latency       float64
	HasLatency    bool
	LastDeploy    time.Time // zero when missing or unparseable
	LastDeployRaw string
}

type rawService struct {
	Name       string   `json:"name"`
	Status     string   `json:"status"`
	Region     string   `json:"region"`
	LatencyMS  *float64 `json:"latency_ms"`
	Version    string   `json:"version"`
	LastDeploy string   `json:"last_deploy"`
}

func loadServices(path string) ([]Service, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()

	data, err := io.ReadAll(io.LimitReader(f, maxFileSize+1))
	if err != nil {
		return nil, fmt.Errorf("reading %s: %w", path, err)
	}
	if len(data) > maxFileSize {
		return nil, fmt.Errorf("%s: file is larger than %d MiB", path, maxFileSize>>20)
	}
	services, err := parseServices(data)
	if err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	return services, nil
}

func parseServices(data []byte) ([]Service, error) {
	var raw []rawService
	if err := json.Unmarshal(data, &raw); err != nil {
		var syn *json.SyntaxError
		if errors.As(err, &syn) {
			line, col := lineCol(data, syn.Offset)
			return nil, fmt.Errorf("invalid JSON at line %d, column %d: %v", line, col, syn)
		}
		var ute *json.UnmarshalTypeError
		if errors.As(err, &ute) {
			if ute.Field == "" {
				return nil, fmt.Errorf("expected a JSON array of services, got %s", ute.Value)
			}
			line, _ := lineCol(data, ute.Offset)
			return nil, fmt.Errorf("line %d: field %q should be %s, got %s", line, ute.Field, ute.Type, ute.Value)
		}
		return nil, fmt.Errorf("invalid services file: %w", err)
	}
	if raw == nil {
		return nil, errors.New("expected a JSON array of services, got null")
	}

	services := make([]Service, 0, len(raw))
	for _, r := range raw {
		s := Service{
			Name:          sanitize(r.Name),
			RawStatus:     sanitize(r.Status),
			Status:        parseStatus(r.Status),
			Region:        sanitize(r.Region),
			Version:       sanitize(r.Version),
			LastDeployRaw: sanitize(r.LastDeploy),
		}
		if s.Name == "" {
			s.Name = "(unnamed)"
		}
		if r.LatencyMS != nil && *r.LatencyMS >= 0 {
			s.Latency, s.HasLatency = *r.LatencyMS, true
		}
		if t, err := time.Parse(time.RFC3339, strings.TrimSpace(r.LastDeploy)); err == nil {
			s.LastDeploy = t
		}
		services = append(services, s)
	}
	return services, nil
}

// sanitize removes characters that could corrupt the terminal: control
// characters (including ESC) and bidi overrides. Tabs and newlines become spaces.
func sanitize(s string) string {
	s = strings.Map(func(r rune) rune {
		switch {
		case r == '\t' || r == '\n' || r == '\r':
			return ' '
		case unicode.IsControl(r):
			return -1
		case r >= 0x202A && r <= 0x202E, r >= 0x2066 && r <= 0x2069:
			return -1
		}
		return r
	}, s)
	return strings.TrimSpace(s)
}

func lineCol(data []byte, off int64) (int, int) {
	if off < 0 {
		off = 0
	}
	if off > int64(len(data)) {
		off = int64(len(data))
	}
	before := data[:off]
	line := bytes.Count(before, []byte("\n")) + 1
	col := len(before) - (bytes.LastIndexByte(before, '\n') + 1) + 1
	return line, col
}

func (s Service) StatusText() string {
	if s.Status != StatusUnknown {
		return s.Status.String()
	}
	if s.RawStatus == "" {
		return "unknown (missing)"
	}
	return fmt.Sprintf("unknown (%q)", s.RawStatus)
}

func (s Service) LatencyText() string {
	if !s.HasLatency {
		return "n/a"
	}
	if s.Status == StatusDown && s.Latency == 0 {
		return "n/a (no response)"
	}
	return strconv.FormatFloat(s.Latency, 'f', -1, 64) + " ms"
}

func (s Service) DeployText() string {
	switch {
	case !s.LastDeploy.IsZero():
		return s.LastDeploy.UTC().Format("2006-01-02 15:04") + " UTC"
	case s.LastDeployRaw != "":
		return s.LastDeployRaw + " (unparsed)"
	default:
		return "n/a"
	}
}

func (s Service) DeployAge(now time.Time) string {
	if s.LastDeploy.IsZero() {
		return ""
	}
	return humanAge(now.Sub(s.LastDeploy))
}

func humanAge(d time.Duration) string {
	switch {
	case d < 0:
		return "in the future (check clocks)"
	case d < time.Minute:
		return "just now"
	case d < time.Hour:
		return fmt.Sprintf("%dm ago", int(d.Minutes()))
	case d < 48*time.Hour:
		return fmt.Sprintf("%dh ago", int(d.Hours()))
	default:
		return fmt.Sprintf("%dd ago", int(d.Hours()/24))
	}
}

func countStatuses(services []Service) [statusCount]int {
	var c [statusCount]int
	for _, s := range services {
		c[s.Status]++
	}
	return c
}

func orNA(s string) string {
	if s == "" {
		return "n/a"
	}
	return s
}

func plural(n int, word string) string {
	if n == 1 {
		return fmt.Sprintf("%d %s", n, word)
	}
	return fmt.Sprintf("%d %ss", n, word)
}
```

File: plain.go
```go
package main

import (
	"bufio"
	"fmt"
	"io"
	"strings"
	"time"
)

// writePlain prints a linear, color-free listing for pipes, scripts, and
// screen readers.
func writePlain(w io.Writer, services []Service) error {
	bw := bufio.NewWriter(w)
	if len(services) == 0 {
		fmt.Fprintln(bw, "No services.")
		return bw.Flush()
	}
	for i, s := range services {
		if i > 0 {
			fmt.Fprintln(bw)
		}
		deploy := "n/a"
		if !s.LastDeploy.IsZero() {
			deploy = s.LastDeploy.UTC().Format(time.RFC3339)
		} else if s.LastDeployRaw != "" {
			deploy = s.LastDeployRaw + " (unparsed)"
		}
		fmt.Fprintf(bw, "Name: %s\n", s.Name)
		fmt.Fprintf(bw, "Status: %s\n", s.StatusText())
		fmt.Fprintf(bw, "Region: %s\n", orNA(s.Region))
		fmt.Fprintf(bw, "Latency: %s\n", s.LatencyText())
		fmt.Fprintf(bw, "Version: %s\n", orNA(s.Version))
		fmt.Fprintf(bw, "Last deploy: %s\n", deploy)
	}
	fmt.Fprintf(bw, "\nSummary: %s\n", summary(services))
	return bw.Flush()
}

func summary(services []Service) string {
	c := countStatuses(services)
	var parts []string
	for _, st := range []Status{StatusUp, StatusDegraded, StatusDown, StatusUnknown} {
		if c[st] > 0 {
			parts = append(parts, fmt.Sprintf("%d %s", c[st], st))
		}
	}
	return plural(len(services), "service") + ": " + strings.Join(parts, ", ")
}
```

File: styles.go
```go
package main

import "charm.land/lipgloss/v2"

// styles are semantic tokens. They use the 16 ANSI colors so the user's
// terminal theme (light, dark, high-contrast) decides the actual shades.
type styles struct {
	title    lipgloss.Style
	muted    lipgloss.Style
	label    lipgloss.Style
	value    lipgloss.Style
	key      lipgloss.Style
	selected lipgloss.Style

	up       lipgloss.Style
	degraded lipgloss.Style
	down     lipgloss.Style
	unknown  lipgloss.Style
}

func newStyles() styles {
	return styles{
		title:    lipgloss.NewStyle().Bold(true),
		muted:    lipgloss.NewStyle().Faint(true),
		label:    lipgloss.NewStyle().Faint(true),
		value:    lipgloss.NewStyle(),
		key:      lipgloss.NewStyle().Bold(true),
		selected: lipgloss.NewStyle().Reverse(true).Bold(true),

		up:       lipgloss.NewStyle().Foreground(lipgloss.Color("2")),
		degraded: lipgloss.NewStyle().Foreground(lipgloss.Color("3")),
		down:     lipgloss.NewStyle().Foreground(lipgloss.Color("1")),
		unknown:  lipgloss.NewStyle().Faint(true),
	}
}

func (st styles) status(s Status) lipgloss.Style {
	switch s {
	case StatusUp:
		return st.up
	case StatusDegraded:
		return st.degraded
	case StatusDown:
		return st.down
	default:
		return st.unknown
	}
}

// glyphs keeps every non-ASCII symbol in one place so --ascii can swap them.
type glyphs struct {
	vbar     string
	ellipsis string
	ok       string
	fail     string
	warn     string
	upDown   string
}

var unicodeGlyphs = glyphs{vbar: "│", ellipsis: "…", ok: "✓", fail: "✗", warn: "!", upDown: "↑/↓"}

var asciiGlyphs = glyphs{vbar: "|", ellipsis: "...", ok: "ok:", fail: "error:", warn: "!", upDown: "up/down"}
```

File: model.go
```go
package main

import (
	"fmt"
	"time"

	tea "charm.land/bubbletea/v2"
)

const (
	minWidth   = 40 // single-pane floor
	minHeight  = 10 // header + spacer + 7 detail rows + footer
	splitWidth = 72 // list and detail side by side from here up
	listMinW   = 24
	listMaxW   = 36
	chromeRows = 3 // header, spacer, footer

	statusMessageTTL = 4 * time.Second
)

type layout int

const (
	layoutTooSmall layout = iota
	layoutSingle
	layoutSplit
)

type msgKind int

const (
	msgNone msgKind = iota
	msgSuccess
	msgError
)

type servicesLoadedMsg struct {
	services []Service
	err      error
}

type clearStatusMsg struct{ id int }

type model struct {
	path        string
	displayPath string
	services    []Service

	selected int
	offset   int

	width, height int
	detailOpen    bool // single-pane drill-down

	loading bool
	stale   bool // last reload failed; showing last good data

	msgText string
	msgKind msgKind
	msgID   int

	now func() time.Time
	st  styles
	g   glyphs
}

func newModel(path string, services []Service, now func() time.Time, g glyphs) model {
	return model{
		path:        path,
		displayPath: sanitize(path),
		services:    services,
		now:         now,
		st:          newStyles(),
		g:           g,
	}
}

func (m model) Init() tea.Cmd { return nil }

func (m model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = msg.Width, msg.Height
		m.ensureVisible()
		return m, nil

	case tea.KeyPressMsg:
		return m.handleKey(msg)

	case servicesLoadedMsg:
		return m.applyLoad(msg)

	case clearStatusMsg:
		if msg.id == m.msgID {
			m.clearStatus()
		}
		return m, nil

	case tea.ResumeMsg:
		// The file may have changed while we were suspended.
		cmd := m.startReload()
		return m, cmd
	}
	return m, nil
}

func (m model) handleKey(msg tea.KeyPressMsg) (tea.Model, tea.Cmd) {
	k := msg.String()
	switch k {
	case "ctrl+c":
		return m, tea.Quit
	case "ctrl+z":
		return m, tea.Suspend
	}

	if m.layout() == layoutTooSmall {
		if k == "q" {
			return m, tea.Quit
		}
		return m, nil
	}

	inDetail := m.inDetail()
	switch k {
	case "q":
		if inDetail {
			m.detailOpen = false
			return m, nil
		}
		return m, tea.Quit
	case "esc":
		// Innermost step first; Esc never quits.
		switch {
		case m.msgKind == msgError:
			m.clearStatus()
		case inDetail:
			m.detailOpen = false
		}
	case "up", "k":
		m.moveBy(-1)
	case "down", "j":
		m.moveBy(1)
	case "pgup":
		m.moveBy(-m.pageSize())
	case "pgdown":
		m.moveBy(m.pageSize())
	case "home", "g":
		m.moveTo(0)
	case "end", "G":
		m.moveTo(len(m.services) - 1)
	case "enter", "right", "l":
		if m.layout() == layoutSingle && len(m.services) > 0 {
			m.detailOpen = true
		}
	case "left", "h", "backspace":
		if inDetail {
			m.detailOpen = false
		}
	case "r":
		cmd := m.startReload()
		return m, cmd
	}
	return m, nil
}

func (m *model) startReload() tea.Cmd {
	if m.loading {
		return nil
	}
	m.loading = true
	path := m.path
	return func() tea.Msg {
		s, err := loadServices(path)
		return servicesLoadedMsg{services: s, err: err}
	}
}

func (m model) applyLoad(msg servicesLoadedMsg) (tea.Model, tea.Cmd) {
	m.loading = false
	if msg.err != nil {
		m.stale = true
		cmd := m.setStatus(msgError, "reload failed: "+msg.err.Error())
		return m, cmd
	}

	// Keep the selection on the same service (by name) and at the same
	// screen row; if it vanished, the clamped old index is its neighbor.
	screenRow := m.selected - m.offset
	idx := m.selected
	if cur, ok := m.current(); ok {
		for i, s := range msg.services {
			if s.Name == cur.Name {
				idx = i
				break
			}
		}
	}
	m.services = msg.services
	m.stale = false
	if len(m.services) == 0 {
		m.selected, m.offset, m.detailOpen = 0, 0, false
	} else {
		m.selected = clamp(idx, 0, len(m.services)-1)
		m.offset = m.selected - screenRow
		m.ensureVisible()
	}
	cmd := m.setStatus(msgSuccess, "reloaded "+plural(len(m.services), "service"))
	return m, cmd
}

func (m *model) setStatus(kind msgKind, text string) tea.Cmd {
	m.msgID++
	m.msgKind, m.msgText = kind, text
	if kind == msgError {
		return nil // errors stay until dismissed
	}
	id := m.msgID
	return tea.Tick(statusMessageTTL, func(time.Time) tea.Msg { return clearStatusMsg{id: id} })
}

func (m *model) clearStatus() {
	m.msgKind, m.msgText = msgNone, ""
}

func (m *model) moveTo(i int) {
	n := len(m.services)
	if n == 0 {
		m.selected, m.offset = 0, 0
		return
	}
	m.selected = clamp(i, 0, n-1)
	m.ensureVisible()
}

func (m *model) moveBy(d int) { m.moveTo(m.selected + d) }

func (m *model) ensureVisible() {
	rows := m.listRows()
	if m.selected < m.offset {
		m.offset = m.selected
	}
	if m.selected >= m.offset+rows {
		m.offset = m.selected - rows + 1
	}
	m.offset = clamp(m.offset, 0, max(0, len(m.services)-rows))
}

func (m model) layout() layout {
	switch {
	case m.width < minWidth || m.height < minHeight:
		return layoutTooSmall
	case m.width >= splitWidth:
		return layoutSplit
	default:
		return layoutSingle
	}
}

func (m model) inDetail() bool {
	return m.layout() == layoutSingle && m.detailOpen && len(m.services) > 0
}

func (m model) listRows() int  { return max(1, m.height-chromeRows) }
func (m model) pageSize() int  { return max(1, m.listRows()-1) }
func (m model) listWidth() int { return clamp(m.width*35/100, listMinW, listMaxW) }

func (m model) current() (Service, bool) {
	if m.selected < 0 || m.selected >= len(m.services) {
		return Service{}, false
	}
	return m.services[m.selected], true
}

func clamp(v, lo, hi int) int {
	if hi < lo {
		return lo
	}
	return min(max(v, lo), hi)
}

// String helps when debugging the model in tests.
func (m model) String() string {
	return fmt.Sprintf("model{selected:%d offset:%d size:%dx%d detail:%v}", m.selected, m.offset, m.width, m.height, m.detailOpen)
}
```

File: view.go
```go
package main

import (
	"fmt"
	"strings"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
	"github.com/charmbracelet/x/ansi"
)

const (
	statusColW   = 8 // len("degraded")
	detailLabelW = 13
)

type hint struct{ key, desc string }

func (m model) View() tea.View {
	v := tea.NewView(m.render())
	v.AltScreen = true
	return v
}

func (m model) render() string {
	if m.width == 0 || m.height == 0 {
		return "" // no WindowSizeMsg yet
	}
	if m.layout() == layoutTooSmall {
		return m.renderTooSmall()
	}

	rows := m.listRows()
	var body []string
	switch {
	case m.layout() == layoutSplit:
		lw := m.listWidth()
		dw := m.width - lw - 3
		left := m.renderList(lw, rows)
		right := m.renderDetail(dw, rows)
		sep := " " + m.st.muted.Render(m.g.vbar) + " "
		body = make([]string, rows)
		for i := range rows {
			body[i] = left[i] + sep + right[i]
		}
	case m.inDetail():
		body = m.renderDetail(m.width, rows)
	default:
		body = m.renderList(m.width, rows)
	}

	lines := make([]string, 0, m.height)
	lines = append(lines, m.renderHeader(), strings.Repeat(" ", m.width))
	lines = append(lines, body...)
	lines = append(lines, m.renderFooter())
	return strings.Join(lines, "\n")
}

func (m model) renderHeader() string {
	w := m.width - 2
	title := m.st.title.Render("Services")
	if n := len(m.services); n > 0 {
		title += m.st.muted.Render(fmt.Sprintf(" %d/%d", m.selected+1, n))
	}
	withFile := title + m.st.muted.Render("  "+m.displayPath)
	counts := m.renderCounts()

	// Drop the file name first, then the counts.
	for _, c := range [][2]string{{withFile, counts}, {title, counts}, {title, ""}} {
		lw, rw := lipgloss.Width(c[0]), lipgloss.Width(c[1])
		gap := 0
		if c[1] != "" {
			gap = 2
		}
		if lw+gap+rw <= w {
			return " " + c[0] + strings.Repeat(" ", w-lw-rw) + c[1] + " "
		}
	}
	return " " + m.fit(title, w) + " "
}

func (m model) renderCounts() string {
	c := countStatuses(m.services)
	var parts []string
	if m.stale {
		parts = append(parts, m.st.degraded.Render(m.g.warn+" stale"))
	}
	for _, s := range []Status{StatusUp, StatusDegraded, StatusDown, StatusUnknown} {
		if c[s] > 0 {
			parts = append(parts, m.st.status(s).Render(fmt.Sprintf("%d %s", c[s], s)))
		}
	}
	return strings.Join(parts, "  ")
}

func (m model) renderList(w, rows int) []string {
	lines := make([]string, 0, rows)
	if len(m.services) == 0 {
		lines = append(lines,
			" "+m.fit("No services in "+m.displayPath+".", w-1),
			" "+m.st.muted.Render(m.fit("Add entries, then press r to reload.", w-1)),
		)
		return padLines(lines, w, rows)
	}

	nameW := max(1, w-2-statusColW-1) // 1-cell pads on both sides + gap
	for i := range rows {
		idx := m.offset + i
		if idx >= len(m.services) {
			break
		}
		s := m.services[idx]
		name := m.fit(s.Name, nameW)
		status := m.fit(s.Status.String(), statusColW)
		ss := m.st.status(s.Status)
		if idx == m.selected {
			sel := m.st.selected
			lines = append(lines, sel.Render(" "+name+" ")+ss.Reverse(true).Bold(true).Render(status)+sel.Render(" "))
		} else {
			lines = append(lines, " "+name+" "+ss.Render(status)+" ")
		}
	}
	return padLines(lines, w, rows)
}

func (m model) renderDetail(w, rows int) []string {
	lines := make([]string, 0, rows)
	s, ok := m.current()
	if !ok {
		return padLines(lines, w, rows)
	}

	cw := w - 1
	valW := max(0, cw-detailLabelW)
	row := func(label, value string, vs lipgloss.Style) string {
		return " " + m.st.label.Render(m.fit(label, detailLabelW)) + vs.Render(m.fit(value, valW))
	}

	fields := []string{
		row("Status", s.StatusText(), m.st.status(s.Status).Bold(true)),
		row("Region", orNA(s.Region), m.st.value),
		row("Latency", s.LatencyText(), m.st.value),
		row("Version", orNA(s.Version), m.st.value),
		row("Last deploy", s.DeployText(), m.st.value),
	}
	if age := s.DeployAge(m.now()); age != "" {
		fields = append(fields, row("", age, m.st.muted))
	}

	lines = append(lines, " "+m.st.title.Render(m.fit(s.Name, cw)))
	if rows > len(fields)+1 {
		lines = append(lines, strings.Repeat(" ", w))
	}
	lines = append(lines, fields...)
	return padLines(lines, w, rows)
}

func (m model) renderFooter() string {
	w := m.width - 2
	var msg string
	switch {
	case m.loading:
		msg = m.st.muted.Render("reloading" + m.g.ellipsis)
	case m.msgKind == msgSuccess:
		msg = m.st.up.Render(m.g.ok + " " + m.msgText)
	case m.msgKind == msgError:
		msg = m.st.down.Render(m.g.fail + " " + m.msgText)
	}

	hints := m.hints()
	for {
		line := m.renderHints(hints)
		if msg != "" {
			if line != "" {
				line = msg + "   " + line
			} else {
				line = msg
			}
		}
		if lipgloss.Width(line) <= w || len(hints) == 0 {
			return " " + m.fit(line, w) + " "
		}
		// Drop the second-to-last hint so "q quit" always survives.
		if len(hints) >= 2 {
			hints = append(append([]hint{}, hints[:len(hints)-2]...), hints[len(hints)-1])
		} else {
			hints = nil
		}
	}
}

func (m model) hints() []hint {
	var hs []hint
	if m.msgKind == msgError {
		hs = append(hs, hint{"esc", "dismiss"})
	}
	n := len(m.services)
	switch {
	case m.inDetail():
		hs = append(hs, hint{m.g.upDown, "prev/next"})
		if m.msgKind != msgError {
			hs = append(hs, hint{"esc", "back"})
		}
	case m.layout() == layoutSingle && n > 0:
		hs = append(hs, hint{m.g.upDown, "move"}, hint{"enter", "details"})
	case n > 0:
		hs = append(hs, hint{m.g.upDown, "move"})
	}
	return append(hs, hint{"r", "reload"}, hint{"q", "quit"})
}

func (m model) renderHints(hs []hint) string {
	parts := make([]string, len(hs))
	for i, h := range hs {
		parts[i] = m.st.key.Render(h.key) + " " + m.st.muted.Render(h.desc)
	}
	return strings.Join(parts, "  ")
}

func (m model) renderTooSmall() string {
	lines := []string{
		fmt.Sprintf("terminal too small: need %dx%d, have %dx%d", minWidth, minHeight, m.width, m.height),
		"resize the window, or press q to quit",
	}
	if len(lines) > m.height {
		lines = lines[:m.height]
	}
	for i := range lines {
		lines[i] = m.fit(lines[i], m.width)
	}
	return strings.Join(lines, "\n")
}

// fit truncates s (which may contain ANSI) to w cells with an ellipsis and
// pads it to exactly w cells. Widths are terminal cells, not bytes or runes.
func (m model) fit(s string, w int) string {
	if w <= 0 {
		return ""
	}
	if lipgloss.Width(s) > w {
		tail := m.g.ellipsis
		if lipgloss.Width(tail) >= w {
			tail = ""
		}
		s = ansi.Truncate(s, w, tail)
	}
	if pad := w - lipgloss.Width(s); pad > 0 {
		s += strings.Repeat(" ", pad)
	}
	return s
}

func padLines(lines []string, w, rows int) []string {
	if len(lines) > rows {
		lines = lines[:rows]
	}
	for len(lines) < rows {
		lines = append(lines, strings.Repeat(" ", w))
	}
	return lines
}
```

File: model_test.go
```go
package main

import (
	"bytes"
	"strings"
	"testing"
	"time"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
)

const sample = `[
  {"name":"api-gateway","status":"up","region":"us-east-1","latency_ms":42,"version":"2.14.1","last_deploy":"2026-11-20T14:02:00Z"},
  {"name":"billing-worker","status":"degraded","region":"eu-west-1","latency_ms":870,"version":"3.2.7","last_deploy":"2026-11-25T22:15:00Z"},
  {"name":"notifications","status":"down","region":"eu-west-1","latency_ms":0,"version":"5.0.2","last_deploy":"2026-11-26T07:30:00Z"},
  {"name":"日本語-service-with-a-very-long-name","status":"MAINT","version":"1"}
]`

var fixedNow = time.Date(2026, 11, 28, 12, 0, 0, 0, time.UTC)

func testModel(t *testing.T, w, h int) model {
	t.Helper()
	svcs, err := parseServices([]byte(sample))
	if err != nil {
		t.Fatal(err)
	}
	m := newModel("services.json", svcs, func() time.Time { return fixedNow }, unicodeGlyphs)
	return send(m, tea.WindowSizeMsg{Width: w, Height: h})
}

func send(m model, msg tea.Msg) model {
	next, _ := m.Update(msg)
	return next.(model)
}

func key(s string) tea.KeyPressMsg {
	switch s {
	case "up":
		return tea.KeyPressMsg{Code: tea.KeyUp}
	case "down":
		return tea.KeyPressMsg{Code: tea.KeyDown}
	case "enter":
		return tea.KeyPressMsg{Code: tea.KeyEnter}
	case "esc":
		return tea.KeyPressMsg{Code: tea.KeyEscape}
	}
	r := []rune(s)[0]
	return tea.KeyPressMsg{Code: r, Text: s}
}

func TestParseServices(t *testing.T) {
	svcs, err := parseServices([]byte(sample))
	if err != nil {
		t.Fatal(err)
	}
	if len(svcs) != 4 {
		t.Fatalf("got %d services", len(svcs))
	}
	if svcs[1].Status != StatusDegraded || svcs[2].Status != StatusDown {
		t.Errorf("statuses not parsed: %v %v", svcs[1].Status, svcs[2].Status)
	}
	if svcs[3].Status != StatusUnknown || !strings.Contains(svcs[3].StatusText(), "MAINT") {
		t.Errorf("unknown status: %q", svcs[3].StatusText())
	}
	if got := svcs[2].LatencyText(); got != "n/a (no response)" {
		t.Errorf("down latency: %q", got)
	}
	if got := svcs[3].DeployText(); got != "n/a" {
		t.Errorf("missing deploy: %q", got)
	}
}

func TestParseRejectsBadInput(t *testing.T) {
	for _, in := range []string{`{}`, `[`, `null`, `[{"name": 3}]`, `[] trailing`} {
		if _, err := parseServices([]byte(in)); err == nil {
			t.Errorf("%q: expected error", in)
		}
	}
}

func TestSanitizeStripsEscapes(t *testing.T) {
	svcs, err := parseServices([]byte(`[{"name":"evil\u001b[2Jname\nx"}]`))
	if err != nil {
		t.Fatal(err)
	}
	if strings.ContainsRune(svcs[0].Name, 0x1b) || strings.Contains(svcs[0].Name, "\n") {
		t.Errorf("control characters survived: %q", svcs[0].Name)
	}
}

func TestNavigationClamps(t *testing.T) {
	m := testModel(t, 80, 24)
	m = send(m, key("up"))
	if m.selected != 0 {
		t.Fatalf("up at top: %d", m.selected)
	}
	for range 10 {
		m = send(m, key("down"))
	}
	if m.selected != 3 {
		t.Fatalf("down past end: %d", m.selected)
	}
	m = send(m, key("g"))
	if m.selected != 0 {
		t.Fatalf("g: %d", m.selected)
	}
}

func TestQuitKeys(t *testing.T) {
	m := testModel(t, 80, 24)
	for _, k := range []tea.KeyPressMsg{key("q"), {Code: 'c', Mod: tea.ModCtrl}} {
		_, cmd := m.Update(k)
		if cmd == nil {
			t.Fatalf("%v: no cmd", k)
		}
		if _, ok := cmd().(tea.QuitMsg); !ok {
			t.Fatalf("%v: expected QuitMsg", k)
		}
	}
	_, cmd := m.Update(key("esc"))
	if cmd != nil {
		t.Fatal("esc must never quit")
	}
}

func TestSinglePaneDrillDown(t *testing.T) {
	m := testModel(t, 60, 24)
	if m.layout() != layoutSingle {
		t.Fatalf("layout at 60 cols: %v", m.layout())
	}
	m = send(m, key("enter"))
	if !m.inDetail() || !strings.Contains(m.render(), "Last deploy") {
		t.Fatal("enter should open details")
	}
	_, cmd := m.Update(key("q"))
	if cmd != nil {
		t.Fatal("q in details should go back, not quit")
	}
	m = send(m, key("esc"))
	if m.inDetail() {
		t.Fatal("esc should close details")
	}
}

func TestReloadKeepsSelectionByName(t *testing.T) {
	m := testModel(t, 80, 24)
	m = send(m, key("down"))
	m = send(m, key("down")) // notifications
	svcs, _ := parseServices([]byte(sample))
	reordered := []Service{svcs[2], svcs[0], svcs[1]}
	m.loading = true
	m = send(m, servicesLoadedMsg{services: reordered})
	if cur, _ := m.current(); cur.Name != "notifications" {
		t.Fatalf("selection moved to %q", cur.Name)
	}
}

func TestReloadErrorKeepsData(t *testing.T) {
	m := testModel(t, 80, 24)
	m.loading = true
	m = send(m, servicesLoadedMsg{err: errTest("boom")})
	if len(m.services) != 4 || !m.stale || m.msgKind != msgError {
		t.Fatalf("bad error state: %v stale=%v", m, m.stale)
	}
	m = send(m, key("esc"))
	if m.msgKind != msgNone {
		t.Fatal("esc should dismiss the error")
	}
}

type errTest string

func (e errTest) Error() string { return string(e) }

func TestRenderFitsTerminal(t *testing.T) {
	for _, sz := range [][2]int{{160, 40}, {80, 24}, {72, 24}, {60, 24}, {40, 10}, {30, 6}, {10, 1}} {
		w, h := sz[0], sz[1]
		m := testModel(t, w, h)
		for _, detail := range []bool{false, true} {
			m.detailOpen = detail
			lines := strings.Split(m.render(), "\n")
			if m.layout() != layoutTooSmall && len(lines) != h {
				t.Errorf("%dx%d: %d lines, want %d", w, h, len(lines), h)
			}
			if len(lines) > h {
				t.Errorf("%dx%d: %d lines overflow", w, h, len(lines))
			}
			for i, l := range lines {
				if lw := lipgloss.Width(l); lw > w {
					t.Errorf("%dx%d line %d: width %d", w, h, i, lw)
				}
			}
		}
	}
}

func TestEmptyFile(t *testing.T) {
	m := newModel("services.json", []Service{}, func() time.Time { return fixedNow }, asciiGlyphs)
	m = send(m, tea.WindowSizeMsg{Width: 80, Height: 24})
	m = send(m, key("down"))
	m = send(m, key("enter"))
	if !strings.Contains(m.render(), "No services") {
		t.Fatal("empty state missing")
	}
}

func TestPlainOutput(t *testing.T) {
	svcs, _ := parseServices([]byte(sample))
	var buf bytes.Buffer
	if err := writePlain(&buf, svcs); err != nil {
		t.Fatal(err)
	}
	out := buf.String()
	for _, want := range []string{"Name: api-gateway", "Status: degraded", "Summary: 4 services: 1 up, 1 degraded, 1 down, 1 unknown"} {
		if !strings.Contains(out, want) {
			t.Errorf("plain output missing %q", want)
		}
	}
	if strings.ContainsRune(out, 0x1b) {
		t.Error("plain output contains escape sequences")
	}
}
```

File: README.md
````markdown
# svcdash

Terminal dashboard for the services in a JSON file.

```sh
go mod tidy && go build
./svcdash services.json
```

- `↑/↓` (or `k/j`), `pgup/pgdown`, `home/end` (or `g/G`) move the selection
- `r` reloads the file; the selection stays on the same service
- `q` or `Ctrl+C` quits; `Ctrl+Z` suspends
- At 72+ columns the list and details sit side by side. Narrower than that,
  `enter` opens details and `esc` goes back. The minimum is 40x10.

Scripting and accessibility: `svcdash --plain services.json` (or piping the
output anywhere) prints plain `Field: value` lines, plus a summary.
`NO_COLOR=1` disables color; `--ascii` / `SVCDASH_ASCII=1` avoids Unicode symbols.

Exit codes: `0` ok, `1` the file can't be read or parsed, `2` usage error.

Tests: `go test ./...`
````
