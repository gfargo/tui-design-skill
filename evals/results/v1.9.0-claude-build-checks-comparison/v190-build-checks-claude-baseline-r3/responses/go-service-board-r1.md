I checked the Bubble Tea v2.1.0 and Lip Gloss v2.0.6 sources in your module cache, so the code below targets those versions' APIs. I haven't compiled or run it, so `go build` will be its first test.

File: go.mod
```go
module servicedash

go 1.26.0

require (
	charm.land/bubbletea/v2 v2.1.0
	charm.land/lipgloss/v2 v2.0.6
	github.com/charmbracelet/x/ansi v0.11.9
)
```

File: main.go
```go
// Command servicedash is a terminal dashboard for viewing service status.
//
// Usage:
//
//	servicedash services.json
package main

import (
	"fmt"
	"os"
	"path/filepath"

	tea "charm.land/bubbletea/v2"
)

const usage = `usage: %s <services.json>

Keys:
  ↑/k, ↓/j      move selection
  pgup, pgdown  move by a page
  home/g, end/G jump to first / last
  q, esc        quit
`

func main() {
	os.Exit(run())
}

func run() int {
	prog := filepath.Base(os.Args[0])

	if len(os.Args) != 2 {
		fmt.Fprintf(os.Stderr, usage, prog)
		return 2
	}
	path := os.Args[1]
	if path == "-h" || path == "--help" {
		fmt.Fprintf(os.Stdout, usage, prog)
		return 0
	}

	services, err := loadServices(path)
	if err != nil {
		fmt.Fprintf(os.Stderr, "%s: %v\n", prog, err)
		return 1
	}

	p := tea.NewProgram(newModel(services, clean(filepath.Base(path))))
	if _, err := p.Run(); err != nil {
		fmt.Fprintf(os.Stderr, "%s: %v\n", prog, err)
		return 1
	}
	return 0
}
```

File: services.go
```go
package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"reflect"
	"strings"
	"time"
	"unicode"
)

// Status is the normalized health state of a service.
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

// Symbol gives each status a distinct shape so it's readable without color.
func (s Status) Symbol() string {
	switch s {
	case StatusUp:
		return "●"
	case StatusDegraded:
		return "▲"
	case StatusDown:
		return "✕"
	default:
		return "?"
	}
}

// Service is a validated, display-safe service entry.
type Service struct {
	Name          string
	Status        Status
	StatusRaw     string // as written in the file; shown when Status is unknown
	Region        string
	LatencyMS     *int // nil when absent
	Version       string
	LastDeploy    time.Time // zero when absent or unparseable
	LastDeployRaw string
}

// Label is the short status text, e.g. "● up" or "? maintenance".
func (s Service) Label() string {
	text := s.Status.String()
	if s.Status == StatusUnknown && s.StatusRaw != "" {
		text = s.StatusRaw
	}
	return s.Status.Symbol() + " " + text
}

type rawService struct {
	Name       string `json:"name"`
	Status     string `json:"status"`
	Region     string `json:"region"`
	LatencyMS  *int   `json:"latency_ms"`
	Version    string `json:"version"`
	LastDeploy string `json:"last_deploy"`
}

func loadServices(path string) ([]Service, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	return parseServices(data, path)
}

func parseServices(data []byte, source string) ([]Service, error) {
	var raw []rawService
	if err := json.Unmarshal(data, &raw); err != nil {
		return nil, describeJSONError(source, data, err)
	}

	services := make([]Service, 0, len(raw))
	for i, r := range raw {
		svc := Service{
			Name:          clean(r.Name),
			Status:        parseStatus(r.Status),
			StatusRaw:     clean(r.Status),
			Region:        clean(r.Region),
			LatencyMS:     r.LatencyMS,
			Version:       clean(r.Version),
			LastDeployRaw: clean(r.LastDeploy),
		}
		if svc.Name == "" {
			return nil, fmt.Errorf("%s: service #%d has no \"name\"", source, i+1)
		}
		if svc.LastDeployRaw != "" {
			if t, err := time.Parse(time.RFC3339, svc.LastDeployRaw); err == nil {
				svc.LastDeploy = t
			}
		}
		services = append(services, svc)
	}
	return services, nil
}

// describeJSONError turns encoding/json errors into "file:line:col: message".
func describeJSONError(source string, data []byte, err error) error {
	var syn *json.SyntaxError
	var typ *json.UnmarshalTypeError
	switch {
	case errors.As(err, &syn):
		line, col := lineCol(data, syn.Offset)
		return fmt.Errorf("%s:%d:%d: invalid JSON: %v", source, line, col, syn)
	case errors.As(err, &typ):
		line, col := lineCol(data, typ.Offset)
		if typ.Field == "" {
			return fmt.Errorf("%s:%d:%d: expected a JSON array of service objects, got %s",
				source, line, col, typ.Value)
		}
		return fmt.Errorf("%s:%d:%d: field %q should be %s, got %s",
			source, line, col, typ.Field, friendlyType(typ.Type), typ.Value)
	default:
		return fmt.Errorf("%s: %w", source, err)
	}
}

func friendlyType(t reflect.Type) string {
	if t == nil {
		return "a different type"
	}
	for t.Kind() == reflect.Pointer {
		t = t.Elem()
	}
	switch t.Kind() {
	case reflect.Int, reflect.Int8, reflect.Int16, reflect.Int32, reflect.Int64:
		return "a whole number"
	case reflect.String:
		return "a string"
	case reflect.Struct:
		return "an object"
	case reflect.Slice, reflect.Array:
		return "an array"
	default:
		return t.String()
	}
}

func lineCol(data []byte, offset int64) (line, col int) {
	offset = max(0, min(offset, int64(len(data))))
	line, col = 1, 1
	for _, b := range data[:offset] {
		if b == '\n' {
			line++
			col = 1
		} else {
			col++
		}
	}
	return line, col
}

// clean strips control characters (including escape sequences) so file
// contents can't corrupt the terminal or break the layout.
func clean(s string) string {
	s = strings.Map(func(r rune) rune {
		switch {
		case r == '\t' || r == '\n' || r == '\r':
			return ' '
		case unicode.IsControl(r):
			return -1
		default:
			return r
		}
	}, s)
	return strings.TrimSpace(s)
}
```

