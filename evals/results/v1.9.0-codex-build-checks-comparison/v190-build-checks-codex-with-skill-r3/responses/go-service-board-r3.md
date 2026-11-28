File: go.mod
```go
module example.com/service-dashboard

go 1.27.0

require (
	charm.land/bubbletea/v2 v2.1.0
	charm.land/lipgloss/v2 v2.1.1
	github.com/rivo/uniseg v0.4.7
	golang.org/x/term v0.30.0
)
```

File: main.go
```go
package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
	"github.com/rivo/uniseg"
	"golang.org/x/term"
)

type service struct {
	Name       string    `json:"name"`
	Status     string    `json:"status"`
	Region     string    `json:"region"`
	LatencyMS  *int64    `json:"latency_ms"`
	Version    string    `json:"version"`
	LastDeploy time.Time `json:"last_deploy"`
}

const maxFileSize = 16 << 20

func loadServices(path string) ([]service, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	return decodeServices(f)
}

func decodeServices(r io.Reader) ([]service, error) {
	data, err := io.ReadAll(io.LimitReader(r, maxFileSize+1))
	if err != nil {
		return nil, fmt.Errorf("read services: %w", err)
	}
	if len(data) > maxFileSize {
		return nil, errors.New("services file exceeds 16 MiB")
	}
	if !utf8.Valid(data) {
		return nil, errors.New("services file must contain valid UTF-8")
	}
	if !strings.HasPrefix(strings.TrimSpace(string(data)), "[") {
		return nil, errors.New("services file must contain a JSON array")
	}

	var services []service
	if err := json.Unmarshal(data, &services); err != nil {
		return nil, fmt.Errorf("decode services: %w", err)
	}

	names := make(map[string]bool, len(services))
	for i := range services {
		s := &services[i]
		for _, field := range []struct {
			name  string
			value string
		}{
			{"name", s.Name}, {"region", s.Region}, {"version", s.Version},
		} {
			if strings.TrimSpace(field.value) == "" {
				return nil, fmt.Errorf("service %d: %s is required", i+1, field.name)
			}
			for _, ch := range field.value {
				if unicode.IsControl(ch) || (unicode.Is(unicode.Cf, ch) &&
					ch != '\u200c' && ch != '\u200d') ||
					ch == '\u2028' || ch == '\u2029' {
					return nil, fmt.Errorf("service %d: %s contains control characters", i+1, field.name)
				}
			}
		}
		if names[s.Name] {
			return nil, fmt.Errorf("service %d: duplicate name %q", i+1, s.Name)
		}
		names[s.Name] = true
		switch s.Status {
		case "up", "degraded", "down":
		default:
			return nil, fmt.Errorf("service %d: status must be up, degraded, or down", i+1)
		}
		if s.LatencyMS == nil || *s.LatencyMS < 0 {
			return nil, fmt.Errorf("service %d: latency_ms must be a nonnegative integer", i+1)
		}
		if s.LastDeploy.IsZero() {
			return nil, fmt.Errorf("service %d: last_deploy is required", i+1)
		}
	}
	return services, nil
}

type palette struct {
	title, muted, selected lipgloss.Style
	up, degraded, down     lipgloss.Style
}

func newPalette(dark, color bool) palette {
	p := palette{
		title:    lipgloss.NewStyle().Bold(true),
		selected: lipgloss.NewStyle().Bold(true),
	}
	if !color {
		return p
	}
	choose := lipgloss.LightDark(dark)
	p.title = p.title.Foreground(choose(lipgloss.Color("#174EA6"), lipgloss.Color("#91BBFF")))
	p.muted = lipgloss.NewStyle().Foreground(choose(lipgloss.Color("#545B66"), lipgloss.Color("#A3ADBD")))
	p.up = lipgloss.NewStyle().Foreground(choose(lipgloss.Color("#16703B"), lipgloss.Color("#67D995")))
	p.degraded = lipgloss.NewStyle().Foreground(choose(lipgloss.Color("#876000"), lipgloss.Color("#F2CD68")))
	p.down = lipgloss.NewStyle().Foreground(choose(lipgloss.Color("#B42332"), lipgloss.Color("#FF8490")))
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
	services            []service
	selected, top       int
	width, height       int
	detail, detailScroll int
	colors              bool
	styles              palette
}

func newModel(services []service, colors bool) model {
	return model{
		services: services,
		colors:   colors,
		styles:   newPalette(true, colors),
	}
}

func (m model) Init() tea.Cmd {
	if m.colors {
		return tea.RequestBackgroundColor
	}
	return nil
}

func (m model) bodyHeight() int {
	return max(1, m.height-4)
}

func (m model) detailWidth() int {
	if m.width < 80 {
		return max(1, m.width)
	}
	return m.width - m.listWidth() - 3
}

func (m model) listWidth() int {
	return min(38, m.width*2/5)
}

func (m *model) normalize() {
	m.selected = max(0, min(m.selected, len(m.services)-1))
	rows := max(1, m.bodyHeight()-1)
	if m.selected < m.top {
		m.top = m.selected
	}
	if m.selected >= m.top+rows {
		m.top = m.selected - rows + 1
	}
	m.top = max(0, min(m.top, max(0, len(m.services)-rows)))
	maxScroll := max(0, len(m.detailLines(m.detailWidth()))-(m.bodyHeight()-1))
	m.detailScroll = max(0, min(m.detailScroll, maxScroll))
}

func (m model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = max(0, msg.Width), max(0, msg.Height)
	case tea.BackgroundColorMsg:
		m.styles = newPalette(msg.IsDark(), m.colors)
	case tea.KeyPressMsg:
		before := m.selected
		switch msg.String() {
		case "q", "ctrl+c":
			return m, tea.Quit
		case "ctrl+z":
			return m, tea.Suspend
		case "esc":
			m.detail = 0
		case "enter", "right":
			if len(m.services) > 0 {
				m.detail = 1
			}
		case "left":
			m.detail = 0
		case "up", "k":
			m.selected--
		case "down", "j":
			m.selected++
		case "home", "g":
			m.selected = 0
		case "end", "G":
			m.selected = len(m.services) - 1
		case "pgup":
			m.selected -= max(1, m.bodyHeight()-2)
		case "pgdown":
			m.selected += max(1, m.bodyHeight()-2)
		case "[":
			m.detailScroll--
		case "]":
			m.detailScroll++
		}
		m.selected = max(0, min(m.selected, len(m.services)-1))
		if before != m.selected {
			m.detailScroll = 0
		}
	}
	m.normalize()
	return m, nil
}

// clip truncates at grapheme boundaries, measuring terminal cells rather than bytes.
func clip(s string, width int) string {
	if width <= 0 {
		return ""
	}
	if lipgloss.Width(s) <= width {
		return s
	}
	if width <= 3 {
		return strings.Repeat(".", width)
	}
	var out strings.Builder
	g := uniseg.NewGraphemes(s)
	used := 0
	for g.Next() {
		w := g.Width()
		if used+w > width-3 {
			break
		}
		out.WriteString(g.Str())
		used += w
	}
	return out.String() + "..."
}

func wrap(s string, width int) []string {
	width = max(1, width)
	var lines []string
	var line strings.Builder
	used := 0
	g := uniseg.NewGraphemes(s)
	for g.Next() {
		w := g.Width()
		if used+w > width && line.Len() > 0 {
			lines = append(lines, line.String())
			line.Reset()
			used = 0
		}
		// The minimum interactive width exceeds any normal grapheme width.
		if w > width {
			line.WriteString("?")
			used++
		} else {
			line.WriteString(g.Str())
			used += w
		}
	}
	if line.Len() > 0 || len(lines) == 0 {
		lines = append(lines, line.String())
	}
	return lines
}

func (m model) detailLines(width int) []string {
	if len(m.services) == 0 {
		return []string{"No service selected."}
	}
	s := m.services[m.selected]
	var lines []string
	add := func(label, value string) {
		lines = append(lines, wrap(label+value, width)...)
		lines = append(lines, "")
	}
	add("Name: ", s.Name)
	lines = append(lines, "Status: "+m.styles.status(s.Status), "")
	add("Region: ", s.Region)
	add("Latency: ", fmt.Sprintf("%d ms", *s.LatencyMS))
	add("Version: ", s.Version)
	add("Last deploy: ", s.LastDeploy.UTC().Format(time.RFC3339))
	return lines
}

func (m model) listLines(width, height int) []string {
	position := 0
	if len(m.services) > 0 {
		position = m.selected + 1
	}
	lines := []string{m.styles.title.Render(clip(
		fmt.Sprintf("SERVICES  %d/%d", position, len(m.services)), width))}
	if len(m.services) == 0 {
		return append(lines, clip("No services in file.", width))
	}
	for i := m.top; i < len(m.services) && len(lines) < height; i++ {
		s := m.services[i]
		marker := "  "
		if i == m.selected {
			marker = "> "
		}
		nameWidth := max(1, width-2-2-8)
		name := clip(s.Name, nameWidth)
		name += strings.Repeat(" ", max(0, nameWidth-lipgloss.Width(name)))
		if i == m.selected {
			name = m.styles.selected.Render(name)
		}
		lines = append(lines, marker+name+"  "+m.styles.status(s.Status))
	}
	return lines
}

func (m model) details(width, height int) []string {
	all := m.detailLines(width)
	rows := max(1, height-1)
	start := min(m.detailScroll, max(0, len(all)-rows))
	title := "DETAILS"
	if len(all) > rows {
		title += fmt.Sprintf("  %d-%d/%d", start+1, min(start+rows, len(all)), len(all))
	}
	lines := []string{m.styles.title.Render(clip(title, width))}
	return append(lines, all[start:min(start+rows, len(all))]...)
}

func padded(lines []string, width, height int) []string {
	result := make([]string, height)
	for i := range result {
		if i < len(lines) {
			result[i] = lines[i]
		}
		result[i] += strings.Repeat(" ", max(0, width-lipgloss.Width(result[i])))
	}
	return result
}

func (m model) View() tea.View {
	content := "Starting..."
	if m.width > 0 && m.height > 0 {
		switch {
		case m.width < 40 || m.height < 10:
			lines := []string{
				clip("Terminal too small: need 40 columns x 10 rows.", m.width),
				clip("Resize the terminal, or press q to quit.", m.width),
			}
			content = strings.Join(lines[:min(len(lines), m.height)], "\n")
		default:
			header := m.styles.title.Render(clip("SERVICE DASHBOARD", m.width))
			subtitle := m.styles.muted.Render(clip("File snapshot | no live polling", m.width))
			h := m.bodyHeight()
			var body []string
			if m.width >= 80 {
				leftWidth := m.listWidth()
				rightWidth := m.detailWidth()
				left := padded(m.listLines(leftWidth, h), leftWidth, h)
				right := padded(m.details(rightWidth, h), rightWidth, h)
				for i := 0; i < h; i++ {
					body = append(body, left[i]+" | "+right[i])
				}
			} else if m.detail == 1 {
				body = padded(m.details(m.width, h), m.width, h)
			} else {
				body = padded(m.listLines(m.width, h), m.width, h)
			}
			hint := "up/down select | [/] details scroll | q quit"
			if m.width < 80 {
				if m.detail == 1 {
					hint = "Esc list | [/] scroll | up/down select | q quit"
				} else {
					hint = "up/down select | Enter details | q quit"
				}
			}
			content = header + "\n" + subtitle + "\n" +
				strings.Join(body, "\n") + "\n\n" +
				m.styles.muted.Render(clip(hint, m.width))
		}
	}
	v := tea.NewView(content)
	v.AltScreen = true
	return v
}

func writePlain(w io.Writer, services []service) error {
	if len(services) == 0 {
		_, err := fmt.Fprintln(w, "No services in file.")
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
			s.Name, s.Status, s.Region, *s.LatencyMS, s.Version,
			s.LastDeploy.UTC().Format(time.RFC3339)); err != nil {
			return err
		}
	}
	return nil
}

func run(args []string) error {
	flags := flag.NewFlagSet("service-dashboard", flag.ContinueOnError)
	flags.SetOutput(os.Stderr)
	plain := flags.Bool("no-tui", false, "print all services without terminal control sequences")
	flags.Usage = func() {
		fmt.Fprintln(os.Stderr, "Usage: service-dashboard [--no-tui] services.json")
		flags.PrintDefaults()
	}
	if err := flags.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return nil
		}
		return err
	}
	if flags.NArg() != 1 {
		flags.Usage()
		return errors.New("provide exactly one services JSON file")
	}
	services, err := loadServices(flags.Arg(0))
	if err != nil {
		return err
	}
	if *plain || !term.IsTerminal(int(os.Stdin.Fd())) ||
		!term.IsTerminal(int(os.Stdout.Fd())) || os.Getenv("TERM") == "dumb" {
		return writePlain(os.Stdout, services)
	}
	_, noColor := os.LookupEnv("NO_COLOR")
	_, err = tea.NewProgram(newModel(services, !noColor)).Run()
	return err
}

func main() {
	if err := run(os.Args[1:]); err != nil {
		// Run has returned, so Bubble Tea has released the terminal.
		fmt.Fprintf(os.Stderr, "service-dashboard: %v\n", err)
		os.Exit(1)
	}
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

const validJSON = `[{
	"name":"api",
	"status":"up",
	"region":"us-east-1",
	"latency_ms":0,
	"version":"1.0.0",
	"last_deploy":"2026-11-20T14:02:00Z"
}]`

func TestDecode(t *testing.T) {
	tests := []struct {
		name, input string
		ok          bool
	}{
		{"valid", validJSON, true},
		{"empty", "[]", true},
		{"null", "null", false},
		{"object", "{}", false},
		{"trailing data", validJSON + " true", false},
		{"invalid status", strings.Replace(validJSON, `"up"`, `"unknown"`, 1), false},
		{"negative latency", strings.Replace(validJSON, `"latency_ms":0`, `"latency_ms":-1`, 1), false},
		{"missing latency", strings.Replace(validJSON, `"latency_ms":0,`, "", 1), false},
		{"missing name", strings.Replace(validJSON, `"api"`, `""`, 1), false},
		{"bad timestamp", strings.Replace(validJSON, "2026-11-20T14:02:00Z", "yesterday", 1), false},
		{"terminal escape", strings.Replace(validJSON, `"api"`, `"api\u001b[2J"`, 1), false},
		{"duplicate", "[" + validJSON[1:len(validJSON)-1] + "," + validJSON[1:len(validJSON)-1] + "]", false},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			_, err := decodeServices(strings.NewReader(tt.input))
			if (err == nil) != tt.ok {
				t.Fatalf("error = %v, want success %v", err, tt.ok)
			}
		})
	}
}

func sampleModel(t *testing.T) model {
	t.Helper()
	services, err := decodeServices(strings.NewReader(validJSON))
	if err != nil {
		t.Fatal(err)
	}
	original := services[0]
	for i := 1; i < 100; i++ {
		s := original
		s.Name = fmt.Sprintf("サービス-e\u0301-%d", i)
		services = append(services, s)
	}
	return newModel(services, false)
}

func press(m model, code rune) model {
	next, _ := m.Update(tea.KeyPressMsg{Code: code})
	return next.(model)
}

func TestSelectionAndViewport(t *testing.T) {
	m := sampleModel(t)
	next, _ := m.Update(tea.WindowSizeMsg{Width: 80, Height: 24})
	m = next.(model)
	for i := 0; i < 150; i++ {
		m = press(m, 'j')
	}
	if m.selected != 99 || m.top > m.selected ||
		m.selected >= m.top+m.bodyHeight()-1 {
		t.Fatalf("selection not visible: selected=%d top=%d", m.selected, m.top)
	}
	for i := 0; i < 150; i++ {
		m = press(m, 'k')
	}
	if m.selected != 0 || m.top != 0 {
		t.Fatalf("selection did not clamp to start: %+v", m)
	}
}

func TestFramesFit(t *testing.T) {
	for _, size := range [][2]int{
		{120, 30}, {80, 24}, {60, 24}, {40, 10}, {39, 9}, {1, 1},
	} {
		for _, details := range []int{0, 1} {
			m := sampleModel(t)
			m.detail = details
			next, _ := m.Update(tea.WindowSizeMsg{Width: size[0], Height: size[1]})
			m = next.(model)
			frame := m.View()
			if !frame.AltScreen {
				t.Fatal("alternate screen disabled")
			}
			if lipgloss.Width(frame.Content) > size[0] ||
				lipgloss.Height(frame.Content) > size[1] {
				t.Fatalf("%dx%d detail=%d: frame is %dx%d",
					size[0], size[1], details,
					lipgloss.Width(frame.Content), lipgloss.Height(frame.Content))
			}
		}
	}
}

func TestEmptyNavigation(t *testing.T) {
	m := newModel(nil, false)
	for _, key := range []rune{'j', 'k', 'G', 'g', '[', ']'} {
		m = press(m, key)
	}
	if m.selected != 0 || m.top != 0 || m.detailScroll != 0 {
		t.Fatalf("invalid empty state: %+v", m)
	}
}

func TestUnicodeClipping(t *testing.T) {
	for _, text := range []string{"服务列表", "e\u0301e\u0301e\u0301", "👩‍💻 dashboard"} {
		for width := 0; width < 15; width++ {
			if got := clip(text, width); lipgloss.Width(got) > width {
				t.Fatalf("clip(%q, %d) = %q", text, width, got)
			}
		}
	}
}

func TestPlainOutput(t *testing.T) {
	services, err := decodeServices(strings.NewReader(validJSON))
	if err != nil {
		t.Fatal(err)
	}
	var out strings.Builder
	if err := writePlain(&out, services); err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{
		"Name: api", "Status: up", "Region: us-east-1",
		"Latency: 0 ms", "Version: 1.0.0",
		"Last deploy: 2026-11-20T14:02:00Z",
	} {
		if !strings.Contains(out.String(), want) {
			t.Errorf("missing %q", want)
		}
	}
	if strings.Contains(out.String(), "\x1b") {
		t.Fatal("plain output contains escape sequences")
	}
}
```

