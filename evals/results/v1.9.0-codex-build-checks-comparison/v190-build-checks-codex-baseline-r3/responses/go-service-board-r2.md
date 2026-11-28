File: go.mod
```go
module services-dashboard

go 1.27.0

require (
	charm.land/bubbletea/v2 v2.0.0
	charm.land/lipgloss/v2 v2.0.0
	github.com/charmbracelet/x/ansi v0.11.0
)
```

File: main.go
```go
package main

import (
	"fmt"
	"os"

	tea "charm.land/bubbletea/v2"
)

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
		return fmt.Errorf("usage: services-dashboard <services.json>")
	}

	services, err := loadServices(args[0])
	if err != nil {
		return err
	}

	_, err = tea.NewProgram(model{services: services}).Run()
	if err != nil {
		return fmt.Errorf("run terminal dashboard: %w", err)
	}
	return nil
}
```

File: services.go
```go
package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"strings"
	"time"
	"unicode"
)

type service struct {
	Name       string
	Status     string
	Region     string
	LatencyMS  int64
	Version    string
	LastDeploy time.Time
}

type serviceJSON struct {
	Name       string    `json:"name"`
	Status     string    `json:"status"`
	Region     string    `json:"region"`
	LatencyMS  *int64    `json:"latency_ms"`
	Version    string    `json:"version"`
	LastDeploy time.Time `json:"last_deploy"`
}

func loadServices(path string) ([]service, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, fmt.Errorf("open services file: %w", err)
	}
	defer f.Close()

	services, err := decodeServices(f)
	if err != nil {
		return nil, fmt.Errorf("read %q: %w", path, err)
	}
	return services, nil
}

func decodeServices(r io.Reader) ([]service, error) {
	decoder := json.NewDecoder(r)
	decoder.DisallowUnknownFields()

	var input []serviceJSON
	if err := decoder.Decode(&input); err != nil {
		return nil, fmt.Errorf("decode JSON array: %w", err)
	}
	if input == nil {
		return nil, fmt.Errorf("expected a JSON array; use [] for no services")
	}

	var extra any
	if err := decoder.Decode(&extra); err != io.EOF {
		if err == nil {
			return nil, fmt.Errorf("unexpected data after services array")
		}
		return nil, fmt.Errorf("invalid trailing data: %w", err)
	}

	result := make([]service, 0, len(input))
	names := make(map[string]bool, len(input))
	for i, item := range input {
		fail := func(reason string) ([]service, error) {
			return nil, fmt.Errorf("service %d: %s", i+1, reason)
		}

		for _, field := range []struct {
			name  string
			value string
		}{
			{"name", item.Name},
			{"region", item.Region},
			{"version", item.Version},
		} {
			if strings.TrimSpace(field.value) == "" {
				return fail(field.name + " must not be empty")
			}
			for _, r := range field.value {
				if !unicode.IsPrint(r) {
					return fail(field.name + " must contain only printable characters")
				}
			}
		}

		switch item.Status {
		case "up", "degraded", "down":
		default:
			return fail("status must be up, degraded, or down")
		}

		if item.LatencyMS == nil || *item.LatencyMS < 0 {
			return fail("latency_ms must be a nonnegative integer")
		}
		if item.LastDeploy.IsZero() {
			return fail("last_deploy must be a nonzero RFC3339 timestamp")
		}
		if names[item.Name] {
			return fail("duplicate service name")
		}
		names[item.Name] = true

		result = append(result, service{
			Name:       item.Name,
			Status:     item.Status,
			Region:     item.Region,
			LatencyMS:  *item.LatencyMS,
			Version:    item.Version,
			LastDeploy: item.LastDeploy,
		})
	}
	return result, nil
}
```

File: dashboard.go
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
	minWidth  = 64
	minHeight = 14
)

var (
	titleStyle = lipgloss.NewStyle().Bold(true)
	mutedStyle = lipgloss.NewStyle().Foreground(lipgloss.Color("8"))
	borderStyle = lipgloss.NewStyle().
			Border(lipgloss.RoundedBorder()).
			BorderForeground(lipgloss.Color("8"))
	selectionStyle = lipgloss.NewStyle().
			Background(lipgloss.Color("236")).
			Bold(true)
)

type model struct {
	services []service
	selected int
	offset   int
	width    int
	height   int
}

func (m model) Init() tea.Cmd {
	return nil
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
	m.normalizeSelection()
	return m, nil
}

// Each pane has two border rows and one heading row. The dashboard
// additionally reserves one row each for its title and keyboard help.
func (m model) visibleRows() int {
	return max(1, m.height-5)
}

