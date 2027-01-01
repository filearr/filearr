package tray

// menu.go turns a Status into the text and the icon the tray shows. It makes no
// Windows calls and reads no clock, so every state can be tested anywhere.

import (
	_ "embed" // for the icon files
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode"
	"unicode/utf16"
)

// Icon is the state the tray icon shows. The four differ in shape.
type Icon int

const (
	Normal Icon = iota
	Scanning
	Paused
	Attention
)

var (
	//go:embed icons/normal.ico
	normalICO []byte
	//go:embed icons/scanning.ico
	scanningICO []byte
	//go:embed icons/paused.ico
	pausedICO []byte
	//go:embed icons/attention.ico
	attentionICO []byte
)

// ICO is the icon as a Windows .ico file.
func (i Icon) ICO() []byte {
	switch i {
	case Scanning:
		return scanningICO
	case Paused:
		return pausedICO
	case Attention:
		return attentionICO
	}
	return normalICO
}

// Item is one menu entry the person can click. ID is "scan", "pause", "resume",
// "inventory", "settings", "logs" or "hide".
type Item struct {
	ID, Text string
	Enabled  bool
}

// Menu is everything the tray shows. Lines and the items' texts are ready for a
// Windows menu: one line each, with "&" doubled because a single one underlines
// the next letter. The tooltip is plain text.
type Menu struct {
	Icon    Icon
	Lines   [4]string // title, connection, scan, next scan; "": leave out
	Items   []Item
	Tooltip string
}

const (
	failuresForAttention = 3   // in a row, on any one channel
	maxFolder            = 60  // characters of a folder path
	maxTooltip           = 127 // UTF-16 characters; Windows has room for no more
)

// Render draws the status as seen at now, in now's time zone. A nil st means
// that the service does not answer. A notice, the result of an action, takes
// the place of the scan line.
func Render(st *Status, now time.Time, notice string) Menu {
	m := Menu{Icon: icon(st), Items: items(st)}
	if st == nil {
		m.Lines = [4]string{"Filearr", "The Filearr service is not answering"}
	} else {
		m.Lines = [4]string{title(st.Host), connectionLine(st, now), scanLine(st, now), nextScanLine(st, now)}
	}
	if notice != "" {
		m.Lines[2] = oneLine(notice)
	}
	m.Tooltip = cutTooltip(m.Lines[0] + "\n" + m.Lines[1])
	for i, line := range m.Lines {
		m.Lines[i] = strings.ReplaceAll(line, "&", "&&")
	}
	return m
}

// starting is what the tray shows until the service has answered for the first
// time, or has failed to. Until then only hiding works.
func starting() Menu {
	m := Menu{
		Icon:  Normal,
		Lines: [4]string{"Filearr", "Asking the service for its status"},
		Items: items(&Status{}),
	}
	for i := range m.Items {
		m.Items[i].Enabled = m.Items[i].ID == "hide"
	}
	m.Tooltip = m.Lines[0] + "\n" + m.Lines[1]
	return m
}

func icon(st *Status) Icon {
	switch {
	case st == nil || failing(st, "commands") || failing(st, "policy") || failing(st, "replication"):
		return Attention
	case st.ScanRunning:
		return Scanning
	case st.Paused || st.Suspended:
		return Paused
	}
	return Normal
}

func failing(st *Status, channel string) bool {
	return st.Channels[channel].Failures >= failuresForAttention
}

func title(host string) string {
	if host == "" {
		return "Filearr"
	}
	return "Filearr on " + oneLine(host)
}

// stuckAlone says what one failing channel holds up while the server works.
var stuckAlone = map[string]string{
	"settings":     "settings are not being received",
	"commands":     "commands from the server are not arriving",
	"file changes": "file changes are not being sent",
}

func connectionLine(st *Status, now time.Time) string {
	// The server works when any channel got through after the newest failure
	// streak began. An idle channel without failures proves nothing.
	var stuck []string
	var newest Channel
	for _, c := range []struct{ name, carries string }{
		{"policy", "settings"}, {"commands", "commands"}, {"replication", "file changes"},
	} {
		if !failing(st, c.name) {
			continue
		}
		stuck = append(stuck, c.carries)
		if ch := st.Channels[c.name]; len(stuck) == 1 || ch.FailingSince.After(newest.FailingSince) {
			newest = ch
		}
	}
	state := "Connected"
	switch {
	case len(stuck) > 0 && !st.LastContact.After(newest.FailingSince):
		state = serverProblem(newest.Class)
	case len(stuck) == 1:
		return "Connected, but " + stuckAlone[stuck[0]]
	case len(stuck) > 1:
		return "Connected, but " + strings.Join(stuck, " and ") + " are not getting through"
	case st.Maintenance:
		state = serverProblem("maintenance")
	case st.LastContact.IsZero():
		return "Connecting to the server"
	}
	if st.LastContact.IsZero() {
		return state + ", no check-in yet"
	}
	return state + ", last check-in " + age(now.Sub(st.LastContact))
}

// serverProblem puts a Channel's Class in plain words.
func serverProblem(class string) string {
	switch class {
	case "unreachable":
		return "Server not reachable"
	case "timeout":
		return "Server does not answer in time"
	case "overloaded":
		return "Server is busy"
	case "maintenance":
		return "Server is in maintenance"
	case "auth":
		return "Server refuses this agent"
	}
	return "Contact with the server fails"
}

