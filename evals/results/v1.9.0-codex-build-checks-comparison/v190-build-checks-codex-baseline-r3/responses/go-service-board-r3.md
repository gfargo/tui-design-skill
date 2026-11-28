File: go.mod
```go
module services-dashboard

go 1.27.0

require (
	charm.land/bubbletea/v2 v2.0.0
	charm.land/lipgloss/v2 v2.0.0
	github.com/charmbracelet/x/ansi v0.11.6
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

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
	"github.com/charmbracelet/x/ansi"
)

type service struct {
	Name       string    `json:"name"`
	Status     string    `json:"status"`
	Region     string    `json:"region"`
	LatencyMS  *int      `json:"latency_ms"`
	Version    string    `json:"version"`
	LastDeploy time.Time `json:"last_deploy"`
}

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, "services-dashboard:", err)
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

	f, err := os.Open(args[0])
	if err != nil {
		return fmt.Errorf("open services: %w", err)
	}
	services, loadErr := readServices(f)
	closeErr := f.Close()
	if loadErr != nil {
		return fmt.Errorf("%s: %w", args[0], loadErr)
	}
	if closeErr != nil {
		return fmt.Errorf("close services: %w", closeErr)
	}

	_, err = tea.NewProgram(model{services: services}).Run()
	if err != nil {
		return fmt.Errorf("run dashboard: %w", err)
	}
	return nil
}

// Unknown fields are allowed so producers can add metadata independently.
func readServices(r io.Reader) ([]service, error) {
	dec := json.NewDecoder(r)
	var services []service
	if err := dec.Decode(&services); err != nil {
		return nil, fmt.Errorf("decode JSON array: %w", err)
	}
	if services == nil {
		return nil, errors.New("expected a JSON array; use [] for no services")
	}

	var extra any
	if err := dec.Decode(&extra); err != io.EOF {
		if err == nil {
			return nil, errors.New("unexpected JSON after services array")
		}
		return nil, fmt.Errorf("invalid trailing data: %w", err)
	}

	for i, s := range services {
		fail := func(message string) ([]service, error) {
			return nil, fmt.Errorf("service %d: %s", i+1, message)
		}
		for _, field := range []struct {
			name  string
			value string
		}{
			{"name", s.Name},
			{"region", s.Region},
			{"version", s.Version},
		} {
			if strings.TrimSpace(field.value) == "" {
				return fail(field.name + " must not be empty")
			}
			// Prevent file contents from injecting terminal control sequences.
			if strings.ContainsFunc(field.value, unicode.IsControl) {
				return fail(field.name + " contains a control character")
			}
		}
		switch s.Status {
		case "up", "degraded", "down":
		default:
			return fail("status must be up, degraded, or down")
		}
		if s.LatencyMS == nil || *s.LatencyMS < 0 {
			return fail("latency_ms must be a nonnegative integer")
		}
		if s.LastDeploy.IsZero() {
			return fail("last_deploy must be a nonzero RFC3339 timestamp")
		}
	}
	return services, nil
}

var (
	titleStyle = lipgloss.NewStyle().Bold(true).Foreground(lipgloss.Color("39"))
	mutedStyle = lipgloss.NewStyle().Foreground(lipgloss.Color("245"))
	focusStyle = lipgloss.NewStyle().Bold(true).Foreground(lipgloss.Color("39"))
	frameStyle = lipgloss.NewStyle().
			Border(lipgloss.RoundedBorder()).
			BorderForeground(lipgloss.Color("240"))
)

func statusText(status string) string {
	color := lipgloss.Color("196")
	switch status {
	case "up":
		color = lipgloss.Color("82")
	case "degraded":
		color = lipgloss.Color("220")
	}
	return lipgloss.NewStyle().Foreground(color).Bold(true).Render(status)
}

type model struct {
	services []service
	selected int
	offset   int
	width    int
	height   int
}

func (m model) Init() tea.Cmd { return nil }

func (m model) visibleRows() int {
	// Header, footer, two border rows, and two list heading rows.
	return max(1, m.height-6)
}

func (m *model) keepVisible() {
	if len(m.services) == 0 {
		m.selected, m.offset = 0, 0
		return
	}
	m.selected = max(0, min(m.selected, len(m.services)-1))
	rows := m.visibleRows()
	if m.selected < m.offset {
		m.offset = m.selected
	}
	if m.selected >= m.offset+rows {
		m.offset = m.selected - rows + 1
	}
	m.offset = max(0, min(m.offset, max(0, len(m.services)-rows)))
}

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
	m.keepVisible()
	return m, nil
}

// fit truncates by terminal cell width without breaking ANSI styles or Unicode.
func fit(s string, width int) string {
	return ansi.Truncate(s, max(0, width), "…")
}

// Every pane has exactly width columns and height rows, including its border.
func pane(lines []string, width, height int, focused bool) string {
	innerWidth, innerHeight := width-2, height-2
	body := make([]string, innerHeight)
	for i := range body {
		if i < len(lines) {
			body[i] = fit(lines[i], innerWidth)
		}
	}
	style := frameStyle
	if focused {
		style = style.BorderForeground(lipgloss.Color("39"))
	}
	return style.
		Width(innerWidth).
		Height(innerHeight).
		Render(strings.Join(body, "\n"))
}

func (m model) listLines(width int) []string {
	lines := []string{titleStyle.Render(" SERVICES"), ""}
	if len(m.services) == 0 {
		return append(lines, mutedStyle.Render(" No services"))
	}
	end := min(len(m.services), m.offset+m.visibleRows())
	for i := m.offset; i < end; i++ {
		s := m.services[i]
		prefix := "  "
		if i == m.selected {
			prefix = focusStyle.Render("> ")
		}

		// Reserve enough space for the complete, colored status.
		nameWidth := max(1, width-2-lipgloss.Width(s.Status)-1)
		name := lipgloss.NewStyle().Width(nameWidth).
			Render(fit(s.Name, nameWidth))
		if i == m.selected {
			name = focusStyle.Render(name)
		}
		lines = append(lines, prefix+name+" "+statusText(s.Status))
	}
	return lines
}

func (m model) detailLines() []string {
	lines := []string{titleStyle.Render(" SERVICE DETAILS"), ""}
	if len(m.services) == 0 {
		return append(lines, mutedStyle.Render(" No service selected"))
	}
	s := m.services[m.selected]
	return append(lines,
		" Name:        "+s.Name,
		" Status:      "+statusText(s.Status),
		" Region:      "+s.Region,
		fmt.Sprintf(" Latency:     %d ms", *s.LatencyMS),
		" Version:     "+s.Version,
		" Last deploy:",
		" "+s.LastDeploy.UTC().Format(time.RFC3339),
	)
}

func (m model) View() tea.View {
	var content string
	switch {
	case m.width <= 0 || m.height <= 0:
		content = "Loading dashboard…"
	case m.width < 64 || m.height < 13:
		lines := []string{
			"Terminal too small.",
			"Resize to at least 64 columns × 13 rows.",
			"q / esc: quit",
		}
		for i := range lines {
			lines[i] = fit(lines[i], m.width)
		}
		content = strings.Join(lines[:min(len(lines), m.height)], "\n")
	default:
		leftWidth := max(26, min(42, m.width/3))
		rightWidth := m.width - leftWidth
		paneHeight := m.height - 2

		header := fit(titleStyle.Render(" SERVICE DASHBOARD")+
			mutedStyle.Render(fmt.Sprintf("  |  %d services", len(m.services))), m.width)

		body := lipgloss.JoinHorizontal(lipgloss.Top,
			pane(m.listLines(leftWidth-2), leftWidth, paneHeight, true),
			pane(m.detailLines(), rightWidth, paneHeight, false),
		)

		position := "0/0"
		if len(m.services) > 0 {
			position = fmt.Sprintf("%d/%d", m.selected+1, len(m.services))
		}
		footer := fit(mutedStyle.Render(
			" ↑/↓ select • Home/End • PgUp/PgDn • q quit | "+position,
		), m.width)
		content = header + "\n" + body + "\n" + footer
	}

	view := tea.NewView(content)
	view.AltScreen = true
	return view
}
```

