File: go.mod
```go
module services-dashboard

go 1.27.0

require (
	charm.land/bubbletea/v2 v2.1.0
	charm.land/lipgloss/v2 v2.0.6
	github.com/charmbracelet/x/ansi v0.11.9
	github.com/charmbracelet/x/term v0.2.2
)
```

File: main.go
```go
package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"os"

	tea "charm.land/bubbletea/v2"
	"github.com/charmbracelet/x/term"
)

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

func run(args []string, stdout, stderr io.Writer) int {
	flags := flag.NewFlagSet("services-dashboard", flag.ContinueOnError)
	flags.SetOutput(stderr)
	plain := flags.Bool("no-tui", false, "print a plain snapshot and exit")
	flags.Usage = func() {
		fmt.Fprintln(stderr, "Usage: services-dashboard [--no-tui] services.json")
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

	// Load and validate before entering raw mode or the alternate screen.
	services, err := loadServices(flags.Arg(0))
	if err != nil {
		fmt.Fprintf(stderr, "error: %s\n", clean(err.Error()))
		return 1
	}

	if *plain ||
		!term.IsTerminal(os.Stdin.Fd()) ||
		!term.IsTerminal(os.Stdout.Fd()) ||
		os.Getenv("TERM") == "dumb" {
		if err := writePlain(stdout, services); err != nil {
			fmt.Fprintf(stderr, "error: write output: %s\n", clean(err.Error()))
			return 1
		}
		return 0
	}

	m := newModel(services)
	p := tea.NewProgram(m, tea.WithOutput(stdout))
	if _, err := p.Run(); err != nil {
		// Run has restored the terminal before returning.
		fmt.Fprintf(stderr, "error: dashboard: %s\n", clean(err.Error()))
		return 1
	}
	return 0
}

func writePlain(w io.Writer, services []service) error {
	if len(services) == 0 {
		_, err := fmt.Fprintln(w, "No services in this snapshot.")
		return err
	}
	for i, s := range services {
		if i > 0 {
			if _, err := fmt.Fprintln(w); err != nil {
				return err
			}
		}
		if _, err := fmt.Fprintf(w,
			"Name: %s\nStatus: %s\nRegion: %s\nLatency: %d ms\nVersion: %s\nLast deploy: %s\n",
			s.Name, s.Status, s.Region, s.LatencyMS, s.Version, s.LastDeploy,
		); err != nil {
			return err
		}
	}
	return nil
}
```