func (m *model) normalizeSelection() {
	if len(m.services) == 0 {
		m.selected, m.offset = 0, 0
		return
	}

	m.selected = max(0, min(m.selected, len(m.services)-1))
	rows := m.visibleRows()
	m.offset = max(0, min(m.offset, max(0, len(m.services)-rows)))
	if m.selected < m.offset {
		m.offset = m.selected
	}
	if m.selected >= m.offset+rows {
		m.offset = m.selected - rows + 1
	}
}

func (m model) View() tea.View {
	view := tea.NewView(m.render())
	view.AltScreen = true
	return view
}

func (m model) render() string {
	if m.width == 0 || m.height == 0 {
		return ""
	}
	if m.width < minWidth || m.height < minHeight {
		message := fmt.Sprintf(
			"Resize to at least %dx%d (now %dx%d). q: quit",
			minWidth, minHeight, m.width, m.height,
		)
		return fit(message, m.width)
	}

	up, degraded, down := 0, 0, 0
	for _, s := range m.services {
		switch s.Status {
		case "up":
			up++
		case "degraded":
			degraded++
		case "down":
			down++
		}
	}

	header := titleStyle.Render("SERVICES") + "  " +
		statusText("up", fmt.Sprintf("%d up", up)) + "  " +
		statusText("degraded", fmt.Sprintf("%d degraded", degraded)) + "  " +
		statusText("down", fmt.Sprintf("%d down", down))

	// Outer widths include each pane's two border columns.
	leftWidth := max(26, min(42, m.width/3))
	rightWidth := m.width - leftWidth - 1
	innerHeight := m.height - 4

	left := pane(m.listLines(leftWidth-2), leftWidth, innerHeight)
	right := pane(m.detailLines(), rightWidth, innerHeight)
	body := lipgloss.JoinHorizontal(lipgloss.Top, left, " ", right)

	help := "Arrows/j/k: select  Home/End  PgUp/PgDn  q/Esc: quit"
	return fit(header, m.width) + "\n" + body + "\n" +
		mutedStyle.Render(fit(help, m.width))
}

func (m model) listLines(width int) []string {
	if len(m.services) == 0 {
		return []string{
			titleStyle.Render("Services (0)"),
			mutedStyle.Render("No services in this file."),
		}
	}

	end := min(len(m.services), m.offset+m.visibleRows())
	lines := []string{
		titleStyle.Render(fmt.Sprintf(
			"Services %d-%d / %d", m.offset+1, end, len(m.services),
		)),
	}

	// Reserve space for the longest status so names never hide statuses.
	nameWidth := max(1, width-12)
	for i := m.offset; i < end; i++ {
		s := m.services[i]
		marker := "  "
		if i == m.selected {
			marker = "> "
		}

		row := marker + fit(s.Name, nameWidth) + " " +
			statusText(s.Status, s.Status)
		row = fit(row, width)
		if i == m.selected {
			row = selectionStyle.Render(row)
		}
		lines = append(lines, row)
	}
	return lines
}

func (m model) detailLines() []string {
	if len(m.services) == 0 {
		return []string{
			titleStyle.Render("Service details"),
			"Add services to the JSON file",
			"and restart the dashboard.",
		}
	}

	s := m.services[m.selected]
	return []string{
		titleStyle.Render("Service details"),
		"",
		titleStyle.Render(s.Name),
		"Status       " + statusText(s.Status, s.Status),
		"Region       " + s.Region,
		fmt.Sprintf("Latency      %d ms", s.LatencyMS),
		"Version      " + s.Version,
		"Last deploy",
		s.LastDeploy.UTC().Format("2006-01-02 15:04:05 UTC"),
	}
}

func statusText(status, text string) string {
	color := lipgloss.Color("1")
	switch status {
	case "up":
		color = lipgloss.Color("2")
	case "degraded":
		color = lipgloss.Color("3")
	}
	return lipgloss.NewStyle().Foreground(color).Render(text)
}

// fit truncates by terminal cells, preserving ANSI styling and Unicode.
// Padding prevents short rows from changing pane geometry.
func fit(text string, width int) string {
	if width <= 0 {
		return ""
	}
	text = ansi.Truncate(text, width, "…")
	return text + strings.Repeat(" ", max(0, width-lipgloss.Width(text)))
}

