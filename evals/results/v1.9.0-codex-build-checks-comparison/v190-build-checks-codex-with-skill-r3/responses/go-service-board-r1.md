Complete project below. Uses the requested skill’s responsive layout: two panes at 80+ columns, single-pane navigation below 80, and a minimum size of 40×12. Build execution was unavailable in this read-only workspace.

File: go.mod
```go
module services-dashboard

go 1.27.0

require (
	charm.land/bubbletea/v2 v2.1.0
	charm.land/lipgloss/v2 v2.1.1
	golang.org/x/term v0.30.0
)
```

File: main.go
```go
package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"runtime"
	"strconv"
	"strings"
	"time"
	"unicode"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
	"golang.org/x/term"
)

const maxFileSize = 8 << 20

type service struct {
	Name       string    `json:"name"`
	Status     string    `json:"status"`
	Region     string    `json:"region"`
	Latency    *int      `json:"latency_ms"`
	Version    string    `json:"version"`
	LastDeploy time.Time `json:"last_deploy"`
}

func parseServices(r io.Reader) ([]service, error) {
	data, err := io.ReadAll(io.LimitReader(r, maxFileSize+1))
	if err != nil {
		return nil, fmt.Errorf("read services: %w", err)
	}
	if len(data) > maxFileSize {
		return nil, errors.New("services file exceeds 8 MiB")
	}
	data = bytes.TrimSpace(data)
	if len(data) == 0 || data[0] != '[' {
		return nil, errors.New("services file must contain a JSON array")
	}

	var services []service
	if err := json.Unmarshal(data, &services); err != nil {
		return nil, fmt.Errorf("decode services: %w", err)
	}
	names := make(map[string]bool, len(services))
	for i, s := range services {
		fail := func(message string) ([]service, error) {
			return nil, fmt.Errorf("service %d: %s", i+1, message)
		}
		for _, field := range []struct {
			name, value string
		}{
			{"name", s.Name},
			{"region", s.Region},
			{"version", s.Version},
		} {
			if strings.TrimSpace(field.value) == "" {
				return fail(field.name + " is required")
			}
			// Never allow file contents to inject terminal controls.
			if strings.IndexFunc(field.value, func(r rune) bool {
				return unicode.IsControl(r) || unicode.In(r, unicode.Cf)
			}) >= 0 {
				return fail(field.name + " contains control characters")
			}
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
		if s.Latency == nil || *s.Latency < 0 {
			return fail("latency_ms must be a nonnegative integer")
		}
		if s.LastDeploy.IsZero() {
			return fail("last_deploy must be a nonzero RFC3339 timestamp")
		}
	}
	return services, nil
}

type palette struct {
	title, muted, selected lipgloss.Style
	up, degraded, down     lipgloss.Style
}

func makePalette(dark, noColor bool) palette {
	p := palette{
		title:    lipgloss.NewStyle().Bold(true),
		muted:    lipgloss.NewStyle(),
		selected: lipgloss.NewStyle().Bold(true),
		up:       lipgloss.NewStyle(),
		degraded: lipgloss.NewStyle(),
		down:     lipgloss.NewStyle(),
	}
	if noColor {
		return p
	}
	choose := lipgloss.LightDark(dark)
	p.title = p.title.Foreground(choose(
		lipgloss.Color("#004F87"), lipgloss.Color("#82CFFF")))
	p.muted = p.muted.Foreground(choose(
		lipgloss.Color("#595959"), lipgloss.Color("#A0A0A0")))
	p.selected = p.selected.Foreground(choose(
		lipgloss.Color("#004F87"), lipgloss.Color("#82CFFF")))
	p.up = p.up.Foreground(choose(
		lipgloss.Color("#16733C"), lipgloss.Color("#64D98B")))
	p.degraded = p.degraded.Foreground(choose(
		lipgloss.Color("#806000"), lipgloss.Color("#F2CC60")))
	p.down = p.down.Foreground(choose(
		lipgloss.Color("#BA2020"), lipgloss.Color("#FF8585")))
	return p
}

func (p palette) status(s string) string {
	switch s {
	case "up":
		return p.up.Render(s)
	case "degraded":
		return p.degraded.Render(s)
	default:
		return p.down.Render(s)
	}
}

type model struct {
	services              []service
	selected, detailTop   int
	width, height         int
	showDetails, noColor  bool
	styles                palette
}

func newModel(services []service, noColor bool) model {
	return model{
		services: services,
		noColor:  noColor,
		styles:   makePalette(true, noColor),
	}
}

func (m model) Init() tea.Cmd {
	if m.noColor {
		return nil
	}
	return tea.RequestBackgroundColor
}

func (m model) Update(message tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := message.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = msg.Width, msg.Height
		m.detailTop = 0
	case tea.BackgroundColorMsg:
		m.styles = makePalette(msg.IsDark(), m.noColor)
	case tea.KeyPressMsg:
		previous := m.selected
		switch msg.String() {
		case "ctrl+c", "q":
			return m, tea.Quit
		case "ctrl+z":
			if runtime.GOOS != "windows" {
				return m, tea.Suspend
			}
		case "up", "k", "left":
			m.selected--
		case "down", "j", "right":
			m.selected++
		case "home", "g":
			m.selected = 0
		case "end", "G":
			m.selected = len(m.services) - 1
		case "enter", "tab":
			if m.width < 80 {
				m.showDetails = !m.showDetails
			}
		case "esc":
			m.showDetails = false
		case "pgup":
			m.detailTop = max(0, m.detailTop-max(1, m.height-5))
		case "pgdown":
			m.detailTop += max(1, m.height-5)
		}
		m.selected = min(max(0, m.selected), max(0, len(m.services)-1))
		if previous != m.selected {
			m.detailTop = 0
		}
	}
	return m, nil
}

func clip(s string, width int) string {
	return lipgloss.NewStyle().MaxWidth(max(0, width)).Render(s)
}

func fit(s string, width int) string {
	s = clip(s, width)
	return s + strings.Repeat(" ", max(0, width-lipgloss.Width(s)))
}

func (m model) listRows(width, height int) []string {
	rows := []string{m.styles.title.Render("SERVICES")}
	if len(m.services) == 0 {
		return append(rows, "No services configured.")
	}

	capacity := max(1, height-1)
	start := max(0, m.selected-capacity/2)
	start = min(start, max(0, len(m.services)-capacity))
	end := min(len(m.services), start+capacity)

	for i := start; i < end; i++ {
		s := m.services[i]
		marker := "  "
		name := s.Name
		if i == m.selected {
			marker = "> "
			name = m.styles.selected.Render(name)
		}
		// Reserve eight cells for the longest status ("degraded").
		nameWidth := max(1, width-11)
		rows = append(rows,
			marker+fit(name, nameWidth)+" "+m.styles.status(s.Status))
	}
	return rows
}

func (m model) detailRows(width, height int) []string {
	if len(m.services) == 0 {
		return []string{m.styles.title.Render("DETAILS"), "Select a service."}
	}
	s := m.services[m.selected]
	latency := strconv.Itoa(*s.Latency) + " ms"
	if s.Status == "down" {
		latency += " (reported; service down)"
	}

	// Wrap the complete values; page keys reveal overflow.
	wrap := lipgloss.NewStyle().Width(width)
	fields := []string{
		m.styles.title.Render(s.Name),
		"",
		"Status: " + m.styles.status(s.Status),
		"Region: " + s.Region,
		"Latency: " + latency,
		"Version: " + s.Version,
		"Last deploy (UTC):",
		s.LastDeploy.UTC().Format(time.RFC3339),
	}
	var lines []string
	for _, field := range fields {
		lines = append(lines, strings.Split(wrap.Render(field), "\n")...)
	}
	top := min(m.detailTop, max(0, len(lines)-height))
	end := min(len(lines), top+height)
	rows := append([]string(nil), lines[top:end]...)
	if len(lines) > height && len(rows) > 0 {
		rows[len(rows)-1] = m.styles.muted.Render(fmt.Sprintf(
			"Lines %d-%d/%d | PgUp/PgDn", top+1, end, len(lines)))
	}
	return rows
}

func (m model) frame() string {
	if m.width <= 0 || m.height <= 0 {
		return "Starting services dashboard..."
	}
	if m.width < 40 || m.height < 12 {
		lines := []string{"Terminal too small.", "Need 40x12. Resize or q to quit."}
		for i := range lines {
			lines[i] = clip(lines[i], m.width)
		}
		return strings.Join(lines[:min(len(lines), m.height)], "\n")
	}

	bodyHeight := m.height - 4
	lines := []string{
		clip(m.styles.title.Render("SERVICES / snapshot"), m.width),
		clip(m.styles.muted.Render("Local file data; restart to refresh."), m.width),
	}

	if m.width >= 80 {
		leftWidth := min(38, m.width*2/5)
		rightWidth := m.width - leftWidth - 3
		left := m.listRows(leftWidth, bodyHeight)
		right := m.detailRows(rightWidth, bodyHeight)
		for i := 0; i < bodyHeight; i++ {
			l, r := "", ""
			if i < len(left) {
				l = left[i]
			}
			if i < len(right) {
				r = right[i]
			}
			lines = append(lines, fit(l, leftWidth)+" | "+fit(r, rightWidth))
		}
	} else {
		rows := m.listRows(m.width, bodyHeight)
		if m.showDetails {
			rows = m.detailRows(m.width, bodyHeight)
		}
		for i := 0; i < bodyHeight; i++ {
			row := ""
			if i < len(rows) {
				row = rows[i]
			}
			lines = append(lines, fit(row, m.width))
		}
	}

	position := "0/0"
	if len(m.services) > 0 {
		position = fmt.Sprintf("%d/%d", m.selected+1, len(m.services))
	}
	lines = append(lines, clip(m.styles.muted.Render(
		position+" | Arrows select | Home/End | PgUp/PgDn details"), m.width))
	help := "q/Ctrl+C quit | Ctrl+Z suspend"
	if runtime.GOOS == "windows" {
		help = "q/Ctrl+C quit"
	}
	if m.width < 80 {
		help = "Enter/Tab list/details | Esc list | q quit"
	}
	lines = append(lines, clip(m.styles.muted.Render(help), m.width))
	return strings.Join(lines, "\n")
}

func (m model) View() tea.View {
	view := tea.NewView(m.frame())
	view.AltScreen = true
	return view
}

func printPlain(w io.Writer, services []service) error {
	if len(services) == 0 {
		_, err := fmt.Fprintln(w, "No services configured.")
		return err
	}
	for i, s := range services {
		if i > 0 {
			if _, err := fmt.Fprintln(w); err != nil {
				return err
			}
		}
		_, err := fmt.Fprintf(w,
			"Name: %s\nStatus: %s\nRegion: %s\nLatency: %d ms\nVersion: %s\nLast deploy (UTC): %s\n",
			s.Name, s.Status, s.Region, *s.Latency, s.Version,
			s.LastDeploy.UTC().Format(time.RFC3339))
		if err != nil {
			return err
		}
	}
	return nil
}

func run(args []string) int {
	flags := flag.NewFlagSet("services-dashboard", flag.ContinueOnError)
	flags.SetOutput(os.Stderr)
	plain := flags.Bool("no-tui", false, "print all services without terminal controls")
	flags.Usage = func() {
		fmt.Fprintln(os.Stderr,
			"Usage: services-dashboard [--no-tui] services.json")
		flags.PrintDefaults()
	}
	if err := flags.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return 0
		}
		return 2
	}
	if flags.NArg() != 1 {
		flags.Usage()
		return 2
	}

	file, err := os.Open(flags.Arg(0))
	if err != nil {
		fmt.Fprintf(os.Stderr, "services-dashboard: %v\n", err)
		return 1
	}
	services, loadErr := parseServices(file)
	closeErr := file.Close()
	if err := errors.Join(loadErr, closeErr); err != nil {
		fmt.Fprintf(os.Stderr, "services-dashboard: %v\n", err)
		return 1
	}

	if *plain || !term.IsTerminal(int(os.Stdout.Fd())) ||
		!term.IsTerminal(int(os.Stdin.Fd())) || os.Getenv("TERM") == "dumb" {
		if err := printPlain(os.Stdout, services); err != nil {
			fmt.Fprintf(os.Stderr, "services-dashboard: write output: %v\n", err)
			return 1
		}
		return 0
	}

	noColor := os.Getenv("NO_COLOR") != ""
	_, err = tea.NewProgram(newModel(services, noColor)).Run()
	if err != nil {
		fmt.Fprintf(os.Stderr, "services-dashboard: %v\n", err)
		return 1
	}
	return 0
}

func main() {
	os.Exit(run(os.Args[1:]))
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

const validService = `{
	"name":"api-gateway",
	"status":"up",
	"region":"us-east-1",
	"latency_ms":42,
	"version":"2.14.1",
	"last_deploy":"2026-11-20T14:02:00Z"
}`

func TestParseServices(t *testing.T) {
	tests := []struct {
		name, input string
		valid       bool
	}{
		{"normal", "[" + validService + "]", true},
		{"empty", "[]", true},
		{"null", "null", false},
		{"object", validService, false},
		{"trailing data", "[" + validService + "] true", false},
		{"duplicate", "[" + validService + "," + validService + "]", false},
		{"missing latency", "[" + strings.ReplaceAll(
			validService, `"latency_ms":42,`, "") + "]", false},
		{"negative latency", "[" + strings.ReplaceAll(
			validService, `"latency_ms":42`, `"latency_ms":-1`) + "]", false},
		{"unknown status", "[" + strings.ReplaceAll(
			validService, `"up"`, `"unknown"`) + "]", false},
		{"terminal injection", "[" + strings.ReplaceAll(
			validService, `"api-gateway"`, `"api\u001b[2J"`) + "]", false},
		{"bad timestamp", "[" + strings.ReplaceAll(
			validService, "2026-11-20T14:02:00Z", "yesterday") + "]", false},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			_, err := parseServices(strings.NewReader(tt.input))
			if (err == nil) != tt.valid {
				t.Fatalf("valid=%v, error=%v", tt.valid, err)
			}
		})
	}
}

func fixture(t *testing.T) []service {
	t.Helper()
	services, err := parseServices(strings.NewReader("[" + validService + "]"))
	if err != nil {
		t.Fatal(err)
	}
	return services
}

func press(m model, code rune) model {
	next, _ := m.Update(tea.KeyPressMsg{Code: code})
	return next.(model)
}

func TestNavigationAndNarrowDetails(t *testing.T) {
	services := fixture(t)
	second := services[0]
	second.Name = "auth-service"
	services = append(services, second)
	m := newModel(services, true)
	m.width, m.height = 60, 24

	m = press(m, tea.KeyDown)
	if m.selected != 1 {
		t.Fatal("down did not select second service")
	}
	m = press(m, tea.KeyDown)
	if m.selected != 1 {
		t.Fatal("selection exceeded last service")
	}
	m = press(m, tea.KeyEnter)
	if !m.showDetails {
		t.Fatal("enter did not open narrow details")
	}
	m = press(m, tea.KeyEscape)
	if m.showDetails {
		t.Fatal("escape did not return to list")
	}
	m = press(m, tea.KeyUp)
	m = press(m, tea.KeyUp)
	if m.selected != 0 {
		t.Fatal("selection moved below zero")
	}

	empty := press(newModel(nil, true), tea.KeyDown)
	if empty.selected != 0 {
		t.Fatal("empty list selection is invalid")
	}
}

func TestFramesStayInsideTerminal(t *testing.T) {
	services := fixture(t)
	services[0].Name = strings.Repeat("界e\u0301", 100)
	services[0].Region = strings.Repeat("region-", 100)
	for _, size := range [][2]int{
		{120, 30}, {80, 24}, {60, 24}, {40, 12}, {20, 5}, {1, 1},
	} {
		for _, details := range []bool{false, true} {
			m := newModel(services, true)
			m.width, m.height = size[0], size[1]
			m.showDetails = details
			frame := m.frame()
			if lipgloss.Width(frame) > m.width {
				t.Fatalf("%v: frame exceeds width", size)
			}
			if lipgloss.Height(frame) > m.height {
				t.Fatalf("%v: frame exceeds height", size)
			}
			if strings.Contains(frame, "\x1b") {
				t.Fatal("NO_COLOR frame contains escape sequences")
			}
		}
	}
}

func TestPlainOutputIncludesAllFields(t *testing.T) {
	var out strings.Builder
	if err := printPlain(&out, fixture(t)); err != nil {
		t.Fatal(err)
	}
	for _, expected := range []string{
		"api-gateway", "Status: up", "us-east-1", "42 ms",
		"2.14.1", "2026-11-20T14:02:00Z",
	} {
		if !strings.Contains(out.String(), expected) {
			t.Errorf("plain output missing %q", expected)
		}
	}
	if strings.Contains(out.String(), "\x1b") {
		t.Fatal("plain output contains terminal controls")
	}
}
```

