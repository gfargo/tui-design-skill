I couldn't compile or run this. Go isn't available where I wrote it, so I checked it by reading only. It has no `require` lines in `go.mod` for that reason: `go mod tidy` will add the current Bubble Tea and Lip Gloss v2 versions itself. It uses the `charm.land/...` import paths that the stable v2 releases moved to, and the included tests check the layout as well as the JSON loading.

File: go.mod
```go
module servicedash

go 1.25.0
```

File: main.go
```go
// Command servicedash is a terminal dashboard that shows service health
// read from a JSON file.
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

func main() {
	os.Exit(run(os.Args[1:]))
}

func run(args []string) int {
	prog := filepath.Base(os.Args[0])

	if len(args) == 1 && (args[0] == "-h" || args[0] == "--help") {
		printUsage(prog)
		return 0
	}
	if len(args) != 1 {
		printUsage(prog)
		return 2
	}

	path := args[0]
	services, err := loadServices(path)
	if err != nil {
		fmt.Fprintf(os.Stderr, "%s: %v\n", prog, err)
		return 1
	}

	p := tea.NewProgram(newModel(path, services))
	if _, err := p.Run(); err != nil {
		fmt.Fprintf(os.Stderr, "%s: %v\n", prog, err)
		return 1
	}
	return 0
}

func printUsage(prog string) {
	fmt.Fprintf(os.Stderr, "usage: %s <services.json>\n\n", prog)
	fmt.Fprintln(os.Stderr, "Keys: ↑/↓ or k/j select, pgup/pgdn page, home/end jump, r reload, q quit")
}
```