File: services.go
```go
package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"strings"
	"time"
	"unicode"

	"github.com/charmbracelet/x/ansi"
)

const maxFileBytes = 8 << 20 // 8 MiB

type service struct {
	Name       string
	Status     string
	Region     string
	LatencyMS  int
	Version    string
	LastDeploy string
}

type serviceJSON struct {
	Name       string `json:"name"`
	Status     string `json:"status"`
	Region     string `json:"region"`
	LatencyMS  *int   `json:"latency_ms"`
	Version    string `json:"version"`
	LastDeploy string `json:"last_deploy"`
}

func loadServices(path string) ([]service, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, fmt.Errorf("open %q: %w", path, err)
	}
	defer f.Close()
	return decodeServices(f)
}

func decodeServices(r io.Reader) ([]service, error) {
	data, err := io.ReadAll(io.LimitReader(r, maxFileBytes+1))
	if err != nil {
		return nil, fmt.Errorf("read services: %w", err)
	}
	if len(data) > maxFileBytes {
		return nil, fmt.Errorf("services file exceeds the 8 MiB limit")
	}
	data = bytes.TrimSpace(data)
	if len(data) == 0 || data[0] != '[' {
		return nil, fmt.Errorf("expected a JSON array of services; use [] for an empty snapshot")
	}

	var entries []serviceJSON
	// Unmarshal rejects trailing documents. Unknown fields are allowed so
	// producers can add metadata without breaking existing dashboards.
	if err := json.Unmarshal(data, &entries); err != nil {
		return nil, fmt.Errorf("decode services JSON: %w", err)
	}

	out := make([]service, 0, len(entries))
	seen := make(map[string]bool, len(entries))
	for i, entry := range entries {
		s := service{
			Name:       strings.TrimSpace(clean(entry.Name)),
			Status:     strings.ToLower(strings.TrimSpace(clean(entry.Status))),
			Region:     strings.TrimSpace(clean(entry.Region)),
			Version:    strings.TrimSpace(clean(entry.Version)),
			LastDeploy: strings.TrimSpace(clean(entry.LastDeploy)),
		}
		bad := func(reason string) ([]service, error) {
			return nil, fmt.Errorf("service %d: %s", i+1, reason)
		}
		if s.Name == "" || s.Region == "" || s.Version == "" {
			return bad("name, region, and version must be nonempty strings")
		}
		if seen[s.Name] {
			return bad(fmt.Sprintf("duplicate service name %q", s.Name))
		}
		switch s.Status {
		case "up", "degraded", "down":
		default:
			return bad("status must be up, degraded, or down")
		}
		if entry.LatencyMS == nil || *entry.LatencyMS < 0 {
			return bad("latency_ms must be a nonnegative integer")
		}
		s.LatencyMS = *entry.LatencyMS
		if _, err := time.Parse(time.RFC3339, s.LastDeploy); err != nil {
			return bad("last_deploy must be an RFC3339 timestamp")
		}
		seen[s.Name] = true
		out = append(out, s)
	}
	return out, nil
}

// File contents are data, never terminal instructions. Preserve ordinary
// Unicode, including combining marks and emoji joiners.
func clean(s string) string {
	return strings.Map(func(r rune) rune {
		if unicode.IsControl(r) ||
			r == '\u2028' || r == '\u2029' ||
			r == '\u061c' || r == '\u200e' || r == '\u200f' ||
			(r >= '\u202a' && r <= '\u202e') ||
			(r >= '\u2066' && r <= '\u2069') {
			return -1
		}
		return r
	}, ansi.Strip(s))
}
```

