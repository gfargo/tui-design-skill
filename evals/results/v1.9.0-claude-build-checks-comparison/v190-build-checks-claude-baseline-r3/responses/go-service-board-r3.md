I couldn't compile or run this here because I only had read and search tools, not a shell. Please check it with `go mod tidy && go build && go test ./...`. It uses the Bubble Tea v2 (`charm.land/bubbletea/v2`) and Lip Gloss v2 (`charm.land/lipgloss/v2`) APIs.

File: go.mod
```go
module servicedash

go 1.24
```

File: main.go
```go
// Command servicedash is a terminal dashboard that shows service health
// from a JSON file.
//
// Usage:
//
//	servicedash services.json
package main

import (
	"fmt"
	"os"
	"path/filepath"
	"time"

	tea "charm.land/bubbletea/v2"
)

const usage = `Usage: %s <services.json>

Shows a dashboard of the services listed in the given JSON file.

Keys:
  up/down, k/j     move selection
  pgup/pgdown      move one page
  home/end, g/G    jump to first/last
  r                reload the file
  q, esc, ctrl+c   quit
`

func main() {
	os.Exit(run(os.Args[1:]))
}

func run(args []string) int {
	prog := filepath.Base(os.Args[0])

	if len(args) == 1 && (args[0] == "-h" || args[0] == "--help") {
		fmt.Printf(usage, prog)
		return 0
	}
	if len(args) != 1 {
		fmt.Fprintf(os.Stderr, usage, prog)
		return 2
	}

	path := args[0]
	services, err := loadServices(path)
	if err != nil {
		fmt.Fprintf(os.Stderr, "%s: %v\n", prog, err)
		return 1
	}

	m := newModel(path, services, time.Now)
	if _, err := tea.NewProgram(m).Run(); err != nil {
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
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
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

// rawService mirrors one entry of services.json. Unknown fields are ignored
// so the file format can grow without breaking the dashboard.
type rawService struct {
	Name       string   `json:"name"`
	Status     string   `json:"status"`
	Region     string   `json:"region"`
	LatencyMS  *float64 `json:"latency_ms"`
	Version    string   `json:"version"`
	LastDeploy string   `json:"last_deploy"`
}

// Service is a validated, display-safe service entry.
type Service struct {
	Name          string
	Status        Status
	RawStatus     string
	Region        string
	LatencyMS     *float64  // nil when missing or invalid
	Version       string
	LastDeploy    time.Time // zero when missing or unparseable
	LastDeployRaw string
}

func loadServices(path string) ([]Service, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err // *PathError already includes the path
	}
	services, err := parseServices(data)
	if err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	return services, nil
}

func parseServices(data []byte) ([]Service, error) {
	data = bytes.TrimPrefix(data, []byte("\xef\xbb\xbf")) // tolerate a UTF-8 BOM
	if len(bytes.TrimSpace(data)) == 0 {
		return nil, errors.New("file is empty; expected a JSON array of services")
	}

	var raw []rawService
	if err := json.Unmarshal(data, &raw); err != nil {
		return nil, describeJSONError(data, err)
	}

	services := make([]Service, 0, len(raw))
	for i, r := range raw {
		svc := Service{
			Name:          sanitize(r.Name),
			Status:        parseStatus(r.Status),
			RawStatus:     sanitize(r.Status),
			Region:        sanitize(r.Region),
			LatencyMS:     r.LatencyMS,
			Version:       sanitize(r.Version),
			LastDeployRaw: sanitize(r.LastDeploy),
		}
		if svc.Name == "" {
			svc.Name = fmt.Sprintf("(unnamed #%d)", i+1)
		}
		if svc.LatencyMS != nil && *svc.LatencyMS < 0 {
			svc.LatencyMS = nil
		}
		if t, err := time.Parse(time.RFC3339, svc.LastDeployRaw); err == nil {
			svc.LastDeploy = t
		}
		services = append(services, svc)
	}
	return services, nil
}

func describeJSONError(data []byte, err error) error {
	var syn *json.SyntaxError
	var typ *json.UnmarshalTypeError
	switch {
	case errors.As(err, &syn):
		line, col := lineCol(data, syn.Offset)
		return fmt.Errorf("invalid JSON at line %d, column %d: %v", line, col, err)
	case errors.As(err, &typ) && typ.Field == "":
		return fmt.Errorf("expected a JSON array of service objects, got JSON %s", typ.Value)
	case errors.As(err, &typ):
		return fmt.Errorf("field %q has the wrong type: expected %v, got JSON %s", typ.Field, typ.Type, typ.Value)
	default:
		return fmt.Errorf("invalid JSON: %w", err)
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

// sanitize trims whitespace and strips control characters (including ANSI
// escape sequences' ESC byte) and bidi overrides so file contents can't
// corrupt the terminal or the layout.
func sanitize(s string) string {
	return strings.Map(func(r rune) rune {
		if unicode.IsControl(r) || unicode.Is(unicode.Bidi_Control, r) {
			return -1
		}
		return r
	}, strings.TrimSpace(s))
}
```