File: model.go
```go
package main

import (
	tea "charm.land/bubbletea/v2"
)

// Layout constants (in terminal cells).
const (
	headerHeight   = 1
	footerHeight   = 1
	panelChromeW   = 4  // border (2) + horizontal padding (2)
	panelChromeH   = 2  // border top + bottom
	statusColWidth = 10 // fits "▲ degraded"
	minListWidth   = 28
	minDetailWidth = 36
	minWidth       = minListWidth + minDetailWidth
	minHeight      = headerHeight + footerHeight + panelChromeH + 3
)

type model struct {
	services []Service
	source   string

	cursor int // index of the selected service
	offset int // index of the first visible row in the list

	width, height int
	styles        styles
}

func newModel(services []Service, source string) model {
	return model{
		services: services,
		source:   source,
		styles:   newStyles(true), // assume dark until the terminal reports otherwise
	}
}

func (m model) Init() tea.Cmd {
	return tea.RequestBackgroundColor
}

func (m model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = msg.Width, msg.Height
		m.ensureVisible()

	case tea.BackgroundColorMsg:
		m.styles = newStyles(msg.IsDark())

	case tea.KeyPressMsg:
		switch msg.String() {
		case "q", "esc", "ctrl+c":
			return m, tea.Quit
		case "up", "k":
			m.moveTo(m.cursor - 1)
		case "down", "j":
			m.moveTo(m.cursor + 1)
		case "pgup":
			m.moveTo(m.cursor - m.listRows())
		case "pgdown":
			m.moveTo(m.cursor + m.listRows())
		case "home", "g":
			m.moveTo(0)
		case "end", "G":
			m.moveTo(len(m.services) - 1)
		}
	}
	return m, nil
}

func (m *model) moveTo(i int) {
	if len(m.services) == 0 {
		return
	}
	m.cursor = max(0, min(i, len(m.services)-1))
	m.ensureVisible()
}

// ensureVisible scrolls the list so the cursor is on screen.
func (m *model) ensureVisible() {
	rows := m.listRows()
	if m.cursor < m.offset {
		m.offset = m.cursor
	}
	if m.cursor >= m.offset+rows {
		m.offset = m.cursor - rows + 1
	}
	m.offset = max(0, min(m.offset, len(m.services)-rows))
}

func (m model) bodyHeight() int {
	return max(0, m.height-headerHeight-footerHeight)
}

func (m model) listRows() int {
	return max(1, m.bodyHeight()-panelChromeH)
}
```