File: service.go
```go
package main

import (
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

// maxFileSize guards against accidentally pointing the dashboard at a huge file.
const maxFileSize = 10 << 20 // 10 MiB

// Status is the normalized health state of a service.
type Status int

const (
	StatusUnknown Status = iota
	StatusUp
	StatusDegraded
	StatusDown
)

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

// Service is one validated, display-ready entry from services.json.
type Service struct {
	Name          string
	Status        Status
	RawStatus     string // original value, shown when Status is unknown
	Region        string
	LatencyMS     *float64 // nil when the field is missing or null
	Version       string
	LastDeploy    time.Time // zero when missing or unparseable
	LastDeployRaw string
}

// rawService mirrors the JSON shape. Unknown fields are ignored so the
// file can grow without breaking the dashboard.
type rawService struct {
	Name       string   `json:"name"`
	Status     string   `json:"status"`
	Region     string   `json:"region"`
	LatencyMS  *float64 `json:"latency_ms"`
	Version    string   `json:"version"`
	LastDeploy string   `json:"last_deploy"`
}

// loadServices reads and parses the services file at path.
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
		return nil, fmt.Errorf("%s is larger than %d MiB", path, maxFileSize>>20)
	}
	return parseServices(data, path)
}

// parseServices decodes services JSON. source is used only in error messages.
func parseServices(data []byte, source string) ([]Service, error) {
	if len(strings.TrimSpace(string(data))) == 0 {
		return nil, fmt.Errorf("%s is empty; expected a JSON array of services", source)
	}

	var raws []rawService
	if err := json.Unmarshal(data, &raws); err != nil {
		return nil, describeJSONError(err, data, source)
	}

	services := make([]Service, 0, len(raws))
	for _, r := range raws {
		s := Service{
			Name:          sanitize(r.Name),
			RawStatus:     sanitize(r.Status),
			Status:        parseStatus(r.Status),
			Region:        sanitize(r.Region),
			LatencyMS:     r.LatencyMS,
			Version:       sanitize(r.Version),
			LastDeployRaw: sanitize(r.LastDeploy),
		}
		if s.Name == "" {
			s.Name = "(unnamed)"
		}
		if s.LastDeployRaw != "" {
			if t, err := time.Parse(time.RFC3339, s.LastDeployRaw); err == nil {
				s.LastDeploy = t
			}
		}
		services = append(services, s)
	}
	return services, nil
}

func describeJSONError(err error, data []byte, source string) error {
	var syn *json.SyntaxError
	if errors.As(err, &syn) {
		line, col := lineCol(data, syn.Offset)
		return fmt.Errorf("%s: invalid JSON at line %d, column %d: %v", source, line, col, syn)
	}
	var typ *json.UnmarshalTypeError
	if errors.As(err, &typ) {
		line, col := lineCol(data, typ.Offset)
		if typ.Field == "" {
			return fmt.Errorf("%s: expected a JSON array of services, got %s (line %d, column %d)",
				source, typ.Value, line, col)
		}
		return fmt.Errorf("%s: field %q should be %s, got %s (line %d, column %d)",
			source, typ.Field, typ.Type, typ.Value, line, col)
	}
	return fmt.Errorf("%s: %w", source, err)
}

func lineCol(data []byte, offset int64) (line, col int) {
	if offset < 0 {
		offset = 0
	}
	if offset > int64(len(data)) {
		offset = int64(len(data))
	}
	line, col = 1, 1
	for _, c := range data[:offset] {
		if c == '\n' {
			line++
			col = 1
		} else {
			col++
		}
	}
	return line, col
}

// sanitize removes control and bidi-override characters so the file
// can't inject terminal escape sequences or garble the layout.
func sanitize(s string) string {
	s = strings.Map(func(r rune) rune {
		switch {
		case r == '\t' || r == '\n' || r == '\r':
			return ' '
		case unicode.IsControl(r), unicode.Is(unicode.Bidi_Control, r):
			return -1
		default:
			return r
		}
	}, s)
	return strings.TrimSpace(s)
}

// latencyText formats latency for display.
func (s Service) latencyText() string {
	if s.LatencyMS == nil {
		return "—"
	}
	v := *s.LatencyMS
	if v < 0 {
		return "invalid (" + strconv.FormatFloat(v, 'f', -1, 64) + ")"
	}
	if v == 0 && s.Status == StatusDown {
		return "— (no response)"
	}
	return strconv.FormatFloat(v, 'f', -1, 64) + " ms"
}

// humanizeSince renders t relative to now, e.g. "3d ago".
func humanizeSince(t, now time.Time) string {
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
		s = fmt.Sprintf("%dm", int(d/time.Minute))
	case d < 48*time.Hour:
		s = fmt.Sprintf("%dh", int(d/time.Hour))
	default:
		s = fmt.Sprintf("%dd", int(d/(24*time.Hour)))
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

// Basic ANSI colors follow the user's terminal theme, so the dashboard
// reads well on both light and dark backgrounds.
var (
	colorUp       = lipgloss.Color("2") // green
	colorDegraded = lipgloss.Color("3") // yellow
	colorDown     = lipgloss.Color("1") // red
	colorMuted    = lipgloss.Color("8") // bright black / gray
	colorAccent   = lipgloss.Color("6") // cyan

	titleStyle    = lipgloss.NewStyle().Bold(true).Foreground(colorAccent)
	faintStyle    = lipgloss.NewStyle().Faint(true)
	labelStyle    = lipgloss.NewStyle().Faint(true)
	selectedStyle = lipgloss.NewStyle().Bold(true).Foreground(colorAccent)
	cursorStyle   = lipgloss.NewStyle().Bold(true).Foreground(colorAccent)
	detailTitle   = lipgloss.NewStyle().Bold(true)
	errorStyle    = lipgloss.NewStyle().Foreground(colorDown)

	panelStyle = lipgloss.NewStyle().
			Border(lipgloss.RoundedBorder()).
			BorderForeground(colorMuted).
			Padding(0, 1)
)

// Panel frame: 1 border + 1 padding on each side horizontally, 1 border
// top and bottom.
const (
	panelFrameW = 4
	panelFrameH = 2
)

func statusStyle(s Status) lipgloss.Style {
	switch s {
	case StatusUp:
		return lipgloss.NewStyle().Foreground(colorUp)
	case StatusDegraded:
		return lipgloss.NewStyle().Foreground(colorDegraded).Bold(true)
	case StatusDown:
		return lipgloss.NewStyle().Foreground(colorDown).Bold(true)
	default:
		return lipgloss.NewStyle().Foreground(colorMuted)
	}
}
```

