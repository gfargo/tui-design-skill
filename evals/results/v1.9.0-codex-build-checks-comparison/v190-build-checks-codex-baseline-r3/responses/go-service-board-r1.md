File: go.mod
```go
module services-dashboard

go 1.27.0

require (
	charm.land/bubbletea/v2 v2.1.0
	charm.land/lipgloss/v2 v2.0.6
)
```

File: main.go
```go
package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
)

const maxFileSize = 8 << 20 // 8 MiB

type service struct {
	Name       string    `json:"name"`
	Status     string    `json:"status"`
	Region     string    `json:"region"`
	LatencyMS  *int64    `json:"latency_ms"`
	Version    string    `json:"version"`
	LastDeploy time.Time `json:"last_deploy"`
}

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintf(os.Stderr, "services-dashboard: %v\n", err)
		os.Exit(1)
	}
}

func run(args []string) error {
	if len(args) == 1 && (args[0] == "-h" || args[0] == "--help") {
		fmt.Println("Usage: services-dashboard <services.json>")
		return nil
	}
	if len(args) != 1 {
		return errors.New("usage: services-dashboard <services.json>")
	}

	services, err := loadServices(args[0])
	if err != nil {
		return err
	}

	_, err = tea.NewProgram(model{services: services}).Run()
	if err != nil {
		return fmt.Errorf("run dashboard: %w", err)
	}
	return nil
}

func loadServices(path string) ([]service, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, fmt.Errorf("open %q: %w", path, err)
	}
	defer f.Close()

	data, err := io.ReadAll(io.LimitReader(f, maxFileSize+1))
	if err != nil {
		return nil, fmt.Errorf("read %q: %w", path, err)
	}
	if len(data) > maxFileSize {
		return nil, fmt.Errorf("%q exceeds the 8 MiB limit", path)
	}
	services, err := decodeServices(data)
	if err != nil {
		return nil, fmt.Errorf("parse %q: %w", path, err)
	}
	return services, nil
}

func decodeServices(data []byte) ([]service, error) {
	if !utf8.Valid(data) {
		return nil, errors.New("file must contain valid UTF-8")
	}
	if !strings.HasPrefix(strings.TrimSpace(string(data)), "[") {
		return nil, errors.New("expected a JSON array of services")
	}

	var services []service
	// Unmarshal also rejects trailing data. Unknown fields are allowed so
	// producers can extend the schema without breaking the dashboard.
	if err := json.Unmarshal(data, &services); err != nil {
		return nil, err
	}

	names := make(map[string]bool, len(services))
	for i, s := range services {
		fail := func(reason string) ([]service, error) {
			return nil, fmt.Errorf("service %d: %s", i+1, reason)
		}
		if !safeText(s.Name) || !safeText(s.Region) || !safeText(s.Version) {
			return fail("name, region, and version must be nonempty text without control characters")
		}
		if names[s.Name] {
			return fail("duplicate service name")
		}
		names[s.Name] = true
		switch s.Status {
		case "up", "degraded", "down":
		default:
			return fail("status must be up, degraded, or down")
		}
		if s.LatencyMS == nil || *s.LatencyMS < 0 {
			return fail("latency_ms must be a nonnegative integer")
		}
		if s.LastDeploy.IsZero() {
			return fail("last_deploy must be an RFC3339 timestamp")
		}
	}
	return services, nil
}

// Reject terminal escape sequences, line breaks, and invisible formatting
// controls before any JSON strings reach the terminal.
func safeText(s string) bool {
	if strings.TrimSpace(s) == "" {
		return false
	}
	for _, r := range s {
		if unicode.IsControl(r) || unicode.Is(unicode.Cf, r) ||
			r == '\u2028' || r == '\u2029' {
			return false
		}
	}
	return true
}

var (
	titleStyle = lipgloss.NewStyle().Bold(true).
			Foreground(lipgloss.Color("#7DD3FC"))
	mutedStyle = lipgloss.NewStyle().
			Foreground(lipgloss.Color("#9CA3AF"))
	selectedStyle = lipgloss.NewStyle().Bold(true).
			Foreground(lipgloss.Color("#FFFFFF")).
			Background(lipgloss.Color("#24364B"))
	panelStyle = lipgloss.NewStyle().
			Border(lipgloss.RoundedBorder()).
			BorderForeground(lipgloss.Color("#475569"))
)

func statusText(status string) string {
	color := "#4ADE80"
	switch status {
	case "degraded":
		color = "#FACC15"
	case "down":
		color = "#F87171"
	}
	return lipgloss.NewStyle().
		Foreground(lipgloss.Color(color)).
		Render(status)
}

type model struct {
	services      []service
	selected, top int
	width, height int
}

func (m model) Init() tea.Cmd { return nil }

func (m model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = msg.Width, msg.Height
	case tea.KeyPressMsg:
		switch msg.String() {
		case "q", "esc", "ctrl+c":
			return m, tea.Quit
		case "up", "left", "k":
			m.selected--
		case "down", "right", "j":
			m.selected++
		case "home":
			m.selected = 0
		case "end":
			m.selected = len(m.services) - 1
		case "pgup":
			m.selected -= m.visibleRows()
		case "pgdown":
			m.selected += m.visibleRows()
		}
	}
	m.normalize()
	return m, nil
}

func (m model) visibleRows() int {
	// Header and footer use two rows. Panel borders and heading use four.
	return max(1, m.height-6)
}

func (m *model) normalize() {
	if len(m.services) == 0 {
		m.selected, m.top = 0, 0
		return
	}
	m.selected = max(0, min(m.selected, len(m.services)-1))
	rows := m.visibleRows()
	if m.selected < m.top {
		m.top = m.selected
	}
	if m.selected >= m.top+rows {
		m.top = m.selected - rows + 1
	}
	m.top = max(0, min(m.top, max(0, len(m.services)-rows)))
}

// Width and MaxWidth together pad short text and crop long text using
// terminal cell widths, including wide Unicode characters.
func fit(text string, width int) string {
	return lipgloss.NewStyle().
		Width(width).MaxWidth(width).Render(text)
}

func panel(content string, width, height int) string {
	return panelStyle.
		Width(width-2).Height(height-2).
		MaxWidth(width).MaxHeight(height).
		Render(content)
}

func (m model) View() tea.View {
	v := tea.NewView(m.render())
	v.AltScreen = true
	return v
}

func (m model) render() string {
	if m.width == 0 || m.height == 0 {
		return "Starting dashboard…"
	}
	if m.width < 64 || m.height < 14 {
		message := "Resize terminal to at least 64 × 14. q: quit"
		return lipgloss.NewStyle().
			MaxWidth(max(1, m.width)).
			MaxHeight(max(1, m.height)).
			Render(message)
	}

	leftWidth := min(48, max(26, m.width/3))
	rightWidth := m.width - leftWidth
	panelHeight := m.height - 2

	header := fit(titleStyle.Render(" SERVICE DASHBOARD")+
		mutedStyle.Render(fmt.Sprintf("  ·  %d services", len(m.services))), m.width)

	body := lipgloss.JoinHorizontal(
		lipgloss.Top,
		panel(m.list(leftWidth-2), leftWidth, panelHeight),
		panel(m.details(rightWidth-2), rightWidth, panelHeight),
	)

	position := "0/0"
	if len(m.services) > 0 {
		position = fmt.Sprintf("%d/%d", m.selected+1, len(m.services))
	}
	footer := fit(mutedStyle.Render(
		" ↑/↓ ←/→ select · Home/End · PgUp/PgDn · q quit · "+position,
	), m.width)
	return header + "\n" + body + "\n" + footer
}

func (m model) list(width int) string {
	lines := []string{titleStyle.Render(" Services"), ""}
	if len(m.services) == 0 {
		return strings.Join(append(lines, " No services configured."), "\n")
	}

	end := min(len(m.services), m.top+m.visibleRows())
	for i := m.top; i < end; i++ {
		s := m.services[i]
		marker := "  "
		if i == m.selected {
			marker = "› "
		}
		// Reserve eight cells for the longest status, "degraded".
		nameWidth := width - 11
		row := marker + fit(s.Name, nameWidth) + " " +
			fit(statusText(s.Status), 8)
		if i == m.selected {
			row = selectedStyle.Render(row)
		}
		lines = append(lines, row)
	}
	return strings.Join(lines, "\n")
}

func (m model) details(width int) string {
	if len(m.services) == 0 {
		return titleStyle.Render(" Details") +
			"\n\n Add services to the JSON file and restart."
	}

	s := m.services[m.selected]
	field := func(label, value string) string {
		return fit(mutedStyle.Render(label+": ")+value, width)
	}
	lines := []string{
		titleStyle.Render(" Details"),
		"",
		field("Name", s.Name),
		field("Status", statusText(s.Status)),
		field("Region", s.Region),
		field("Latency", fmt.Sprintf("%d ms", *s.LatencyMS)),
		field("Version", s.Version),
		field("Last deploy", s.LastDeploy.UTC().Format(time.RFC3339)),
	}
	return strings.Join(lines, "\n")
}
```

