I built it as a full-screen dashboard: the list on the left, details on the right, and one thin divider between them. I couldn't compile or run anything here, so none of this has been built or tested yet. The included tests are the first thing to run (see the end).

**Layout at 80 columns and wider** (the selected row is shown in reverse video):
```
 Services  5 up  2 degraded  1 down                         services.json
 api-gateway        up       │ billing-worker
 auth-service       up       │
 billing-worker     degraded │ Status      degraded
 search-indexer     up       │ Region      eu-west-1
 notifications      down     │ Latency     870 ms
 …                           │ Last deploy 2026-11-25 22:15 UTC
                             │             2d 13h ago
 ↑/↓ move  r reload  q quit                                          3/8
```

**Narrow terminals:**
- **Below 65 columns** (for example a 60-column tmux split): one pane at a time. The list fills the screen, Enter opens the details, and Esc or q goes back.
- **Below 32×8:** the screen says "Terminal too small: need 32x8, have W×H", and q and Ctrl+C still work. When height is short, the details pane drops the blank line first, then the "2d ago" line.

**What makes it solid:**
- **Status is never color alone.** Each status shows as a word ("up", "degraded", "down") plus its color, so it still reads under `NO_COLOR` and for colorblind teammates. I used the terminal's standard 16 colors, so it matches each person's theme. Statuses the app doesn't recognize show as the raw word, dimmed.
- **Bad input fails clearly.** File and JSON problems are caught before the screen opens. You get a readable message on stderr, often with a line and column number, and exit code 1. Text from the file is stripped of control characters, so a bad name can't mess up the terminal.
- **Reloading is safe.** `r` reloads the file in the background and keeps the same service selected. If the reload fails, the previous data stays on screen and the error shows in the footer until you press Esc.
- **Long lists and long names work.** The list scrolls to keep the selection visible. Truncation is measured in screen columns, so Chinese/Japanese characters and emoji line up.
- **Plain text mode.** With `--plain`, or when the output is piped, it prints labelled plain text instead of the dashboard. That works for scripts and screen readers.
- **Other details:** Ctrl+Z suspends and the file reloads when you resume, and the "2d ago" ages refresh every 30 seconds. If your locale isn't UTF-8, it uses ASCII symbols (you can force them with `SVCDASH_ASCII=1`).

The layout has no nested boxes, uses two cues per status (the word and its color), and marks only the selected row.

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
// Command svcdash shows a terminal dashboard of the services in a JSON file.
package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"time"

	tea "charm.land/bubbletea/v2"
	"github.com/charmbracelet/colorprofile"
	"golang.org/x/term"
)

const usageText = `Usage: svcdash [--plain] <services.json>

Shows a dashboard of the services listed in a JSON file.

Keys: up/down (or j/k) move, enter opens details on narrow terminals,
esc goes back, r reloads the file, q quits.

Environment:
  NO_COLOR=1       disable color
  SVCDASH_ASCII=1  use ASCII symbols only
  SVCDASH_PLAIN=1  always print plain text instead of the dashboard

Flags:
`

func main() {
	interactive := term.IsTerminal(int(os.Stdout.Fd()))
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr, interactive))
}

// run is main without the process exit, so it can be tested.
// Exit codes: 0 ok, 1 runtime or data error, 2 usage error, 130 interrupted.
func run(args []string, stdout, stderr io.Writer, interactive bool) int {
	fs := flag.NewFlagSet("svcdash", flag.ContinueOnError)
	fs.SetOutput(stderr)
	plain := fs.Bool("plain", false, "print the services as plain text and exit\n(the default when stdout is not a terminal)")
	fs.Usage = func() {
		fmt.Fprint(fs.Output(), usageText)
		fs.PrintDefaults()
	}

	// Accept flags before or after the file argument.
	var positional []string
	for {
		if err := fs.Parse(args); err != nil {
			if errors.Is(err, flag.ErrHelp) {
				return 0
			}
			return 2
		}
		if fs.NArg() == 0 {
			break
		}
		positional = append(positional, fs.Arg(0))
		args = fs.Args()[1:]
	}
	if len(positional) != 1 {
		fmt.Fprintf(stderr, "svcdash: expected one argument, the path to services.json (got %d)\n\n", len(positional))
		fs.Usage()
		return 2
	}
	path := positional[0]

	// Load before taking over the terminal so a bad file gives a clean
	// error on stderr instead of a flash of an empty dashboard.
	services, err := loadServices(path)
	if err != nil {
		fmt.Fprintf(stderr, "svcdash: %v\n", err)
		return 1
	}

	if *plain || os.Getenv("SVCDASH_PLAIN") != "" || !interactive {
		if err := writePlain(stdout, path, services, time.Now()); err != nil {
			fmt.Fprintf(stderr, "svcdash: writing output: %v\n", err)
			return 1
		}
		return 0
	}

	var opts []tea.ProgramOption
	if os.Getenv("NO_COLOR") != "" {
		// Keep bold/reverse (selection stays visible), drop all color.
		opts = append(opts, tea.WithColorProfile(colorprofile.Ascii))
	}

	p := tea.NewProgram(newModel(path, services, detectGlyphs(), time.Now()), opts...)
	if _, err := p.Run(); err != nil {
		if errors.Is(err, tea.ErrInterrupted) {
			return 130
		}
		fmt.Fprintf(stderr, "svcdash: %v\n", err)
		return 1
	}
	return 0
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
	"io/fs"
	"os"
	"reflect"
	"strings"
	"time"
	"unicode"
)

// Status is the normalized health of a service.
type Status int

const (
	StatusUnknown Status = iota
	StatusUp
	StatusDegraded
	StatusDown
)

func parseStatus(s string) Status {
	switch strings.ToLower(strings.TrimSpace(s)) {
	case "up":
		return StatusUp
	case "degraded":
		return StatusDegraded
	case "down":
		return StatusDown
	}
	return StatusUnknown
}