File: model.go
```go
package main

import (
	"fmt"
	"time"

	tea "charm.land/bubbletea/v2"
)

type model struct {
	path     string
	services []Service
	cursor   int
	offset   int // index of first visible row in the list
	width    int
	height   int

	notice    string
	noticeErr bool
}

type reloadedMsg struct {
	services []Service
	err      error
	at       time.Time
}

func newModel(path string, services []Service) model {
	return model{path: path, services: services}
}

func (m model) Init() tea.Cmd { return nil }

func (m model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = msg.Width, msg.Height
		m.ensureVisible()

	case tea.KeyPressMsg:
		switch msg.String() {
		case "q", "esc", "ctrl+c":
			return m, tea.Quit
		case "up", "k":
			m.move(-1)
		case "down", "j":
			m.move(1)
		case "pgup":
			m.move(-m.listRows())
		case "pgdown":
			m.move(m.listRows())
		case "home", "g":
			m.cursor = 0
			m.ensureVisible()
		case "end", "G":
			m.cursor = len(m.services) - 1
			m.ensureVisible()
		case "r":
			m.notice, m.noticeErr = "Reloading…", false
			return m, reloadCmd(m.path)
		}

	case reloadedMsg:
		if msg.err != nil {
			// Keep showing the last good data.
			m.notice, m.noticeErr = "Reload failed: "+msg.err.Error(), true
			return m, nil
		}
		m.applyReload(msg.services)
		m.notice = fmt.Sprintf("Reloaded %d services at %s", len(msg.services), msg.at.Format("15:04:05"))
		m.noticeErr = false
	}
	return m, nil
}

func (m model) View() tea.View {
	v := tea.NewView(m.render())
	v.AltScreen = true
	return v
}

func reloadCmd(path string) tea.Cmd {
	return func() tea.Msg {
		s, err := loadServices(path)
		return reloadedMsg{services: s, err: err, at: time.Now()}
	}
}

// applyReload swaps in new data, keeping the same service selected (by
// name) if it still exists.
func (m *model) applyReload(services []Service) {
	selected := ""
	if m.cursor >= 0 && m.cursor < len(m.services) {
		selected = m.services[m.cursor].Name
	}
	m.services = services
	for i, s := range services {
		if s.Name == selected {
			m.cursor = i
			break
		}
	}
	m.ensureVisible()
}

func (m *model) move(delta int) {
	m.cursor += delta
	m.ensureVisible()
}

// listRows is the number of service rows that fit in the list panel.
func (m model) listRows() int {
	return max(1, m.height-headerH-footerH-panelFrameH)
}

// ensureVisible clamps the cursor and scrolls so the cursor is on screen.
func (m *model) ensureVisible() {
	n := len(m.services)
	if n == 0 {
		m.cursor, m.offset = 0, 0
		return
	}
	m.cursor = min(max(m.cursor, 0), n-1)

	rows := m.listRows()
	if m.cursor < m.offset {
		m.offset = m.cursor
	}
	if m.cursor >= m.offset+rows {
		m.offset = m.cursor - rows + 1
	}
	m.offset = min(max(m.offset, 0), max(0, n-rows))
}
```