File: model.go
```go
package main

import (
	"fmt"
	"math"
	"strings"
	"time"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
	"github.com/charmbracelet/x/ansi"
)

const (
	minWidth    = 56
	minHeight   = 10
	headerH     = 1
	footerH     = 1
	panelFrameW = 4  // border (2) + horizontal padding (2)
	panelFrameH = 2  // border (2)
	statusW     = 10 // "● degraded"
	maxNameW    = 32
	labelW      = 13
)

// Basic ANSI colors follow the user's terminal theme, so they stay readable
// on both light and dark backgrounds.
var (
	colorUp       = lipgloss.Color("2")
	colorDegraded = lipgloss.Color("3")
	colorDown     = lipgloss.Color("1")
	colorMuted    = lipgloss.Color("8")
	colorAccent   = lipgloss.Color("6")

	upStyle       = lipgloss.NewStyle().Foreground(colorUp)
	degradedStyle = lipgloss.NewStyle().Foreground(colorDegraded)
	downStyle     = lipgloss.NewStyle().Foreground(colorDown)
	unknownStyle  = lipgloss.NewStyle().Foreground(colorMuted)

	titleStyle    = lipgloss.NewStyle().Bold(true)
	faintStyle    = lipgloss.NewStyle().Faint(true)
	selectedStyle = lipgloss.NewStyle().Bold(true).Foreground(colorAccent)
	errorStyle    = lipgloss.NewStyle().Foreground(colorDown)
	panelStyle    = lipgloss.NewStyle().
			Border(lipgloss.RoundedBorder()).
			BorderForeground(colorMuted).
			Padding(0, 1)
)

type tickMsg time.Time

type reloadedMsg struct {
	services []Service
	err      error
}

func tick() tea.Cmd {
	return tea.Tick(time.Minute, func(t time.Time) tea.Msg { return tickMsg(t) })
}

func reloadCmd(path string) tea.Cmd {
	return func() tea.Msg {
		services, err := loadServices(path)
		return reloadedMsg{services: services, err: err}
	}
}

type model struct {
	path      string
	services  []Service
	cursor    int
	offset    int
	width     int
	height    int
	notice    string
	noticeErr bool
	now       func() time.Time
}

func newModel(path string, services []Service, now func() time.Time) model {
	m := model{path: sanitize(path), services: services, now: now}
	m.clamp()
	return m
}

func (m model) Init() tea.Cmd {
	// Periodic tick keeps the "x ago" timestamps fresh.
	return tick()
}

func (m model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	var cmd tea.Cmd

	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = msg.Width, msg.Height

	case tickMsg:
		cmd = tick()

	case reloadedMsg:
		if msg.err != nil {
			m.notice = "Reload failed: " + strings.ReplaceAll(msg.err.Error(), "\n", " ")
			m.noticeErr = true
			break
		}
		selected := ""
		if m.cursor < len(m.services) {
			selected = m.services[m.cursor].Name
		}
		m.services = msg.services
		m.cursor = 0
		for i, s := range m.services {
			if s.Name == selected {
				m.cursor = i
				break
			}
		}
		m.notice = fmt.Sprintf("Reloaded %d services", len(m.services))
		m.noticeErr = false

	case tea.KeyPressMsg:
		m.notice = ""
		switch msg.String() {
		case "ctrl+c", "q", "esc":
			return m, tea.Quit
		case "up", "k":
			m.cursor--
		case "down", "j":
			m.cursor++
		case "pgup":
			m.cursor -= m.listRows()
		case "pgdown":
			m.cursor += m.listRows()
		case "home", "g":
			m.cursor = 0
		case "end", "G", "shift+g":
			m.cursor = len(m.services) - 1
		case "r":
			cmd = reloadCmd(m.path)
		}
	}

	m.clamp()
	return m, cmd
}

func (m model) View() tea.View {
	v := tea.NewView(m.render())
	v.AltScreen = true
	return v
}

// listRows is the number of service rows visible in the list panel.
func (m model) listRows() int {
	return max(1, m.height-headerH-footerH-panelFrameH-1) // -1 for panel title
}

// clamp keeps the cursor in range and the scroll offset showing the cursor.
func (m *model) clamp() {
	n := len(m.services)
	if n == 0 {
		m.cursor, m.offset = 0, 0
		return
	}
	m.cursor = max(0, min(m.cursor, n-1))
	rows := m.listRows()
	if m.cursor < m.offset {
		m.offset = m.cursor
	}
	if m.cursor >= m.offset+rows {
		m.offset = m.cursor - rows + 1
	}
	m.offset = max(0, min(m.offset, n-rows))
}

type layout struct {
	leftInner  int
	rightInner int
	innerH     int
	nameW      int
}

func (m model) layout() layout {
	avail := m.width - 2*panelFrameW
	nameW := 8
	for _, s := range m.services {
		nameW = max(nameW, ansi.StringWidth(s.Name))
	}
	nameW = min(nameW, maxNameW)
	left := min(2+nameW+2+statusW, avail/2)
	return layout{
		leftInner:  left,
		rightInner: avail - left,
		innerH:     m.height - headerH - footerH - panelFrameH,
		nameW:      max(1, left-2-2-statusW),
	}
}

func (m model) render() string {
	if m.width <= 0 || m.height <= 0 {
		return ""
	}
	if m.width < minWidth || m.height < minHeight {
		return fitBlock([]string{
			titleStyle.Render("Terminal too small"),
			fmt.Sprintf("Have %d×%d, need at least %d×%d.", m.width, m.height, minWidth, minHeight),
			faintStyle.Render("Resize the window or press q to quit."),
		}, m.width, m.height)
	}

	l := m.layout()
	left := panelStyle.Render(fitBlock(m.listLines(l), l.leftInner, l.innerH))
	right := panelStyle.Render(fitBlock(m.detailLines(l), l.rightInner, l.innerH))
	body := lipgloss.JoinHorizontal(lipgloss.Top, left, right)

	return strings.Join([]string{m.header(), body, m.footer()}, "\n")
}

func (m model) header() string {
	var counts [4]int
	for _, s := range m.services {
		counts[s.Status]++
	}
	sep := faintStyle.Render(" · ")
	parts := []string{
		faintStyle.Render(fmt.Sprintf("%d services", len(m.services))),
		upStyle.Render(fmt.Sprintf("%d up", counts[StatusUp])),
		degradedStyle.Render(fmt.Sprintf("%d degraded", counts[StatusDegraded])),
		downStyle.Render(fmt.Sprintf("%d down", counts[StatusDown])),
	}
	if counts[StatusUnknown] > 0 {
		parts = append(parts, unknownStyle.Render(fmt.Sprintf("%d unknown", counts[StatusUnknown])))
	}
	summary := strings.Join(parts, sep)

	title := titleStyle.Render("Service Dashboard")
	for _, candidate := range []string{title + faintStyle.Render("  "+m.path), title} {
		gap := m.width - ansi.StringWidth(candidate) - ansi.StringWidth(summary)
		if gap >= 2 {
			return candidate + strings.Repeat(" ", gap) + summary
		}
	}
	return fitLine(summary, m.width)
}

func (m model) footer() string {
	if m.notice != "" {
		style := faintStyle
		if m.noticeErr {
			style = errorStyle
		}
		return fitLine(style.Render(m.notice), m.width)
	}
	return fitLine(faintStyle.Render("↑/↓ move · pgup/pgdn page · home/end jump · r reload · q quit"), m.width)
}

func (m model) listLines(l layout) []string {
	n := len(m.services)
	rows := l.innerH - 1

	title := "Services"
	if n > rows {
		title = fmt.Sprintf("Services %d–%d of %d", m.offset+1, min(m.offset+rows, n), n)
	}
	lines := []string{titleStyle.Render(title)}

	if n == 0 {
		return append(lines, faintStyle.Render("No services in file"))
	}
	for i := m.offset; i < n && i < m.offset+rows; i++ {
		lines = append(lines, m.row(i, l.nameW))
	}
	return lines
}

func (m model) row(i, nameW int) string {
	s := m.services[i]
	name := padRight(ansi.Truncate(s.Name, nameW, "…"), nameW)
	marker := "  "
	if i == m.cursor {
		marker = selectedStyle.Render("▸ ")
		name = selectedStyle.Render(name)
	}
	return marker + name + "  " + statusBadge(s.Status)
}

func (m model) detailLines(l layout) []string {
	if len(m.services) == 0 {
		return []string{
			titleStyle.Render("Details"),
			"",
			faintStyle.Render("Add services to " + m.path + " and press r to reload."),
		}
	}

	s := m.services[m.cursor]
	field := func(label, value string) string {
		return faintStyle.Render(padRight(label, labelW)) + value
	}
	return []string{
		titleStyle.Render(ansi.Truncate(s.Name, l.rightInner, "…")),
		"",
		field("Status", statusDetail(s)),
		field("Region", orDash(s.Region)),
		field("Latency", formatLatency(s)),
		field("Version", orDash(s.Version)),
		field("Last deploy", formatDeploy(s, m.now())),
	}
}

func statusStyle(s Status) lipgloss.Style {
	switch s {
	case StatusUp:
		return upStyle
	case StatusDegraded:
		return degradedStyle
	case StatusDown:
		return downStyle
	default:
		return unknownStyle
	}
}

// statusBadge pairs color with a symbol and word, so status is readable
// without relying on color alone.
func statusBadge(s Status) string {
	symbol := "●"
	if s == StatusUnknown {
		symbol = "?"
	}
	return statusStyle(s).Render(symbol + " " + s.String())
}

func statusDetail(s Service) string {
	badge := statusBadge(s.Status)
	if s.Status != StatusUnknown {
		return badge
	}
	if s.RawStatus == "" {
		return badge + faintStyle.Render(" (missing)")
	}
	return badge + faintStyle.Render(fmt.Sprintf(" (%q)", s.RawStatus))
}

func formatLatency(s Service) string {
	if s.LatencyMS == nil {
		return "—"
	}
	v := *s.LatencyMS
	if s.Status == StatusDown && v == 0 {
		return "—" + faintStyle.Render(" (no response)")
	}
	if v == math.Trunc(v) {
		return fmt.Sprintf("%.0f ms", v)
	}
	return fmt.Sprintf("%.1f ms", v)
}

func formatDeploy(s Service, now time.Time) string {
	if s.LastDeployRaw == "" {
		return "—"
	}
	if s.LastDeploy.IsZero() {
		return s.LastDeployRaw + faintStyle.Render(" (unrecognized format)")
	}
	return s.LastDeploy.UTC().Format("2006-01-02 15:04 UTC") +
		faintStyle.Render("  ("+relative(s.LastDeploy, now)+")")
}

func relative(t, now time.Time) string {
	d := now.Sub(t)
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

func orDash(s string) string {
	if s == "" {
		return "—"
	}
	return s
}

func padRight(s string, w int) string {
	if n := w - ansi.StringWidth(s); n > 0 {
		return s + strings.Repeat(" ", n)
	}
	return s
}

func fitLine(s string, w int) string {
	return padRight(ansi.Truncate(s, w, "…"), w)
}

// fitBlock returns exactly h lines, each exactly w cells wide, so panel
// sizes never depend on content.
func fitBlock(lines []string, w, h int) string {
	if w <= 0 || h <= 0 {
		return ""
	}
	out := make([]string, h)
	for i := range out {
		line := ""
		if i < len(lines) {
			line = lines[i]
		}
		out[i] = fitLine(line, w)
	}
	return strings.Join(out, "\n")
}
```