// Service is one entry from services.json, sanitized for display.
type Service struct {
	Name          string
	Status        Status
	StatusText    string // as written in the file (cleaned), used for unknown statuses
	Region        string
	LatencyMS     *float64 // nil when missing
	Version       string
	LastDeploy    time.Time // zero when missing or unparseable
	LastDeployRaw string
}

// DisplayName never returns an empty string.
func (s Service) DisplayName() string {
	if s.Name == "" {
		return "(unnamed)"
	}
	return s.Name
}

// StatusLabel is the word shown next to the color, so meaning survives without color.
func (s Service) StatusLabel() string {
	switch s.Status {
	case StatusUp:
		return "up"
	case StatusDegraded:
		return "degraded"
	case StatusDown:
		return "down"
	}
	if s.StatusText == "" {
		return "unknown"
	}
	return strings.ToLower(s.StatusText)
}

type rawService struct {
	Name       string   `json:"name"`
	Status     string   `json:"status"`
	Region     string   `json:"region"`
	LatencyMS  *float64 `json:"latency_ms"`
	Version    string   `json:"version"`
	LastDeploy string   `json:"last_deploy"`
}

func (r rawService) toService() Service {
	s := Service{
		Name:          clean(r.Name),
		Status:        parseStatus(r.Status),
		StatusText:    clean(r.Status),
		Region:        clean(r.Region),
		LatencyMS:     r.LatencyMS,
		Version:       clean(r.Version),
		LastDeployRaw: clean(r.LastDeploy),
	}
	if s.LastDeployRaw != "" {
		if t, err := time.Parse(time.RFC3339, s.LastDeployRaw); err == nil {
			s.LastDeploy = t
		}
	}
	return s
}

type tally struct{ up, degraded, down, unknown int }

func countStatuses(services []Service) tally {
	var t tally
	for _, s := range services {
		switch s.Status {
		case StatusUp:
			t.up++
		case StatusDegraded:
			t.degraded++
		case StatusDown:
			t.down++
		default:
			t.unknown++
		}
	}
	return t
}

func loadServices(path string) ([]Service, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		var pe *fs.PathError
		if errors.As(err, &pe) {
			err = pe.Err
		}
		return nil, fmt.Errorf("cannot read %s: %w", path, err)
	}
	services, err := parseServices(data)
	if err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	return services, nil
}

func parseServices(data []byte) ([]Service, error) {
	data = bytes.TrimPrefix(data, []byte("\xef\xbb\xbf")) // tolerate a UTF-8 BOM
	trimmed := bytes.TrimSpace(data)
	if len(trimmed) == 0 {
		return nil, errors.New("file is empty; expected a JSON array of services")
	}
	if trimmed[0] != '[' {
		return nil, errors.New("expected a JSON array of services (the file should start with '[')")
	}

	var raw []*rawService
	if err := json.Unmarshal(data, &raw); err != nil {
		return nil, describeJSONError(data, err)
	}
	out := make([]Service, 0, len(raw))
	for i, r := range raw {
		if r == nil {
			return nil, fmt.Errorf("entry %d is null; expected a service object", i+1)
		}
		out = append(out, r.toService())
	}
	return out, nil
}

func describeJSONError(data []byte, err error) error {
	var se *json.SyntaxError
	if errors.As(err, &se) {
		line, col := lineCol(data, se.Offset)
		return fmt.Errorf("invalid JSON at line %d, column %d: %v", line, col, se)
	}
	var te *json.UnmarshalTypeError
	if errors.As(err, &te) {
		line, col := lineCol(data, te.Offset)
		if te.Field == "" {
			return fmt.Errorf("line %d, column %d: expected a service object, got %s", line, col, te.Value)
		}
		return fmt.Errorf("line %d, column %d: %q should be %s, got %s",
			line, col, te.Field, jsonKind(te.Type), te.Value)
	}
	return fmt.Errorf("invalid JSON: %w", err)
}

func jsonKind(t reflect.Type) string {
	if t == nil {
		return "a different type"
	}
	switch t.Kind() {
	case reflect.String:
		return "a string"
	case reflect.Float32, reflect.Float64, reflect.Int, reflect.Int64:
		return "a number"
	case reflect.Struct, reflect.Pointer, reflect.Map:
		return "an object"
	case reflect.Slice, reflect.Array:
		return "an array"
	}
	return t.String()
}

func lineCol(data []byte, off int64) (int, int) {
	off = max(0, min(off, int64(len(data))))
	before := data[:off]
	line := bytes.Count(before, []byte("\n")) + 1
	col := int(off) - (bytes.LastIndexByte(before, '\n') + 1) + 1
	return line, col
}

// clean removes control and bidi-override characters so data from the file
// can't inject escape sequences or reorder text on screen.
func clean(s string) string {
	return strings.TrimSpace(strings.Map(func(r rune) rune {
		switch {
		case r == '\t' || r == '\n' || r == '\r':
			return ' '
		case unicode.IsControl(r), unicode.Is(unicode.Bidi_Control, r):
			return -1
		}
		return r
	}, s))
}
```

File: format.go
```go
package main

import (
	"fmt"
	"math"
	"time"
)

// latencyText formats latency; muted reports values that are not real measurements.
func latencyText(s Service) (text string, muted bool) {
	if s.Status == StatusDown {
		return "n/a (service down)", true
	}
	if s.LatencyMS == nil {
		return "unknown", true
	}
	v := *s.LatencyMS
	if v == math.Trunc(v) {
		return fmt.Sprintf("%d ms", int64(v)), false
	}
	return fmt.Sprintf("%.1f ms", v), false
}

