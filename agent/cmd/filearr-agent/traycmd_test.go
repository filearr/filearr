package main

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"sort"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	agentcfg "github.com/filearr/filearr/agent/internal/config"
	"github.com/filearr/filearr/agent/internal/localapi"
	"github.com/filearr/filearr/agent/internal/tray"
)

// trayNow is local time, like the clock the scheduler reads.
var trayNow = time.Date(2026, 8, 3, 12, 0, 0, 0, time.Local)

var (
	trayAllowed = localapi.PolicyView{WebUIEnabled: true, ScanControl: true}
	trayAdmin   = localapi.Caller{Admin: true}
)

// trayDir gives a data dir with one folder to scan and a process in its starting
// state.
func trayDir(t *testing.T) string {
	t.Helper()
	for _, k := range []string{envScanCron, envScanEvery, envScanOnBoot} {
		t.Setenv(k, "")
	}
	reset := func() {
		scanInFlight.Store(false)
		schedBase.Store(nil)
	}
	reset()
	t.Cleanup(reset)
	old := syncStatus
	syncStatus = &syncTracker{channels: map[string]*syncChannel{}, now: time.Now}
	t.Cleanup(func() { syncStatus = old })
	dir := t.TempDir()
	writeFolders(t, dir, dir)
	return dir
}

func ago(d time.Duration) string { return trayNow.Add(-d).UTC().Format(time.RFC3339) }

func adminStatus(dir string) tray.Status {
	return trayStatus(dir, newOpState(dir, discard()), trayAllowed, trayAdmin, trayNow)
}

func TestStatusOfAFreshAgent(t *testing.T) {
	dir := trayDir(t)
	if err := os.Remove(filepath.Join(dir, scanConfigName)); err != nil {
		t.Fatal(err)
	}
	host, _ := os.Hostname()
	want := tray.Status{Host: host, Channels: map[string]tray.Channel{}, Refused: map[string]string{"scan": "no_folders"}}
	if got := adminStatus(dir); !reflect.DeepEqual(got, want) {
		t.Fatalf("got %+v, want %+v", got, want)
	}
}

func TestStatusRunningScan(t *testing.T) {
	dir := trayDir(t)
	scanInFlight.Store(true)
	if st := adminStatus(dir); !st.ScanRunning || st.ScanRoot != "" {
		t.Fatalf("a scan that has not reported yet: %+v", st)
	}
	writeScanStatus(dir, scanStatus{Root: `D:\media`, Running: true, Seen: 12480, UpdatedAt: ago(5 * time.Second)})
	if st := adminStatus(dir); !st.ScanRunning || st.ScanRoot != `D:\media` || st.ScanSeen != 12480 {
		t.Fatalf("running scan: %+v", st)
	}
}

func TestStatusManualScanCounts(t *testing.T) {
	dir := trayDir(t)
	writeScanStatus(dir, scanStatus{Root: `D:\media`, Running: true, Seen: 500, UpdatedAt: ago(time.Minute)})
	st := adminStatus(dir)
	if !st.ScanRunning || st.ScanRoot != `D:\media` || st.ScanSeen != 500 {
		t.Fatalf("manual scan: %+v", st)
	}
	if st.Refused["scan"] != "scan_running" {
		t.Fatalf("the refusals must know about the manual scan: %v", st.Refused)
	}
}

// Between two roots, and before the first progress report of a root, only
// scan-roots.json says that a manual scan is under way.
func TestStatusManualScanStartingARoot(t *testing.T) {
	dir := trayDir(t)
	updateScanRoots(dir, `D:\a`, rootScanStat{Status: "finished", Seen: 900, FinishedAt: ago(10 * time.Second)})
	writeScanStatus(dir, scanStatus{Root: `D:\a`, Status: "finished", Seen: 900, UpdatedAt: ago(10 * time.Second)})
	updateScanRoots(dir, `D:\b`, rootScanStat{Status: "running", StartedAt: ago(9 * time.Second)})
	if st := adminStatus(dir); !st.ScanRunning || st.ScanRoot != `D:\b` || st.ScanSeen != 0 {
		t.Fatalf("second root just started: %+v", st)
	}
}

