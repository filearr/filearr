package tray

import (
	"bytes"
	"encoding/binary"
	"slices"
	"strings"
	"testing"
	"time"
	"unicode/utf16"
	"unicode/utf8"
)

// menuNow is a Thursday afternoon in a zone that is not UTC.
var menuNow = time.Date(2027, time.January, 14, 15, 30, 0, 0, time.FixedZone("UTC-6", -6*3600))

// healthy is an agent in contact, never scanned, without a schedule.
func healthy() *Status {
	return &Status{
		Host:        "MYPC",
		LastContact: menuNow.Add(-2 * time.Minute),
		Channels:    map[string]Channel{"policy": {}, "commands": {}, "replication": {}},
	}
}

func at(day, hour, minute int) time.Time {
	return time.Date(2027, time.January, day, hour, minute, 0, 0, menuNow.Location())
}

func TestRender(t *testing.T) {
	const connected = "Connected, last check-in 2 min ago"
	hoursAgo := func(n int) time.Time { return menuNow.Add(-time.Duration(n) * time.Hour) }
	// failing breaks one channel after the last contact, 2 h ago: nothing has
	// worked since. The other channels are idle, with 0 failures.
	failing := func(name string, n int, class string) func(*Status) {
		return func(st *Status) {
			st.LastContact = hoursAgo(2)
			st.Channels[name] = Channel{Failures: n, FailingSince: hoursAgo(1), Class: class}
		}
	}
	// stuck breaks channels 3 h ago, while contact goes on.
	stuck := func(names ...string) func(*Status) {
		return func(st *Status) {
			for _, name := range names {
				st.Channels[name] = Channel{Failures: 3, FailingSince: hoursAgo(3), Class: "unreachable"}
			}
		}
	}
	scanning := func(st *Status) { st.ScanRunning, st.ScanRoot, st.ScanSeen = true, `D:\media`, 12480 }
	ended := func(result string, end time.Time) func(*Status) {
		return func(st *Status) { st.LastScanResult, st.LastScanEnd = result, end }
	}
	next := func(at time.Time) func(*Status) { return func(st *Status) { st.NextScan = at } }

	// An empty want is not checked.
	tests := []struct {
		name                   string
		change                 func(*Status)
		connection, scan, next string
		icon                   Icon
	}{
		{"healthy", func(*Status) {}, connected, "Never scanned", "No schedule", Normal},
		{"no contact yet", func(st *Status) { st.LastContact, st.Channels = time.Time{}, nil },
			"Connecting to the server", "", "", Normal},
		{"no contact yet, 2 failures", func(st *Status) {
			st.LastContact = time.Time{}
			st.Channels = map[string]Channel{"commands": {2, hoursAgo(1), "unreachable"}}
		}, "Connecting to the server", "", "", Normal},
		{"never any contact", func(st *Status) {
			st.LastContact = time.Time{}
			st.Channels = map[string]Channel{"commands": {3, hoursAgo(1), "unreachable"}}
		}, "Server not reachable, no check-in yet", "", "", Attention},

		{"unreachable", failing("commands", 3, "unreachable"), "Server not reachable, last check-in 2 h ago", "", "", Attention},
		{"overloaded", failing("commands", 3, "overloaded"), "Server is busy, last check-in 2 h ago", "", "", Attention},
		{"maintenance", failing("commands", 3, "maintenance"), "Server is in maintenance, last check-in 2 h ago", "", "", Attention},
		{"auth", failing("commands", 3, "auth"), "Server refuses this agent, last check-in 2 h ago", "", "", Attention},
		{"timeout", failing("commands", 3, "timeout"), "Server does not answer in time, last check-in 2 h ago", "", "", Attention},
		{"error", failing("commands", 3, "error"), "Contact with the server fails, last check-in 2 h ago", "", "", Attention},
		{"class from a newer service", failing("commands", 3, "flux_error"), "Contact with the server fails, last check-in 2 h ago", "", "", Attention},
		{"2 failures", failing("commands", 2, "unreachable"), "Connected, last check-in 2 h ago", "", "", Normal},

		{"replication fails, no contact since", failing("replication", 3, "overloaded"),
			"Server is busy, last check-in 2 h ago", "", "", Attention},
		{"policy fails, no contact since", failing("policy", 3, "auth"),
			"Server refuses this agent, last check-in 2 h ago", "", "", Attention},

		{"commands stuck", stuck("commands"),
			"Connected, but commands from the server are not arriving", "", "", Attention},
		{"replication stuck", stuck("replication"),
			"Connected, but file changes are not being sent", "", "", Attention},
		{"policy stuck", stuck("policy"),
			"Connected, but settings are not being received", "", "", Attention},
		{"policy and replication stuck", stuck("policy", "replication"),
			"Connected, but settings and file changes are not getting through", "", "", Attention},
		{"commands and policy stuck", stuck("commands", "policy"),
			"Connected, but settings and commands are not getting through", "", "", Attention},
		{"commands and replication stuck", stuck("commands", "replication"),
			"Connected, but commands and file changes are not getting through", "", "", Attention},
		// The channel that had the last contact fails now too: nothing works.
		{"commands stuck, then the server goes down", func(st *Status) {
			stuck("commands")(st)
			failing("replication", 3, "unreachable")(st)
		}, "Server not reachable, last check-in 2 h ago", "", "", Attention},
		{"replication stuck, then the server goes down", func(st *Status) {
			stuck("replication", "policy")(st)
			failing("commands", 3, "timeout")(st)
		}, "Server does not answer in time, last check-in 2 h ago", "", "", Attention},
		// One failure is no fault yet, so it does not change the line.
		{"replication stuck, commands failed once", func(st *Status) {
			stuck("replication")(st)
			st.Channels["commands"] = Channel{Failures: 1, FailingSince: menuNow, Class: "unreachable"}
		}, "Connected, but file changes are not being sent", "", "", Attention},
		{"announced maintenance", func(st *Status) { st.Maintenance = true },
			"Server is in maintenance, last check-in 2 min ago", "", "", Normal},

		{"scanning", scanning, connected, `Scanning D:\media, 12,480 files so far`, "", Scanning},
		{"scanning, 1 file", func(st *Status) { scanning(st); st.ScanSeen = 1 },
			"", `Scanning D:\media, 1 file so far`, "", Scanning},
		{"scanning, 999 files", func(st *Status) { scanning(st); st.ScanSeen = 999 },
			"", `Scanning D:\media, 999 files so far`, "", Scanning},
		{"scanning, millions", func(st *Status) { scanning(st); st.ScanSeen = 1000042 },
			"", `Scanning D:\media, 1,000,042 files so far`, "", Scanning},
		{"scanning, no count yet", func(st *Status) { scanning(st); st.ScanSeen = 0 },
			"", `Scanning D:\media`, "", Scanning},
		{"scanning, no report yet", func(st *Status) { st.ScanRunning = true }, "", "Scanning", "", Scanning},
		{"attention wins over scanning", func(st *Status) { scanning(st); failing("commands", 3, "unreachable")(st) },
			"Server not reachable, last check-in 2 h ago", `Scanning D:\media, 12,480 files so far`, "", Attention},
		{"attention wins over paused", func(st *Status) { st.Paused = true; failing("policy", 3, "error")(st) },
			"", "Scanning is paused", "", Attention},

		{"paused while scanning", func(st *Status) { scanning(st); st.Paused = true },
			"", "Paused, current scan is finishing", "", Scanning},
		{"paused", func(st *Status) { st.Paused = true; st.NextScan = at(14, 22, 0) },
			"", "Scanning is paused", "Next scan: after resuming", Paused},
		{"suspended", func(st *Status) { st.Suspended = true; st.NextScan = at(14, 22, 0) },
			"", "Suspended by the server", "Next scan: after resuming", Paused},
		{"suspended and paused", func(st *Status) { st.Suspended, st.Paused = true, true },
			"", "Suspended by the server", "", Paused},
		{"suspended while scanning", func(st *Status) { scanning(st); st.Suspended = true },
			"", "Suspended by the server, current scan is finishing", "", Scanning},
		{"paused without a schedule", func(st *Status) { st.Paused = true },
			"", "", "No schedule", Paused},

		{"finished", ended("finished", at(14, 4, 5)), "", "Last scan finished today 04:05", "", Normal},
		{"failed", ended("failed", at(14, 4, 5)), "", "Last scan failed today 04:05", "", Normal},
		{"stopped", ended("stopped", at(13, 23, 59)), "", "Last scan was stopped yesterday 23:59", "", Normal},
		{"result from a newer service", ended("odd_result", at(14, 4, 5)), "", "Last scan ended today 04:05", "", Normal},
		{"finished days ago", ended("finished", at(3, 4, 5)), "", "Last scan finished 3 Jan 04:05", "", Normal},
		{"finished last year", ended("finished", time.Date(2026, 12, 31, 4, 5, 0, 0, menuNow.Location())),
			"", "Last scan finished 31 Dec 2026 04:05", "", Normal},
		{"finished, clock set back", ended("finished", at(15, 4, 5)), "", "Last scan finished 15 Jan 04:05", "", Normal},
		{"finished, other time zone", ended("finished", at(14, 4, 5).UTC()), "", "Last scan finished today 04:05", "", Normal},

		{"next today", next(at(14, 22, 0)), "", "", "Next scan: today 22:00", Normal},
		{"next tomorrow", next(at(15, 0, 0).UTC()), "", "", "Next scan: tomorrow 00:00", Normal},
		{"next later", next(at(20, 22, 0)), "", "", "Next scan: 20 Jan 22:00", Normal},
		{"next is due", next(at(13, 22, 0)), "", "", "Next scan: today 15:30", Normal},
		{"next at start", func(st *Status) { st.OnStartOnly = true }, "", "", "Next scan: when the agent starts", Normal},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			st := healthy()
			tt.change(st)
			m := Render(st, menuNow, "")
			if m.Lines[0] != "Filearr on MYPC" {
				t.Errorf("title = %q", m.Lines[0])
			}
			for i, want := range []string{tt.connection, tt.scan, tt.next} {
				if want != "" && m.Lines[i+1] != want {
					t.Errorf("line %d = %q, want %q", i+1, m.Lines[i+1], want)
				}
			}
			if m.Icon != tt.icon {
				t.Errorf("icon = %d, want %d", m.Icon, tt.icon)
			}
			if want := m.Lines[0] + "\n" + m.Lines[1]; m.Tooltip != want {
				t.Errorf("tooltip = %q, want %q", m.Tooltip, want)
			}
		})
	}
}