// deployText returns the absolute deploy time in UTC and its age relative to now.
func deployText(now time.Time, s Service) (when, age string) {
	if s.LastDeploy.IsZero() {
		if s.LastDeployRaw == "" {
			return "unknown", ""
		}
		return s.LastDeployRaw + " (unrecognized format)", ""
	}
	return s.LastDeploy.UTC().Format("2006-01-02 15:04 UTC"), relativeTime(now, s.LastDeploy)
}

func relativeTime(now, t time.Time) string {
	d := now.Sub(t)
	prefix, suffix := "", " ago"
	if d < 0 {
		d = -d
		prefix, suffix = "in ", ""
	}
	if d < time.Minute {
		return "just now"
	}
	days := int(d / (24 * time.Hour))
	hours := int(d/time.Hour) % 24
	mins := int(d/time.Minute) % 60

	var s string
	switch {
	case d < time.Hour:
		s = fmt.Sprintf("%dm", mins)
	case d < 24*time.Hour:
		s = fmt.Sprintf("%dh %dm", hours, mins)
	case days < 7:
		s = fmt.Sprintf("%dd %dh", days, hours)
	default:
		s = fmt.Sprintf("%dd", days)
	}
	return prefix + s + suffix
}

func orUnknown(s string) string {
	if s == "" {
		return "unknown"
	}
	return s
}
```

File: glyphs.go
```go
package main

import (
	"os"
	"runtime"
	"strings"
)

// glyphs holds every non-ASCII symbol the UI draws, so there is one ASCII fallback.
type glyphs struct {
	vbar     string
	ellipsis string
	updown   string
}

var (
	unicodeGlyphs = glyphs{vbar: "│", ellipsis: "…", updown: "↑/↓"}
	asciiGlyphs   = glyphs{vbar: "|", ellipsis: "...", updown: "up/down"}
)

func detectGlyphs() glyphs {
	if os.Getenv("SVCDASH_ASCII") != "" || !localeIsUTF8() {
		return asciiGlyphs
	}
	return unicodeGlyphs
}

func localeIsUTF8() bool {
	for _, k := range []string{"LC_ALL", "LC_CTYPE", "LANG"} {
		if v := strings.ToLower(os.Getenv(k)); v != "" {
			return strings.Contains(v, "utf-8") || strings.Contains(v, "utf8")
		}
	}
	// Windows Terminal doesn't set a locale variable but handles Unicode.
	return runtime.GOOS == "windows"
}
```

File: styles.go
```go
package main

import "charm.land/lipgloss/v2"

// styles are semantic tokens. Colors are ANSI 0-15 so they follow the
// user's terminal theme (light, dark, or high-contrast) instead of overriding it.
type styles struct {
	plain    lipgloss.Style
	title    lipgloss.Style
	faint    lipgloss.Style
	selected lipgloss.Style
	err      lipgloss.Style

	up       lipgloss.Style
	degraded lipgloss.Style
	down     lipgloss.Style
	unknown  lipgloss.Style
}

func newStyles() styles {
	return styles{
		plain:    lipgloss.NewStyle(),
		title:    lipgloss.NewStyle().Bold(true),
		faint:    lipgloss.NewStyle().Faint(true),
		selected: lipgloss.NewStyle().Reverse(true),
		err:      lipgloss.NewStyle().Foreground(lipgloss.Color("1")),

		up:       lipgloss.NewStyle().Foreground(lipgloss.Color("2")),
		degraded: lipgloss.NewStyle().Foreground(lipgloss.Color("3")),
		down:     lipgloss.NewStyle().Foreground(lipgloss.Color("1")),
		unknown:  lipgloss.NewStyle().Faint(true),
	}
}

func (s styles) status(st Status) lipgloss.Style {
	switch st {
	case StatusUp:
		return s.up
	case StatusDegraded:
		return s.degraded
	case StatusDown:
		return s.down
	}
	return s.unknown
}
```

File: model.go
```go
package main

import (
	"fmt"
	"time"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
)

const (
	minWidth       = 32 // below this: "terminal too small"
	minHeight      = 8
	minListWidth   = 24
	maxListWidth   = 40
	minDetailWidth = 40 // split view needs minListWidth+1+minDetailWidth = 65 columns
	statusColW     = 8  // len("degraded")
	labelW         = 12 // len("Last deploy") + 1
	statusTTL      = 4 * time.Second
	clockInterval  = 30 * time.Second // refreshes "2d 3h ago"
)

type msgKind int

const (
	msgNone msgKind = iota
	msgInfo
	msgError
)

type statusLine struct {
	text string
	kind msgKind
	id   int
}

type (
	servicesLoadedMsg struct {
		services []Service
		err      error
	}
	clearStatusMsg struct{ id int }
	clockMsg       time.Time
)

type model struct {
	path        string
	displayPath string

	services []Service
	tally    tally
	nameW    int // widest display name, cached on load

	selected int
	offset   int // first visible list row

	width, height int
	detailOpen    bool // narrow (single-pane) mode only

	loading   bool
	status    statusLine
	statusSeq int

	now time.Time
	g   glyphs
	st  styles
}

func newModel(path string, services []Service, g glyphs, now time.Time) model {
	m := model{path: path, displayPath: clean(path), g: g, st: newStyles(), now: now}
	m.setServices(services)
	return m
}

func (m model) Init() tea.Cmd { return clockTick() }

func (m model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = msg.Width, msg.Height
		if m.layout().split {
			m.detailOpen = false // both panes are visible; no drill-down state
		}
		m.ensureVisible()
		return m, nil

	case tea.KeyPressMsg:
		return m.handleKey(msg)

	case servicesLoadedMsg:
		m.loading = false
		if msg.err != nil {
			// Keep the last good data on screen; the error stays until dismissed.
			m.setStatus(msgError, clean("reload failed, still showing previous data: "+msg.err.Error()))
			return m, nil
		}
		m.setServices(msg.services)
		cmd := m.flash(fmt.Sprintf("Reloaded %d services from %s", len(msg.services), m.displayPath))
		return m, cmd

	case clearStatusMsg:
		if msg.id == m.status.id && m.status.kind == msgInfo {
			m.status = statusLine{}
		}
		return m, nil

	case clockMsg:
		m.now = time.Time(msg)
		return m, clockTick()

	case tea.ResumeMsg:
		// The file may have changed while we were suspended.
		return m.startReload()
	}
	return m, nil
}

