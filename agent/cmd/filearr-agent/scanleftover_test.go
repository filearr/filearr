package main

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/filearr/filearr/agent/internal/filelock"
	"github.com/filearr/filearr/agent/internal/localapi"
)

func stamp(t time.Time) string { return t.UTC().Format(time.RFC3339) }

// killedScan leaves the files of a scan that was killed while it read /b, a
// minute after it had started there.
func killedScan(dir string, started time.Time) (lastReport time.Time) {
	lastReport = started.Add(time.Minute)
	updateScanRoots(dir, "/a", rootScanStat{
		Status: "finished", Seen: 7, StartedAt: stamp(started.Add(-time.Hour)), FinishedAt: stamp(started),
	})
	updateScanRoots(dir, "/b", rootScanStat{Status: "running", StartedAt: stamp(started)})
	writeScanStatus(dir, scanStatus{
		Root: "/b", Running: true, Seen: 500, New: 20, Changed: 3, UpdatedAt: stamp(lastReport),
	})
	return lastReport
}

func rootStats(t *testing.T, dir string) map[string]rootScanStat {
	t.Helper()
	var roots map[string]rootScanStat
	readStateFile(dir, scanRootsFile, &roots)
	return roots
}

// wantScanAllowed asks page and pipe for a scan. Neither may refuse it.
func wantScanAllowed(t *testing.T, b *trayBench) {
	t.Helper()
	before := b.scans
	if status, body := askPage(t, b); status != 200 {
		t.Errorf("page: %d %s", status, body)
	}
	if code, reply := askPipe(b.backend, true, "POST", "/scan", ""); code != 200 {
		t.Errorf("pipe: %d %v", code, reply)
	}
	if b.scans != before+2 {
		t.Errorf("%d scans started, want 2", b.scans-before)
	}
}

func TestLeftoverScanEndsAtServiceStart(t *testing.T) {
	b := newTrayBench(t, context.Background(), trayAllowed, nil)
	lastReport := killedScan(b.dir, time.Now().Add(-3*time.Minute).Truncate(time.Second))
	endLeftoverScans(b.dir, b.backend.log)

	st := b.backend.Status(trayAdmin)
	if st.ScanRunning || st.Refused["scan"] != "" || st.LastScanResult != "stopped" || !st.LastScanEnd.Equal(lastReport) {
		t.Errorf("status %+v, want a scan stopped at %s", st, lastReport)
	}
	wantScanAllowed(t, b)

	roots := rootStats(t, b.dir)
	want := rootScanStat{
		Status: "stopped", Seen: 500, New: 20, Changed: 3,
		StartedAt: stamp(lastReport.Add(-time.Minute)), FinishedAt: stamp(lastReport), DurationSeconds: 60,
	}
	if roots["/b"] != want {
		t.Errorf("/b: %+v, want %+v", roots["/b"], want)
	}
	if roots["/a"].Status != "finished" || roots["/a"].Seen != 7 {
		t.Errorf("/a changed: %+v", roots["/a"])
	}
	var progress scanStatus
	readStateFile(b.dir, "scan-status.json", &progress)
	if progress.Running || progress.Status != "stopped" || progress.Seen != 500 || progress.UpdatedAt != stamp(lastReport) {
		t.Errorf("progress: %+v", progress)
	}
}

// Without a report of its own, a scan ended when it started.
func TestLeftoverScanBeforeItsFirstReport(t *testing.T) {
	now := time.Now().Truncate(time.Second)
	for name, older := range map[string]scanStatus{
		"no report":           {},
		"of another folder":   {Root: "/a", Running: true, Seen: 9, UpdatedAt: stamp(now)},
		"of an earlier scan":  {Root: "/b", Running: true, Seen: 9, UpdatedAt: stamp(now.Add(-time.Hour))},
		"of a finished scan":  {Root: "/b", Status: "finished", Seen: 9, UpdatedAt: stamp(now)},
		"without a good time": {Root: "/b", Running: true, Seen: 9, UpdatedAt: "soon"},
	} {
		t.Run(name, func(t *testing.T) {
			dir := trayDir(t)
			if older.Root != "" {
				writeScanStatus(dir, older)
			}
			updateScanRoots(dir, "/b", rootScanStat{Status: "running", StartedAt: stamp(now)})
			endLeftoverScans(dir, discard())
			want := rootScanStat{Status: "stopped", StartedAt: stamp(now), FinishedAt: stamp(now)}
			if got := rootStats(t, dir)["/b"]; got != want {
				t.Errorf("%+v, want %+v", got, want)
			}
		})
	}
}