func TestRenderAge(t *testing.T) {
	for _, tt := range []struct {
		age  time.Duration
		want string
	}{
		{-3 * time.Hour, "just now"}, // the clock was set back
		{0, "just now"},
		{59 * time.Second, "just now"},
		{time.Minute, "1 min ago"},
		{59*time.Minute + 59*time.Second, "59 min ago"},
		{time.Hour, "1 h ago"},
		{23*time.Hour + 59*time.Minute, "23 h ago"},
		{24 * time.Hour, "1 day ago"},
		{49 * time.Hour, "2 days ago"},
	} {
		st := healthy()
		st.LastContact = menuNow.Add(-tt.age)
		if got, want := Render(st, menuNow, "").Lines[1], "Connected, last check-in "+tt.want; got != want {
			t.Errorf("%v: %q, want %q", tt.age, got, want)
		}
	}
}

func TestRenderItems(t *testing.T) {
	type items = []Item
	tests := []struct {
		name   string
		change func(*Status)
		want   items
	}{
		{"all allowed", func(*Status) {}, items{
			{"scan", "Scan now", true},
			{"pause", "Pause scanning", true},
			{"inventory", "Run inventory now", true},
			{"settings", "Open settings...", true},
			{"logs", "View logs...", true},
			{"hide", "Hide until next sign-in", true},
		}},
		{"paused", func(st *Status) { st.Paused = true; st.Refused = map[string]string{"scan": "scan_paused"} }, items{
			{"scan", "Scan now (paused)", false},
			{"resume", "Resume scanning", true},
			{"inventory", "Run inventory now", true},
			{"settings", "Open settings...", true},
			{"logs", "View logs...", true},
			{"hide", "Hide until next sign-in", true},
		}},
		// The rules allow a pause and a resume here, but neither would do anything.
		{"suspended and paused", func(st *Status) {
			st.Suspended, st.Paused = true, true
			st.Refused = map[string]string{"scan": "central_suspended", "inventory": "central_suspended"}
		}, items{
			{"scan", "Scan now (suspended by the server)", false},
			{"pause", "Pause scanning (suspended by the server)", false},
			{"inventory", "Run inventory now (suspended by the server)", false},
			{"settings", "Open settings...", true},
			{"logs", "View logs...", true},
			{"hide", "Hide until next sign-in", true},
		}},
		{"ordinary user while suspended", func(st *Status) {
			st.Suspended = true
			st.Refused = map[string]string{}
			for _, a := range []string{"scan", "pause", "resume", "inventory", "page"} {
				st.Refused[a] = "administrators_only"
			}
		}, items{
			{"scan", "Scan now (administrators only)", false},
			{"pause", "Pause scanning (administrators only)", false},
			{"inventory", "Run inventory now (administrators only)", false},
			{"settings", "Open settings... (administrators only)", false},
			{"logs", "View logs... (administrators only)", false},
			{"hide", "Hide until next sign-in", true},
		}},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			st := healthy()
			tt.change(st)
			if got := Render(st, menuNow, "").Items; !slices.Equal(got, tt.want) {
				t.Errorf("items:\n got %v\nwant %v", got, tt.want)
			}
		})
	}
}