func TestStatusIgnoresAbandonedScan(t *testing.T) {
	dir := trayDir(t)
	writeScanStatus(dir, scanStatus{Root: `D:\media`, Running: true, Seen: 500, UpdatedAt: ago(11 * time.Minute)})
	updateScanRoots(dir, `D:\media`, rootScanStat{Status: "running", StartedAt: ago(20 * time.Minute)})
	st := adminStatus(dir)
	if st.ScanRunning || st.ScanRoot != "" || st.ScanSeen != 0 || st.Refused["scan"] != "" {
		t.Fatalf("an abandoned scan still counts: %+v", st)
	}
	// The clock was set back after the scan died: not running for hours either.
	writeScanStatus(dir, scanStatus{Root: `D:\media`, Running: true, UpdatedAt: ago(-3 * time.Hour)})
	if adminStatus(dir).ScanRunning {
		t.Fatal("a report from the future counts as running")
	}
}

func TestStatusLastScan(t *testing.T) {
	dir := trayDir(t)
	updateScanRoots(dir, "/a", rootScanStat{Status: "finished", FinishedAt: ago(3 * time.Hour)})
	updateScanRoots(dir, "/b", rootScanStat{Status: "failed", FinishedAt: ago(time.Hour)})
	updateScanRoots(dir, "/c", rootScanStat{Status: "stopped", FinishedAt: ago(2 * time.Hour)})
	updateScanRoots(dir, "/d", rootScanStat{Status: "running", StartedAt: ago(30 * time.Minute)})
	st := adminStatus(dir)
	if !st.LastScanEnd.Equal(trayNow.Add(-time.Hour)) || st.LastScanResult != "failed" {
		t.Fatalf("last scan: %s %q", st.LastScanEnd, st.LastScanResult)
	}
}

// Two folders can end in the same second. The worst result counts.
func TestStatusLastScanTie(t *testing.T) {
	for _, tc := range []struct{ other, want string }{{"finished", "stopped"}, {"failed", "failed"}} {
		dir := trayDir(t)
		for _, path := range []string{"/a", "/b", "/c"} {
			updateScanRoots(dir, path, rootScanStat{Status: tc.other, FinishedAt: ago(time.Hour)})
		}
		updateScanRoots(dir, "/d", rootScanStat{Status: "stopped", FinishedAt: ago(time.Hour)})
		for range 20 { // the order of a Go map changes
			if st := adminStatus(dir); st.LastScanResult != tc.want {
				t.Fatalf("stopped and %s: %q, want %q", tc.other, st.LastScanResult, tc.want)
			}
		}
	}
}

func TestStatusSurvivesBrokenFiles(t *testing.T) {
	for _, content := range []string{"", "{", "null", "[]", `{"running":true}`, `{"/a":null}`, `{"/a":{"status":"finished","finished_at":"soon"}}`} {
		dir := trayDir(t)
		for _, name := range []string{"scan-status.json", scanRootsFile, agentcfg.LocalSettingsName, suspendStateName, "scan.json", "policy.json"} {
			if err := os.WriteFile(filepath.Join(dir, name), []byte(content), 0o644); err != nil {
				t.Fatal(err)
			}
		}
		st := adminStatus(dir)
		if st.ScanRunning || st.LastScanResult != "" || !st.NextScan.IsZero() {
			t.Errorf("files holding %q: %+v", content, st)
		}
	}
	if st := trayStatus(trayDir(t), nil, trayAllowed, trayAdmin, trayNow); st.Paused {
		t.Error("no operational state: must not be paused")
	}
}