func TestLeftoverOfAChildThatDied(t *testing.T) {
	b := newTrayBench(t, context.Background(), trayAllowed, nil)
	var lastReport time.Time
	die := func(context.Context, *config) error {
		lastReport = killedScan(b.dir, time.Now().Add(-3*time.Minute).Truncate(time.Second))
		return errors.New("signal: killed")
	}
	check := func(t *testing.T) {
		waitUntil(t, "the end of the scan", func() bool { return !scanInFlight.Load() })
		st := b.backend.Status(trayAdmin)
		if st.ScanRunning || st.LastScanResult != "stopped" || !st.LastScanEnd.Equal(lastReport) {
			t.Errorf("status %+v, want a scan stopped at %s", st, lastReport)
		}
		wantScanAllowed(t, b)
	}
	t.Run("asked for", func(t *testing.T) {
		if err := triggerScanNow(context.Background(), &config{DataDir: b.dir}, "local page", b.backend.log, die); err != nil {
			t.Fatal(err)
		}
		check(t)
	})
	t.Run("scheduled", func(t *testing.T) {
		oldTick, oldDelay := schedTick, schedOnStartDelay
		schedTick, schedOnStartDelay = 5*time.Millisecond, 0
		t.Cleanup(func() { schedTick, schedOnStartDelay = oldTick, oldDelay })
		t.Setenv(envScanOnBoot, "true")
		ctx, cancel := context.WithCancel(context.Background())
		done, died := make(chan struct{}), make(chan struct{})
		go func() {
			defer close(done)
			runScanScheduler(ctx, &config{DataDir: b.dir}, b.backend.log, func(ctx context.Context, cfg *config) error {
				defer close(died)
				return die(ctx, cfg)
			}, nil)
		}()
		defer func() { cancel(); <-done }()
		closes(t, "the scan", died)
		check(t)
	})
}

// A scan that runs holds the lock, whoever started it.
func TestRunningScanIsNoLeftover(t *testing.T) {
	b := newTrayBench(t, context.Background(), trayAllowed, nil)
	lock, err := filelock.TryAcquire(filepath.Join(b.dir, scanLockName))
	if err != nil {
		t.Fatal(err)
	}
	defer lock.Release()
	killedScan(b.dir, time.Now().Add(-3*time.Minute))
	before := readAll(t, b.dir)
	endLeftoverScans(b.dir, b.backend.log)
	if after := readAll(t, b.dir); after != before {
		t.Errorf("changed from\n%s\nto\n%s", before, after)
	}
	if st := b.backend.Status(trayAdmin); !st.ScanRunning || st.Refused["scan"] != "scan_running" {
		t.Errorf("status %+v", st)
	}
}

// readAll is the content of both state files of the scans.
func readAll(t *testing.T, dir string) string {
	t.Helper()
	all := ""
	for _, name := range []string{scanRootsFile, "scan-status.json"} {
		raw, err := os.ReadFile(filepath.Join(dir, name))
		if err != nil && !os.IsNotExist(err) {
			t.Fatal(err)
		}
		all += name + ": " + string(raw) + "\n"
	}
	return all
}

func TestLeftoverFilesThatNeedNothing(t *testing.T) {
	endLeftoverScans(filepath.Join(t.TempDir(), "missing"), discard())
	for _, content := range []string{"", "{", "null", "[]", `{"/a":null}`, `{"/a":{"status":"running"`, `{"/a":{"status":"finished"}}`} {
		dir := trayDir(t)
		for _, name := range []string{scanRootsFile, "scan-status.json"} {
			if err := os.WriteFile(filepath.Join(dir, name), []byte(content), 0o644); err != nil {
				t.Fatal(err)
			}
		}
		before := readAll(t, dir)
		endLeftoverScans(dir, discard())
		if after := readAll(t, dir); after != before {
			t.Errorf("changed from\n%s\nto\n%s", before, after)
		}
	}
	// One damaged file does not keep the other from being put right.
	dir := trayDir(t)
	if err := os.WriteFile(filepath.Join(dir, scanRootsFile), []byte("{"), 0o644); err != nil {
		t.Fatal(err)
	}
	writeScanStatus(dir, scanStatus{Root: "/b", Running: true, UpdatedAt: stamp(time.Now())})
	endLeftoverScans(dir, discard())
	if r := readScanReport(dir, time.Now()); r.running {
		t.Errorf("still running: %+v", r)
	}
}

