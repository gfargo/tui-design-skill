I couldn't compile or run anything here because I have no shell, so neither `go build` nor `go test` has been run. I checked the APIs against the Bubble Tea v2 / Lip Gloss v2 notes in the skill. The go.mod lists Bubble Tea v2.1.0 and Lip Gloss v2.1.1. It leaves out `github.com/charmbracelet/x/ansi`, which those already pull in, and `go mod tidy` will add it as a direct dependency. If anything fails to build, paste me the error.

**Layout.** The list is on the left and details on the right, with one faint divider and no boxes. If the terminal is too narrow for both panes, only the list shows; Enter opens the details and Esc goes back.

```
80 columns                                       60 columns (one pane)
 Services  services.json  5 up  2 degraded  1 down  3/8    Services  5 up  2 degraded  1 down  3/8
                                                          
 api-gateway        up       │  billing-worker            api-gateway                      up
 auth-service       up       │  degraded                  auth-service                     up
▌billing-worker     degraded▐│                            ▌billing-worker              degraded▐
 search-indexer     up       │  Region       eu-west-1    notifications                    down
 notifications      down     │  Latency      870 ms       …
 …                           │  Version      3.2.7       
                             │  Last deploy  2026-11-25 22:15 UTC (2d ago)
 ↑/↓ select ⋅ r reload ⋅ q quit                            ↑/↓ select ⋅ enter details ⋅ r reload ⋅ q quit
```

**Sizes.**
- **80×24:** both panes. The list is sized to the longest name, between 24 and 40 columns, and the details get the rest.
- **60 columns:** one pane.
- **Under 40×10:** a "Terminal too small" message that gives the minimum size; `q` and Ctrl+C still work.
- **Long lists:** the list scrolls to keep the selection on screen, and the header shows the position (e.g. 3/8).

**Making it solid.**
- **Display:**
  - Status always shows as a word and a color (green up, yellow degraded, red down), so it still reads with `NO_COLOR` or for colorblind teammates.
  - The selected row uses reverse video.
  - It only uses the terminal's own 16 colors plus bold and faint, so it fits light and dark themes.
- **Startup errors:** a missing file, an empty file or broken JSON prints a clear error and exits with code 1. JSON errors include the line and column. Bad arguments exit with code 2.
- **Bad entries:** an entry that's broken or has no name is skipped and the rest still load. The footer shows a warning about it until you dismiss it with Esc.
- **Untrusted text:** control and bidi characters are stripped from the file's text, so a teammate's file can't send escape codes to your terminal.
- **Reload (`r`):** reads the file in the background and keeps the same service selected. If the reload fails, the last good data stays on screen with the error in the footer.
- **Suspend:** Ctrl+Z suspends, and the file is reloaded when you come back.
- **Plain output:** `--plain`, or piping the output somewhere, prints a plain table instead of the dashboard.
- **Display choice of mine:** a down service with latency 0 shows "no response" instead of "0 ms".
- **Tests:** `model_test.go` covers parsing, key handling, reload and that each screen fits 120×40, 80×24, 60×24 and 40×10.

File: go.mod
```go
module servicedash

go 1.26

require (
	charm.land/bubbletea/v2 v2.1.0
	charm.land/lipgloss/v2 v2.1.1
)
```

File: main.go
```go
package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"text/tabwriter"
	"time"

	tea "charm.land/bubbletea/v2"
)

var progName = "servicedash"

const usageText = `Usage: %[1]s [--plain] <services.json>

Interactive dashboard for the services listed in a JSON file.

Options:
  --plain     print a plain table instead of the dashboard
              (automatic when stdout is not a terminal)
  -h, --help  show this help

Keys:
  up/down, j/k     select a service
  pgup/pgdown      page through the list
  home/end, g/G    first / last service
  enter            open details (narrow terminals)
  esc, q           back / dismiss message
  r                reload the file
  q, ctrl+c        quit