File: services_test.go
```go
package main

import (
	"strings"
	"testing"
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
	svcs, err := parseServices([]byte(sampleJSON))
	if err != nil {
		t.Fatal(err)
	}
	if len(svcs) != 8 {
		t.Fatalf("got %d services, want 8", len(svcs))
	}
	if svcs[2].Status != StatusDegraded || svcs[4].Status != StatusDown || svcs[0].Status != StatusUp {
		t.Errorf("unexpected statuses: %v %v %v", svcs[0].Status, svcs[2].Status, svcs[4].Status)
	}
	if svcs[0].LastDeploy.IsZero() {
		t.Error("last_deploy not parsed")
	}
}

func TestParseLenient(t *testing.T) {
	svcs, err := parseServices([]byte(`[{"name":"x\u001b[31m","status":" UP ","extra":1},{"status":"maintenance"},null]`))
	if err != nil {
		t.Fatal(err)
	}
	if svcs[0].Name != "x[31m" {
		t.Errorf("control chars not stripped: %q", svcs[0].Name)
	}
	if svcs[0].Status != StatusUp {
		t.Errorf("status not normalized: %v", svcs[0].Status)
	}
	if svcs[1].Status != StatusUnknown || !strings.HasPrefix(svcs[1].Name, "(unnamed") {
		t.Errorf("unexpected: %+v", svcs[1])
	}
	if len(svcs) != 3 {
		t.Errorf("got %d services, want 3", len(svcs))
	}
}

func TestParseErrors(t *testing.T) {
	for _, in := range []string{``, `   `, `{"name":"x"}`, `[{"name": }]`, `[{"latency_ms":"fast"}]`, `["a"]`} {
		if _, err := parseServices([]byte(in)); err == nil {
			t.Errorf("expected error for %q", in)
		}
	}
}
```