File: README.md
```markdown
# Services dashboard

Requires Go 1.27.

Build and run from the project root:

    go mod tidy
    go test ./...
    go build -o services-dashboard .
    ./services-dashboard services.json

Windows:

    .\services-dashboard.exe services.json

The JSON file is loaded once before the terminal session starts. Restart to
refresh. No network requests are made.

## Controls

- Up/Down or Left/Right: previous/next service.
- j/k: next/previous service.
- Home/End or g/G: first/last service.
- PgUp/PgDn: scroll selected service details.
- Enter/Tab: switch between list and details below 80 columns.
- Esc: return to the narrow list.
- q or Ctrl+C: quit.
- Ctrl+Z: suspend on supported Unix systems; use shell job control to resume.

At 80x24 and wider, services appear on the left and details on the right.
At 60 columns, a single pane shows the list or details. Below 40x12, a resize
message replaces the dashboard. Selection is preserved across resizing.

The list scrolls around the selection. Long list names are clipped to preserve
status visibility; details wrap full values and support paging.

Status is both labeled and colored: green up, yellow degraded, red down.
The `>` marker identifies the selected row without relying on color.
The interface uses ASCII chrome and does not require a special font.
There are no nested borders or repeated row markers.

Set NO_COLOR to a nonempty value to disable styling:

    NO_COLOR=1 ./services-dashboard services.json

For linear output suitable for screen readers and scripts:

    ./services-dashboard --no-tui services.json

Redirected output, nonterminal input, and TERM=dumb automatically use plain
output. Flags must precede the filename.

## Input and errors

The input must be a JSON array. An empty array is supported. Each service must
have a unique, nonempty name; status up, degraded, or down; nonempty region and
version; nonnegative integer latency_ms; and a nonzero RFC3339 last_deploy.
Unknown fields are accepted. Text fields containing terminal control characters
are rejected. Files larger than 8 MiB are rejected.

Latency is displayed as reported by the file, including zero for down services.
Deployment timestamps are displayed in UTC.

Input errors appear on stderr before entering the alternate screen.
Bubble Tea manages terminal restoration during its runtime.

Exit codes: 0 for normal completion, 1 for input/runtime/output errors,
2 for invalid command-line usage.

## Verification

The tests cover parsing, invalid data, navigation bounds, narrow-layout
navigation, Unicode width, frame bounds, monochrome rendering, and plain output.

Before sharing, run the tests and manually check resizing, q/Ctrl+C exit,
and suspend/resume in your team's terminals. Real-terminal lifecycle behavior
is not covered by the unit tests.
```