File: view.go
```go
package main

import (
	"fmt"
	"strings"
	"time"

	"charm.land/lipgloss/v2"
)

const (
	headerH = 1
	footerH = 1

	minWidth  = 60
	minHeight = 8

	cursorW      = 2  // "▸ "
	statusColW   = 10 // "● degraded"
	minListInner = cursorW + 8 + 1 + statusColW
	labelW       = 13
)

func (m model) render() string {
	if m.width <= 0 || m.height <= 0 {
		return "" // waiting for the first WindowSizeMsg
	}
	if m.width < minWidth || m.height < minHeight {
		msg := fmt.Sprintf("Terminal too small (%d×%d).\nNeed at least %d×%d.", m.width, m.height, minWidth, minHeight)
		msg = lipgloss.NewStyle().MaxWidth(m.width).Render(msg)
		return lipgloss.Place(m.width, m.height, lipgloss.Center, lipgloss.Center, msg)
	}

	innerH := m.height - headerH - footerH - panelFrameH
	listW := m.listInnerWidth()
	detailW := m.width - (listW + panelFrameW) - panelFrameW

	body := lipgloss.JoinHorizontal(lipgloss.Top,
		panel(m.renderList(listW, innerH), listW, innerH),
		panel(m.renderDetails(detailW, time.Now()), detailW, innerH),
	)
	return lipgloss.JoinVertical(lipgloss.Left, m.renderHeader(), body, m.renderFooter())
}

// panel draws content in a bordered box whose content area is exactly
// w×h. The sizing is done on a style with no border or padding, so the
// result doesn't depend on how Width interacts with frames.
func panel(content string, w, h int) string {
	inner := lipgloss.NewStyle().
		Width(w).MaxWidth(w).
		Height(h).MaxHeight(h).
		Render(content)
	return panelStyle.Render(inner)
}

// listInnerWidth sizes the list to its longest name, between a minimum
// and about 40% of the screen.
func (m model) listInnerWidth() int {
	longest := 4
	for _, s := range m.services {
		longest = max(longest, lipgloss.Width(s.Name))
	}
	want := cursorW + longest + 1 + statusColW
	limit := max(minListInner, m.width*2/5-panelFrameW)
	return min(max(want, minListInner), limit)
}

func (m model) renderHeader() string {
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
	parts := []string{
		titleStyle.Render("Services"),
		fmt.Sprintf("%d total", len(m.services)),
		statusStyle(StatusUp).Render(fmt.Sprintf("%d up", up)),
		statusStyle(StatusDegraded).Render(fmt.Sprintf("%d degraded", degraded)),
		statusStyle(StatusDown).Render(fmt.Sprintf("%d down", down)),
	}
	if unknown > 0 {
		parts = append(parts, statusStyle(StatusUnknown).Render(fmt.Sprintf("%d unknown", unknown)))
	}
	parts = append(parts, faintStyle.Render(sanitize(m.path)))
	return lipgloss.NewStyle().MaxWidth(m.width).Render(strings.Join(parts, "  "))
}

func (m model) renderFooter() string {
	left := faintStyle.Render("↑/↓ select • pgup/pgdn page • r reload • q quit")

	var right string
	switch {
	case m.notice != "" && m.noticeErr:
		right = errorStyle.Render(m.notice)
	case m.notice != "":
		right = faintStyle.Render(m.notice)
	case len(m.services) > 0:
		right = faintStyle.Render(fmt.Sprintf("%d/%d", m.cursor+1, len(m.services)))
	}

	gap := m.width - lipgloss.Width(left) - lipgloss.Width(right)
	var line string
	if gap >= 1 {
		line = left + strings.Repeat(" ", gap) + right
	} else if right != "" {
		// When space is short, show the notice/position instead of the help.
		line = right
	} else {
		line = left
	}
	return lipgloss.NewStyle().MaxWidth(m.width).Render(line)
}

func (m model) renderList(w, h int) string {
	if len(m.services) == 0 {
		return faintStyle.Render("No services in file.")
	}
	nameW := w - cursorW - 1 - statusColW
	end := min(m.offset+h, len(m.services))

	rows := make([]string, 0, end-m.offset)
	for i := m.offset; i < end; i++ {
		s := m.services[i]
		cursor := strings.Repeat(" ", cursorW)
		nameStyle := lipgloss.NewStyle()
		if i == m.cursor {
			cursor = cursorStyle.Render("▸ ")
			nameStyle = selectedStyle
		}
		name := nameStyle.Render(padRight(truncate(s.Name, nameW), nameW))
		badge := statusStyle(s.Status).Render(padRight("● "+s.Status.String(), statusColW))
		rows = append(rows, cursor+name+" "+badge)
	}
	return strings.Join(rows, "\n")
}

func (m model) renderDetails(w int, now time.Time) string {
	if len(m.services) == 0 {
		return faintStyle.Render("No service selected.")
	}
	s := m.services[m.cursor]
	valW := max(1, w-labelW)

	status := "● " + s.Status.String()
	if s.Status == StatusUnknown && s.RawStatus != "" {
		status += fmt.Sprintf(" (%q)", s.RawStatus)
	}

	lines := []string{
		detailTitle.Render(truncate(s.Name, w)),
		statusStyle(s.Status).Render(truncate(status, w)),
		"",
	}
	field := func(label, value string) {
		lines = append(lines, labelStyle.Render(padRight(label, labelW))+truncate(value, valW))
	}

	field("Region", orDash(s.Region))
	field("Latency", s.latencyText())
	field("Version", orDash(s.Version))
	switch {
	case !s.LastDeploy.IsZero():
		field("Last deploy", s.LastDeploy.UTC().Format("2006-01-02 15:04 MST"))
		lines = append(lines, strings.Repeat(" ", labelW)+faintStyle.Render(truncate(humanizeSince(s.LastDeploy, now), valW)))
	case s.LastDeployRaw != "":
		field("Last deploy", s.LastDeployRaw+" (unrecognized format)")
	default:
		field("Last deploy", "—")
	}
	return strings.Join(lines, "\n")
}

func orDash(s string) string {
	if s == "" {
		return "—"
	}
	return s
}

// truncate shortens plain text s to at most w cells, adding an ellipsis.
func truncate(s string, w int) string {
	if w <= 0 {
		return ""
	}
	if lipgloss.Width(s) <= w {
		return s
	}
	var b strings.Builder
	cur := 0
	for _, r := range s {
		rw := lipgloss.Width(string(r))
		if cur+rw > w-1 {
			break
		}
		b.WriteRune(r)
		cur += rw
	}
	return b.String() + "…"
}

func padRight(s string, w int) string {
	if gap := w - lipgloss.Width(s); gap > 0 {
		return s + strings.Repeat(" ", gap)
	}
	return s
}
```