File: main_test.go
```go
package main

import (
	"fmt"
	"strings"
	"testing"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
)

func validJSON(status, latency string) string {
	return fmt.Sprintf(`[{
		"name":"api-gateway",
		"status":%q,
		"region":"us-east-1",
		"latency_ms":%s,
		"version":"2.14.1",
		"last_deploy":"2026-11-20T14:02:00Z"
	}]`, status, latency)
}

func TestReadServices(t *testing.T) {
	valid := validJSON("up", "42")
	tests := []struct {
		name string
		data string
		ok   bool
	}{
		{"valid", valid, true},
		{"empty array", "[]", true},
		{"zero latency", validJSON("down", "0"), true},
		{"null", "null", false},
		{"wrong root", "{}", false},
		{"invalid status", validJSON("unknown", "42"), false},
		{"negative latency", validJSON("up", "-1"), false},
		{"null latency", validJSON("up", "null"), false},
		{"fractional latency", validJSON("up", "1.5"), false},
		{"missing latency", strings.Replace(valid, `"latency_ms":42,`, "", 1), false},
		{"invalid date", strings.Replace(valid, "2026-11-20T14:02:00Z", "yesterday", 1), false},
		{"missing date", strings.Replace(valid, `"last_deploy":"2026-11-20T14:02:00Z"`, `"other":true`, 1), false},
		{"blank name", strings.Replace(valid, "api-gateway", " ", 1), false},
		{"terminal escape", strings.Replace(valid, "api-gateway", `api\u001b[2J`, 1), false},
		{"trailing JSON", valid + " []", false},
		{"trailing garbage", valid + " garbage", false},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			_, err := readServices(strings.NewReader(tt.data))
			if (err == nil) != tt.ok {
				t.Fatalf("readServices() error = %v, want success %v", err, tt.ok)
			}
		})
	}
}

func TestSelectionAndResize(t *testing.T) {
	m := model{services: make([]service, 100), width: 80, height: 20}
	m.selected = 99
	m.keepVisible()
	if m.offset != 86 {
		t.Fatalf("offset = %d, want 86", m.offset)
	}

	next, _ := m.Update(tea.WindowSizeMsg{Width: 80, Height: 13})
	m = next.(model)
	if m.offset != 93 {
		t.Fatalf("offset after shrinking = %d, want 93", m.offset)
	}

	m.selected = -1
	m.keepVisible()
	if m.selected != 0 || m.offset != 0 {
		t.Fatalf("selection not clamped: %+v", m)
	}

	m.services = nil
	m.keepVisible()
	if m.selected != 0 || m.offset != 0 {
		t.Fatal("empty list must reset selection and offset")
	}
}

func TestPaneDimensions(t *testing.T) {
	output := pane([]string{
		"Heading",
		strings.Repeat("界", 100),
		statusText("degraded"),
	}, 28, 11, true)

	if got := lipgloss.Width(output); got != 28 {
		t.Errorf("width = %d, want 28", got)
	}
	if got := lipgloss.Height(output); got != 11 {
		t.Errorf("height = %d, want 11", got)
	}
}
```

File: README.md
```markdown
# Services dashboard

A terminal dashboard built with Bubble Tea v2 and Lip Gloss v2.

## Build and run

Requires Go 1.27.

    go mod tidy
    go test ./...
    go build -o services-dashboard .
    ./services-dashboard services.json

Run from an interactive terminal. The dashboard uses the alternate screen,
which Bubble Tea restores on exit.

## Controls

- Up/Down or Left/Right: select the previous/next service.
- j/k: select the next/previous service.
- Home/End: select the first/last service.
- Page Up/Page Down: move by one visible page.
- q, Escape, or Ctrl+C: quit.

The selected service stays visible as the list scrolls. Resizing recalculates
the layout. Terminals smaller than 64 columns by 13 rows show a resize prompt.

## Input

The file must contain a JSON array. Each service requires:

- `name`: nonempty string.
- `status`: `up`, `degraded`, or `down`.
- `region`: nonempty string.
- `latency_ms`: nonnegative integer.
- `version`: nonempty string.
- `last_deploy`: nonzero RFC3339 timestamp.

Unknown fields are accepted. Control characters in displayed strings are
rejected. An empty array displays an empty state. Invalid input produces an
error on stderr and a nonzero exit status before opening the dashboard.

Statuses have both text labels and colors: green for up, yellow for degraded,
and red for down. Deployment timestamps display in UTC. Long values truncate
to fit the available terminal width.

The file is read once at startup; restart the dashboard to load changes.

## Verification

The project includes tests for input validation, selection bounds, scrolling,
resize behavior, and pane dimensions.

The project was prepared in a read-only workspace; build and tests were not
executed there. `go mod tidy` generates `go.sum`.
```