func TestStatusNextScan(t *testing.T) {
	base := trayNow.Add(-time.Hour)
	cron := trayNow.Add(10 * time.Hour) // 0 22 * * *
	cases := []struct {
		name      string
		policy    map[string]any
		base      *time.Time
		want      time.Time
		startOnly bool
	}{
		{"cron", map[string]any{"scan_cron": "0 22 * * *"}, &base, cron, false},
		{"interval", map[string]any{"scan_interval_seconds": 7200}, &base, trayNow.Add(time.Hour), false},
		{"both, interval first", map[string]any{"scan_cron": "0 22 * * *", "scan_interval_seconds": 7200}, &base, trayNow.Add(time.Hour), false},
		{"both, cron first", map[string]any{"scan_cron": "0 22 * * *", "scan_interval_seconds": 86400}, &base, cron, false},
		{"interval overdue", map[string]any{"scan_interval_seconds": 600}, &base, trayNow, false},
		{"interval, its start not known yet", map[string]any{"scan_interval_seconds": 7200}, nil, trayNow.Add(2 * time.Hour), false},
		{"on start only", map[string]any{"scan_on_start": true}, &base, time.Time{}, true},
		{"on start and cron", map[string]any{"scan_on_start": true, "scan_cron": "0 22 * * *"}, &base, cron, false},
		{"cron that never matches", map[string]any{"scan_cron": "0 0 31 2 *"}, &base, time.Time{}, false},
		{"none", map[string]any{}, &base, time.Time{}, false},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			dir := trayDir(t)
			savePolicy(t, dir, c.policy)
			schedBase.Store(c.base)
			st := adminStatus(dir)
			if !st.NextScan.Equal(c.want) || st.OnStartOnly != c.startOnly {
				t.Fatalf("next %s, on start only %v; want %s, %v", st.NextScan, st.OnStartOnly, c.want, c.startOnly)
			}
		})
	}
}

func TestSchedulerPublishesItsStart(t *testing.T) {
	dir := trayDir(t)
	before := time.Now()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		defer close(done)
		runScanScheduler(ctx, &config{DataDir: dir}, discard(), nil, nil)
	}()
	defer func() { cancel(); <-done }()
	waitUntil(t, "the start of the scheduler", func() bool { return schedBase.Load() != nil })
	if b := schedBase.Load(); b.Before(before) || b.After(time.Now()) {
		t.Errorf("the interval counts from %s, the scheduler started at %s", b, before)
	}
}

// The scheduler publishes the time its interval counts from: its own start,
// nothing while its scan runs, then the end of that scan.
func TestSchedulerPublishesIntervalStart(t *testing.T) {
	dir := trayDir(t)
	oldTick := schedTick
	schedTick = 5 * time.Millisecond
	t.Cleanup(func() { schedTick = oldTick })
	t.Setenv(envScanEvery, "50ms")

	entered, release := make(chan struct{}), make(chan struct{})
	var runs atomic.Int32
	run := func(ctx context.Context, _ *config) error {
		if runs.Add(1) == 1 {
			close(entered)
			<-release
		} else {
			<-ctx.Done()
		}
		return nil
	}
	var held atomic.Bool
	hold := func() (bool, string) { return held.Load(), "test" }

	before := time.Now()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		defer close(done)
		runScanScheduler(ctx, &config{DataDir: dir}, discard(), run, hold)
	}()
	defer func() { cancel(); <-done }()
	waitFor := func(what string, ok func() bool) {
		t.Helper()
		for deadline := time.Now().Add(5 * time.Second); !ok(); time.Sleep(time.Millisecond) {
			if time.Now().After(deadline) {
				t.Fatalf("timed out waiting for %s", what)
			}
		}
	}

	select {
	case <-entered:
	case <-time.After(5 * time.Second):
		t.Fatal("the interval scan never started")
	}
	if b := schedBase.Load(); b != nil {
		t.Fatalf("while the scan runs the next interval has no start, got %s", b)
	}
	held.Store(true)
	ended := time.Now()
	close(release)
	waitFor("the end of the scan", func() bool { return !scanInFlight.Load() })
	b := schedBase.Load()
	if b == nil || b.Before(ended) || b.Before(before) {
		t.Fatalf("after the scan the interval starts at its end, got %v", b)
	}
}