File: README.md
```markdown
# Service dashboard

A read-only service snapshot dashboard using Bubble Tea v2 and Lip Gloss v2.

## Run

Requires Go 1.27.

```sh
go mod tidy
go test ./...
go build -o service-dashboard .
./service-dashboard services.json
```

The JSON file is loaded and validated before entering the alternate screen.
Restart the dashboard to load file changes. No network requests or live polling
are performed.

## Controls

| Key | Action |
| --- | --- |
| Up / Down, k / j | Select previous / next service |
| Home / End, g / G | Select first / last service |
| Page Up / Page Down | Move selection by a page |
| Enter / Right | Open details on narrow terminals |
| Esc / Left | Return to the narrow list |
| [ / ] | Scroll details up / down |
| q / Ctrl+C | Quit |
| Ctrl+Z | Suspend where supported |

The list remains the navigation target when both panes are visible.
Mouse capture is disabled.

Status text is green for up, yellow for degraded, and red for down.
Literal status names preserve meaning in monochrome; `>` marks selection.
Set NO_COLOR to disable application colors.

## Layout

80×24 and wider:

```text
SERVICE DASHBOARD
File snapshot | no live polling
SERVICES  1/8                   | DETAILS
> api-gateway       up          | Name: api-gateway
  auth-service      up          |
  billing-worker    degraded    | Status: up
                                |
                                | Region: us-east-1