func (m model) handleKey(k tea.KeyPressMsg) (tea.Model, tea.Cmd) {
	switch k.String() {
	case "ctrl+c":
		return m, tea.Quit
	case "ctrl+z":
		return m, tea.Suspend
	}
	if m.tooSmall() {
		if k.String() == "q" {
			return m, tea.Quit
		}
		return m, nil
	}

	lay := m.layout()
	inDetail := !lay.split && m.detailOpen

	switch k.String() {
	case "q":
		if inDetail {
			m.detailOpen = false
			return m, nil
		}
		return m, tea.Quit
	case "esc":
		switch {
		case m.status.kind == msgError:
			m.status = statusLine{}
		case inDetail:
			m.detailOpen = false
		}
	case "backspace", "left", "h":
		if inDetail {
			m.detailOpen = false
		}
	case "enter", "right", "l":
		if !lay.split && len(m.services) > 0 {
			m.detailOpen = true
		}
	case "up", "k":
		m.moveBy(-1)
	case "down", "j":
		m.moveBy(1)
	case "pgup":
		m.moveBy(-max(lay.bodyH-1, 1))
	case "pgdown":
		m.moveBy(max(lay.bodyH-1, 1))
	case "home", "g":
		m.moveTo(0)
	case "end", "G":
		m.moveTo(len(m.services) - 1)
	case "r":
		return m.startReload()
	}
	return m, nil
}

func (m model) startReload() (tea.Model, tea.Cmd) {
	if m.loading {
		return m, nil
	}
	m.loading = true
	return m, loadCmd(m.path)
}

// loadCmd reads the file off the UI goroutine.
func loadCmd(path string) tea.Cmd {
	return func() tea.Msg {
		services, err := loadServices(path)
		return servicesLoadedMsg{services: services, err: err}
	}
}

func clockTick() tea.Cmd {
	return tea.Tick(clockInterval, func(t time.Time) tea.Msg { return clockMsg(t) })
}

// setServices replaces the data, keeping the same service selected by name.
func (m *model) setServices(services []Service) {
	keep, hadSel := "", false
	if m.selected >= 0 && m.selected < len(m.services) {
		keep, hadSel = m.services[m.selected].Name, true
	}
	m.services = services
	m.tally = countStatuses(services)
	m.nameW = 0
	for _, s := range services {
		m.nameW = max(m.nameW, lipgloss.Width(s.DisplayName()))
	}
	if hadSel {
		for i, s := range services {
			if s.Name == keep {
				m.selected = i
				break
			}
		}
	}
	m.ensureVisible()
}

func (m *model) moveTo(i int) { m.selected = i; m.ensureVisible() }
func (m *model) moveBy(d int) { m.moveTo(m.selected + d) }

// ensureVisible clamps the selection and scrolls the list so it stays on screen.
func (m *model) ensureVisible() {
	n := len(m.services)
	m.selected = max(0, min(m.selected, n-1))
	h := m.layout().bodyH
	if h <= 0 || n == 0 {
		m.offset = 0
		return
	}
	if m.selected < m.offset {
		m.offset = m.selected
	}
	if m.selected >= m.offset+h {
		m.offset = m.selected - h + 1
	}
	m.offset = max(0, min(m.offset, n-h))
}

func (m *model) setStatus(kind msgKind, text string) int {
	m.statusSeq++
	m.status = statusLine{text: text, kind: kind, id: m.statusSeq}
	return m.statusSeq
}