File: ui.go
```go
package main

import (
	"fmt"
	"os"
	"strings"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
	"github.com/charmbracelet/x/ansi"
)

const (
	minWidth  = 40
	minHeight = 12
	splitAt   = 80
)

type theme struct {
	title    lipgloss.Style
	selected lipgloss.Style
	up       lipgloss.Style
	degraded lipgloss.Style
	down     lipgloss.Style
}

func makeTheme(noColor bool) theme {
	t := theme{
		title:    lipgloss.NewStyle().Bold(true),
		selected: lipgloss.NewStyle().Bold(true),
	}
	if !noColor {
		// ANSI palette colors adapt to the user's terminal theme.
		t.up = lipgloss.NewStyle().Foreground(lipgloss.Color("2"))
		t.degraded = lipgloss.NewStyle().Foreground(lipgloss.Color("3"))
		t.down = lipgloss.NewStyle().Foreground(lipgloss.Color("1"))
	}
	return t
}

func (t theme) status(s string) string {
	switch s {
	case "up":
		return t.up.Render(s)
	case "degraded":
		return t.degraded.Render(s)
	case "down":
		return t.down.Render(s)
	default:
		return s
	}
}

type model struct {
	services     []service
	selected     int
	width        int
	height       int
	detail       bool
	help         bool
	detailOffset int
	styles       theme
	summary      string
}

func newModel(services []service) model {
	counts := map[string]int{}
	for _, s := range services {
		counts[s.Status]++
	}
	return model{
		services: services,
		styles:   makeTheme(os.Getenv("NO_COLOR") != ""),
		summary: fmt.Sprintf("%d services | %d up | %d degraded | %d down | file snapshot",
			len(services), counts["up"], counts["degraded"], counts["down"]),
	}
}

func (m model) Init() tea.Cmd { return nil }

func (m model) bodyHeight() int {
	// Header, summary, blank, pane heading, footer.
	return max(1, m.height-5)
}

func (m model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = max(0, msg.Width), max(0, msg.Height)
		m.detailOffset = 0
	case tea.KeyPressMsg:
		key := msg.String()
		switch key {
		case "ctrl+c":
			return m, tea.Quit
		case "ctrl+z":
			return m, tea.Suspend
		case "?":
			m.help = !m.help
			return m, nil
		case "esc":
			if m.help {
				m.help = false
			} else {
				m.detail = false
			}
			return m, nil
		case "q":
			if m.help {
				m.help = false
			} else if m.width < splitAt && m.detail {
				m.detail = false
			} else {
				return m, tea.Quit
			}
			return m, nil
		}
		if m.help {
			return m, nil
		}
		switch key {
		case "up", "k":
			m.move(-1)
		case "down", "j":
			m.move(1)
		case "home":
			m.move(-len(m.services))
		case "end":
			m.move(len(m.services))
		case "enter", "right", "l":
			m.detail = true
		case "left", "h":
			m.detail = false
		case "[":
			m.detailOffset = max(0, m.detailOffset-1)
		case "]":
			if len(m.services) > 0 {
				width := m.detailWidth()
				lines := m.detailLines(width)
				m.detailOffset = min(m.detailOffset+1,
					max(0, len(lines)-m.bodyHeight()))
			}
		}
	}
	return m, nil
}

func (m *model) move(delta int) {
	if len(m.services) == 0 {
		return
	}
	m.selected = max(0, min(len(m.services)-1, m.selected+delta))
	m.detailOffset = 0
}

func (m model) leftWidth() int {
	return min(40, max(26, m.width/3))
}

func (m model) detailWidth() int {
	if m.width >= splitAt {
		return max(1, m.width-m.leftWidth()-3)
	}
	return max(1, m.width)
}

// fit measures terminal cells and preserves ANSI sequences and graphemes.
func fit(s string, width int) string {
	if width <= 0 {
		return ""
	}
	s = ansi.Truncate(s, width, "~")
	return s + strings.Repeat(" ", max(0, width-lipgloss.Width(s)))
}

func (m model) listLines(width, height int) []string {
	lines := make([]string, 0, height)
	if len(m.services) == 0 {
		return []string{"No services in this snapshot."}
	}

	// Render only the visible window; selection stays visible on resize.
	start := max(0, m.selected-height+1)
	end := min(len(m.services), start+height)
	for i := start; i < end; i++ {
		s := m.services[i]
		marker := "  "
		if i == m.selected {
			marker = "> "
		}
		// Reserve eight cells for the longest status ("degraded").
		nameWidth := max(1, width-11)
		name := fit(s.Name, nameWidth)
		if i == m.selected {
			name = m.styles.selected.Render(name)
		}
		lines = append(lines, marker+name+" "+m.styles.status(s.Status))
	}
	return lines
}

func (m model) detailLines(width int) []string {
	if len(m.services) == 0 {
		return []string{"Select a service to inspect its details."}
	}
	s := m.services[m.selected]
	fields := []string{
		"Name: " + s.Name,
		"Status: " + m.styles.status(s.Status),
		"Region: " + s.Region,
		fmt.Sprintf("Latency: %d ms", s.LatencyMS),
		"Version: " + s.Version,
		"Last deploy: " + s.LastDeploy,
	}
	var lines []string
	for _, field := range fields {
		lines = append(lines,
			strings.Split(ansi.Hardwrap(field, max(1, width), true), "\n")...)
	}
	return lines
}

func (m model) pane(title string, lines []string, width, height int) string {
	out := make([]string, 0, height+1)
	out = append(out, fit(m.styles.title.Render(title), width))
	for i := 0; i < height; i++ {
		line := ""
		if i < len(lines) {
			line = lines[i]
		}
		out = append(out, fit(line, width))
	}
	return strings.Join(out, "\n")
}

func (m model) details(width, height int) string {
	lines := m.detailLines(width)
	offset := min(m.detailOffset, max(0, len(lines)-height))
	title := "DETAILS"
	if len(lines) > height {
		title += fmt.Sprintf("  lines %d-%d/%d",
			offset+1, min(offset+height, len(lines)), len(lines))
	}
	return m.pane(title, lines[offset:], width, height)
}

func (m model) View() tea.View {
	v := tea.NewView("")
	v.AltScreen = true

	if m.width == 0 || m.height == 0 {
		return v
	}
	if m.width < minWidth || m.height < minHeight {
		lines := []string{
			fmt.Sprintf("Need %dx%d; current %dx%d.",
				minWidth, minHeight, m.width, m.height),
			"Resize terminal. q / Ctrl+C quit.",
		}
		for i := range lines {
			lines[i] = fit(lines[i], m.width)
		}
		v.SetContent(strings.Join(lines[:min(len(lines), m.height)], "\n"))
		return v
	}

	height := m.bodyHeight()
	var body string
	footer := "Up/Down select  Enter details  ? help  q quit"

	switch {
	case m.help:
		body = m.pane("HELP", []string{
			"Up/Down, j/k: select a service",
			"Home/End: first/last service",
			"Enter/Right: open narrow details",
			"Left/Esc: back; [ / ]: scroll details",
			"?: help; q: back or quit",
			"Ctrl+C: quit; Ctrl+Z: suspend",
			"Snapshot only; restart to reload.",
		}, m.width, height)
		footer = "? / Esc close help  Ctrl+C quit"
	case m.width >= splitAt:
		left := m.leftWidth()
		listTitle := "SERVICES"
		if len(m.services) > 0 {
			listTitle += fmt.Sprintf(" %d/%d", m.selected+1, len(m.services))
		}
		list := m.pane(listTitle, m.listLines(left, height), left, height)
		separator := strings.TrimSuffix(strings.Repeat(" | \n", height+1), "\n")
		body = lipgloss.JoinHorizontal(lipgloss.Top,
			list, separator, m.details(m.detailWidth(), height))
	case m.detail:
		body = m.details(m.width, height)
		footer = "Up/Down select  [/] scroll  Esc back  ? help"
	default:
		title := "SERVICES"
		if len(m.services) > 0 {
			title += fmt.Sprintf(" %d/%d", m.selected+1, len(m.services))
		}
		body = m.pane(title,
			m.listLines(m.width, height), m.width, height)
	}

	v.SetContent(strings.Join([]string{
		fit(m.styles.title.Render("SERVICE DASHBOARD"), m.width),
		fit(m.summary, m.width),
		fit("", m.width),
		body,
		fit(footer, m.width),
	}, "\n"))
	return v
}
```

