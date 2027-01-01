package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/filearr/filearr/agent/internal/localapi"
	"github.com/filearr/filearr/agent/internal/tray"
	"github.com/filearr/filearr/agent/internal/traysup"
	"github.com/filearr/filearr/agent/internal/update"
)

type safeLog struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (l *safeLog) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.buf.Write(p)
}

func (l *safeLog) String() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.buf.String()
}

func captureLog() (*slog.Logger, *safeLog) {
	out := &safeLog{}
	return slog.New(slog.NewTextHandler(out, nil)), out
}

func waitUntil(t *testing.T, what string, ok func() bool) {
	t.Helper()
	for deadline := time.Now().Add(5 * time.Second); !ok(); time.Sleep(2 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatalf("waited too long for %s", what)
		}
	}
}

func closes(t *testing.T, what string, done <-chan struct{}) {
	t.Helper()
	select {
	case <-done:
	case <-time.After(10 * time.Second):
		t.Fatalf("%s did not end", what)
	}
}

// trayBench is the service's side of the tray with a counted scan. The real one
// would start this test program again.
type trayBench struct {
	dir     string
	ops     *opState
	seams   *localapi.ControlSeams
	scans   int
	log     *safeLog
	backend *trayBackend
}

func newTrayBench(t *testing.T, ctx context.Context, pv localapi.PolicyView, web *localapi.WebUIServer) *trayBench {
	t.Helper()
	b := &trayBench{dir: trayDir(t)}
	var log *slog.Logger
	log, b.log = captureLog()
	b.ops = newOpState(b.dir, log)
	b.seams = webControlSeams(ctx, &config{DataDir: b.dir}, b.ops, log)
	b.seams.ScanNow = func(context.Context) error { b.scans++; return nil }
	b.seams.InventoryNow = func(context.Context) (map[string]any, error) { return map[string]any{"id": "1"}, nil }
	b.backend = newTrayBackend(ctx, b.dir, b.ops, b.seams, web, func() localapi.PolicyView { return pv }, log)
	return b
}

// askPipe sends one request of the tray, as an administrator or not.
func askPipe(b tray.Backend, admin bool, method, path, body string) (status int, reply map[string]any) {
	h := tray.Handler(b, func(*http.Request) (localapi.Caller, error) { return localapi.Caller{Admin: admin}, nil })
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(method, path, strings.NewReader(body)))
	_ = json.Unmarshal(rec.Body.Bytes(), &reply)
	return rec.Code, reply
}

func testPage(t *testing.T, pv localapi.PolicyView, seams *localapi.ControlSeams) *localapi.WebUIServer {
	t.Helper()
	web, err := localapi.NewWebUI(localapi.WebUIConfig{
		Addr: "127.0.0.1:0", Policy: func() localapi.PolicyView { return pv }, Controls: seams,
	})
	if err != nil {
		t.Fatal(err)
	}
	return web
}

func runPage(t *testing.T, web *localapi.WebUIServer) (stop func()) {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); _ = web.Run(ctx) }()
	stop = func() { cancel(); <-done }
	t.Cleanup(stop)
	waitUntil(t, "the page", func() bool { _, err := web.SignInLink("controls", false); return err == nil })
	return stop
}

// askPage signs in on a page with the bench's controls and asks for a scan.
func askPage(t *testing.T, b *trayBench) (status int, body string) {
	t.Helper()
	web := testPage(t, trayAllowed, b.seams)
	runPage(t, web)
	link, err := web.SignInLink("controls", false)
	if err != nil {
		t.Fatal(err)
	}
	jar, _ := cookiejar.New(nil)
	client := &http.Client{Jar: jar, Timeout: 30 * time.Second}
	resp, err := client.Get(link)
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	u, _ := url.Parse(link)
	resp, err = client.Post("http://"+u.Host+"/api/control/scan-now", "application/json", strings.NewReader("{}"))
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, string(raw)
}

func TestTrayWorksWithPageOff(t *testing.T) {
	stopped := testPage(t, trayAllowed, nil)
	runPage(t, stopped)()
	off := trayAllowed
	off.WebUIEnabled = false
	for name, tc := range map[string]struct {
		web *localapi.WebUIServer
		pv  localapi.PolicyView
	}{
		"could not start":   {nil, trayAllowed},
		"never ran":         {testPage(t, trayAllowed, nil), trayAllowed},
		"stopped":           {stopped, trayAllowed},
		"off by the policy": {testPage(t, off, nil), off},
	} {
		t.Run(name, func(t *testing.T) {
			b := newTrayBench(t, context.Background(), tc.pv, tc.web)
			if code, st := askPipe(b.backend, true, "GET", "/status", ""); code != http.StatusOK || st["Host"] == nil {
				t.Errorf("status: %d %v", code, st)
			}
			if code, reply := askPipe(b.backend, true, "POST", "/scan", ""); code != http.StatusOK || b.scans != 1 {
				t.Errorf("scan: %d %v, %d scans", code, reply, b.scans)
			}
			for _, tab := range []string{"controls", "logs"} {
				code, reply := askPipe(b.backend, true, "POST", "/page", `{"tab":"`+tab+`"}`)
				if code != http.StatusServiceUnavailable || reply["code"] != "web_ui_disabled" {
					t.Errorf("link to %s: %d %v", tab, code, reply)
				}
			}
		})
	}
}