// flash shows an info message that clears itself after statusTTL.
func (m *model) flash(text string) tea.Cmd {
	id := m.setStatus(msgInfo, text)
	return tea.Tick(statusTTL, func(time.Time) tea.Msg { return clearStatusMsg{id: id} })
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

type layout struct {
	split   bool
	listW   int
	detailW int
	bodyH   int // rows between header and footer
}

func (m model) layout() layout {
	l := layout{bodyH: max(m.height-2, 0), listW: m.width, detailW: m.width}
	if m.width >= minListWidth+1+minDetailWidth {
		natural := 1 + m.nameW + 2 + statusColW + 1
		hi := min(maxListWidth, m.width-1-minDetailWidth)
		l.listW = max(minListWidth, min(natural, hi))
		l.detailW = m.width - l.listW - 1
		l.split = true
	}
	return l
}

func (m model) tooSmall() bool { return m.width < minWidth || m.height < minHeight }

func (m model) View() tea.View {
	v := tea.NewView(m.render())
	v.AltScreen = true
	return v
}

// render builds the frame: exactly m.height lines, each exactly m.width cells.
func (m model) render() string {
	if m.width <= 0 || m.height <= 0 {
		return "loading" // no WindowSizeMsg yet
	}
	if m.tooSmall() {
		return m.renderTooSmall()
	}
	lay := m.layout()
	lines := make([]string, 0, m.height)
	lines = append(lines, m.renderHeader())
	lines = append(lines, m.renderBody(lay)...)
	lines = append(lines, m.renderFooter(lay))
	return strings.Join(lines, "\n")
}

func (m model) renderTooSmall() string {
	lines := []string{
		fit(m.g, fmt.Sprintf("Terminal too small: need %dx%d, have %dx%d", minWidth, minHeight, m.width, m.height), m.width),
		fit(m.g, "Resize the window, or press q to quit", m.width),
	}
	return strings.Join(lines[:min(len(lines), m.height)], "\n")
}

type seg struct {
	text  string
	style *lipgloss.Style
}

func renderSegs(segs []seg) string {
	var b strings.Builder
	for _, s := range segs {
		if s.style == nil {
			b.WriteString(s.text)
		} else {
			b.WriteString(s.style.Render(s.text))
		}
	}
	return b.String()
}

func segsText(segs []seg) string {
	var b strings.Builder
	for _, s := range segs {
		b.WriteString(s.text)
	}
	return b.String()
}

func segsWidth(segs []seg) int { return lipgloss.Width(segsText(segs)) }

func (m model) renderHeader() string {
	t := m.tally
	count := func(n int, word string, st lipgloss.Style) []seg {
		if n == 0 {
			st = m.st.faint
		}
		return []seg{{text: "  "}, {text: fmt.Sprintf("%d %s", n, word), style: &st}}
	}
	var counts []seg
	counts = append(counts, count(t.up, "up", m.st.up)...)
	counts = append(counts, count(t.degraded, "degraded", m.st.degraded)...)
	counts = append(counts, count(t.down, "down", m.st.down)...)
	if t.unknown > 0 {
		counts = append(counts, count(t.unknown, "unknown", m.st.unknown)...)
	}

	full := append([]seg{{text: " "}, {text: "Services", style: &m.st.title}}, counts...)
	short := append([]seg{{text: " "}}, counts[1:]...) // counts only
	right := []seg{{text: m.displayPath, style: &m.st.faint}, {text: " "}}

	w := m.width
	fw, sw, rw := segsWidth(full), segsWidth(short), segsWidth(right)
	switch {
	case fw+2+rw <= w:
		return renderSegs(full) + spaces(w-fw-rw) + renderSegs(right)
	case fw <= w:
		return renderSegs(full) + spaces(w-fw)
	case sw <= w:
		return renderSegs(short) + spaces(w-sw)
	}
	return fit(m.g, segsText(short), w)
}

func (m model) renderBody(lay layout) []string {
	if len(m.services) == 0 {
		return m.renderEmpty(lay.bodyH)
	}
	if lay.split {
		list := m.renderList(lay.listW, lay.bodyH)
		detail := m.renderDetail(lay.detailW, lay.bodyH)
		div := m.st.faint.Render(m.g.vbar)
		out := make([]string, lay.bodyH)
		for i := range out {
			out[i] = list[i] + div + detail[i]
		}
		return out
	}
	if m.detailOpen {
		return m.renderDetail(m.width, lay.bodyH)
	}
	return m.renderList(m.width, lay.bodyH)
}

func (m model) renderEmpty(h int) []string {
	msgs := []string{
		"",
		" No services in " + m.displayPath + ".",
		" Add entries to the file, then press r to reload.",
	}
	out := make([]string, h)
	for i := range out {
		if i < len(msgs) {
			out[i] = fit(m.g, msgs[i], m.width)
		} else {
			out[i] = spaces(m.width)
		}
	}
	return out
}

// renderList draws the visible window of rows: " name  status ".
func (m model) renderList(w, h int) []string {
	nameW := max(w-1-2-statusColW-1, 1)
	out := make([]string, h)
	for row := range out {
		i := m.offset + row
		if i >= len(m.services) {
			out[row] = spaces(w)
			continue
		}
		s := m.services[i]
		name := fit(m.g, s.DisplayName(), nameW)
		status := fit(m.g, s.StatusLabel(), statusColW)
		st := m.st.status(s.Status)
		if i == m.selected {
			out[row] = m.st.selected.Render(" "+name+"  ") +
				st.Reverse(true).Render(status) +
				m.st.selected.Render(" ")
		} else {
			out[row] = " " + name + "  " + st.Render(status) + " "
		}
	}
	return out
}

func (m model) renderDetail(w, h int) []string {
	s := m.services[m.selected]
	valW := max(w-1-labelW-1, 1)
	row := func(label, value string, st *lipgloss.Style) string {
		v := fit(m.g, value, valW)
		if st != nil {
			v = st.Render(v)
		}
		return " " + m.st.faint.Render(fit(m.g, label, labelW)) + v + " "
	}

	statusSt := m.st.status(s.Status)
	lat, latMuted := latencyText(s)
	var latSt *lipgloss.Style
	if latMuted {
		latSt = &m.st.faint
	}
	deployed, age := deployText(m.now, s)

	name := " " + m.st.title.Render(fit(m.g, s.DisplayName(), max(w-2, 1))) + " "
	blank := spaces(w)
	fields := []string{
		row("Status", s.StatusLabel(), &statusSt),
		row("Region", orUnknown(s.Region), nil),
		row("Latency", lat, latSt),
		row("Version", orUnknown(s.Version), nil),
		row("Last deploy", deployed, nil),
	}

	// When short on rows, drop the spacer first, then the age line.
	room := h - 1 - len(fields)
	withAge := age != "" && room >= 1
	if withAge {
		room--
	}
	withBlank := room >= 1

	lines := []string{name}
	if withBlank {
		lines = append(lines, blank)
	}
	lines = append(lines, fields...)
	if withAge {
		lines = append(lines, row("", age, &m.st.faint))
	}
	for len(lines) < h {
		lines = append(lines, blank)
	}
	return lines[:h]
}

func (m model) renderFooter(lay layout) string {
	text, style := " "+m.hints(lay), m.st.faint
	right := ""
	if n := len(m.services); n > 0 {
		right = fmt.Sprintf("%d/%d ", m.selected+1, n)
	}
	switch {
	case m.loading:
		text = " Reloading " + m.displayPath + m.g.ellipsis
	case m.status.kind == msgError:
		text, style, right = " error: "+m.status.text, m.st.err, "esc dismiss "
	case m.status.kind == msgInfo:
		text, style = " "+m.status.text, m.st.plain
	}

	leftW := m.width - lipgloss.Width(right)
	if leftW < 12 {
		right, leftW = "", m.width
	}
	return style.Render(fit(m.g, text, leftW)) + m.st.faint.Render(right)
}

func (m model) hints(lay layout) string {
	ud := m.g.updown
	switch {
	case len(m.services) == 0:
		return "r reload  q quit"
	case lay.split:
		return ud + " move  r reload  q quit"
	case m.detailOpen:
		return "esc back  " + ud + " prev/next  r reload"
	default:
		return ud + " move  enter details  r reload  q quit"
	}
}

func spaces(n int) string { return strings.Repeat(" ", max(n, 0)) }

// fit truncates plain text to w terminal cells (not bytes or runes) with an
// ellipsis, then pads it to exactly w cells.
func fit(g glyphs, s string, w int) string {
	if w <= 0 {
		return ""
	}
	if sw := lipgloss.Width(s); sw <= w {
		return s + spaces(w-sw)
	}
	t := ansi.Truncate(s, w, g.ellipsis)
	if lipgloss.Width(t) > w {
		t = ansi.Truncate(s, w, "")
	}
	return t + spaces(w-lipgloss.Width(t))
}
```

File: plain.go
```go
package main

import (
	"bufio"
	"fmt"
	"io"
	"time"
)

// writePlain prints labelled, linear output for scripts, pipes, and screen
// readers: no color, no layout, one "label: value" per line.
func writePlain(w io.Writer, path string, services []Service, now time.Time) error {
	bw := bufio.NewWriter(w)
	t := countStatuses(services)
	fmt.Fprintf(bw, "%s: %d services: %d up, %d degraded, %d down",
		clean(path), len(services), t.up, t.degraded, t.down)
	if t.unknown > 0 {
		fmt.Fprintf(bw, ", %d unknown", t.unknown)
	}
	fmt.Fprintln(bw)

	for _, s := range services {
		lat, _ := latencyText(s)
		when, age := deployText(now, s)
		if age != "" {
			when += " (" + age + ")"
		}
		fmt.Fprintf(bw, "\n%s\n", s.DisplayName())
		fmt.Fprintf(bw, "  status: %s\n", s.StatusLabel())
		fmt.Fprintf(bw, "  region: %s\n", orUnknown(s.Region))
		fmt.Fprintf(bw, "  latency: %s\n", lat)
		fmt.Fprintf(bw, "  version: %s\n", orUnknown(s.Version))
		fmt.Fprintf(bw, "  last deploy: %s\n", when)
	}
	return bw.Flush()
}
```

File: services_test.go
```go
package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const sampleJSON = `[
  {"name": "api-gateway", "status": "up", "region": "us-east-1", "latency_ms": 42, "version": "2.14.1", "last_deploy": "2026-11-20T14:02:00Z"},
  {"name": "auth-service", "status": "up", "region": "us-east-1", "latency_ms": 18, "version": "1.9.0", "last_deploy": "2026-11-18T09:41:00Z"},
  {"name": "billing-worker", "status": "degraded", "region": "eu-west-1", "latency_ms": 870, "version": "3.2.7", "last_deploy": "2026-11-25T22:15:00Z"},
  {"name": "search-indexer", "status": "up", "region": "us-west-2", "latency_ms": 133, "version": "0.31.4", "last_deploy": "2026-11-02T11:00:00Z"},
  {"name": "notifications", "status": "down", "region": "eu-west-1", "latency_ms": 0, "version": "5.0.2", "last_deploy": "2026-11-26T07:30:00Z"},
  {"name": "media-transcoder", "status": "up", "region": "ap-south-1", "latency_ms": 260, "version": "1.4.0", "last_deploy": "2026-10-29T16:20:00Z"},
  {"name": "ledger-db-proxy", "status": "degraded", "region": "us-east-1", "latency_ms": 410, "version": "2.0.0", "last_deploy": "2026-11-21T03:05:00Z"},
  {"name": "feature-flags", "status": "up", "region": "us-west-2", "latency_ms": 9, "version": "4.6.3", "last_deploy": "2026-11-27T18:44:00Z"}
]`

func TestParseSample(t *testing.T) {
	services, err := parseServices([]byte(sampleJSON))
	if err != nil {
		t.Fatal(err)
	}
	if len(services) != 8 {
		t.Fatalf("got %d services, want 8", len(services))
	}
	got := countStatuses(services)
	if got != (tally{up: 5, degraded: 2, down: 1}) {
		t.Errorf("tally = %+v", got)
	}
	if services[2].LastDeploy.IsZero() {
		t.Error("last_deploy not parsed")
	}
}

func TestUnknownStatusKeepsItsWord(t *testing.T) {
	s, err := parseServices([]byte(`[{"name":"x","status":"Maintenance"}]`))
	if err != nil {
		t.Fatal(err)
	}
	if s[0].Status != StatusUnknown || s[0].StatusLabel() != "maintenance" {
		t.Errorf("got %v %q", s[0].Status, s[0].StatusLabel())
	}
}

func TestParseErrors(t *testing.T) {
	cases := map[string]string{
		"":                         "empty",
		`{"name":"x"}`:             "array",
		`[{"name": 1}]`:            "name",
		`[{"name":"a",}]`:          "invalid JSON",
		`[null]`:                   "null",
		`[{"latency_ms": "fast"}]`: "latency_ms",
	}
	for in, want := range cases {
		_, err := parseServices([]byte(in))
		if err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("parseServices(%q) error = %v, want mention of %q", in, err, want)
		}
	}
}