File: services_test.go
```go
package main

import (
	"bytes"
	"strings"
	"testing"
)

const validService = `{
	"name":"api-gateway",
	"status":"up",
	"region":"us-east-1",
	"latency_ms":42,
	"version":"2.14.1",
	"last_deploy":"2026-11-20T14:02:00Z"
}`

func TestDecodeServices(t *testing.T) {
	tests := []struct {
		name string
		json string
		ok   bool
	}{
		{"valid", "[" + validService + "]", true},
		{"empty", "[]", true},
		{"null", "null", false},
		{"object", validService, false},
		{"malformed", "[", false},
		{"trailing document", "[] []", false},
		{"null entry", "[null]", false},
		{"duplicate", "[" + validService + "," + validService + "]", false},
		{"bad status", "[" + strings.Replace(validService,
			`"up"`, `"unknown"`, 1) + "]", false},
		{"missing latency", "[" + strings.Replace(validService,
			`"latency_ms":42,`, "", 1) + "]", false},
		{"negative latency", "[" + strings.Replace(validService,
			`"latency_ms":42`, `"latency_ms":-1`, 1) + "]", false},
		{"bad timestamp", "[" + strings.Replace(validService,
			"2026-11-20T14:02:00Z", "yesterday", 1) + "]", false},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			_, err := decodeServices(strings.NewReader(tt.json))
			if (err == nil) != tt.ok {
				t.Fatalf("error = %v, want success %v", err, tt.ok)
			}
		})
	}
}

func TestFileLimit(t *testing.T) {
	_, err := decodeServices(strings.NewReader(strings.Repeat(" ", maxFileBytes+1)))
	if err == nil {
		t.Fatal("expected oversized-file error")
	}
}

func TestCleanTerminalText(t *testing.T) {
	input := "\x1b[31m東京\x1b[0m\n\t\u202ebilling"
	if got := clean(input); got != "東京billing" {
		t.Fatalf("clean = %q", got)
	}
}

func TestPlainOutput(t *testing.T) {
	services, err := decodeServices(strings.NewReader("[" + validService + "]"))
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	if err := writePlain(&out, services); err != nil {
		t.Fatal(err)
	}
	want := "Name: api-gateway\nStatus: up\nRegion: us-east-1\n" +
		"Latency: 42 ms\nVersion: 2.14.1\nLast deploy: 2026-11-20T14:02:00Z\n"
	if out.String() != want {
		t.Fatalf("output = %q", out.String())
	}
}
```