File: main_test.go
```go
package main

import (
	"strings"
	"testing"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
)

const validJSON = `[
	{
		"name":"api",
		"status":"up",
		"region":"us-east-1",
		"latency_ms":0,
		"version":"1.0.0",
		"last_deploy":"2026-11-20T14:02:00Z"
	}
]`

func TestDecodeServices(t *testing.T) {
	tests := []struct {
		name string
		data string
		ok   bool
	}{
		{"valid zero latency", validJSON, true},
		{"empty array", "[]", true},
		{"null", "null", false},
		{"object", "{}", false},
		{"trailing JSON", validJSON + "[]", false},
		{"unknown status", strings.Replace(validJSON, `"up"`, `"unknown"`, 1), false},
		{"negative latency", strings.Replace(validJSON, `"latency_ms":0`, `"latency_ms":-1`, 1), false},
		{"missing latency", strings.Replace(validJSON, `"latency_ms":0,`, "", 1), false},
		{"null latency", strings.Replace(validJSON, `"latency_ms":0`, `"latency_ms":null`, 1), false},
		{"invalid timestamp", strings.Replace(validJSON, "2026-11-20T14:02:00Z", "yesterday", 1), false},
		{"terminal escape", strings.Replace(validJSON, `"api"`, `"api\u001b[2J"`, 1), false},
		{"line break", strings.Replace(validJSON, `"api"`, `"api\nbad"`, 1), false},
		{"null entry", "[null]", false},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			_, err := decodeServices([]byte(tt.data))
			if (err == nil) != tt.ok {
				t.Fatalf("decodeServices() error = %v; want success %v", err, tt.ok)
			}
		})
	}
}

func TestDuplicateNames(t *testing.T) {
	entry := strings.TrimSpace(validJSON)
	entry = strings.TrimSpace(entry[1 : len(entry)-1])
	if _, err := decodeServices([]byte("[" + entry + "," + entry + "]")); err == nil {
		t.Fatal("expected duplicate-name error")
	}
}

func TestNavigationAndResize(t *testing.T) {
	services := make([]service, 100)
	m := model{services: services, width: 80, height: 24}

	next, _ := m.Update(tea.KeyPressMsg{Code: tea.KeyEnd})
	m = next.(model)
	if m.selected != 99 || m.top != 82 {
		t.Fatalf("end: selected=%d top=%d", m.selected, m.top)
	}

	next, _ = m.Update(tea.WindowSizeMsg{Width: 64, Height: 14})
	m = next.(model)
	if m.top != 92 {
		t.Fatalf("resize: top=%d, want 92", m.top)
	}

	next, _ = m.Update(tea.KeyPressMsg{Code: tea.KeyHome})
	m = next.(model)
	next, _ = m.Update(tea.KeyPressMsg{Code: tea.KeyUp})
	m = next.(model)
	if m.selected != 0 || m.top != 0 {
		t.Fatalf("selection must stay at the first service: %+v", m)
	}
}

func TestEmptyNavigation(t *testing.T) {
	m := model{}
	next, _ := m.Update(tea.KeyPressMsg{Code: tea.KeyDown})
	m = next.(model)
	if m.selected != 0 || m.top != 0 {
		t.Fatal("empty list must retain a safe selection")
	}
}

func TestLayoutFitsTerminal(t *testing.T) {
	services, err := decodeServices([]byte(validJSON))
	if err != nil {
		t.Fatal(err)
	}
	services[0].Name = strings.Repeat("界", 100)

	for _, size := range [][2]int{{64, 14}, {80, 24}, {120, 40}, {20, 5}} {
		m := model{services: services, width: size[0], height: size[1]}
		content := m.render()
		if w, h := lipgloss.Width(content), lipgloss.Height(content); w > m.width || h > m.height {
			t.Errorf("%dx%d terminal: rendered %dx%d", m.width, m.height, w, h)
		}
	}
}
```