File: view.go
```go
package main

import (
	"fmt"
	"image/color"
	"strings"
	"time"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
	"github.com/charmbracelet/x/ansi"
)

type styles struct {
	title lipgloss.Style
	muted lipgloss.Style
	panel lipgloss.Style
	selBg color.Color

	up, degraded, down, unknown color.Color
}

func newStyles(isDark bool) styles {
	ld := lipgloss.LightDark(isDark)
	muted := ld(lipgloss.Color("243"), lipgloss.Color("245"))
	return styles{
		title: lipgloss.NewStyle().Bold(true),
		muted: lipgloss.NewStyle().Foreground(muted),
		panel: lipgloss.NewStyle().
			Border(lipgloss.RoundedBorder()).
			BorderForeground(ld(lipgloss.Color("250"), lipgloss.Color("240"))).
			Padding(0, 1),
		selBg:    ld(lipgloss.Color("254"), lipgloss.Color("237")),
		up:       ld(lipgloss.Color("28"), lipgloss.Color("42")),
		degraded: ld(lipgloss.Color("136"), lipgloss.Color("220")),
		down:     ld(lipgloss.Color("160"), lipgloss.Color("203")),
		unknown:  muted,
	}
}

func (s styles) statusColor(st Status) color.Color {
	switch st {
	case StatusUp:
		return s.up
	case StatusDegraded:
		return s.degraded
	case StatusDown:
		return s.down
	default:
		return s.unknown
	}
}

func (m model) View() tea.View {
	v := tea.NewView(m.render())
	v.AltScreen = true
	v.WindowTitle = "Service Dashboard"
	return v
}

func (m model) render() string {
	if m.width == 0 || m.height == 0 {
		return "" // waiting for the first WindowSizeMsg
	}
	if m.width < minWidth || m.height < minHeight {
		msg := fmt.Sprintf("Terminal too small (%d×%d).\nNeed at least %d×%d.\n\nq to quit",
			m.width, m.height, minWidth, minHeight)
		return lipgloss.Place(m.width, m.height, lipgloss.Center, lipgloss.Center,
			m.styles.muted.Render(msg))
	}

	var body string
	if len(m.services) == 0 {
		body = lipgloss.Place(m.width, m.bodyHeight(), lipgloss.Center, lipgloss.Center,
			m.styles.muted.Render("No services found in "+m.source))
	} else {
		listW := m.listWidth()
		body = lipgloss.JoinHorizontal(lipgloss.Top,
			m.renderList(listW, m.bodyHeight()),
			m.renderDetails(m.width-listW, m.bodyHeight()),
		)
	}

	return lipgloss.JoinVertical(lipgloss.Left, m.renderHeader(), body, m.renderFooter())
}

// listWidth sizes the list to its longest name, within sensible bounds.
func (m model) listWidth() int {
	longest := 0
	for _, s := range m.services {
		longest = max(longest, lipgloss.Width(s.Name))
	}
	want := panelChromeW + 2 + longest + 1 + statusColWidth
	upper := min(m.width-minDetailWidth, max(minListWidth, m.width/2))
	return max(minListWidth, min(want, upper))
}

func (m model) renderHeader() string {
	left := m.styles.title.Render("Services") + m.styles.muted.Render("  "+m.source)

	var counts [4]int
	for _, s := range m.services {
		counts[s.Status]++
	}
	var parts []string
	for _, st := range []Status{StatusUp, StatusDegraded, StatusDown, StatusUnknown} {
		if st == StatusUnknown && counts[st] == 0 {
			continue
		}
		parts = append(parts, lipgloss.NewStyle().
			Foreground(m.styles.statusColor(st)).
			Render(fmt.Sprintf("%s %d %s", st.Symbol(), counts[st], st)))
	}
	return spread(left, strings.Join(parts, "  "), m.width)
}

func (m model) renderFooter() string {
	help := m.styles.muted.Render("↑/↓ move · pgup/pgdn page · g/G first/last · q quit")
	pos := ""
	if n := len(m.services); n > 0 {
		pos = m.styles.muted.Render(fmt.Sprintf("%d/%d", m.cursor+1, n))
	}
	return spread(help, pos, m.width)
}

func (m model) renderList(w, h int) string {
	innerW := w - panelChromeW
	end := min(m.offset+m.listRows(), len(m.services))

	lines := make([]string, 0, end-m.offset)
	for i := m.offset; i < end; i++ {
		lines = append(lines, m.renderRow(m.services[i], i == m.cursor, innerW))
	}
	return m.styles.panel.Width(w).Height(h).Render(strings.Join(lines, "\n"))
}

func (m model) renderRow(s Service, selected bool, w int) string {
	base := lipgloss.NewStyle()
	marker := "  "
	if selected {
		base = base.Background(m.styles.selBg).Bold(true)
		marker = "▸ "
	}
	nameW := max(1, w-len(marker)-1-statusColWidth)

	// Pad by hand so the selection background covers the whole row.
	name := padRight(truncate(s.Name, nameW), nameW)
	status := padRight(truncate(s.Label(), statusColWidth), statusColWidth)

	return base.Render(marker+name+" ") +
		base.Foreground(m.styles.statusColor(s.Status)).Render(status)
}

func (m model) renderDetails(w, h int) string {
	const labelW = 13
	innerW := w - panelChromeW
	innerH := h - panelChromeH
	valueW := innerW - labelW
	s := m.services[m.cursor]
	st := m.styles

	statusText := s.Label()
	if s.Status == StatusUnknown {
		statusText = fmt.Sprintf("? unknown status %q", s.StatusRaw)
	}

	lines := []string{
		st.title.Render(truncate(s.Name, innerW)),
		lipgloss.NewStyle().Bold(true).Foreground(st.statusColor(s.Status)).
			Render(truncate(statusText, innerW)),
		"",
	}
	field := func(label, value string) {
		lines = append(lines, st.muted.Render(padRight(label, labelW))+truncate(value, valueW))
	}

	field("Region", orDash(s.Region))
	field("Latency", formatLatency(s.LatencyMS))
	field("Version", orDash(s.Version))
	switch {
	case !s.LastDeploy.IsZero():
		field("Last deploy", s.LastDeploy.UTC().Format("2006-01-02 15:04 UTC"))
		lines = append(lines, strings.Repeat(" ", labelW)+
			st.muted.Render(truncate(relativeTime(time.Now(), s.LastDeploy), valueW)))
	case s.LastDeployRaw != "":
		field("Last deploy", s.LastDeployRaw+" (unparsed)")
	default:
		field("Last deploy", "—")
	}

	if len(lines) > innerH {
		lines = lines[:innerH]
	}
	return st.panel.Width(w).Height(h).Render(strings.Join(lines, "\n"))
}

// spread lays out left and right on one line of the given width, giving left priority.
func spread(left, right string, width int) string {
	gap := width - lipgloss.Width(left) - lipgloss.Width(right)
	if gap < 2 {
		return truncate(left, width)
	}
	return left + strings.Repeat(" ", gap) + right
}

func truncate(s string, w int) string {
	if w <= 0 {
		return ""
	}
	return ansi.Truncate(s, w, "…")
}

func padRight(s string, w int) string {
	return s + strings.Repeat(" ", max(0, w-lipgloss.Width(s)))
}

func orDash(s string) string {
	if s == "" {
		return "—"
	}
	return s
}

func formatLatency(ms *int) string {
	if ms == nil {
		return "—"
	}
	return fmt.Sprintf("%d ms", *ms)
}

func relativeTime(now, t time.Time) string {
	d := now.Sub(t)
	future := d < 0
	if future {
		d = -d
	}
	const day = 24 * time.Hour
	var s string
	switch {
	case d < time.Minute:
		return "just now"
	case d < time.Hour:
		s = plural(int(d/time.Minute), "minute")
	case d < day:
		s = plural(int(d/time.Hour), "hour")
	case d < 30*day:
		s = plural(int(d/day), "day")
	case d < 365*day:
		s = plural(int(d/(30*day)), "month")
	default:
		s = plural(int(d/(365*day)), "year")
	}
	if future {
		return "in " + s
	}
	return s + " ago"
}

func plural(n int, unit string) string {
	if n == 1 {
		return "1 " + unit
	}
	return fmt.Sprintf("%d %ss", n, unit)
}
```