func TestRenderRefusals(t *testing.T) {
	for code, reason := range map[string]string{
		"local_control_denied": "managed by server",
		"administrators_only":  "administrators only",
		"web_ui_disabled":      "local page is turned off",
		"policy_stale":         "no contact with the server for too long",
		"central_suspended":    "suspended by the server",
		"scan_paused":          "paused",
		"scan_running":         "scan is running",
		"no_folders":           "no folders are set up",
		"central_refused":      "the server did not accept it",
		"server_unreachable":   "the server could not be reached",
		"control_unavailable":  "not available",
		"brand_new_code":       "not available",
	} {
		st := healthy()
		st.Refused = map[string]string{"scan": code}
		got, want := Render(st, menuNow, "").Items[0], Item{"scan", "Scan now (" + reason + ")", false}
		if got != want {
			t.Errorf("%s: %v, want %v", code, got, want)
		}
	}
}

func TestRenderServiceSilent(t *testing.T) {
	m := Render(nil, menuNow, "")
	if want := [4]string{"Filearr", "The Filearr service is not answering"}; m.Lines != want {
		t.Errorf("lines = %q, want %q", m.Lines, want)
	}
	if m.Icon != Attention {
		t.Errorf("icon = %d, want Attention", m.Icon)
	}
	if want := "Filearr\nThe Filearr service is not answering"; m.Tooltip != want {
		t.Errorf("tooltip = %q, want %q", m.Tooltip, want)
	}
	want := []Item{
		{"scan", "Scan now (service is not answering)", false},
		{"pause", "Pause scanning (service is not answering)", false},
		{"inventory", "Run inventory now (service is not answering)", false},
		{"settings", "Open settings... (service is not answering)", false},
		{"logs", "View logs... (service is not answering)", false},
		{"hide", "Hide until next sign-in", true},
	}
	if !slices.Equal(m.Items, want) {
		t.Errorf("items:\n got %v\nwant %v", m.Items, want)
	}
}