File: README.md
```markdown
# Services dashboard

Requires Go 1.27 and an interactive terminal.

## Build and run

Place your services.json in the project root, then run:

    go mod tidy
    go test ./...
    go build -o services-dashboard .
    ./services-dashboard services.json

## Controls

- Arrow keys or j/k: select a service.
- Home/End: select the first/last service.
- Page Up/Page Down: move one page.
- q, Esc, or Ctrl+C: quit.

The left panel scrolls to keep the selection visible. The right panel shows
all selected-service fields. Status labels use green for up, yellow for
degraded, and red for down.

The dashboard handles terminal resizing and requests at least 64 columns
and 14 rows. Long values are clipped to fit. Deployment timestamps display
in UTC. Colors depend on terminal capabilities.

## Input

The file is loaded once at startup. Restart to read changes.

Input must be a JSON array. An empty array is supported. Each service needs
a unique, nonempty name; a status of up, degraded, or down; nonempty region
and version; a nonnegative integer latency_ms; and an RFC3339 last_deploy.

Unknown fields are accepted. Files larger than 8 MiB, malformed JSON,
duplicate service names, and terminal control characters are rejected with
an error on stderr and a nonzero exit code.

The application uses Bubble Tea's alternate screen so quitting restores
the previous terminal screen.

## Verification

The included tests cover input validation, navigation boundaries, scrolling,
resizing, empty lists, and layout dimensions. Tests and compilation were
not executed in the read-only authoring environment.
```