File: ui_test.go
```go
package main

import (
	"fmt"
	"strings"
	"testing"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
)

func sampleServices(n int) []service {
	services := make([]service, n)
	for i := range services {
		services[i] = service{
			Name:       fmt.Sprintf("service-%04d-東京-e\u0301-👩‍💻", i),
			Status:     []string{"up", "degraded", "down"}[i%3],
			Region:     "us-east-1",
			LatencyMS:  42,
			Version:    "2.14.1",
			LastDeploy: "2026-11-20T14:02:00Z",
		}
	}
	return services
}

func press(m model, code rune) model {
	next, _ := m.Update(tea.KeyPressMsg{Code: code})
	return next.(model)
}

func TestSelectionBoundariesAndNarrowNavigation(t *testing.T) {
	m := newModel(sampleServices(1000))
	m.width, m.height = 60, 24

	m = press(m, tea.KeyUp)
	if m.selected != 0 {
		t.Fatal("selection moved before first service")
	}
	m = press(m, tea.KeyEnd)
	if m.selected != 999 {
		t.Fatal("End did not select last service")
	}
	m = press(m, tea.KeyDown)
	if m.selected != 999 {
		t.Fatal("selection moved past last service")
	}
	m = press(m, tea.KeyEnter)
	if !m.detail {
		t.Fatal("Enter did not open details")
	}
	m = press(m, tea.KeyEsc)
	if m.detail {
		t.Fatal("Esc did not return to list")
	}
	m = press(m, tea.KeyHome)
	if m.selected != 0 {
		t.Fatal("Home did not select first service")
	}
}

func TestEmptyNavigation(t *testing.T) {
	m := newModel(nil)
	m = press(m, tea.KeyDown)
	m = press(m, tea.KeyEnd)
	m = press(m, ']')
	if m.selected != 0 || m.detailOffset != 0 {
		t.Fatal("empty navigation changed selection or offset")
	}
}

func TestFramesStayInsideTerminal(t *testing.T) {
	for _, size := range [][2]int{
		{120, 32}, {80, 24}, {60, 24}, {40, 12}, {20, 5}, {1, 1},
	} {
		for _, count := range []int{0, 8, 1000} {
			for _, state := range []string{"list", "detail", "help"} {
				t.Run(fmt.Sprintf("%dx%d/%d/%s",
					size[0], size[1], count, state), func(t *testing.T) {
					m := newModel(sampleServices(count))
					m.styles = makeTheme(true)
					m.width, m.height = size[0], size[1]
					m.detail = state == "detail"
					m.help = state == "help"
					m.move(count)
					frame := m.View()
					if !frame.AltScreen {
						t.Fatal("alternate screen disabled")
					}
					content := frame.Content
					if lipgloss.Height(content) > m.height {
						t.Fatalf("frame exceeds height: %d", lipgloss.Height(content))
					}
					for _, line := range strings.Split(content, "\n") {
						if lipgloss.Width(line) > m.width {
							t.Fatalf("line exceeds width: %q", line)
						}
					}
					if m.width >= minWidth && m.height >= minHeight &&
						!m.help && !m.detail && count > 0 &&
						!strings.Contains(content, "> ") {
						t.Fatal("selected row is not visible")
					}
				})
			}
		}
	}
}
```