File: model_test.go
```go
package main

import (
	"strings"
	"testing"
	"time"

	tea "charm.land/bubbletea/v2"
	"github.com/charmbracelet/x/ansi"
)

func fixedNow() time.Time { return time.Date(2026, 11, 28, 12, 0, 0, 0, time.UTC) }

func sized(t *testing.T, svcs []Service, w, h int) model {
	t.Helper()
	m := newModel("services.json", svcs, fixedNow)
	updated, _ := m.Update(tea.WindowSizeMsg{Width: w, Height: h})
	return updated.(model)
}

func TestRenderFitsTerminal(t *testing.T) {
	svcs, err := parseServices([]byte(sampleJSON))
	if err != nil {
		t.Fatal(err)
	}
	for _, list := range [][]Service{svcs, nil} {
		for _, sz := range [][2]int{{1, 1}, {20, 5}, {55, 9}, {56, 10}, {80, 24}, {121, 37}, {300, 80}} {
			m := sized(t, list, sz[0], sz[1])
			lines := strings.Split(m.render(), "\n")
			if len(lines) > sz[1] {
				t.Errorf("%dx%d: %d lines exceed height", sz[0], sz[1], len(lines))
			}
			for i, line := range lines {
				if w := ansi.StringWidth(line); w > sz[0] {
					t.Errorf("%dx%d: line %d is %d wide", sz[0], sz[1], i, w)
				}
			}
		}
	}
}

func TestNavigationAndScrolling(t *testing.T) {
	svcs, _ := parseServices([]byte(sampleJSON))
	m := sized(t, svcs, 80, minHeight) // 5 visible rows

	press := func(code rune) {
		updated, _ := m.Update(tea.KeyPressMsg{Code: code})
		m = updated.(model)
	}

	press(tea.KeyUp)
	if m.cursor != 0 {
		t.Fatalf("cursor moved above top: %d", m.cursor)
	}
	press(tea.KeyEnd)
	if m.cursor != 7 {
		t.Fatalf("end: cursor = %d, want 7", m.cursor)
	}
	if m.cursor < m.offset || m.cursor >= m.offset+m.listRows() {
		t.Fatalf("cursor %d not visible (offset %d, rows %d)", m.cursor, m.offset, m.listRows())
	}
	press(tea.KeyDown)
	if m.cursor != 7 {
		t.Fatalf("cursor moved past end: %d", m.cursor)
	}
	press(tea.KeyHome)
	if m.cursor != 0 || m.offset != 0 {
		t.Fatalf("home: cursor %d offset %d", m.cursor, m.offset)
	}
}
```

