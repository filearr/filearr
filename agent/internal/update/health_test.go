package update

import (
	"context"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"
)

type trial struct {
	u       *Updater
	dir     string
	exe     string
	exits   atomic.Int32
	contact atomic.Int32
	asked   atomic.Int32 // how often the trial looked for word from central
}

// newTrial sets up a swapped-in 1.5.0 that has been booted twice already.
func newTrial(t *testing.T) *trial {
	t.Helper()
	srv := httptest.NewServer((&fakeCentral{t: t}).handler())
	t.Cleanup(srv.Close)
	tr := &trial{dir: t.TempDir()}
	tr.exe = filepath.Join(tr.dir, "filearr-agent")
	prev := PreviousBinaryPath(tr.exe)
	writeFile(t, tr.exe, "NEW")
	writeFile(t, prev, "OLD")
	if err := SaveState(tr.dir, State{NewVersion: "1.5.0", PreviousBinaryPath: prev, Attempts: 2, MaxAttempts: 3}); err != nil {
		t.Fatal(err)
	}
	tr.u = New(Config{
		BaseURL: srv.URL, DataDir: tr.dir, ExePath: tr.exe, CurrentVersion: "1.5.0",
		ServiceManaged: true,
		HealthWindow:   time.Millisecond, RefusedLimit: 60 * time.Millisecond, contactEvery: 2 * time.Millisecond,
		Contact: func() Contact { tr.asked.Add(1); return Contact(tr.contact.Load()) },
		exit:    func(int) { tr.exits.Add(1) },
	})
	return tr
}

func TestTrialConfirmedOnlyAfterContact(t *testing.T) {
	tr := newTrial(t)
	done := make(chan struct{})
	go func() { defer close(done); tr.u.RunHealthWindow(context.Background()) }()
	// The counter is written before central is first asked about, which a slow disk
	// can delay. Not polled: on Windows, reading the file could block that write.
	for end := time.Now().Add(30 * time.Second); tr.asked.Load() == 0 && time.Now().Before(end); {
		time.Sleep(time.Millisecond)
	}
	time.Sleep(150 * time.Millisecond) // well past both limits, central away
	select {
	case <-done:
		t.Fatal("trial ended without any word from central")
	default:
	}
	st, err := LoadState(tr.dir)
	if err != nil || st == nil {
		t.Fatalf("trial state gone: %v %v", st, err)
	}
	if st.Attempts != 0 {
		t.Fatalf("attempts = %d: restarts while offline would count as crashes", st.Attempts)
	}
	tr.contact.Store(int32(ContactOK))
	<-done
	if st, _ := LoadState(tr.dir); st != nil {
		t.Fatalf("not confirmed: %+v", st)
	}
	if readFile(t, tr.exe) != "NEW" || tr.exits.Load() != 0 {
		t.Fatal("a healthy update was undone")
	}
}

func TestTrialRolledBackWhenRefused(t *testing.T) {
	tr := newTrial(t)
	tr.contact.Store(int32(ContactRefused))
	tr.u.RunHealthWindow(context.Background())
	if got := readFile(t, tr.exe); got != "OLD" {
		t.Fatalf("binary = %q, want the previous one", got)
	}
	if tr.exits.Load() != 1 {
		t.Fatal("did not restart into the previous binary")
	}
	if r := LoadRejected(tr.dir); r == nil || r.Version != "1.5.0" || r.Reason == "" {
		t.Fatalf("rejected = %+v", r)
	}
	if st, _ := LoadState(tr.dir); st != nil {
		t.Fatalf("state left behind: %+v", st)
	}
}

func TestTrialShutdownLeavesItOpen(t *testing.T) {
	tr := newTrial(t)
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Millisecond)
	defer cancel()
	tr.u.RunHealthWindow(ctx)
	if st, _ := LoadState(tr.dir); st == nil {
		t.Fatal("a shutdown settled the trial")
	}
	if _, err := os.Stat(PreviousBinaryPath(tr.exe)); err != nil {
		t.Fatalf("previous binary gone: %v", err)
	}
}

func TestRejectedVersionSkippedOnlyByThePollLoop(t *testing.T) {
	pub, priv := testKeypair(t)
	content := []byte("NEW BINARY")
	m := signedManifest(t, priv, "1.5.0", "agent-linux-amd64", content, "linux", "amd64")
	fc := &fakeCentral{t: t, manifest: m, artifact: content, artifactN: "agent-linux-amd64"}
	srv := httptest.NewServer(fc.handler())
	defer srv.Close()
	dir := t.TempDir()
	exe := filepath.Join(dir, "filearr-agent")
	writeFile(t, exe, "OLD")
	if err := SaveRejected(dir, Rejected{Version: "1.5.0", Reason: "test"}); err != nil {
		t.Fatal(err)
	}
	u := buildUpdater(t, srv, pub, dir, exe, "1.4.0", "linux", "amd64", func(string, []string) error { return nil })
	if err := u.checkAndApply(context.Background()); err != nil {
		t.Fatal(err)
	}
	if readFile(t, exe) != "OLD" {
		t.Fatal("poll loop reinstalled a rolled-back version")
	}
	if _, applied, err := u.TriggerNow(context.Background(), nil); err != nil || !applied {
		t.Fatalf("operator trigger: applied=%v err=%v", applied, err)
	}
	if readFile(t, exe) != "NEW BINARY" {
		t.Fatal("operator trigger did not install it")
	}
}
