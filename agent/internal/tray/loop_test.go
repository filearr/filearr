package tray

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/url"
	"os"
	"reflect"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	"github.com/filearr/filearr/agent/internal/localapi"
)

const goodLink = "http://127.0.0.1:8686/?code=5ec2e7#controls"

// fakeService is the API. Each request is written down with the second in which
// it came, and takes as long as its delay says.
type fakeService struct {
	mu    sync.Mutex
	began time.Time
	calls []string

	statusDelay, doDelay time.Duration
	status               func() (Status, error)
	do                   func(a localapi.Action) (string, error)
	link                 func(tab string) (string, error)
}

func (f *fakeService) note(ctx context.Context, what string, delay time.Duration) error {
	f.mu.Lock()
	f.calls = append(f.calls, fmt.Sprintf("%v %s", time.Since(f.began), what))
	f.mu.Unlock()
	select {
	case <-time.After(delay):
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

func (f *fakeService) seen() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return slices.Clone(f.calls)
}

func (f *fakeService) Status(ctx context.Context) (Status, error) {
	if err := f.note(ctx, "status", f.statusDelay); err != nil {
		return Status{}, err
	}
	return f.status()
}

func (f *fakeService) Do(ctx context.Context, a localapi.Action) (string, error) {
	if err := f.note(ctx, string(a), f.doDelay); err != nil {
		return "", err
	}
	return f.do(a)
}

func (f *fakeService) PageLink(ctx context.Context, tab string) (string, error) {
	if err := f.note(ctx, "link "+tab, f.doDelay); err != nil {
		return "", err
	}
	return f.link(tab)
}

// fakeUI keeps what was shown.
type fakeUI struct {
	mu     sync.Mutex
	shown  []Menu
	clicks chan string
}

func (u *fakeUI) Show(m Menu) {
	u.mu.Lock()
	defer u.mu.Unlock()
	u.shown = append(u.shown, m)
}

func (u *fakeUI) Clicks() <-chan string { return u.clicks }

func (u *fakeUI) last(t *testing.T) Menu {
	t.Helper()
	u.mu.Lock()
	defer u.mu.Unlock()
	if len(u.shown) == 0 {
		t.Fatal("nothing was shown")
	}
	return u.shown[len(u.shown)-1]
}

// rig is a running loop in a synctest bubble.
type rig struct {
	t       *testing.T
	api     *fakeService
	ui      *fakeUI
	opened  []string
	openErr error
	cancel  context.CancelFunc
	code    chan int
}

// inBubble runs the loop with a healthy service, changed by change, and test
// once the first requests have settled. The loop must end when its context does.
func inBubble(t *testing.T, change func(*rig), test func(*rig)) {
	t.Helper()
	synctest.Test(t, func(t *testing.T) {
		ctx, cancel := context.WithCancel(t.Context())
		defer cancel()
		r := &rig{t: t, cancel: cancel, code: make(chan int, 1), ui: &fakeUI{clicks: make(chan string)}}
		r.api = &fakeService{
			began:  time.Now(),
			status: func() (Status, error) { return Status{Host: "MYPC", LastContact: time.Now()}, nil },
			do:     func(a localapi.Action) (string, error) { return "done: " + string(a), nil },
			link:   func(string) (string, error) { return goodLink, nil },
		}
		if change != nil {
			change(r)
		}
		go func() {
			r.code <- Loop(ctx, r.api, r.ui, func(link string) error { r.opened = append(r.opened, link); return r.openErr })
		}()
		synctest.Wait()
		test(r)
		cancel()
		synctest.Wait()
		select {
		case <-r.code:
		default:
			if !t.Failed() {
				t.Error("the loop did not end with its context")
			}
		}
	})
}

func (r *rig) wait(d time.Duration) {
	time.Sleep(d)
	synctest.Wait()
}

// click must be taken at once.
func (r *rig) click(id string) {
	r.t.Helper()
	select {
	case r.ui.clicks <- id:
	case <-time.After(time.Nanosecond):
		r.t.Fatalf("the loop did not take the click on %s", id)
	}
	synctest.Wait()
}

func (r *rig) wantCalls(want ...string) {
	r.t.Helper()
	if got := r.api.seen(); !reflect.DeepEqual(got, want) {
		r.t.Errorf("requests\n got %q\nwant %q", got, want)
	}
}

// ended returns the exit code, which must be there without waiting.
func (r *rig) ended() int {
	r.t.Helper()
	select {
	case code := <-r.code:
		r.code <- code // for the check at the end
		return code
	default:
		r.t.Fatal("the loop is still running")
		return -1
	}
}

func TestLoopAsksEveryTenSeconds(t *testing.T) {
	inBubble(t, nil, func(r *rig) {
		r.wantCalls("0s status")
		if got := r.ui.last(t); got.Lines[0] != "Filearr on MYPC" {
			t.Errorf("shown %q", got.Lines)
		}
		r.wait(25 * time.Second)
		r.wantCalls("0s status", "10s status", "20s status")
	})
}

func TestLoopNeverAsksTwiceAtOnce(t *testing.T) {
	inBubble(t, func(r *rig) { r.api.statusDelay = 34 * time.Second }, func(r *rig) {
		r.wait(33 * time.Second)
		r.wantCalls("0s status")
		r.wait(10 * time.Second)
		r.wantCalls("0s status", "40s status")
	})
}

func TestLoopShowsThatNothingAnswersAndGoesOn(t *testing.T) {
	var up atomic.Bool
	inBubble(t, func(r *rig) {
		r.api.status = func() (Status, error) {
			if !up.Load() {
				return Status{Host: "MYPC"}, errors.New("no such pipe")
			}
			return Status{Host: "MYPC"}, nil
		}
	}, func(r *rig) {
		if got, want := r.ui.last(t), Render(nil, time.Now(), ""); !reflect.DeepEqual(got, want) {
			t.Errorf("shown %+v, want %+v", got, want)
		}
		up.Store(true)
		r.wait(10 * time.Second)
		if got := r.ui.last(t); got.Lines[0] != "Filearr on MYPC" {
			t.Errorf("after the service came back: %q", got.Lines)
		}
	})
}

func TestLoopActions(t *testing.T) {
	for _, a := range []string{"scan", "pause", "resume", "inventory"} {
		t.Run(a, func(t *testing.T) {
			inBubble(t, nil, func(r *rig) {
				r.wait(3 * time.Second)
				r.click(a)
				r.wantCalls("0s status", "3s "+a, "3s status")
				if got := r.ui.last(t).Lines[2]; got != "done: "+a {
					t.Errorf("notice %q", got)
				}
				// It stays for a whole interval and goes with the next refresh.
				r.wait(9 * time.Second)
				if got := r.ui.last(t).Lines[2]; got != "done: "+a {
					t.Errorf("after 9 s: %q", got)
				}
				r.wait(time.Second)
				r.wantCalls("0s status", "3s "+a, "3s status", "13s status")
				if got := r.ui.last(t).Lines[2]; got != "Never scanned" {
					t.Errorf("after the next refresh: %q", got)
				}
			})
		})
	}
}

// The answer to a question from before the action may not know its effect.
func TestLoopAsksAgainWhenTheActionOvertookTheStatus(t *testing.T) {
	inBubble(t, func(r *rig) { r.api.statusDelay = 4 * time.Second }, func(r *rig) {
		r.wait(time.Second)
		r.click("pause")
		r.wantCalls("0s status", "1s pause")
		r.wait(3 * time.Second)
		r.wantCalls("0s status", "1s pause", "4s status")
	})
}

// A first status that takes long must not hold back the result of an action.
func TestLoopShowsTheNoticeAtOnce(t *testing.T) {
	inBubble(t, func(r *rig) { r.api.statusDelay = 4 * time.Second }, func(r *rig) {
		r.wait(5 * time.Second)
		r.click("pause")
		if got := r.ui.last(t).Lines[2]; got != "done: pause" {
			t.Errorf("notice %q", got)
		}
	})
}

// Clicks during a slow request are kept, in order, but the same one only once.
func TestLoopRunsClicksInOrder(t *testing.T) {
	inBubble(t, func(r *rig) { r.api.doDelay = 2 * time.Second }, func(r *rig) {
		for _, id := range []string{"pause", "pause", "resume", "resume", "pause"} {
			r.click(id)
		}
		r.wait(7 * time.Second)
		var actions []string
		for _, call := range r.api.seen() {
			if !strings.HasSuffix(call, "status") {
				actions = append(actions, call)
			}
		}
		if want := []string{"0s pause", "2s resume", "4s pause"}; !reflect.DeepEqual(actions, want) {
			t.Errorf("got %q, want %q", actions, want)
		}
	})
}

func TestLoopIgnoresAnUnknownClick(t *testing.T) {
	inBubble(t, nil, func(r *rig) {
		r.click("schedule")
		r.click("")
		r.wantCalls("0s status")
	})
}

func TestLoopSaysWhyItFailed(t *testing.T) {
	refusal := func(code string) error {
		return &localapi.Refusal{Status: 409, Code: code, Message: "central says " + goodLink}
	}
	timeout := &url.Error{Op: "Post", URL: goodLink, Err: os.ErrDeadlineExceeded}
	for _, tc := range []struct {
		click string
		err   error
		want  string
	}{
		{"scan", refusal("scan_running"), "Scan not started (scan is running)"},
		{"pause", refusal("administrators_only"), "Scanning not paused (administrators only)"},
		{"resume", refusal("local_control_denied"), "Scanning not resumed (managed by server)"},
		{"inventory", refusal("central_refused"), "Inventory not started (the server did not accept it)"},
		{"inventory", refusal("server_unreachable"), "Inventory not started (the server could not be reached)"},
		{"scan", refusal("no_folders"), "Scan not started (no folders are set up)"},
		{"inventory", refusal("central_suspended"), "Inventory not started (suspended by the server)"},
		{"settings", refusal("web_ui_disabled"), "Page not opened (local page is turned off)"},
		{"logs", refusal("policy_stale"), "Page not opened (no contact with the server for too long)"},
		{"scan", refusal("something_new"), "Scan not started (the service could not do it)"},
		{"scan", timeout, "No answer from the service yet"},
		{"inventory", context.DeadlineExceeded, "No answer from the service yet"},
		{"settings", timeout, "No answer from the service yet"},
		{"scan", errors.New("broken " + goodLink), "Scan not started (no usable answer from the service)"},
	} {
		t.Run(tc.click+" "+tc.want, func(t *testing.T) {
			inBubble(t, func(r *rig) {
				r.api.do = func(localapi.Action) (string, error) { return "", tc.err }
				r.api.link = func(string) (string, error) { return goodLink, tc.err }
			}, func(r *rig) {
				r.click(tc.click)
				if got := r.ui.last(t).Lines[2]; got != tc.want {
					t.Errorf("notice %q, want %q", got, tc.want)
				}
				if len(r.opened) != 0 {
					t.Errorf("opened %q", r.opened)
				}
			})
		})
	}
}

func TestLoopOpensThePage(t *testing.T) {
	for id, tab := range map[string]string{"settings": "controls", "logs": "logs"} {
		t.Run(id, func(t *testing.T) {
			inBubble(t, nil, func(r *rig) {
				r.click(id)
				r.wantCalls("0s status", "0s link "+tab, "0s status")
				if !reflect.DeepEqual(r.opened, []string{goodLink}) {
					t.Errorf("opened %q", r.opened)
				}
				if got := r.ui.last(t).Lines[2]; got != "Never scanned" {
					t.Errorf("a notice without need: %q", got)
				}
			})
		})
	}
}

func TestLoopDoesNotOpenAForeignLink(t *testing.T) {
	inBubble(t, func(r *rig) {
		r.api.link = func(string) (string, error) { return "http://example.com/?code=5ec2e7", nil }
	}, func(r *rig) {
		r.click("settings")
		if len(r.opened) != 0 {
			t.Errorf("opened %q", r.opened)
		}
		if got := r.ui.last(t).Lines[2]; got != "Page not opened (its address is not on this PC)" {
			t.Errorf("notice %q", got)
		}
	})
}

func TestLoopSaysThatTheBrowserDidNotOpen(t *testing.T) {
	inBubble(t, func(r *rig) { r.openErr = errors.New("cannot open " + goodLink) }, func(r *rig) {
		r.click("logs")
		if got := r.ui.last(t).Lines[2]; got != "Page not opened (the browser did not start)" {
			t.Errorf("notice %q", got)
		}
	})
}

func TestLoopHide(t *testing.T) {
	inBubble(t, nil, func(r *rig) {
		r.click("hide")
		if code := r.ended(); code != 10 {
			t.Errorf("exit code %d, want 10", code)
		}
	})
}

func TestLoopHidesWhileTheServiceIsSlow(t *testing.T) {
	inBubble(t, func(r *rig) { r.api.statusDelay, r.api.doDelay = time.Hour, time.Hour }, func(r *rig) {
		for _, it := range r.ui.last(t).Items {
			if it.Enabled != (it.ID == "hide") {
				t.Errorf("before the first answer: %q enabled %v", it.Text, it.Enabled)
			}
		}
		r.click("scan")
		r.click("hide")
		if code := r.ended(); code != 10 {
			t.Errorf("exit code %d, want 10", code)
		}
	})
}

func TestLoopEndsWithItsContext(t *testing.T) {
	inBubble(t, func(r *rig) { r.api.statusDelay, r.api.doDelay = time.Hour, time.Hour }, func(r *rig) {
		r.click("scan")
		r.cancel()
		synctest.Wait()
		if code := r.ended(); code != 0 {
			t.Errorf("exit code %d, want 0", code)
		}
		if len(r.ui.shown) != 1 { // the starting menu
			t.Errorf("shown at the end: %+v", r.ui.shown)
		}
	})
}

func TestOnThisPC(t *testing.T) {
	own := func() ([]net.Addr, error) {
		return []net.Addr{
			&net.IPNet{IP: net.ParseIP("192.0.2.7"), Mask: net.CIDRMask(24, 32)},
			&net.IPNet{IP: net.ParseIP("2001:db8::7"), Mask: net.CIDRMask(64, 128)},
		}, nil
	}
	for link, want := range map[string]bool{
		"http://127.0.0.1:8686/?code=5ec2e7#controls": true,
		"http://[::1]:8686/?code=5ec2e7#logs":         true,
		"http://192.0.2.7:8686/?code=5ec2e7#logs":     true,
		"http://[2001:db8::7]:8686/":                  true,

		"":                                      false,
		"http://":                               false,
		"http://192.0.2.8:8686/":                false, // same network, another PC
		"http://example.com/":                   false,
		"http://localhost.example.com:8686/":    false,
		"http://127.0.0.1.example.com:8686/":    false,
		"http://0.0.0.0:8686/":                  false,
		"https://127.0.0.1:8686/":               false,
		"http://127.0.0.1:8686@example.com/":    false,
		"http://someone@127.0.0.1:8686/":        false,
		"http://127.0.0.1\\@example.com/":       false,
		"file:///C:/Windows/System32/calc.exe":  false,
		"file://127.0.0.1/share/calc.exe":       false,
		"//127.0.0.1:8686/":                     false,
		"127.0.0.1:8686":                        false,
		"http:127.0.0.1:8686":                   false,
		`C:\Windows\System32\calc.exe`:          false,
		`cmd.exe /c calc`:                       false,
		`http://127.0.0.1:8686/" --load "x`:     false,
		`http://127.0.0.1:8686/?code=1" --load`: false,
		"http://127.0.0.1:8686/\r\ncalc":        false,
		" http://127.0.0.1:8686/":               false,
	} {
		if got := onThisPC(link, own); got != want {
			t.Errorf("%q: %v, want %v", link, got, want)
		}
	}

	broken := func() ([]net.Addr, error) { return nil, errors.New("no list") }
	if !onThisPC("http://127.0.0.1:8686/", broken) || onThisPC("http://192.0.2.7:8686/", broken) {
		t.Error("without the list of addresses only loopback counts")
	}
}

// --- drawing ------------------------------------------------------------------

// fakeBar is a menu as systray keeps it: a title or state that is set on a
// hidden entry brings it back.
type fakeBar struct {
	iconErr error
	log     []string
	entries []*fakeEntry
}

type fakeEntry struct {
	bar             *fakeBar
	name, title     string
	disabled, shown bool
}

func (b *fakeBar) entry(name string) entry {
	e := &fakeEntry{bar: b, name: name, shown: true}
	b.entries = append(b.entries, e)
	return e
}
func (b *fakeBar) separator() { b.entries = append(b.entries, &fakeEntry{title: "---", shown: true}) }
func (b *fakeBar) icon(i Icon) error {
	b.log = append(b.log, fmt.Sprintf("icon %d", i))
	return b.iconErr
}

func (b *fakeBar) tooltip(s string)      { b.log = append(b.log, "tooltip "+s) }
func (e *fakeEntry) note(s string)       { e.shown = true; e.bar.log = append(e.bar.log, e.name+" "+s) }
func (e *fakeEntry) SetTitle(s string)   { e.title = s; e.note("title") }
func (e *fakeEntry) Enable()             { e.disabled = false; e.note("enable") }
func (e *fakeEntry) Disable()            { e.disabled = true; e.note("disable") }
func (e *fakeEntry) Hide()               { e.note("hide"); e.shown = false }
func (b *fakeBar) changes() (l []string) { l, b.log = b.log, nil; return l }

func (b *fakeBar) visible() []string {
	var out []string
	for _, e := range b.entries {
		if !e.shown {
			continue
		}
		s := e.title
		if e.disabled {
			s = "[" + s + "]"
		}
		out = append(out, s)
	}
	return out
}

func TestDrawing(t *testing.T) {
	bar := &fakeBar{}
	d := newDrawing(bar)

	_ = d.show(Render(nil, menuNow, ""))
	want := []string{
		"[Filearr]", "[The Filearr service is not answering]", "---",
		"[Scan now (service is not answering)]", "[Pause scanning (service is not answering)]",
		"[Run inventory now (service is not answering)]", "---",
		"[Open settings... (service is not answering)]", "[View logs... (service is not answering)]", "---",
		"Hide until next sign-in",
	}
	if got := bar.visible(); !reflect.DeepEqual(got, want) {
		t.Errorf("without the service:\n got %q\nwant %q", got, want)
	}

	st := healthy()
	_ = d.show(Render(st, menuNow, ""))
	running := []string{
		"[Filearr on MYPC]", "[Connected, last check-in 2 min ago]", "[Never scanned]", "[No schedule]", "---",
		"Scan now", "Pause scanning", "Run inventory now", "---", "Open settings...", "View logs...", "---",
		"Hide until next sign-in",
	}
	if got := bar.visible(); !reflect.DeepEqual(got, running) {
		t.Errorf("healthy:\n got %q\nwant %q", got, running)
	}

	// The same again touches nothing: an open menu would flicker.
	bar.changes()
	_ = d.show(Render(st, menuNow, ""))
	if got := bar.changes(); len(got) != 0 {
		t.Errorf("changed without need: %q", got)
	}
	// One minute later only that line and the tooltip change.
	_ = d.show(Render(st, menuNow.Add(time.Minute), ""))
	if got := bar.changes(); !reflect.DeepEqual(got, []string{
		"tooltip Filearr on MYPC\nConnected, last check-in 3 min ago", "line1 title",
	}) {
		t.Errorf("a minute later: %q", got)
	}

	st.Paused = true
	_ = d.show(Render(st, menuNow, ""))
	if got := bar.visible(); got[6] != "Resume scanning" || got[5] != "Scan now" || got[7] != "Run inventory now" || len(got) != len(running) {
		t.Errorf("paused: %q", got)
	}
	st.Paused = false
	_ = d.show(Render(st, menuNow, ""))
	if got := bar.visible(); !reflect.DeepEqual(got, running) {
		t.Errorf("resumed:\n got %q\nwant %q", got, running)
	}
	st.Refused = map[string]string{"scan": "scan_running"}
	_ = d.show(Render(st, menuNow, ""))
	if got := bar.visible(); got[5] != "[Scan now (scan is running)]" {
		t.Errorf("refused: %q", got)
	}
}

func TestDrawingTheStartingMenu(t *testing.T) {
	bar := &fakeBar{}
	_ = newDrawing(bar).show(starting())
	want := []string{
		"[Filearr]", "[Asking the service for its status]", "---",
		"[Scan now]", "[Pause scanning]", "[Run inventory now]", "---",
		"[Open settings...]", "[View logs...]", "---", "Hide until next sign-in",
	}
	if got := bar.visible(); !reflect.DeepEqual(got, want) {
		t.Errorf("got %q\nwant %q", got, want)
	}
	if !slices.Contains(bar.log, "icon 0") || !slices.Contains(bar.log, "tooltip Filearr\nAsking the service for its status") {
		t.Errorf("icon or tooltip missing: %q", bar.log)
	}
}

// An icon that could not be set is tried again with every refresh. After
// several failures in a row the tray gives up, so that it is started anew.
func TestDrawingTriesAFailedIconAgain(t *testing.T) {
	bar := &fakeBar{}
	d := newDrawing(bar)
	good, bad := Render(healthy(), menuNow, ""), Render(nil, menuNow, "")
	show := func(m Menu, iconErr error, wantIcon string, giveUp bool) {
		t.Helper()
		bar.iconErr = iconErr
		bar.changes()
		err := d.show(m)
		if (err != nil) != giveUp {
			t.Errorf("error %v, want one: %v", err, giveUp)
		}
		icon := ""
		for _, c := range bar.changes() {
			if strings.HasPrefix(c, "icon") {
				icon += c
			}
		}
		if icon != wantIcon {
			t.Errorf("set %q, want %q", icon, wantIcon)
		}
	}
	broken := errors.New("no room on the disk")
	show(good, nil, "icon 0", false)
	show(bad, broken, "icon 3", false)
	// Nobody knows what is on the taskbar now, so the old icon is set again.
	show(good, nil, "icon 0", false)
	show(good, nil, "", false)

	show(bad, broken, "icon 3", false)
	show(bad, broken, "icon 3", false)
	show(bad, nil, "icon 3", false) // the count starts again
	show(good, broken, "icon 0", false)
	show(good, broken, "icon 0", false)
	show(good, broken, "icon 0", true)
	if got := bar.visible(); got[0] != "[Filearr on MYPC]" {
		t.Errorf("without an icon the menu must still be right: %q", got)
	}
}

// Every item that Render can give has its place in the menu.
func TestEveryItemHasAPlace(t *testing.T) {
	paused := healthy()
	paused.Paused = true
	for _, st := range []*Status{nil, healthy(), paused} {
		for _, it := range Render(st, menuNow, "").Items {
			if !slices.Contains(itemOrder, it.ID) {
				t.Errorf("no place for %q", it.ID)
			}
		}
	}
}