File: README.md
````markdown
# servicedash

A terminal dashboard for service health, built with Bubble Tea v2 and Lip Gloss v2.

```sh
go mod tidy
go build -o servicedash .
./servicedash services.json
```

| Key              | Action              |
|------------------|---------------------|
| ↑/↓ or k/j       | Move selection      |
| PgUp/PgDn        | Move one page       |
| Home/End or g/G  | Jump to first/last  |
| r                | Reload the file     |
| q, Esc, Ctrl+C   | Quit                |

`services.json` must be a JSON array of objects with `name`, `status`
(`up`/`degraded`/`down`), `region`, `latency_ms`, `version` and
`last_deploy` (RFC 3339). Extra fields are ignored. Missing or unrecognized
values are shown as `—` or `unknown` instead of failing.
````

**How it handles problems:**
- **Bad input:** a missing file, invalid JSON (with line and column), a top-level object instead of an array, or a wrong field type each gives a clear error and a non-zero exit code before the UI starts. A missing argument prints usage and exits with code 2.
- **Messy data:** an unknown status shows as a gray `? unknown` with the raw value, a missing name becomes `(unnamed #N)`, and a bad timestamp is shown as written. Control characters and ANSI escapes are stripped from names and other text so they can't mess up the terminal.
- **Layout:** each panel is padded and cut to an exact size, so long names or values are shortened with `…` and never break the layout. If the list is taller than the window, it scrolls and the title shows a range like "Services 3–7 of 20". Below 56×10 the app asks you to resize instead of drawing a broken screen.
- **Colors:** the status colors use your terminal's own green, yellow and red, so they suit light and dark themes. Every status also has a symbol and a word, so it doesn't depend on color alone.
- **Things I added:** `r` reloads the file in the background and keeps your selection, deploy times show how long ago they were ("2d ago") and refresh every minute, and the header counts services by status.

**Versions:** `go.mod` has no `require` lines, so `go mod tidy` will add the latest Bubble Tea v2, Lip Gloss v2 and `charmbracelet/x/ansi` and write `go.sum`. Commit both files so your team builds with the same versions.