// A link is given only to people the rules let in, and one given by the policy
// for everyone ends with that policy.
func TestTrayPageLink(t *testing.T) {
	var mu sync.Mutex
	pv := trayAllowed
	pv.AuthRequired = true
	policy := func() localapi.PolicyView { mu.Lock(); defer mu.Unlock(); return pv }
	web, err := localapi.NewWebUI(localapi.WebUIConfig{Addr: "127.0.0.1:0", Policy: policy})
	if err != nil {
		t.Fatal(err)
	}
	runPage(t, web)
	b := newTrayBench(t, context.Background(), pv, web)
	b.backend.policy = policy

	if code, reply := askPipe(b.backend, false, "POST", "/page", `{"tab":"logs"}`); reply["code"] != "administrators_only" || reply["link"] != nil {
		t.Errorf("ordinary user: %d %v", code, reply)
	}
	mu.Lock()
	pv.ControlAllUsers = true
	mu.Unlock()
	clients := map[bool]*http.Client{}
	var page string
	for _, admin := range []bool{true, false} {
		_, reply := askPipe(b.backend, admin, "POST", "/page", `{"tab":"logs"}`)
		link, _ := reply["link"].(string)
		jar, _ := cookiejar.New(nil)
		clients[admin] = &http.Client{Jar: jar, Timeout: 5 * time.Second}
		resp, err := clients[admin].Get(link)
		if err != nil {
			t.Fatal(err)
		}
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Errorf("administrator %v: the link gives %d", admin, resp.StatusCode)
		}
		u, _ := url.Parse(link)
		page = "http://" + u.Host + "/"
		if code := u.Query().Get("code"); code == "" || strings.Contains(b.log.String(), code) {
			t.Errorf("no code, or it is in the log:\n%s", b.log)
		}
	}
	mu.Lock()
	pv.ControlAllUsers = false
	mu.Unlock()
	for admin, want := range map[bool]int{true: http.StatusOK, false: http.StatusUnauthorized} {
		resp, err := clients[admin].Get(page)
		if err != nil {
			t.Fatal(err)
		}
		resp.Body.Close()
		if resp.StatusCode != want {
			t.Errorf("administrator %v, policy off again: %d, want %d", admin, resp.StatusCode, want)
		}
	}
}

func TestTrayNotices(t *testing.T) {
	b := newTrayBench(t, context.Background(), trayAllowed, nil)
	say := func(path, body string) string {
		t.Helper()
		code, reply := askPipe(b.backend, true, "POST", path, body)
		text, _ := reply["notice"].(string)
		if code != http.StatusOK || text == "" || strings.Contains(strings.ToLower(text), "central") {
			t.Errorf("%s %s: %d %v", path, body, code, reply)
		}
		return text
	}
	for _, tc := range []struct{ path, body, want string }{
		{"/scan", "", "Scan started"},
		{"/inventory", "", "Inventory requested from the server"},
		{"/pause", `{"paused":true}`, "Scanning paused"},
		{"/pause", `{"paused":false}`, "Scanning resumed"},
	} {
		if got := say(tc.path, tc.body); got != tc.want {
			t.Errorf("%s %s: %q, want %q", tc.path, tc.body, got, tc.want)
		}
	}
	if err := b.ops.SetSuspended(context.Background(), true); err != nil {
		t.Fatal(err)
	}
	if got := say("/pause", `{"paused":false}`); got != "No longer paused here, but still suspended by the server" {
		t.Errorf("resumed while suspended: %q", got)
	}
}

// The tray waits only 5 seconds for an answer. That must not cut off a request
// to the server, but the end of the service does.
func TestTrayActionOutlivesItsRequest(t *testing.T) {
	daemon, stop := context.WithCancel(context.Background())
	defer stop()
	b := newTrayBench(t, daemon, trayAllowed, nil)
	running := make(chan context.Context, 1)
	b.backend.seams.InventoryNow = func(ctx context.Context) (map[string]any, error) {
		running <- ctx
		<-ctx.Done()
		return nil, ctx.Err()
	}
	request, giveUp := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		defer close(done)
		_, _ = b.backend.Do(request, trayAdmin, localapi.ActionInventory)
	}()
	action := <-running
	giveUp()
	if err := action.Err(); err != nil {
		t.Errorf("the action ended with its request: %v", err)
	}
	if until, ok := action.Deadline(); !ok || time.Until(until) > trayActionLimit {
		t.Errorf("the action has no limit: %v, %v", until, ok)
	}
	stop()
	closes(t, "the action", done)
}