func TestRenderNotice(t *testing.T) {
	st := healthy()
	st.NextScan = at(14, 22, 0)
	st.ScanRunning, st.ScanRoot = true, `D:\media`
	m := Render(st, menuNow, "Scan started")
	want := [4]string{"Filearr on MYPC", "Connected, last check-in 2 min ago", "Scan started", "Next scan: today 22:00"}
	if m.Lines != want || m.Icon != Scanning {
		t.Errorf("lines = %q, icon %d; want %q, icon %d", m.Lines, m.Icon, want, Scanning)
	}
	if got := Render(nil, menuNow, "The scan could not be started").Lines[2]; got != "The scan could not be started" {
		t.Errorf("notice without a service = %q", got)
	}
}

// A folder name can hold nearly any character. In the menu it must stay one
// line of plain text.
func TestRenderHostileText(t *testing.T) {
	for _, tt := range []struct{ root, want string }{
		{`D:\R&B`, `Scanning D:\R&&B`},
		{`D:\a && b`, `Scanning D:\a &&&& b`},
		{"/srv/a\nb\r\tc\x00d", "Scanning /srv/a b  c d"},
		{"/srv/a\u2028b\u2029c\u0085d", "Scanning /srv/a b c d"},
		{"/srv/\u202egpj.exe", "Scanning /srv/ gpj.exe"}, // would turn the line around
		{"/srv/\u00dcbung \U0001f3b5", "Scanning /srv/\u00dcbung \U0001f3b5"},
	} {
		st := healthy()
		st.ScanRunning, st.ScanRoot = true, tt.root
		if got := Render(st, menuNow, "").Lines[2]; got != tt.want {
			t.Errorf("root %q: %q, want %q", tt.root, got, tt.want)
		}
	}
	if got := Render(healthy(), menuNow, "one & two\nthree").Lines[2]; got != "one && two three" {
		t.Errorf("notice = %q", got)
	}
}