`

func main() {
	if len(os.Args) > 0 && os.Args[0] != "" {
		progName = filepath.Base(os.Args[0])
	}
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr, isTerminal(os.Stdout)))
}

func run(args []string, stdout, stderr io.Writer, stdoutIsTTY bool) int {
	plain := false
	var paths []string

parse:
	for i, a := range args {
		switch {
		case a == "--":
			paths = append(paths, args[i+1:]...)
			break parse
		case a == "-h" || a == "--help" || a == "-help":
			fmt.Fprintf(stdout, usageText, progName)
			return 0
		case a == "--plain" || a == "-plain":
			plain = true
		case strings.HasPrefix(a, "-") && len(a) > 1:
			fmt.Fprintf(stderr, "%s: unknown option %q\n\n", progName, a)
			fmt.Fprintf(stderr, usageText, progName)
			return 2
		default:
			paths = append(paths, a)
		}
	}
	if len(paths) != 1 {
		fmt.Fprintf(stderr, "%s: expected exactly one services file, got %d\n\n", progName, len(paths))
		fmt.Fprintf(stderr, usageText, progName)
		return 2
	}
	path := paths[0]

	services, warnings, err := loadServices(path)
	if err != nil {
		fmt.Fprintf(stderr, "%s: %v\n", progName, err)
		return 1
	}

	if plain || !stdoutIsTTY {
		for _, w := range warnings {
			fmt.Fprintf(stderr, "%s: warning: %s\n", progName, w)
		}
		if len(services) == 0 {
			fmt.Fprintf(stderr, "%s: no services in %s\n", progName, path)
		}
		if err := writePlain(stdout, services); err != nil {
			fmt.Fprintf(stderr, "%s: %v\n", progName, err)
			return 1
		}
		return 0
	}

	p := tea.NewProgram(newModel(path, services, warnings, time.Now))
	if _, err := p.Run(); err != nil {
		if errors.Is(err, tea.ErrInterrupted) {
			return 130
		}
		fmt.Fprintf(stderr, "%s: %v\n", progName, err)
		return 1
	}
	return 0
}

// writePlain prints one line per service with no color or layout tricks, for
// scripts, pipes, and screen readers.
func writePlain(w io.Writer, services []Service) error {
	tw := tabwriter.NewWriter(w, 0, 0, 2, ' ', 0)
	fmt.Fprintln(tw, "NAME\tSTATUS\tREGION\tLATENCY_MS\tVERSION\tLAST_DEPLOY")
	for _, s := range services {
		lat := "-"
		if s.Latency != nil {
			lat = strconv.FormatFloat(*s.Latency, 'f', -1, 64)
		}
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\t%s\n",
			s.Name, s.StatusWord(), orDash(s.Region), lat, orDash(s.Version), orDash(s.DeployRaw))
	}
	return tw.Flush()
}

func orDash(s string) string {
	if s == "" {
		return "-"
	}
	return s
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
	"math"
	"os"
	"reflect"
	"strings"
	"time"
	"unicode"
)

type Status int

const (
	StatusUnknown Status = iota
	StatusUp
	StatusDegraded
	StatusDown
)

func parseStatus(s string) Status {
	switch s {
	case "up":
		return StatusUp
	case "degraded":
		return StatusDegraded
	case "down":
		return StatusDown
	}
	return StatusUnknown
}

// Service is one validated, display-safe entry from services.json.
type Service struct {
	Name       string
	Status     Status
	StatusText string // lowercased original, kept for unknown statuses
	Region     string
	Latency    *float64 // nil when missing or null
	Version    string
	DeployRaw  string
	Deployed   time.Time // zero when missing or unparseable
}

func (s Service) StatusWord() string {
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
	return s.StatusText
}

type serviceJSON struct {
	Name       string   `json:"name"`
	Status     string   `json:"status"`
	Region     string   `json:"region"`
	LatencyMS  *float64 `json:"latency_ms"`
	Version    string   `json:"version"`
	LastDeploy string   `json:"last_deploy"`
}

// loadServices reads and parses the file. A non-nil error means nothing
// usable was loaded; warnings describe entries that were skipped or odd.
func loadServices(path string) ([]Service, []string, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, nil, err
	}
	services, warnings, err := parseServices(data)
	if err != nil {
		return nil, nil, fmt.Errorf("%s: %w", path, err)
	}
	return services, warnings, nil
}

func parseServices(data []byte) ([]Service, []string, error) {
	data = bytes.TrimPrefix(data, []byte("\xef\xbb\xbf")) // UTF-8 BOM
	if len(bytes.TrimSpace(data)) == 0 {
		return nil, nil, errors.New("file is empty; expected a JSON array of services")
	}

	var raw []json.RawMessage
	if err := json.Unmarshal(data, &raw); err != nil {
		return nil, nil, describeJSONError(data, err)
	}
	if raw == nil {
		return nil, nil, errors.New("expected a JSON array of services, found null")
	}

	services := make([]Service, 0, len(raw))
	var warnings []string
	for i, r := range raw {
		n := i + 1
		if bytes.Equal(bytes.TrimSpace(r), []byte("null")) {
			warnings = append(warnings, fmt.Sprintf("entry %d skipped: it is null", n))
			continue
		}
		var sj serviceJSON
		if err := json.Unmarshal(r, &sj); err != nil {
			warnings = append(warnings, fmt.Sprintf("entry %d skipped: %s", n, describeFieldError(err)))
			continue
		}
		name := sanitize(sj.Name)
		if name == "" {
			warnings = append(warnings, fmt.Sprintf("entry %d skipped: missing \"name\"", n))
			continue
		}
		s := Service{
			Name:       name,
			StatusText: strings.ToLower(sanitize(sj.Status)),
			Region:     sanitize(sj.Region),
			Latency:    sj.LatencyMS,
			Version:    sanitize(sj.Version),
			DeployRaw:  sanitize(sj.LastDeploy),
		}
		s.Status = parseStatus(s.StatusText)
		if s.Status == StatusUnknown {
			warnings = append(warnings, fmt.Sprintf("%s: unknown status %q (expected up, degraded, or down)", name, s.StatusText))
		}
		if s.DeployRaw != "" {
			if t, err := time.Parse(time.RFC3339, s.DeployRaw); err == nil {
				s.Deployed = t
			} else {
				warnings = append(warnings, fmt.Sprintf("%s: last_deploy %q is not an RFC 3339 time", name, s.DeployRaw))
			}
		}
		services = append(services, s)
	}
	return services, warnings, nil
}

func describeJSONError(data []byte, err error) error {
	var syn *json.SyntaxError
	if errors.As(err, &syn) {
		line, col := lineCol(data, syn.Offset)
		return fmt.Errorf("invalid JSON at line %d, column %d: %v", line, col, syn)
	}
	var typ *json.UnmarshalTypeError
	if errors.As(err, &typ) {
		return fmt.Errorf("expected a JSON array of services, found %s", typ.Value)
	}
	return err
}

func describeFieldError(err error) string {
	var typ *json.UnmarshalTypeError
	if errors.As(err, &typ) {
		if typ.Field == "" {
			return fmt.Sprintf("expected an object, found %s", typ.Value)
		}
		return fmt.Sprintf("%q should be %s, not %s", typ.Field, describeType(typ.Type), typ.Value)
	}
	return err.Error()
}

func describeType(t reflect.Type) string {
	if t == nil {
		return "a different type"
	}
	for t.Kind() == reflect.Pointer {
		t = t.Elem()
	}
	switch t.Kind() {
	case reflect.String:
		return "a string"
	case reflect.Float32, reflect.Float64, reflect.Int, reflect.Int64:
		return "a number"
	case reflect.Struct, reflect.Map:
		return "an object"
	case reflect.Slice, reflect.Array:
		return "an array"
	}
	return t.String()
}

// lineCol converts a byte offset from json.SyntaxError into a 1-based
// line and column pointing at the offending byte.
func lineCol(data []byte, offset int64) (int, int) {
	if offset > int64(len(data)) {
		offset = int64(len(data))
	}
	if offset < 1 {
		return 1, 1
	}
	prefix := data[:offset-1]
	line := 1 + bytes.Count(prefix, []byte("\n"))
	col := len(prefix) - bytes.LastIndexByte(prefix, '\n')
	return line, col
}

// sanitize removes control and bidi-override characters so text from the
// file can never inject escape sequences or reorder the display.
func sanitize(s string) string {
	s = strings.Map(func(r rune) rune {
		switch {
		case r == '\t' || r == '\n' || r == '\r':
			return ' '
		case unicode.IsControl(r), unicode.Is(unicode.Bidi_Control, r):
			return -1
		}
		return r
	}, s)
	return strings.TrimSpace(s)
}

// formatLatency returns "" when latency is unknown.
func formatLatency(s Service) string {
	if s.Latency == nil {
		return ""
	}
	v := *s.Latency
	if v == 0 && s.Status == StatusDown {
		return "no response"
	}
	if v == math.Trunc(v) && math.Abs(v) < 1e15 {
		return fmt.Sprintf("%d ms", int64(v))
	}
	return fmt.Sprintf("%.1f ms", v)
}

// formatDeploy returns "" when the deploy time is missing.
func formatDeploy(s Service, now time.Time) string {
	if s.DeployRaw == "" {
		return ""
	}
	if s.Deployed.IsZero() {
		return s.DeployRaw
	}
	return s.Deployed.UTC().Format("2006-01-02 15:04 UTC") + " (" + relativeAge(now.Sub(s.Deployed)) + ")"
}

func relativeAge(d time.Duration) string {
	future := d < 0
	if future {
		d = -d
	}
	var s string
	switch {
	case d < time.Minute:
		return "just now"
	case d < time.Hour:
		s = fmt.Sprintf("%dm", int(d.Minutes()))
	case d < 48*time.Hour:
		s = fmt.Sprintf("%dh", int(d.Hours()))
	default:
		s = fmt.Sprintf("%dd", int(d.Hours()/24))
	}
	if future {
		return "in " + s
	}
	return s + " ago"
}
```