File: service_test.go
```go
package main

import (
	"strings"
	"testing"
	"time"
)

const sample = `[
  {"name": "api-gateway", "status": "up", "region": "us-east-1", "latency_ms": 42, "version": "2.14.1", "last_deploy": "2026-11-20T14:02:00Z"},
  {"name": "billing-worker", "status": "Degraded", "region": "eu-west-1", "latency_ms": 870, "version": "3.2.7", "last_deploy": "2026-11-25T22:15:00Z", "extra": true},
  {"name": "notifications", "status": "down", "region": "eu-west-1", "latency_ms": 0, "version": "5.0.2", "last_deploy": "not-a-date"},
  {"status": "maintenance"}
]`

func TestParseServices(t *testing.T) {
	got, err := parseServices([]byte(sample), "test")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if len(got) != 4 {
		t.Fatalf("got %d services, want 4", len(got))
	}
	if got[0].Status != StatusUp || got[1].Status != StatusDegraded || got[2].Status != StatusDown {
		t.Errorf("unexpected statuses: %v %v %v", got[0].Status, got[1].Status, got[2].Status)
	}
	if got[3].Status != StatusUnknown || got[3].RawStatus != "maintenance" || got[3].Name != "(unnamed)" {
		t.Errorf("unexpected unknown entry: %+v", got[3])
	}
	if got[0].LastDeploy.IsZero() {
		t.Error("expected last_deploy to parse")
	}
	if !got[2].LastDeploy.IsZero() || got[2].LastDeployRaw != "not-a-date" {
		t.Errorf("expected unparsed last_deploy to be kept raw: %+v", got[2])
	}
	if got[2].latencyText() != "— (no response)" {
		t.Errorf("down latency text = %q", got[2].latencyText())
	}
	if got[3].latencyText() != "—" {
		t.Errorf("missing latency text = %q", got[3].latencyText())
	}
}

func TestParseErrors(t *testing.T) {
	cases := map[string]string{
		"empty":      "  ",
		"syntax":     "[\n  {\"name\": \"a\",}\n]",
		"not array":  `{"name": "a"}`,
		"wrong type": `[{"name": "a", "latency_ms": "fast"}]`,
	}
	for name, in := range cases {
		t.Run(name, func(t *testing.T) {
			_, err := parseServices([]byte(in), "services.json")
			if err == nil {
				t.Fatal("expected error")
			}
			if !strings.Contains(err.Error(), "services.json") {
				t.Errorf("error should name the file: %v", err)
			}
		})
	}
}

func TestSyntaxErrorLine(t *testing.T) {
	_, err := parseServices([]byte("[\n  {\"name\": \"a\",}\n]"), "f")
	if err == nil || !strings.Contains(err.Error(), "line 2") {
		t.Fatalf("expected line 2 in error, got %v", err)
	}
}

func TestSanitize(t *testing.T) {
	if got := sanitize("\x1b[31mevil\x07\u202e"); got != "[31mevil" {
		t.Errorf("sanitize = %q", got)
	}
}

func TestHumanizeSince(t *testing.T) {
	now := time.Date(2026, 11, 28, 12, 0, 0, 0, time.UTC)
	cases := map[time.Duration]string{
		30 * time.Second: "just now",
		5 * time.Minute:  "5m ago",
		3 * time.Hour:    "3h ago",
		72 * time.Hour:   "3d ago",
		-2 * time.Hour:   "in 2h",
	}
	for d, want := range cases {
		if got := humanizeSince(now.Add(-d), now); got != want {
			t.Errorf("humanizeSince(-%v) = %q, want %q", d, got, want)
		}
	}
}
```