File: README.md
```markdown
# Services dashboard

A read-only file snapshot browser built with Bubble Tea v2 and Lip Gloss v2.

## Build and run

Requires Go 1.27.

    go mod tidy
    go test ./...
    go build -o services-dashboard .
    ./services-dashboard services.json

Flags precede the filename:

    ./services-dashboard --no-tui services.json

`go mod tidy` generates go.sum; commit it when sharing the project.

## Controls

| Key | Action |
| --- | --- |
| Up / Down, k / j | Select previous / next service |
| Home / End | Select first / last service |
| Enter / Right / l | Open details in narrow terminals |
| Left / h / Esc | Return to the list or close help |
| [ / ] | Scroll details up / down |
| ? | Toggle help |
| q | Close help, return from narrow details, or quit |
| Ctrl+C | Quit from anywhere |
| Ctrl+Z | Framework-managed suspend where supported |

Selection stops at the first and last services. Long lists render only their
visible rows. Names truncate by terminal cell width; the detail view wraps
full values and can scroll.

## Layout

At 80×24 and wider, the list stays on the left and details stay on the right.
The list uses roughly one third of the width, capped at 40 columns.

    SERVICE DASHBOARD
    8 services | 5 up | 2 degraded | 1 down | file snapshot

    SERVICES 1/8                | DETAILS
    > api-gateway       up      | Name: api-gateway
      auth-service      up      | Status: up
      billing-worker    degraded| Region: us-east-1
                                  ...

Below 80 columns, including a 60-column tmux split, the list occupies the
whole body. Enter opens the selected service's full-width details; Esc returns.

    SERVICE DASHBOARD
    8 services | 5 up | 2 degraded | 1 down | file snapshot

    SERVICES 1/8
    > api-gateway                                  up
      auth-service                                 up
      billing-worker                               degraded

The minimum interactive size is 40×12. Below that, a size message replaces
the dashboard; quit keys remain active. Resizing preserves selection and
resets detail scrolling.

Clutter audit: border depth is zero. Wide mode uses one separator, with no
outer or nested boxes. Status has two signals: its word and its color.
Only the selected row has a marker. Five rows are reserved for headings,
spacing, and controls; the remaining rows display data.

## Input and output

The input is a JSON array with name, status, region, latency_ms, version,
and last_deploy fields. Status accepts up, degraded, or down and is normalized
to lowercase. Latency must be a nonnegative integer; last_deploy must be
RFC3339. Names must be unique. Unknown fields are permitted.

An empty array displays an empty state. Invalid input fails before entering
the alternate screen. Files larger than 8 MiB are rejected. Terminal escape
sequences, control characters, and bidirectional overrides are removed from
displayed strings.

This is a snapshot, not a live health check. Restart to reread the file.
There is no network access or background polling.

Up is green, degraded is yellow, and down is red. Text labels preserve the
meaning without color. A nonempty NO_COLOR disables application colors.
The interface uses ASCII chrome and requires no special fonts.

--no-tui prints every service and all its fields as plain labeled blocks.
Plain output is also selected automatically when stdin or stdout is not a
terminal, or TERM=dumb. Diagnostics go to stderr.

Exit codes: 0 for normal completion, 1 for input/runtime/output errors,
and 2 for argument errors.

## Verification

Tests cover parsing failures, size limits, terminal-text sanitization, plain
output, navigation boundaries, empty input, large lists, and frame bounds at
120×32, 80×24, 60×24, 40×12, and smaller sizes, including Unicode names.

The dependency APIs were checked against locally installed v2 sources.
Builds and tests were not executed in the read-only delivery environment.

Before distributing, run the commands above, then smoke-test in a terminal:
navigate, resize across 80 columns and below 40×12, open narrow details,
quit normally, interrupt with Ctrl+C, and suspend/resume where supported.
Bubble Tea owns terminal setup, cleanup, signal handling, and panic recovery.
```