File: styles.go
```go
package main

import "charm.land/lipgloss/v2"

// ANSI 16-color indexes follow the user's terminal theme (light or dark),
// so no background detection is needed. Meaning is never color-only:
// every status is also written as a word.
var (
	colorRed    = lipgloss.Color("1")
	colorGreen  = lipgloss.Color("2")
	colorYellow = lipgloss.Color("3")
)

type styles struct {
	title    lipgloss.Style
	muted    lipgloss.Style
	selected lipgloss.Style
	key      lipgloss.Style
	divider  lipgloss.Style
	up       lipgloss.Style
	degraded lipgloss.Style
	down     lipgloss.Style
	unknown  lipgloss.Style
}

func newStyles() styles {
	base := lipgloss.NewStyle()
	return styles{
		title:    base.Bold(true),
		muted:    base.Faint(true),
		selected: base.Reverse(true),
		key:      base.Bold(true),
		divider:  base.Faint(true),
		up:       base.Foreground(colorGreen),
		degraded: base.Foreground(colorYellow),
		down:     base.Foreground(colorRed).Bold(true),
		unknown:  base,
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

func (s styles) message(k msgKind) lipgloss.Style {
	switch k {
	case msgSuccess:
		return s.up
	case msgWarn:
		return s.degraded
	case msgError:
		return s.down
	}
	return s.muted
}
```