// The title goes to the menu and to the tooltip, which needs no doubled "&".
func TestRenderHostWithAmpersand(t *testing.T) {
	st := healthy()
	st.Host = "R&D"
	m := Render(st, menuNow, "")
	if m.Lines[0] != "Filearr on R&&D" {
		t.Errorf("title = %q", m.Lines[0])
	}
	if want := "Filearr on R&D\nConnected, last check-in 2 min ago"; m.Tooltip != want {
		t.Errorf("tooltip = %q, want %q", m.Tooltip, want)
	}
}

func TestRenderLongFolder(t *testing.T) {
	// "&" is doubled for the menu; the cut must not count or split the pair.
	for _, filler := range []string{"x", "&", "\u00fc", "\U0001f3b5"} {
		st := healthy()
		st.ScanRunning, st.ScanSeen = true, 5
		st.ScanRoot = `D:\start` + strings.Repeat(filler, 285) + `\theend`
		line := strings.ReplaceAll(Render(st, menuNow, "").Lines[2], "&&", "&")

		folder, ok := strings.CutPrefix(line, "Scanning ")
		folder, ok2 := strings.CutSuffix(folder, ", 5 files so far")
		if !ok || !ok2 {
			t.Fatalf("line = %q", line)
		}
		if n := utf8.RuneCountInString(folder); n != 60 || !utf8.ValidString(folder) {
			t.Errorf("folder has %d characters, want 60: %q", n, folder)
		}
		if !strings.HasPrefix(folder, `D:\start`) || !strings.HasSuffix(folder, `\theend`) || strings.Count(folder, "…") != 1 {
			t.Errorf("folder = %q, want both ends and one ellipsis", folder)
		}
	}
}

func TestRenderTooltipLimit(t *testing.T) {
	// Two lengths, so that the limit falls once inside a surrogate pair.
	for _, host := range []string{strings.Repeat("\U0001f3b5", 90), "A" + strings.Repeat("\U0001f3b5", 90)} {
		st := healthy()
		st.Host = host
		tip := Render(st, menuNow, "").Tooltip
		n := len(utf16.Encode([]rune(tip)))
		if n > 127 || n < 126 {
			t.Errorf("tooltip has %d UTF-16 characters, want 126 or 127", n)
		}
		if !strings.HasPrefix(tip, "Filearr on "+host[:8]) || !strings.HasSuffix(tip, "\U0001f3b5…") {
			t.Errorf("tooltip = %q", tip)
		}
	}
}

func TestIcons(t *testing.T) {
	seen := map[string]Icon{}
	for _, icon := range []Icon{Normal, Scanning, Paused, Attention} {
		ico := icon.ICO()
		if other, dup := seen[string(ico)]; dup {
			t.Errorf("icons %d and %d are the same", icon, other)
		}
		seen[string(ico)] = icon

		le := binary.LittleEndian
		if len(ico) < 6 || le.Uint16(ico) != 0 || le.Uint16(ico[2:]) != 1 {
			t.Fatalf("icon %d: no ICO header", icon)
		}
		var sizes []int
		for i := range int(le.Uint16(ico[4:])) {
			entry := ico[6+16*i:][:16]
			size := int(entry[0])
			sizes = append(sizes, size)
			if int(entry[1]) != size || le.Uint16(entry[6:]) != 32 {
				t.Errorf("icon %d, %d px: not square or not 32 bits", icon, size)
			}
			data := ico[le.Uint32(entry[12:]):][:le.Uint32(entry[8:])]
			// A bitmap header, then the colours, then a 1-bit mask in 4-byte rows.
			// The height counts colours and mask.
			if le.Uint32(data) != 40 || int(le.Uint32(data[4:])) != size ||
				int(le.Uint32(data[8:])) != 2*size || le.Uint16(data[14:]) != 32 {
				t.Errorf("icon %d, %d px: wrong bitmap header", icon, size)
			}
			if want := 40 + size*size*4 + size*((size+31)/32*4); len(data) != want {
				t.Fatalf("icon %d, %d px: %d bytes, want %d", icon, size, len(data), want)
			}
			pixels := data[40:][:size*size*4]
			if pixels[3] != 0 || bytes.Count(pixels, []byte{0}) == len(pixels) {
				t.Errorf("icon %d, %d px: corner not transparent, or empty", icon, size)
			}
		}
		if want := []int{16, 20, 24, 32, 48}; !slices.Equal(sizes, want) {
			t.Errorf("icon %d: sizes %v, want %v", icon, sizes, want)
		}
	}
}