func TestTrayLogSaysWhoAsked(t *testing.T) {
	everyone := trayAllowed
	everyone.ControlAllUsers = true
	b := newTrayBench(t, context.Background(), everyone, nil)
	for admin, want := range map[bool]string{
		true: `from="tray icon (administrator)"`, false: `from="tray icon (signed-in user)"`,
	} {
		askPipe(b.backend, admin, "POST", "/scan", "")
		if strings.Count(b.log.String(), want) != 1 {
			t.Errorf("%s is missing:\n%s", want, b.log)
		}
	}
}

func TestTriggeredScanLogsItsOrigin(t *testing.T) {
	dir := trayDir(t)
	log, out := captureLog()
	run := func(context.Context, *config) error { return errors.New("no roots") }
	if err := triggerScanNow(context.Background(), &config{DataDir: dir}, "local page", log, run); err != nil {
		t.Fatal(err)
	}
	waitUntil(t, "the end of the scan", func() bool { return !scanInFlight.Load() })
	if got := out.String(); strings.Count(got, `reason="asked for from the local page"`) != 2 {
		t.Errorf("log:\n%s", got)
	}
}

// Page, pipe and status agree on a scan that was started on the command line.
func TestManualScanBlocksPageAndPipe(t *testing.T) {
	b := newTrayBench(t, context.Background(), trayAllowed, nil)
	writeScanStatus(b.dir, scanStatus{
		Root: `D:\media`, Running: true, Seen: 500, UpdatedAt: time.Now().UTC().Format(time.RFC3339),
	})
	status, body := askPage(t, b)
	if status != http.StatusConflict || !strings.Contains(body, "scan_running") {
		t.Errorf("page: %d %s", status, body)
	}
	if code, reply := askPipe(b.backend, true, "POST", "/scan", ""); code != http.StatusConflict || reply["code"] != "scan_running" {
		t.Errorf("pipe: %d %v", code, reply)
	}
	if st := b.backend.Status(trayAdmin); !st.ScanRunning || st.Refused["scan"] != "scan_running" {
		t.Errorf("status: %+v", st)
	}
	if b.scans != 0 {
		t.Errorf("%d scans started", b.scans)
	}
}

func TestTrayPanicDoesNotStopTheDaemon(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	log, out := captureLog()
	working := make(chan struct{})
	done := runTrayParts(ctx, log,
		trayPart{"pipe", func(context.Context) error { panic("trouble with ?code=5ec2e7") }},
		trayPart{"icons", func(ctx context.Context) error { close(working); <-ctx.Done(); return ctx.Err() }},
		trayPart{"other", func(context.Context) error { return errors.New("not today") }},
	)
	closes(t, "the start of the healthy part", working)
	waitUntil(t, "both failures in the log", func() bool {
		return strings.Contains(out.String(), "not today") && strings.Contains(out.String(), "trayservice_test.go")
	})
	select {
	case <-done:
		t.Error("the healthy part was ended")
	default:
	}
	cancel()
	closes(t, "the tray", done)
	if got := out.String(); strings.Contains(got, "5ec2e7") || strings.Count(got, "level=") != 2 {
		t.Errorf("want two lines without the value of the panic:\n%s", got)
	}
}

// Here the tray cannot work: no Windows, or not the SYSTEM account.
func TestStartTrayNeverFails(t *testing.T) {
	b := newTrayBench(t, context.Background(), trayAllowed, nil)
	ctx, cancel := context.WithCancel(context.Background())
	log, out := captureLog()
	done := startTray(ctx, &config{DataDir: b.dir}, b.ops, b.seams, nil, b.backend.policy, log)
	waitUntil(t, "the reason in the log", func() bool { return strings.Contains(out.String(), "level=WARN") })
	cancel()
	closes(t, "the tray", done)
}

// stillLauncher stands for a PC where nobody is signed in.
type stillLauncher struct{}

func (stillLauncher) Sessions() ([]traysup.Session, error) { return nil, nil }
func (stillLauncher) Start(traysup.Session) (traysup.Process, error) {
	return nil, errors.New("nobody is signed in")
}
func (stillLauncher) Close() error { return nil }