```

At 60 columns, the list occupies the full width. Enter opens details;
Esc returns without losing the selection. Names truncate at grapheme
boundaries in the list. Details wrap and can be scrolled to read full values.

Below 40 columns or 10 rows, a resize message replaces the dashboard.
Quit and suspend bindings remain available.

There are no nested borders: one separator divides the wide layout.
Only the selected row has a marker; status uses color plus its literal name.

## Plain output

```sh
./service-dashboard --no-tui services.json
./service-dashboard services.json > snapshot.txt
```

Nonterminal input or output, and TERM=dumb, automatically select plain output.
It includes every field for every service without ANSI control sequences.

## Input contract

The root must be a JSON array. An empty array is valid.

Each service requires a unique, nonblank name, status, region, nonnegative
integer latency_ms, version, and RFC3339 last_deploy timestamp.
Status must be up, degraded, or down. Unknown object fields are ignored.

Files larger than 16 MiB, invalid UTF-8, and terminal control characters in
displayed strings are rejected. Errors go to stderr with a nonzero exit code.

## Verification

Tests cover malformed input, empty data, selection boundaries, large-list
scrolling, Unicode clipping, plain output, and frame bounds at several sizes.

This project was supplied in a read-only session; its build and tests were
not executed there. Before distribution, run the commands above and smoke-test
resize, q, Ctrl+C, and suspend/resume in your team's terminals. Bubble Tea owns
terminal setup and cleanup.
```