func TestCleanStripsTerminalEscapes(t *testing.T) {
	s, err := parseServices([]byte(`[{"name":"evil\u001b[2Jname\u202e"}]`))
	if err != nil {
		t.Fatal(err)
	}
	if strings.ContainsRune(s[0].Name, 0x1b) || strings.ContainsRune(s[0].Name, 0x202e) {
		t.Errorf("control characters survived: %q", s[0].Name)
	}
}

func TestLoadMissingFile(t *testing.T) {
	_, err := loadServices(filepath.Join(t.TempDir(), "nope.json"))
	if err == nil || !strings.Contains(err.Error(), "cannot read") {
		t.Errorf("err = %v", err)
	}
}

func TestRelativeTime(t *testing.T) {
	deploy := time.Date(2026, 11, 25, 22, 15, 0, 0, time.UTC)
	if got := relativeTime(testNow, deploy); got != "2d 13h ago" {
		t.Errorf("got %q", got)
	}
	if got := relativeTime(deploy, testNow); got != "in 2d 13h" {
		t.Errorf("future: got %q", got)
	}
}

func TestRunExitCodes(t *testing.T) {
	path := filepath.Join(t.TempDir(), "services.json")
	if err := os.WriteFile(path, []byte(sampleJSON), 0o644); err != nil {
		t.Fatal(err)
	}
	var out, errb strings.Builder

	if code := run(nil, &out, &errb, false); code != 2 {
		t.Errorf("no args: exit %d, want 2", code)
	}
	if code := run([]string{"missing.json"}, &out, &errb, false); code != 1 {
		t.Errorf("missing file: exit %d, want 1", code)
	}

	out.Reset()
	if code := run([]string{path, "--plain"}, &out, &errb, true); code != 0 {
		t.Fatalf("plain: exit %d, stderr %s", code, errb.String())
	}
	for _, want := range []string{"8 services: 5 up, 2 degraded, 1 down", "billing-worker", "status: degraded", "latency: n/a"} {
		if !strings.Contains(out.String(), want) {
			t.Errorf("plain output missing %q:\n%s", want, out.String())
		}
	}
}
```

File: model_test.go
```go
package main