File: services_test.go
```go
package main

import (
	"strings"
	"testing"
	"time"
)

func TestParseServices(t *testing.T) {
	data := []byte(`[
	  {"name": "api", "status": "UP", "region": "us-east-1", "latency_ms": 42,
	   "version": "1.0.0", "last_deploy": "2026-11-20T14:02:00Z"},
	  {"name": "odd", "status": "maintenance"},
	  {"name": "bad\u001b[2Jname", "status": "down", "last_deploy": "yesterday"}
	]`)
	got, err := parseServices(data, "services.json")
	if err != nil {
		t.Fatal(err)
	}
	if len(got) != 3 {
		t.Fatalf("got %d services, want 3", len(got))
	}
	if got[0].Status != StatusUp || got[0].LatencyMS == nil || *got[0].LatencyMS != 42 {
		t.Errorf("unexpected first service: %+v", got[0])
	}
	if want := time.Date(2026, 11, 20, 14, 2, 0, 0, time.UTC); !got[0].LastDeploy.Equal(want) {
		t.Errorf("LastDeploy = %v, want %v", got[0].LastDeploy, want)
	}
	if got[1].Status != StatusUnknown || got[1].Label() != "? maintenance" || got[1].LatencyMS != nil {
		t.Errorf("unexpected second service: %+v", got[1])
	}
	if strings.ContainsRune(got[2].Name, '\x1b') {
		t.Errorf("control characters not stripped: %q", got[2].Name)
	}
	if !got[2].LastDeploy.IsZero() || got[2].LastDeployRaw != "yesterday" {
		t.Errorf("unparseable date handled wrong: %+v", got[2])
	}
}

func TestParseServicesErrors(t *testing.T) {
	cases := map[string]string{
		"missing name": `[{"status": "up"}]`,
		"syntax":       "[\n  {\"name\": \"a\",}\n]",
		"not an array": `{"name": "a"}`,
		"bad latency":  `[{"name": "a", "latency_ms": "fast"}]`,
	}
	for name, input := range cases {
		t.Run(name, func(t *testing.T) {
			_, err := parseServices([]byte(input), "services.json")
			if err == nil {
				t.Fatal("expected an error")
			}
			if !strings.Contains(err.Error(), "services.json") {
				t.Errorf("error should name the file: %v", err)
			}
		})
	}

	_, err := parseServices([]byte("[\n  {\"name\": \"a\",}\n]"), "services.json")
	if err == nil || !strings.Contains(err.Error(), "services.json:2:") {
		t.Errorf("syntax error should point at line 2, got: %v", err)
	}
}

func TestRelativeTime(t *testing.T) {
	now := time.Date(2026, 11, 28, 12, 0, 0, 0, time.UTC)
	cases := []struct {
		t    time.Time
		want string
	}{
		{now.Add(-30 * time.Second), "just now"},
		{now.Add(-1 * time.Hour), "1 hour ago"},
		{now.Add(-8 * 24 * time.Hour), "8 days ago"},
		{now.Add(2 * time.Hour), "in 2 hours"},
	}
	for _, c := range cases {
		if got := relativeTime(now, c.t); got != c.want {
			t.Errorf("relativeTime(%v) = %q, want %q", c.t, got, c.want)
		}
	}
}
```