// Ending leftovers holds the lock for a moment. A scan that starts just then
// must not fail: in a container the next try would be hours away.
func TestScanOutlastsAShortLock(t *testing.T) {
	data, root := t.TempDir(), t.TempDir()
	lock, err := filelock.TryAcquire(filepath.Join(data, scanLockName))
	if err != nil {
		t.Fatal(err)
	}
	time.AfterFunc(300*time.Millisecond, lock.Release)
	if err := runScan([]string{"-data", data, "-root", root}); err != nil {
		t.Fatal(err)
	}
}

// A scan that starts holds the lock, so what others left running is over.
func TestScanEndsLeftoversOfOthers(t *testing.T) {
	data, root := t.TempDir(), t.TempDir()
	killedScan(data, time.Now().Add(-3*time.Minute))
	if err := runScan([]string{"-data", data, "-root", root}); err != nil {
		t.Fatal(err)
	}
	if got := rootStats(t, data)["/b"].Status; got != "stopped" {
		t.Errorf("/b is %q", got)
	}
}

// While a scan runs, and after one that nobody could put right, the end of the
// scan before it is still known.
func TestStartingAScanKeepsTheLastEnd(t *testing.T) {
	dir := trayDir(t)
	updateScanRoots(dir, `D:\media`, rootScanStat{Status: "finished", Seen: 900, FinishedAt: ago(3 * time.Hour)})
	updateScanRoots(dir, `D:\media`, rootScanStat{Status: "running", StartedAt: ago(20 * time.Minute)})
	st := adminStatus(dir)
	if !st.LastScanEnd.Equal(trayNow.Add(-3*time.Hour)) || st.LastScanResult != "" || st.ScanRunning {
		t.Errorf("status %+v", st)
	}
	updateScanRoots(dir, `D:\media`, rootScanStat{Status: "finished", FinishedAt: ago(time.Hour)})
	if got := rootStats(t, dir)[`D:\media`].FinishedAt; got != ago(time.Hour) {
		t.Errorf("the new end is %s", got)
	}
}

func TestNoFoldersToScan(t *testing.T) {
	folder := t.TempDir()
	selections := func(paths ...string) []any { return []any{map[string]any{"paths": paths}} }
	for _, tc := range []struct {
		name  string
		setup func(t *testing.T, dir string)
		quick bool // the answer without looking for the folders
		exact bool
	}{
		{"fresh agent", func(*testing.T, string) {}, true, true},
		{"folder in scan.json", func(t *testing.T, dir string) { writeFolders(t, dir, folder) }, false, false},
		{"all removed", func(t *testing.T, dir string) { writeFolders(t, dir) }, true, true},
		{"damaged scan.json", func(t *testing.T, dir string) {
			if err := os.WriteFile(filepath.Join(dir, scanConfigName), []byte("{"), 0o644); err != nil {
				t.Fatal(err)
			}
		}, false, false},
		{"from the server", func(t *testing.T, dir string) { seedPolicy(t, dir, selections(folder)) }, false, false},
		{"from the server, pattern without a match", func(t *testing.T, dir string) {
			seedPolicy(t, dir, selections(filepath.Join(folder, "missing*")))
		}, false, true},
		{"policy without folders", func(t *testing.T, dir string) { seedPolicy(t, dir, nil) }, true, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			tc.setup(t, dir)
			if quick, exact := noFolders(dir, false), noFolders(dir, true); quick != tc.quick || exact != tc.exact {
				t.Errorf("none: %v, after looking %v; want %v, %v", quick, exact, tc.quick, tc.exact)
			}
		})
	}
}

func writeFolders(t *testing.T, dir string, folders ...string) {
	t.Helper()
	if err := writeScanConfig(filepath.Join(dir, scanConfigName), scanConfig{Roots: folders}); err != nil {
		t.Fatal(err)
	}
}

// Page, pipe and menu say the same when there is nothing to scan.
func TestScanWithoutFolders(t *testing.T) {
	b := newTrayBench(t, context.Background(), trayAllowed, nil)
	writeFolders(t, b.dir)
	if status, body := askPage(t, b); status != 409 || !strings.Contains(body, "no_folders") {
		t.Errorf("page: %d %s", status, body)
	}
	if code, reply := askPipe(b.backend, true, "POST", "/scan", ""); code != 409 || reply["code"] != "no_folders" {
		t.Errorf("pipe: %d %v", code, reply)
	}
	if got := b.backend.Status(trayAdmin).Refused[string(localapi.ActionScan)]; got != "no_folders" {
		t.Errorf("menu: %q", got)
	}
	if b.scans != 0 {
		t.Errorf("%d scans started", b.scans)
	}
	// Folders from the server that are not in scan.json yet count.
	seedPolicy(t, b.dir, []any{map[string]any{"paths": []string{t.TempDir()}}})
	wantScanAllowed(t, b)
}