import (
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
)

var testNow = time.Date(2026, 11, 28, 12, 0, 0, 0, time.UTC)

var (
	keyUp    = tea.KeyPressMsg{Code: tea.KeyUp}
	keyDown  = tea.KeyPressMsg{Code: tea.KeyDown}
	keyEnter = tea.KeyPressMsg{Code: tea.KeyEnter}
	keyEsc   = tea.KeyPressMsg{Code: tea.KeyEscape}
	keyQ     = tea.KeyPressMsg{Code: 'q', Text: "q"}
	keyCtrlC = tea.KeyPressMsg{Code: 'c', Mod: tea.ModCtrl}
)

func newTestModelWith(t *testing.T, js string, w, h int) model {
	t.Helper()
	services, err := parseServices([]byte(js))
	if err != nil {
		t.Fatal(err)
	}
	m := newModel("services.json", services, unicodeGlyphs, testNow)
	return send(t, m, tea.WindowSizeMsg{Width: w, Height: h})
}

func newTestModel(t *testing.T, w, h int) model { return newTestModelWith(t, sampleJSON, w, h) }

func send(t *testing.T, m model, msgs ...tea.Msg) model {
	t.Helper()
	for _, msg := range msgs {
		u, _ := m.Update(msg)
		m = u.(model)
	}
	return m
}

func isQuit(cmd tea.Cmd) bool {
	if cmd == nil {
		return false
	}
	_, ok := cmd().(tea.QuitMsg)
	return ok
}

func assertFrame(t *testing.T, m model, w, h int) string {
	t.Helper()
	frame := m.render()
	lines := strings.Split(frame, "\n")
	if len(lines) != h {
		t.Fatalf("%dx%d: got %d lines, want %d", w, h, len(lines), h)
	}
	for i, l := range lines {
		if got := lipgloss.Width(l); got != w {
			t.Errorf("%dx%d: line %d is %d cells wide, want %d: %q", w, h, i, got, w, l)
		}
	}
	return frame
}

func TestArrowKeysMoveAndClamp(t *testing.T) {
	m := newTestModel(t, 80, 24)
	m = send(t, m, keyUp)
	if m.selected != 0 {
		t.Fatalf("up at top: selected %d", m.selected)
	}
	m = send(t, m, keyDown, keyDown, keyDown)
	if m.selected != 3 {
		t.Fatalf("selected %d, want 3", m.selected)
	}
	for range 20 {
		m = send(t, m, keyDown)
	}
	if m.selected != 7 {
		t.Fatalf("down past end: selected %d, want 7", m.selected)
	}
}

func TestFrameFillsTerminalExactly(t *testing.T) {
	sizes := []struct {
		w, h   int
		detail bool
	}{
		{140, 40, false}, {80, 24, false}, {65, 20, false}, {64, 20, false},
		{60, 24, false}, {60, 24, true}, {32, 8, false}, {32, 8, true},
	}
	for _, sz := range sizes {
		t.Run(fmt.Sprintf("%dx%d/detail=%v", sz.w, sz.h, sz.detail), func(t *testing.T) {
			m := newTestModel(t, sz.w, sz.h)
			if sz.detail {
				m = send(t, m, keyEnter)
			}
			assertFrame(t, m, sz.w, sz.h)
		})
	}
}

func TestBreakpoints(t *testing.T) {
	if !newTestModel(t, 80, 24).layout().split {
		t.Error("80 columns should show both panes")
	}
	if newTestModel(t, 60, 24).layout().split {
		t.Error("60 columns should be a single pane")
	}
}

func TestWideCharactersMeasuredInCells(t *testing.T) {
	js := `[{"name":"決済サービス-primary-replica-eu-west","status":"up"},{"name":"🚀 launch-control-plane-service","status":"down"}]`
	for _, w := range []int{80, 60, 32} {
		m := newTestModelWith(t, js, w, 10)
		assertFrame(t, m, w, 10)
		assertFrame(t, send(t, m, keyDown, keyEnter), w, 10)
	}
}