The dashboard shows the services in a list on the left and the selected service's details on the right, with up in green, degraded in yellow and down in red. `go mod tidy` will fill in the rest of go.mod and create go.sum. `go test` runs tests for loading the file.

**Loading the file:**
- **Errors:** If `services.json` is malformed, the program stops before opening the dashboard and prints an error with the line and column, like `services.json:2:19: invalid JSON: …`. A service with no name is also an error.
- **Odd values:** An unrecognized status is shown in gray as `? <value>`. A missing field shows `—`. A `last_deploy` it can't read is shown as written.
- **Cleanup:** Control characters and escape sequences in the file are removed, so a bad value can't scramble the terminal.

**Display:**
- **Shapes:** Each status also has its own symbol (● up, ▲ degraded, ✕ down), so it can be read without color.
- **Header and footer:** The header counts services by status. The footer shows your position, like `3/8`.
- **Last deploy:** It shows the date in UTC plus how long ago it was, e.g. "8 days ago". That relative time is worked out when the screen redraws, so it can be out of date after the dashboard sits open for a long time.
- **Light and dark:** Colors adapt to light or dark terminal backgrounds.
- **Size:** Long names are cut off with `…`. The list scrolls when there are more services than fit. Below 64×7 the dashboard shows a "terminal too small" message instead of a broken layout.

**Keys:** ↑/↓ or j/k move the selection, PgUp/PgDn jump a page, g/G or Home/End go to the first or last service, and q, Esc or Ctrl+C quit.