func scanLine(st *Status, now time.Time) string {
	switch {
	case st.Suspended && st.ScanRunning:
		return "Suspended by the server, current scan is finishing"
	case st.Suspended:
		return "Suspended by the server"
	case st.Paused && st.ScanRunning:
		return "Paused, current scan is finishing"
	case st.Paused:
		return "Scanning is paused"
	case st.ScanRunning:
		line := "Scanning"
		if st.ScanRoot != "" {
			line += " " + shorten(oneLine(st.ScanRoot), maxFolder)
		}
		if st.ScanSeen > 0 {
			line += ", " + count(st.ScanSeen, "file") + " so far"
		}
		return line
	case st.LastScanEnd.IsZero():
		return "Never scanned"
	}
	how := "ended"
	switch st.LastScanResult {
	case "finished", "failed":
		how = st.LastScanResult
	case "stopped":
		how = "was stopped"
	}
	return "Last scan " + how + " " + clock(st.LastScanEnd, now, -1, "yesterday")
}

func nextScanLine(st *Status, now time.Time) string {
	next := st.NextScan
	switch {
	case next.IsZero() && !st.OnStartOnly:
		return "No schedule"
	case st.Paused || st.Suspended: // next is when a scan would start otherwise
		return "Next scan: after resuming"
	case next.IsZero():
		return "Next scan: when the agent starts"
	case next.Before(now): // due since the status was made
		next = now
	}
	return "Next scan: " + clock(next, now, 1, "tomorrow")
}

// reasons says why an action is refused, by the code of its localapi.Refusal.
var reasons = map[string]string{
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
}

func items(st *Status) []Item {
	pause := Item{ID: "pause", Text: "Pause scanning"}
	// The person cannot lift the server's suspension, so offer no resume.
	if st != nil && st.Paused && !st.Suspended {
		pause = Item{ID: "resume", Text: "Resume scanning"}
	}
	list := []Item{
		{ID: "scan", Text: "Scan now"},
		pause,
		{ID: "inventory", Text: "Run inventory now"},
		{ID: "settings", Text: "Open settings..."},
		{ID: "logs", Text: "View logs..."},
		{ID: "hide", Text: "Hide until next sign-in"},
	}
	for i := range list {
		if reason := whyNot(st, list[i].ID); reason != "" {
			list[i].Text += " (" + reason + ")"
		} else {
			list[i].Enabled = true
		}
	}
	return list
}

// whyNot is the reason an item is greyed out, "" when it can be used.
func whyNot(st *Status, id string) string {
	action := id
	switch id {
	case "hide": // the tray does this itself
		return ""
	case "settings", "logs":
		action = "page"
	}
	if st == nil {
		return "service is not answering"
	}
	if code, refused := st.Refused[action]; refused {
		if reason, known := reasons[code]; known {
			return reason
		}
		return "not available"
	}
	if id == "pause" && st.Suspended {
		return reasons["central_suspended"]
	}
	return ""
}

// age says how long ago something was. A clock that was set back can put it in
// the future; that reads "just now".
func age(d time.Duration) string {
	switch {
	case d < time.Minute:
		return "just now"
	case d < time.Hour:
		return strconv.Itoa(int(d/time.Minute)) + " min ago"
	case d < 24*time.Hour:
		return strconv.Itoa(int(d/time.Hour)) + " h ago"
	}
	return count(int(d/(24*time.Hour)), "day") + " ago"
}

// clock is the day and time of t. The day is "today", nearName when it is near
// days from today, and otherwise a date, with the year if that is another one.
func clock(t, now time.Time, near int, nearName string) string {
	t = t.In(now.Location())
	sameDay := func(other time.Time) bool {
		return t.Year() == other.Year() && t.YearDay() == other.YearDay()
	}
	// Noon exists on every day, also when the clocks change.
	noon := time.Date(now.Year(), now.Month(), now.Day(), 12, 0, 0, 0, now.Location())
	switch {
	case sameDay(now):
		return "today " + t.Format("15:04")
	case sameDay(noon.AddDate(0, 0, near)):
		return nearName + " " + t.Format("15:04")
	case t.Year() == now.Year():
		return t.Format("2 Jan 15:04")
	}
	return t.Format("2 Jan 2006 15:04")
}

// count is "1 file" or "12,480 files".
func count(n int, noun string) string {
	s := strconv.Itoa(n)
	for i := len(s) - 3; i > 0; i -= 3 {
		s = s[:i] + "," + s[i:]
	}
	if n != 1 {
		noun += "s"
	}
	return s + " " + noun
}

// oneLine replaces what would break the line, move the rest of it to another
// column or turn its direction around.
func oneLine(s string) string {
	return strings.Map(func(r rune) rune {
		if unicode.IsControl(r) || r == '\u2028' || r == '\u2029' || unicode.Is(unicode.Bidi_Control, r) {
			return ' '
		}
		return r
	}, s)
}

// shorten cuts the middle out of s when it has more than limit characters. The
// end, the folder itself, says more than the start and gets two thirds.
func shorten(s string, limit int) string {
	r := []rune(s)
	if len(r) <= limit {
		return s
	}
	head := (limit - 1) / 3
	tail := limit - 1 - head
	return string(slices.Concat(r[:head], []rune("…"), r[len(r)-tail:]))
}

func cutTooltip(s string) string {
	if len(utf16.Encode([]rune(s))) <= maxTooltip {
		return s
	}
	used := 1 // the ellipsis
	for i, r := range s {
		used += utf16.RuneLen(r)
		if used > maxTooltip {
			return s[:i] + "…"
		}
	}
	return s
}