func TestSplitViewShowsSelectedDetails(t *testing.T) {
	m := send(t, newTestModel(t, 100, 24), keyDown, keyDown)
	frame := m.render()
	for _, want := range []string{"billing-worker", "eu-west-1", "870 ms", "2026-11-25 22:15 UTC", "2d 13h ago"} {
		if !strings.Contains(frame, want) {
			t.Errorf("frame missing %q", want)
		}
	}
}

func TestNarrowDrillDownAndQuitLadder(t *testing.T) {
	m := newTestModel(t, 60, 24)
	if strings.Contains(m.render(), "Region") {
		t.Fatal("details should be hidden in the narrow list view")
	}
	m = send(t, m, keyEnter)
	if !m.detailOpen || !strings.Contains(m.render(), "Region") {
		t.Fatal("enter should open details")
	}
	u, cmd := m.Update(keyQ)
	m = u.(model)
	if m.detailOpen || isQuit(cmd) {
		t.Fatal("q in details should go back, not quit")
	}
	m = send(t, m, keyEnter, keyEsc)
	if m.detailOpen {
		t.Fatal("esc should close details")
	}
	if _, cmd := m.Update(keyQ); !isQuit(cmd) {
		t.Fatal("q at the list should quit")
	}
}

func TestCtrlCQuitsFromAnywhere(t *testing.T) {
	m := send(t, newTestModel(t, 60, 24), keyEnter)
	if _, cmd := m.Update(keyCtrlC); !isQuit(cmd) {
		t.Fatal("ctrl+c should quit")
	}
}

func TestTooSmall(t *testing.T) {
	m := newTestModel(t, 20, 5)
	if !strings.Contains(m.render(), "too small") {
		t.Errorf("expected too-small message, got %q", m.render())
	}
	if _, cmd := m.Update(keyQ); !isQuit(cmd) {
		t.Error("q should still quit when too small")
	}
}

func TestScrollKeepsSelectionVisible(t *testing.T) {
	m := newTestModel(t, 80, 8) // 6 list rows
	for range 7 {
		m = send(t, m, keyDown)
	}
	if m.offset != 2 {
		t.Errorf("offset %d, want 2", m.offset)
	}
	if !strings.Contains(m.render(), "feature-flags") {
		t.Error("selected row scrolled out of view")
	}
	m = send(t, m, tea.WindowSizeMsg{Width: 80, Height: 24})
	if m.offset != 0 {
		t.Errorf("after growing, offset %d, want 0", m.offset)
	}
}

func TestReloadKeepsSelectionByName(t *testing.T) {
	m := send(t, newTestModel(t, 80, 24), keyDown, keyDown) // billing-worker
	services, _ := parseServices([]byte(sampleJSON))
	reordered := append([]Service{services[7]}, services[:7]...)
	m = send(t, m, servicesLoadedMsg{services: reordered})
	if got := m.services[m.selected].Name; got != "billing-worker" {
		t.Errorf("selection moved to %q", got)
	}
}

func TestReloadErrorKeepsLastGoodData(t *testing.T) {
	m := newTestModel(t, 80, 24)
	m = send(t, m, tea.KeyPressMsg{Code: 'r', Text: "r"})
	if !m.loading {
		t.Fatal("r should start a reload")
	}
	m = send(t, m, servicesLoadedMsg{err: errors.New("invalid JSON at line 3")})
	if len(m.services) != 8 || m.status.kind != msgError || m.loading {
		t.Fatalf("services=%d status=%v loading=%v", len(m.services), m.status.kind, m.loading)
	}
	if !strings.Contains(m.render(), "error: reload failed") {
		t.Error("error not shown")
	}
	m = send(t, m, keyEsc)
	if m.status.kind != msgNone {
		t.Error("esc should dismiss the error")
	}
}

func TestEmptyFile(t *testing.T) {
	m := newTestModelWith(t, `[]`, 80, 24)
	frame := assertFrame(t, m, 80, 24)
	if !strings.Contains(frame, "No services in services.json") {
		t.Error("missing empty state")
	}
	m = send(t, m, keyDown, keyEnter)
	assertFrame(t, m, 80, 24)
}
```

File: README.md
````markdown
# svcdash

A terminal dashboard for the services in a JSON file.

```sh
go mod tidy && go build
./svcdash services.json          # dashboard
./svcdash --plain services.json  # labelled plain text (also used automatically when piped)
go test ./...
```

| Key | Action |
|---|---|
| ↑/↓ or j/k | Move selection (PgUp/PgDn, Home/End or g/G jump) |
| enter / esc | Open / close details (single-pane mode, under 65 columns) |
| r | Reload the file (keeps the previous data if the new file is invalid) |
| q / ctrl+c | Quit (q goes back first when details are open) |
| ctrl+z | Suspend (Unix); reloads the file on resume |

Status is shown as a word and a color, so it still reads with `NO_COLOR=1`.
`SVCDASH_ASCII=1` forces ASCII symbols; `SVCDASH_PLAIN=1` always prints plain text.
Minimum terminal size is 32×8.

Exit codes: 0 ok, 1 unreadable or invalid file, 2 usage error, 130 interrupted.
````

To check it, run `go mod tidy && go build && go test ./...`. The tests cover key handling and confirm that every frame exactly fills the terminal at 140×40, 80×24, 65 and 64 columns (the split point), 60 columns, the 32×8 minimum, and with wide-character names. They also cover reload behavior, the empty and too-small screens, plain-text output, and exit codes.

`go.mod` pins only Bubble Tea v2.1.0 and Lip Gloss v2.1.1. `go mod tidy` adds the three small packages the code also uses: `colorprofile`, `x/ansi` and `x/term`. If tidy can't find either pinned version, raise it to the latest v2 release.