func TestStatusRefusedEqualsDecide(t *testing.T) {
	actions := []localapi.Action{
		localapi.ActionPause, localapi.ActionResume, localapi.ActionScan, localapi.ActionInventory, localapi.ActionPage,
	}
	policies := []localapi.PolicyView{
		{}, trayAllowed, {WebUIEnabled: true}, {ScanControl: true},
		{ScanControl: true, WebUIEnabled: true, ControlAllUsers: true}, {ScanControl: true, Stale: true},
	}
	for bits := 0; bits < 8; bits++ {
		state := localapi.ControlsState{LocalPaused: bits&1 != 0, CentralSuspended: bits&2 != 0, ScanRunning: bits&4 != 0}
		dir := trayDir(t)
		ops := newOpState(dir, discard())
		ops.localPaused.Store(state.LocalPaused)
		ops.suspended.Store(state.CentralSuspended)
		scanInFlight.Store(state.ScanRunning)
		for _, pv := range policies {
			for _, who := range []localapi.Caller{{}, trayAdmin} {
				want := map[string]string{}
				for _, a := range actions {
					if ref := localapi.Decide(pv, who, a, state); ref != nil {
						want[string(a)] = ref.Code
					}
				}
				st := trayStatus(dir, ops, pv, who, trayNow)
				if !reflect.DeepEqual(st.Refused, want) {
					t.Errorf("%+v %+v %+v: refused %v, want %v", state, pv, who, st.Refused, want)
				}
				if st.Paused != state.LocalPaused || st.Suspended != state.CentralSuspended || st.ScanRunning != state.ScanRunning {
					t.Errorf("state %+v reported as %+v", state, st)
				}
			}
		}
	}
}

func TestStatusContact(t *testing.T) {
	dir := trayDir(t)
	now := trayNow
	syncStatus.now = func() time.Time { return now }
	syncStatus.report("policy", nil, 0)
	now = now.Add(time.Minute)
	syncStatus.report("commands", nil, 0)
	now = now.Add(time.Minute)
	for range 3 {
		syncStatus.report("replication", errors.New("dial tcp: connection refused"), time.Second)
	}
	ops := newOpState(dir, discard())
	ops.SetCentralMaintenance(true)
	st := trayStatus(dir, ops, trayAllowed, trayAdmin, now)
	if !st.LastContact.Equal(trayNow.Add(time.Minute)) {
		t.Errorf("last contact %s", st.LastContact)
	}
	want := map[string]tray.Channel{"policy": {}, "commands": {}, "replication": {Failures: 3, FailingSince: now, Class: "unreachable"}}
	if !reflect.DeepEqual(st.Channels, want) {
		t.Errorf("channels %+v, want %+v", st.Channels, want)
	}
	if !st.Maintenance {
		t.Error("maintenance not reported")
	}
}

func TestStatusHasNoSecrets(t *testing.T) {
	dir := trayDir(t)
	const secret = "s3cr3t-value"
	savePolicy(t, dir, map[string]any{"scan_cron": "0 22 * * *", "unknown_key": secret})
	for _, name := range []string{"state.json", "scan.json"} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(`{"token":"`+secret+`"}`), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	syncStatus.now = func() time.Time { return trayNow }
	syncStatus.report("commands", errors.New("401 for token "+secret), time.Second)

	raw, err := json.Marshal(trayStatus(dir, newOpState(dir, discard()), localapi.PolicyView{}, localapi.Caller{}, trayNow))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(raw), secret) {
		t.Fatalf("the status carries a secret: %s", raw)
	}
	var got struct {
		top      map[string]json.RawMessage
		Channels map[string]map[string]any
	}
	if err := errors.Join(json.Unmarshal(raw, &got.top), json.Unmarshal(raw, &got)); err != nil {
		t.Fatal(err)
	}
	want := []string{
		"Channels", "Host", "LastContact", "LastScanEnd", "LastScanResult", "Maintenance", "NextScan",
		"OnStartOnly", "Paused", "Refused", "ScanRoot", "ScanRunning", "ScanSeen", "Suspended",
	}
	names := make([]string, 0, len(got.top))
	for k := range got.top {
		names = append(names, k)
	}
	sort.Strings(names)
	if !reflect.DeepEqual(names, want) {
		t.Errorf("fields %v, want %v", names, want)
	}
	channel := map[string]any{"Failures": 1.0, "FailingSince": trayNow.Format(time.RFC3339Nano), "Class": "auth"}
	if c := got.Channels["commands"]; !reflect.DeepEqual(c, channel) {
		t.Errorf("channel %v, want %v", c, channel)
	}
}