File: model.go
```go
package main

import (
	"fmt"
	"time"

	tea "charm.land/bubbletea/v2"
	"github.com/charmbracelet/x/ansi"
)

type layoutKind int

const (
	layoutTooSmall layoutKind = iota
	layoutSplit               // list | details
	layoutSingle              // list, Enter drills into details
)

const (
	minWidth       = 40
	minHeight      = 10
	detailMinWidth = 36
	chromeRows     = 3 // header, spacer, footer
	flashDuration  = 4 * time.Second
)

type msgKind int

const (
	msgNone msgKind = iota
	msgInfo
	msgSuccess
	msgWarn
	msgError
)

type statusLine struct {
	kind msgKind
	text string
}

type loadedMsg struct {
	services []Service
	warnings []string
	err      error
}

type clearStatusMsg struct{ id int }

type model struct {
	path        string
	displayPath string
	services    []Service
	cursor      int
	offset      int
	width       int
	height      int
	detailOpen  bool
	loading     bool
	status      statusLine
	statusID    int
	now         func() time.Time
	styles      styles
}

func newModel(path string, services []Service, warnings []string, now func() time.Time) model {
	if now == nil {
		now = time.Now
	}
	m := model{
		path:        path,
		displayPath: sanitize(path),
		services:    services,
		now:         now,
		styles:      newStyles(),
	}
	if len(warnings) > 0 {
		m.status = statusLine{msgWarn, warningSummary(warnings)}
	}
	return m
}

func (m model) Init() tea.Cmd { return nil }

func (m model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = msg.Width, msg.Height
		if m.layout() == layoutSplit {
			m.detailOpen = false
		}
		m.ensureVisible()
		return m, nil
	case tea.KeyPressMsg:
		return m.handleKey(msg)
	case loadedMsg:
		return m.applyLoad(msg)
	case clearStatusMsg:
		if msg.id == m.statusID {
			m.status = statusLine{}
		}
		return m, nil
	case tea.ResumeMsg:
		// The file may have changed while we were suspended.
		return m.reload()
	}
	return m, nil
}

func (m model) handleKey(k tea.KeyPressMsg) (tea.Model, tea.Cmd) {
	switch k.String() {
	case "ctrl+c":
		return m, tea.Quit
	case "ctrl+z":
		return m, tea.Suspend
	case "q":
		if m.detailOpen {
			m.detailOpen = false
			return m, nil
		}
		return m, tea.Quit
	case "esc":
		switch {
		case m.status.kind == msgWarn || m.status.kind == msgError:
			m.status = statusLine{}
		case m.detailOpen:
			m.detailOpen = false
		}
	case "up", "k":
		m.move(-1)
	case "down", "j":
		m.move(1)
	case "pgup":
		m.move(-max(1, m.bodyHeight()-1))
	case "pgdown":
		m.move(max(1, m.bodyHeight()-1))
	case "home", "g":
		m.move(-len(m.services))
	case "end", "G":
		m.move(len(m.services))
	case "enter", "right", "l":
		if m.layout() == layoutSingle && len(m.services) > 0 {
			m.detailOpen = true
		}
	case "left", "h", "backspace":
		m.detailOpen = false
	case "r":
		return m.reload()
	}
	return m, nil
}

func (m model) reload() (tea.Model, tea.Cmd) {
	if m.loading {
		return m, nil
	}
	m.loading = true
	m.statusID++ // cancel any pending fade
	m.status = statusLine{msgInfo, "Reloading…"}
	path := m.path
	return m, func() tea.Msg {
		s, w, err := loadServices(path)
		return loadedMsg{services: s, warnings: w, err: err}
	}
}

func (m model) applyLoad(msg loadedMsg) (tea.Model, tea.Cmd) {
	m.loading = false
	if msg.err != nil {
		// Keep the last good data on screen; the error stays until dismissed.
		m.statusID++
		m.status = statusLine{msgError, "Reload failed: " + sanitize(msg.err.Error()) + " (showing last loaded data)"}
		return m, nil
	}

	selected := ""
	if m.cursor >= 0 && m.cursor < len(m.services) {
		selected = m.services[m.cursor].Name
	}
	m.services = msg.services
	if i := m.indexOf(selected); i >= 0 {
		m.cursor = i
	}
	if len(m.services) == 0 {
		m.detailOpen = false
	}
	m.ensureVisible()

	if len(msg.warnings) > 0 {
		m.statusID++
		m.status = statusLine{msgWarn, warningSummary(msg.warnings)}
		return m, nil
	}
	cmd := m.flash(msgSuccess, "Reloaded "+plural(len(m.services), "service"))
	return m, cmd
}

func (m *model) flash(kind msgKind, text string) tea.Cmd {
	m.statusID++
	id := m.statusID
	m.status = statusLine{kind, text}
	return tea.Tick(flashDuration, func(time.Time) tea.Msg { return clearStatusMsg{id} })
}

func (m *model) move(delta int) {
	if len(m.services) == 0 {
		return
	}
	m.cursor = clamp(m.cursor+delta, 0, len(m.services)-1)
	m.ensureVisible()
}

// ensureVisible clamps the cursor and scrolls the list so it stays on screen.
func (m *model) ensureVisible() {
	n := len(m.services)
	if n == 0 {
		m.cursor, m.offset = 0, 0
		return
	}
	h := max(1, m.bodyHeight())
	m.cursor = clamp(m.cursor, 0, n-1)
	if m.cursor < m.offset {
		m.offset = m.cursor
	}
	if m.cursor >= m.offset+h {
		m.offset = m.cursor - h + 1
	}
	m.offset = clamp(m.offset, 0, max(0, n-h))
}

func (m model) indexOf(name string) int {
	if name == "" {
		return -1
	}
	for i, s := range m.services {
		if s.Name == name {
			return i
		}
	}
	return -1
}

// Layout geometry, derived from the current window size every time.

func (m model) bodyHeight() int { return max(0, m.height-chromeRows) }

func (m model) statusWidth() int {
	w := 4
	for _, s := range m.services {
		w = max(w, ansi.StringWidth(s.StatusWord()))
	}
	return min(w, 12)
}

func (m model) listWidth() int {
	nameW := 10
	for _, s := range m.services {
		nameW = max(nameW, ansi.StringWidth(s.Name))
	}
	return clamp(1+nameW+2+m.statusWidth()+1, 24, 40)
}

func (m model) layout() layoutKind {
	switch {
	case m.width < minWidth || m.height < minHeight:
		return layoutTooSmall
	case m.width >= m.listWidth()+1+detailMinWidth:
		return layoutSplit
	default:
		return layoutSingle
	}
}

func warningSummary(w []string) string {
	if len(w) == 1 {
		return w[0]
	}
	return fmt.Sprintf("%s (+%d more; run with --plain to list all)", w[0], len(w)-1)
}

func plural(n int, word string) string {
	if n == 1 {
		return fmt.Sprintf("%d %s", n, word)
	}
	return fmt.Sprintf("%d %ss", n, word)
}

func clamp(v, lo, hi int) int {
	if hi < lo {
		return lo
	}
	return min(max(v, lo), hi)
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

const hintSep = " ⋅ "

type hint struct{ key, desc string }

func (m model) View() tea.View {
	v := tea.NewView(m.render())
	v.AltScreen = true
	return v
}

func (m model) render() string {
	if m.width <= 0 || m.height <= 0 {
		return "" // no WindowSizeMsg yet
	}
	if m.layout() == layoutTooSmall {
		return m.renderTooSmall()
	}
	rows := make([]string, 0, m.height)
	rows = append(rows, m.renderHeader(), "")
	rows = append(rows, m.renderBody()...)
	rows = append(rows, m.renderFooter())
	return strings.Join(rows, "\n")
}

func (m model) renderTooSmall() string {
	lines := []string{
		fmt.Sprintf("Terminal too small (%dx%d).", m.width, m.height),
		fmt.Sprintf("Need at least %dx%d.", minWidth, minHeight),
		"Resize the window, or press q to quit.",
	}
	for i := range lines {
		lines[i] = trunc(lines[i], m.width)
	}
	return lipgloss.Place(m.width, m.height, lipgloss.Center, lipgloss.Center, strings.Join(lines, "\n"))
}

func (m model) renderHeader() string {
	st := m.styles
	title := " " + st.title.Render("Services")
	withPath := title + "  " + st.muted.Render(m.displayPath)
	counts := m.renderCounts()
	pos := ""
	if n := len(m.services); n > 0 {
		pos = st.muted.Render(fmt.Sprintf("%d/%d", m.cursor+1, n))
	}
	both := joinNonEmpty("  ", counts, pos)

	// Drop the least important pieces first: path, then position, then counts.
	for _, c := range [][2]string{
		{withPath, both}, {title, both}, {title, counts}, {title, pos}, {title, ""},
	} {
		if line, ok := spread(c[0], c[1], m.width); ok {
			return line
		}
	}
	return trunc(title, m.width)
}

func (m model) renderCounts() string {
	var up, degraded, down, unknown int
	for _, s := range m.services {
		switch s.Status {
		case StatusUp:
			up++
		case StatusDegraded:
			degraded++
		case StatusDown:
			down++
		default:
			unknown++
		}
	}
	st := m.styles
	var parts []string
	if up > 0 {
		parts = append(parts, st.up.Render(fmt.Sprintf("%d up", up)))
	}
	if degraded > 0 {
		parts = append(parts, st.degraded.Render(fmt.Sprintf("%d degraded", degraded)))
	}
	if down > 0 {
		parts = append(parts, st.down.Render(fmt.Sprintf("%d down", down)))
	}
	if unknown > 0 {
		parts = append(parts, st.unknown.Render(fmt.Sprintf("%d unknown", unknown)))
	}
	return strings.Join(parts, "  ")
}

func (m model) renderBody() []string {
	h := m.bodyHeight()
	if len(m.services) == 0 {
		return m.emptyLines(m.width, h)
	}
	switch m.layout() {
	case layoutSplit:
		lw := m.listWidth()
		left := m.listLines(lw, h)
		right := m.detailLines(m.width-lw-1, h, 2)
		div := m.styles.divider.Render("│")
		rows := make([]string, h)
		for i := range rows {
			rows[i] = left[i] + div + right[i]
		}
		return rows
	default:
		if m.detailOpen {
			return m.detailLines(m.width, h, 1)
		}
		return m.listLines(m.width, h)
	}
}

func (m model) emptyLines(w, h int) []string {
	msgs := []string{
		" No services in " + m.displayPath + ".",
		m.styles.muted.Render(" Add entries to the file, then press r to reload."),
	}
	lines := make([]string, h)
	for i := range lines {
		if i < len(msgs) {
			lines[i] = trunc(msgs[i], w)
		}
	}
	return lines
}

// listLines renders exactly h rows, each exactly w cells wide.
func (m model) listLines(w, h int) []string {
	sw := m.statusWidth()
	nameW := max(1, w-1-2-sw-1)
	lines := make([]string, h)
	for i := range lines {
		idx := m.offset + i
		if idx >= len(m.services) {
			lines[i] = strings.Repeat(" ", w)
			continue
		}
		s := m.services[idx]
		name := fit(s.Name, nameW)
		word := fit(s.StatusWord(), sw)
		if idx == m.cursor {
			// Style the whole row once so nested resets can't break the highlight.
			lines[i] = m.styles.selected.Render(fit(" "+name+"  "+word+" ", w))
		} else {
			lines[i] = fit(" "+name+"  "+m.styles.status(s.Status).Render(word)+" ", w)
		}
	}
	return lines
}

// detailLines renders h rows no wider than w for the selected service.
func (m model) detailLines(w, h, pad int) []string {
	lines := make([]string, 0, h)
	if m.cursor >= 0 && m.cursor < len(m.services) {
		s := m.services[m.cursor]
		st := m.styles
		p := strings.Repeat(" ", pad)
		inner := max(1, w-pad-1)
		const labelW = 13
		valueW := max(1, inner-labelW)
		field := func(label, value string) string {
			l := st.muted.Render(fit(label, labelW))
			if value == "" {
				return p + l + st.muted.Render("n/a")
			}
			return p + l + trunc(value, valueW)
		}
		lines = append(lines,
			p+st.title.Render(trunc(s.Name, inner)),
			p+st.status(s.Status).Bold(true).Render(trunc(s.StatusWord(), inner)),
			"",
			field("Region", s.Region),
			field("Latency", formatLatency(s)),
			field("Version", s.Version),
			field("Last deploy", formatDeploy(s, m.now())),
		)
	}
	for len(lines) < h {
		lines = append(lines, "")
	}
	return lines[:h]
}

func (m model) hints() []hint {
	dismissable := m.status.kind == msgWarn || m.status.kind == msgError
	if m.detailOpen && m.layout() == layoutSingle {
		hs := []hint{{"q", "back"}, {"↑/↓", "switch"}}
		if dismissable {
			hs = append(hs, hint{"esc", "dismiss"})
		}
		return append(hs, hint{"r", "reload"}, hint{"ctrl+c", "quit"})
	}
	hs := []hint{{"↑/↓", "select"}}
	if m.layout() == layoutSingle && len(m.services) > 0 {
		hs = append(hs, hint{"enter", "details"})
	}
	if dismissable {
		hs = append(hs, hint{"esc", "dismiss"})
	}
	return append(hs, hint{"r", "reload"}, hint{"q", "quit"})
}

func (m model) statusText() string {
	switch m.status.kind {
	case msgSuccess:
		return "✓ " + m.status.text
	case msgWarn:
		return "! " + m.status.text
	case msgError:
		return "✗ " + m.status.text
	case msgInfo:
		return m.status.text
	}
	return ""
}

func (m model) renderFooter() string {
	hs := m.hints()
	lastW := hintsWidth(hs[len(hs)-1:])

	left := ""
	if msg := m.statusText(); msg != "" {
		room := m.width - 1 - 2 - lastW
		if room < 8 {
			room = m.width - 1 // too tight for both: the message wins
		}
		left = m.styles.message(m.status.kind).Render(trunc(msg, room))
	}

	avail := m.width - 1
	if left != "" {
		avail -= ansi.StringWidth(left) + 2
	}
	// Drop hints from the right, but always keep the last (quit/back) one.
	chosen := append([]hint(nil), hs...)
	for len(chosen) > 1 && hintsWidth(chosen) > avail {
		chosen = append(chosen[:len(chosen)-2], chosen[len(chosen)-1])
	}

	var parts []string
	if left != "" {
		parts = append(parts, left)
	}
	if hintsWidth(chosen) <= avail {
		parts = append(parts, m.renderHints(chosen))
	}
	return " " + strings.Join(parts, "  ")
}

func hintsWidth(hs []hint) int {
	w := 0
	for i, h := range hs {
		if i > 0 {
			w += ansi.StringWidth(hintSep)
		}
		w += ansi.StringWidth(h.key) + 1 + ansi.StringWidth(h.desc)
	}
	return w
}

func (m model) renderHints(hs []hint) string {
	parts := make([]string, len(hs))
	for i, h := range hs {
		parts[i] = m.styles.key.Render(h.key) + " " + m.styles.muted.Render(h.desc)
	}
	return strings.Join(parts, m.styles.muted.Render(hintSep))
}

// Width helpers. All measurement is in terminal cells, ANSI-aware.

// trunc shortens s to at most w cells, ending in "…" when cut.
func trunc(s string, w int) string {
	if w <= 0 {
		return ""
	}
	if ansi.StringWidth(s) > w {
		return ansi.Truncate(s, w, "…")
	}
	return s
}

// fit truncates or right-pads s to exactly w cells.
func fit(s string, w int) string {
	s = trunc(s, w)
	if pad := w - ansi.StringWidth(s); pad > 0 {
		s += strings.Repeat(" ", pad)
	}
	return s
}

func spread(left, right string, width int) (string, bool) {
	lw, rw := ansi.StringWidth(left), ansi.StringWidth(right)
	if right == "" {
		return left, lw <= width
	}
	gap := width - lw - rw - 1
	if gap < 2 {
		return "", false
	}
	return left + strings.Repeat(" ", gap) + right + " ", true
}

func joinNonEmpty(sep string, parts ...string) string {
	var out []string
	for _, p := range parts {
		if p != "" {
			out = append(out, p)
		}
	}
	return strings.Join(out, sep)
}
```