File: model_test.go
```go
package main

import (
	"fmt"
	"strings"
	"testing"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
)

func testModel(t *testing.T, n, w, h int) model {
	t.Helper()
	services := make([]Service, n)
	for i := range services {
		services[i] = Service{Name: fmt.Sprintf("service-with-a-long-name-%02d", i), Status: Status(i % 4)}
	}
	m := newModel("services.json", services)
	updated, _ := m.Update(tea.WindowSizeMsg{Width: w, Height: h})
	return updated.(model)
}

func press(m model, code rune) model {
	updated, _ := m.Update(tea.KeyPressMsg{Code: code})
	return updated.(model)
}

func TestNavigationClamps(t *testing.T) {
	m := testModel(t, 3, 80, 24)
	m = press(m, tea.KeyUp)
	if m.cursor != 0 {
		t.Fatalf("cursor = %d after up at top", m.cursor)
	}
	for range 10 {
		m = press(m, tea.KeyDown)
	}
	if m.cursor != 2 {
		t.Fatalf("cursor = %d, want 2", m.cursor)
	}
}

func TestScrollKeepsCursorVisible(t *testing.T) {
	m := testModel(t, 50, 80, 10)
	for range 30 {
		m = press(m, tea.KeyDown)
	}
	rows := m.listRows()
	if m.cursor < m.offset || m.cursor >= m.offset+rows {
		t.Fatalf("cursor %d not within [%d,%d)", m.cursor, m.offset, m.offset+rows)
	}
}

func TestRenderFitsTerminal(t *testing.T) {
	sizes := [][2]int{{20, 5}, {60, 8}, {80, 24}, {120, 40}, {250, 60}}
	for _, n := range []int{0, 1, 8, 100} {
		for _, sz := range sizes {
			m := testModel(t, n, sz[0], sz[1])
			out := m.render()
			lines := strings.Split(out, "\n")
			if len(lines) > sz[1] {
				t.Errorf("n=%d size=%v: %d lines exceeds height", n, sz, len(lines))
			}
			for i, l := range lines {
				if w := lipgloss.Width(l); w > sz[0] {
					t.Errorf("n=%d size=%v: line %d width %d exceeds %d", n, sz, i, w, sz[0])
				}
			}
		}
	}
}
```

File: README.md
````markdown
# servicedash

A terminal dashboard that shows service health from a JSON file.

```sh
go mod tidy
go build
./servicedash services.json
```

## Keys

| Key              | Action                       |
| ---------------- | ---------------------------- |
| ↑ / ↓, k / j     | Move selection               |
| pgup / pgdn      | Move a page                  |
| home / end, g/G  | Jump to first / last         |
| r                | Reload the file              |
| q, esc, ctrl+c   | Quit                         |

## File format

A JSON array of objects with `name`, `status` (`up`, `degraded`, `down`),
`region`, `latency_ms`, `version` and `last_deploy` (RFC 3339). Extra fields
are ignored. Missing fields show as `—`, and other statuses show as
`unknown` along with the original value.

Run `go test ./...` to check parsing and layout.
````

To try it, run `go mod tidy && go build && go test ./... && ./servicedash services.json`. If `go test` fails, the build or the layout has a problem, so please send me the output.

**What else I added to make it solid:**
- **Bad input:** if services.json can't be read or parsed, the program stops before the screen opens and prints a clear error. For broken JSON it gives the line and column; it also says when the top level isn't an array or a field has the wrong type. Extra fields are ignored. Missing fields show as `—`, and other status values show as "unknown" in gray with the original value.
- **Safe text:** the dashboard removes control characters and escape sequences from the file, so a bad value can't mess up anyone's terminal.
- **Layout:** the list is sized to fit the longest name, up to about 40% of the width. Long names are shortened with `…`, and the list scrolls when it doesn't fit. If the terminal is smaller than 60×8, it shows a "too small" message instead of a broken layout.
- **Colors:** it uses the terminal's own green, yellow and red, so it works on light and dark themes. The status is also written out as text, so it doesn't rely on color alone.
- **Extras:**
  - A summary line at the top counts up, degraded and down services.
  - `r` reloads the file and keeps the same service selected. If the reload fails, the last good data stays on screen and the error appears at the bottom.
  - Last deploy shows both the time and how long ago it was.
  - A down service with 0 ms latency shows "— (no response)" instead of "0 ms".