func pane(lines []string, outerWidth, innerHeight int) string {
	rows := make([]string, innerHeight)
	for i := range rows {
		text := ""
		if i < len(lines) {
			text = lines[i]
		}
		rows[i] = fit(text, outerWidth-2)
	}
	return borderStyle.Render(strings.Join(rows, "\n"))
}
```

File: dashboard_test.go
```go
package main

import (
	"strings"
	"testing"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
)

const validInput = `[
	{
		"name": "api",
		"status": "up",
		"region": "us-east-1",
		"latency_ms": 42,
		"version": "1.0.0",
		"last_deploy": "2026-11-20T14:02:00Z"
	}
]`

func TestDecodeServices(t *testing.T) {
	services, err := decodeServices(strings.NewReader(validInput))
	if err != nil {
		t.Fatal(err)
	}
	if len(services) != 1 || services[0].LatencyMS != 42 {
		t.Fatalf("unexpected services: %+v", services)
	}

	empty, err := decodeServices(strings.NewReader("[]"))
	if err != nil || len(empty) != 0 {
		t.Fatalf("empty array: services=%v err=%v", empty, err)
	}
}

func TestRejectInvalidInput(t *testing.T) {
	cases := map[string]string{
		"null":           "null",
		"object":         "{}",
		"trailing JSON":  validInput + " []",
		"malformed":      "[",
		"unknown status": strings.Replace(validInput, `"up"`, `"unknown"`, 1),
		"negative":      strings.Replace(validInput, "42", "-1", 1),
		"missing latency": strings.Replace(
			validInput, `"latency_ms": 42,`, "", 1,
		),
		"null latency": strings.Replace(validInput, "42", "null", 1),
		"bad timestamp": strings.Replace(
			validInput, "2026-11-20T14:02:00Z", "yesterday", 1,
		),
		"terminal escape": strings.Replace(
			validInput, `"api"`, `"api\u001b[2J"`, 1,
		),
		"unknown field": strings.Replace(
			validInput, `"name":`, `"extra": true, "name":`, 1,
		),
		"duplicate name": "[" +
			strings.TrimSpace(strings.TrimSuffix(
				strings.TrimPrefix(validInput, "["), "]",
			)) + "," +
			strings.TrimSpace(strings.TrimSuffix(
				strings.TrimPrefix(validInput, "["), "]",
			)) + "]",
	}

	for name, input := range cases {
		t.Run(name, func(t *testing.T) {
			if _, err := decodeServices(strings.NewReader(input)); err == nil {
				t.Fatal("expected an error")
			}
		})
	}
}

func TestSelectionRemainsVisibleAfterResize(t *testing.T) {
	m := model{
		services: make([]service, 100),
		selected: 99,
		width:    80,
		height:   24,
	}
	m.normalizeSelection()
	if m.offset != 81 {
		t.Fatalf("offset = %d, want 81", m.offset)
	}

	next, _ := m.Update(tea.WindowSizeMsg{Width: 64, Height: 14})
	m = next.(model)
	if m.offset != 91 || m.selected != 99 {
		t.Fatalf("selection lost on resize: %+v", m)
	}

	m.selected = -10
	m.normalizeSelection()
	if m.selected != 0 || m.offset != 0 {
		t.Fatalf("selection did not clamp: %+v", m)
	}
}

func TestRenderedFrameFitsTerminal(t *testing.T) {
	services, err := decodeServices(strings.NewReader(validInput))
	if err != nil {
		t.Fatal(err)
	}
	services[0].Name = strings.Repeat("界", 100)

	for _, size := range [][2]int{{64, 14}, {80, 24}, {140, 40}} {
		m := model{
			services: services,
			width:    size[0],
			height:   size[1],
		}
		view := m.View()
		if !view.AltScreen {
			t.Fatal("alternate screen is disabled")
		}
		if got := lipgloss.Width(view.Content); got != m.width {
			t.Fatalf("width = %d, want %d", got, m.width)
		}
		if got := lipgloss.Height(view.Content); got != m.height {
			t.Fatalf("height = %d, want %d", got, m.height)
		}
	}
}

func TestEmptyAndSmallTerminal(t *testing.T) {
	m := model{width: 80, height: 24}
	if !strings.Contains(m.View().Content, "No services") {
		t.Fatal("missing empty state")
	}

	m.width, m.height = 20, 5
	if got := lipgloss.Width(m.View().Content); got > m.width {
		t.Fatalf("small-terminal message exceeds width: %d", got)
	}
}
```

Run `go mod tidy`, `go test ./...`, and `go build -o services-dashboard`, then `./services-dashboard services.json`.

Build and tests were not executed because this workspace is read-only.