File: model_test.go
```go
package main

import (
	"errors"
	"strings"
	"testing"
	"time"

	tea "charm.land/bubbletea/v2"
	"github.com/charmbracelet/x/ansi"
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

func fixedNow() time.Time { return time.Date(2026, 11, 28, 12, 0, 0, 0, time.UTC) }

func sampleServices(t *testing.T) []Service {
	t.Helper()
	svcs, warns, err := parseServices([]byte(sampleJSON))
	if err != nil {
		t.Fatalf("parse sample: %v", err)
	}
	if len(warns) != 0 {
		t.Fatalf("unexpected warnings: %v", warns)
	}
	return svcs
}

func update(t *testing.T, m model, msg tea.Msg) model {
	t.Helper()
	next, _ := m.Update(msg)
	return next.(model)
}

func sized(t *testing.T, w, h int) model {
	t.Helper()
	m := newModel("services.json", sampleServices(t), nil, fixedNow)
	return update(t, m, tea.WindowSizeMsg{Width: w, Height: h})
}

func keyPress(s string) tea.KeyPressMsg {
	switch s {
	case "up":
		return tea.KeyPressMsg{Code: tea.KeyUp}
	case "down":
		return tea.KeyPressMsg{Code: tea.KeyDown}
	case "enter":
		return tea.KeyPressMsg{Code: tea.KeyEnter}
	case "esc":
		return tea.KeyPressMsg{Code: tea.KeyEscape}
	case "end":
		return tea.KeyPressMsg{Code: tea.KeyEnd}
	case "home":
		return tea.KeyPressMsg{Code: tea.KeyHome}
	case "ctrl+c":
		return tea.KeyPressMsg{Code: 'c', Mod: tea.ModCtrl}
	}
	return tea.KeyPressMsg{Code: []rune(s)[0], Text: s}
}

func press(t *testing.T, m model, keys ...string) model {
	t.Helper()
	for _, k := range keys {
		m = update(t, m, keyPress(k))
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

func plainFrame(m model) string { return ansi.Strip(m.render()) }

func assertFrame(t *testing.T, m model, w, h int) {
	t.Helper()
	lines := strings.Split(m.render(), "\n")
	if len(lines) != h {
		t.Errorf("%dx%d: got %d lines, want %d", w, h, len(lines), h)
	}
	for i, l := range lines {
		if got := ansi.StringWidth(l); got > w {
			t.Errorf("%dx%d: line %d is %d cells wide: %q", w, h, i, got, ansi.Strip(l))
		}
	}
}

func TestParseSample(t *testing.T) {
	svcs := sampleServices(t)
	if len(svcs) != 8 {
		t.Fatalf("got %d services, want 8", len(svcs))
	}
	if svcs[2].Status != StatusDegraded || svcs[4].Status != StatusDown || svcs[0].Status != StatusUp {
		t.Errorf("statuses parsed wrong: %v %v %v", svcs[0].Status, svcs[2].Status, svcs[4].Status)
	}
	if got := formatLatency(svcs[4]); got != "no response" {
		t.Errorf("down service latency = %q", got)
	}
	if got := formatLatency(svcs[2]); got != "870 ms" {
		t.Errorf("latency = %q", got)
	}
	if got, want := formatDeploy(svcs[2], fixedNow()), "2026-11-25 22:15 UTC (2d ago)"; got != want {
		t.Errorf("deploy = %q, want %q", got, want)
	}
}

func TestParseErrors(t *testing.T) {
	for _, tc := range []struct{ in, want string }{
		{"", "empty"},
		{"{}", "array"},
		{"null", "array"},
		{`[{"name": "a",`, "line"},
	} {
		_, _, err := parseServices([]byte(tc.in))
		if err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Errorf("parse %q: err = %v, want it to mention %q", tc.in, err, tc.want)
		}
	}
}

func TestParseSkipsBadEntries(t *testing.T) {
	svcs, warns, err := parseServices([]byte(`[{"name":"a","latency_ms":"fast"},{"name":"b","status":"up"}]`))
	if err != nil {
		t.Fatal(err)
	}
	if len(svcs) != 1 || svcs[0].Name != "b" {
		t.Fatalf("services = %+v", svcs)
	}
	if len(warns) != 1 || !strings.Contains(warns[0], "latency_ms") {
		t.Errorf("warnings = %v", warns)
	}

	svcs, warns, err = parseServices([]byte(`[null, {"name": ""}, "x"]`))
	if err != nil {
		t.Fatal(err)
	}
	if len(svcs) != 0 || len(warns) != 3 {
		t.Errorf("got %d services, %d warnings (%v)", len(svcs), len(warns), warns)
	}
}

func TestSanitizesTerminalEscapes(t *testing.T) {
	svcs, _, err := parseServices([]byte(`[{"name":"evil\u001b[31m\u202e","status":"UP "}]`))
	if err != nil {
		t.Fatal(err)
	}
	if strings.ContainsAny(svcs[0].Name, "\x1b\u202e") {
		t.Errorf("name still contains control characters: %q", svcs[0].Name)
	}
	if svcs[0].Status != StatusUp {
		t.Errorf("status %q not normalized", svcs[0].StatusText)
	}
}

func TestNavigation(t *testing.T) {
	m := sized(t, 80, 24)
	m = press(t, m, "up")
	if m.cursor != 0 {
		t.Errorf("up at top moved cursor to %d", m.cursor)
	}
	m = press(t, m, "down", "j")
	if m.cursor != 2 {
		t.Errorf("cursor = %d, want 2", m.cursor)
	}
	m = press(t, m, "end", "down")
	if m.cursor != 7 {
		t.Errorf("cursor = %d, want 7", m.cursor)
	}
	m = press(t, m, "home")
	if m.cursor != 0 {
		t.Errorf("cursor = %d, want 0", m.cursor)
	}
}

func TestQuitKeys(t *testing.T) {
	m := sized(t, 80, 24)
	if _, cmd := m.Update(keyPress("q")); !isQuit(cmd) {
		t.Error("q did not quit")
	}
	if _, cmd := m.Update(keyPress("ctrl+c")); !isQuit(cmd) {
		t.Error("ctrl+c did not quit")
	}
	if _, cmd := m.Update(keyPress("esc")); cmd != nil {
		t.Error("esc at the root should do nothing")
	}
}

func TestFramesFitAtContractSizes(t *testing.T) {
	for _, sz := range [][2]int{{120, 40}, {80, 24}, {60, 24}, {40, 10}, {30, 8}} {
		m := sized(t, sz[0], sz[1])
		assertFrame(t, m, sz[0], sz[1])
		assertFrame(t, press(t, m, "end", "enter"), sz[0], sz[1])
	}
}

func TestSplitLayoutAt80(t *testing.T) {
	m := press(t, sized(t, 80, 24), "down", "down")
	if m.layout() != layoutSplit {
		t.Fatalf("layout = %v, want split", m.layout())
	}
	f := plainFrame(m)
	for _, want := range []string{"api-gateway", "billing-worker", "eu-west-1", "870 ms", "Last deploy", "5 up", "2 degraded", "1 down"} {
		if !strings.Contains(f, want) {
			t.Errorf("frame missing %q:\n%s", want, f)
		}
	}
}

func TestSinglePaneDrillDownAt60(t *testing.T) {
	m := sized(t, 60, 24)
	if m.layout() != layoutSingle {
		t.Fatalf("layout = %v, want single", m.layout())
	}
	if strings.Contains(plainFrame(m), "Last deploy") {
		t.Error("details visible before drilling in")
	}
	m = press(t, m, "enter")
	if !strings.Contains(plainFrame(m), "Last deploy") {
		t.Error("enter did not open details")
	}
	next, cmd := m.Update(keyPress("q"))
	m = next.(model)
	if cmd != nil || m.detailOpen {
		t.Error("q in details should go back, not quit")
	}
	m = press(t, m, "enter", "esc")
	if m.detailOpen {
		t.Error("esc did not go back")
	}
}

func TestWideningClosesDrillDown(t *testing.T) {
	m := press(t, sized(t, 60, 24), "enter")
	m = update(t, m, tea.WindowSizeMsg{Width: 100, Height: 24})
	if m.detailOpen {
		t.Error("detailOpen should reset in split layout")
	}
}

func TestTooSmall(t *testing.T) {
	m := sized(t, 39, 24)
	if !strings.Contains(plainFrame(m), "too small") {
		t.Errorf("expected too-small message, got:\n%s", plainFrame(m))
	}
	if _, cmd := m.Update(keyPress("q")); !isQuit(cmd) {
		t.Error("q must still quit when too small")
	}
}

func TestScrollKeepsCursorVisible(t *testing.T) {
	m := press(t, sized(t, 80, 10), "end") // body height 7, 8 services
	if m.offset != 1 {
		t.Errorf("offset = %d, want 1", m.offset)
	}
	f := plainFrame(m)
	if !strings.Contains(f, "feature-flags") || strings.Contains(f, "api-gateway") {
		t.Errorf("unexpected visible rows:\n%s", f)
	}
}

func TestReloadPreservesSelectionByName(t *testing.T) {
	m := press(t, sized(t, 80, 24), "down", "down")
	svcs := sampleServices(t)
	reversed := make([]Service, len(svcs))
	for i, s := range svcs {
		reversed[len(svcs)-1-i] = s
	}
	next, cmd := m.Update(loadedMsg{services: reversed})
	m = next.(model)
	if got := m.services[m.cursor].Name; got != "billing-worker" {
		t.Errorf("selection = %q, want billing-worker", got)
	}
	if cmd == nil || m.status.kind != msgSuccess {
		t.Error("expected a fading success message")
	}
}

func TestReloadErrorKeepsLastGoodData(t *testing.T) {
	m := sized(t, 80, 24)
	m = update(t, m, loadedMsg{err: errors.New("services.json: invalid JSON")})
	if len(m.services) != 8 {
		t.Fatalf("lost data on failed reload: %d services", len(m.services))
	}
	if !strings.Contains(plainFrame(m), "Reload failed") {
		t.Error("error not shown")
	}
	m = press(t, m, "esc")
	if m.status.kind != msgNone {
		t.Error("esc did not dismiss the error")
	}
}

func TestEmptyState(t *testing.T) {
	m := update(t, newModel("services.json", nil, nil, fixedNow), tea.WindowSizeMsg{Width: 80, Height: 24})
	m = press(t, m, "down", "enter", "end")
	if !strings.Contains(plainFrame(m), "No services in services.json") {
		t.Errorf("missing empty state:\n%s", plainFrame(m))
	}
	assertFrame(t, m, 80, 24)
}
```

File: README.md
````markdown
# servicedash

Terminal dashboard for the services in a JSON file.

```sh
go mod tidy
go build
./servicedash services.json          # interactive dashboard
./servicedash --plain services.json  # plain table (also used when piped)
go test ./...
```

## Keys

| Key | Action |
|---|---|
| ↑/↓, j/k | select service |
| PgUp/PgDn, Home/End, g/G | page, first, last |
| Enter | open details (narrow terminals) |
| Esc / q | dismiss a warning or error, go back |
| r | reload the file (keeps your selection) |
| q, Ctrl+C | quit |
| Ctrl+Z | suspend (the file reloads when you resume) |

## Layout

- When the terminal is wide enough for both panes (about 65 columns with the sample data), the list is on the left and the details are on the right.
- In narrower terminals, only the list shows. Press Enter to open the details and Esc to go back.
- Below 40x10, the dashboard shows a "terminal too small" message.

Status is always written as a word (`up`, `degraded`, `down`) and colored with
your terminal's own green/yellow/red, so it works with `NO_COLOR`, light and
dark themes, and for colorblind users.

## Data handling

- Broken or nameless entries are skipped and reported as a warning, and the other entries still load.
- An unknown status or a bad `last_deploy` value shows a warning.
- If reloading fails, the last good data stays on screen and the error shows in the footer.
- Control and bidi characters are removed from all text in the file.
- Exit codes: 0 ok, 1 file or runtime error, 2 usage error.
````