// Setting the permissions of an updated program calls Windows, and that may hang
// or panic. The rest of the service must not notice.
func TestTrayRepairDoesNotHoldUpTheService(t *testing.T) {
	release := make(chan struct{})
	for name, tc := range map[string]struct {
		repair   func(string) error
		hangs    bool
		inTheLog string
	}{
		"works":  {func(string) error { return nil }, false, ""},
		"fails":  {func(string) error { return errors.New("access denied") }, false, "access denied"},
		"panics": {func(string) error { panic("trouble") }, false, "trayservice_test.go"},
		"hangs":  {func(string) error { <-release; return nil }, true, ""},
	} {
		t.Run(name, func(t *testing.T) {
			b := newTrayBench(t, context.Background(), trayAllowed, nil)
			if err := update.SaveState(b.dir, update.State{NewVersion: "1.5.4", MaxAttempts: 3}); err != nil {
				t.Fatal(err)
			}
			log, out := captureLog()
			repairing, launching := make(chan struct{}), make(chan struct{})
			var icons trayIcons
			ended := make(chan (<-chan struct{}), 1)
			started := make(chan struct{})
			go func() {
				defer close(started)
				icons.start(context.Background(), func(ctx context.Context) <-chan struct{} {
					done := startTrayWith(ctx, &config{DataDir: b.dir}, b.ops, b.seams, nil, b.backend.policy, log,
						func(path string) error { close(repairing); return tc.repair(path) },
						func(string, *slog.Logger) (traysup.Launcher, error) { close(launching); return stillLauncher{}, nil })
					ended <- done
					return done
				})
			}()
			closes(t, "starting the tray", started)
			closes(t, "the wait for the repair", repairing)
			if !tc.hangs {
				closes(t, "the wait for the launcher", launching)
			}
			if gone := icons.end(300*time.Millisecond, nil); gone == tc.hangs {
				t.Errorf("icons gone: %v", gone)
			}
			if tc.hangs {
				select {
				case <-launching:
					t.Error("icons started before the repair was done")
				default:
				}
				close(release)
			}
			closes(t, "the tray", <-ended)
			if got := out.String(); !strings.Contains(got, tc.inTheLog) {
				t.Errorf("%q is missing in the log:\n%s", tc.inTheLog, got)
			}
		})
	}
}

func TestTrayIconsEnd(t *testing.T) {
	var none trayIcons
	if !none.end(time.Hour, func(uint32, time.Duration) { t.Error("waits for nothing") }) {
		t.Error("nothing started: not ended")
	}
	none.start(context.Background(), func(context.Context) <-chan struct{} { t.Error("started after the end"); return nil })

	var slow trayIcons
	slow.start(context.Background(), func(ctx context.Context) <-chan struct{} {
		done := make(chan struct{})
		go func() { <-ctx.Done(); time.Sleep(50 * time.Millisecond); close(done) }()
		return done
	})
	var steps []uint32
	if !slow.end(10*time.Second, func(step uint32, left time.Duration) {
		steps = append(steps, step)
		if left <= 0 || left > 10*time.Second {
			t.Errorf("%s left", left)
		}
	}) {
		t.Error("the limit passed")
	}
	if len(steps) != 1 || steps[0] != 1 {
		t.Errorf("reports %v, want one at once", steps)
	}

	var stuck trayIcons
	stuck.start(context.Background(), func(context.Context) <-chan struct{} { return make(chan struct{}) })
	begin := time.Now()
	if stuck.end(30*time.Millisecond, nil) {
		t.Error("ended, though it hangs")
	}
	if d := time.Since(begin); d < 30*time.Millisecond || d > 5*time.Second {
		t.Errorf("waited %s", d)
	}
}

// Only while an update is on trial: otherwise an administrator's own permissions
// stay as they are.
func TestUpdatedProgramGetsItsRights(t *testing.T) {
	dir := t.TempDir()
	log, out := captureLog()
	var got []string
	restrict := func(path string) error { got = append(got, path); return errors.New("access denied") }
	restrictUpdatedProgram(dir, restrict, log)
	if len(got) != 0 {
		t.Fatalf("without an update: %v", got)
	}
	if err := update.SaveState(dir, update.State{NewVersion: "1.5.4", MaxAttempts: 3}); err != nil {
		t.Fatal(err)
	}
	restrictUpdatedProgram(dir, restrict, log)
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	if len(got) != 1 || got[0] != exe || !strings.Contains(out.String(), "access denied") {
		t.Errorf("set on %v, want %s; log:\n%s", got, exe, out)
	}

	// The state cannot be read: say so, and leave the program alone.
	if err := os.WriteFile(filepath.Join(dir, "update-state.json"), []byte("{"), 0o600); err != nil {
		t.Fatal(err)
	}
	restrictUpdatedProgram(dir, restrict, log)
	if len(got) != 1 || !strings.Contains(out.String(), "parse state") {
		t.Errorf("set %d times; log:\n%s", len(got), out)
	}
}
