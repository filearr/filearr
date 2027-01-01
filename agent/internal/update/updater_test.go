package update

import (
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"
)

// fakeCentral serves a signed manifest + artifact bytes for one agent.
type fakeCentral struct {
	t         *testing.T
	manifest  Manifest // served as-is (200); if Version=="" -> 204
	artifact  []byte
	artifactN string // filename served under /releases/{version}/artifacts/{name}
	lastCur   string // last ?current= reported by the agent
}

func (f *fakeCentral) handler() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case strings.HasSuffix(r.URL.Path, "/update-manifest"):
			f.lastCur = r.URL.Query().Get("current")
			if f.manifest.Version == "" {
				w.WriteHeader(http.StatusNoContent)
				return
			}
			w.Header().Set("Content-Type", "application/json")
			doc, _ := Marshal(f.manifest)
			_, _ = w.Write(doc)
		case strings.Contains(r.URL.Path, "/artifacts/"):
			if !strings.HasSuffix(r.URL.Path, f.artifactN) {
				http.Error(w, "no such artifact", http.StatusNotFound)
				return
			}
			_, _ = w.Write(f.artifact)
		default:
			http.Error(w, "not found", http.StatusNotFound)
		}
	})
}

func sha256Hex(b []byte) string {
	s := sha256.Sum256(b)
	return hex.EncodeToString(s[:])
}

// buildUpdater wires an Updater against a fake central with stubbed reExec/exit
// so an "apply" never actually forks the test binary.
func buildUpdater(t *testing.T, srv *httptest.Server, pub ed25519.PublicKey, dataDir, exePath, current, plat, arch string, reExec func(string, []string) error) *Updater {
	t.Helper()
	exit := func(int) {} // no-op; ApplyUpdate returns after this in tests
	return New(Config{
		BaseURL:        srv.URL,
		AgentID:        "00000000-0000-0000-0000-000000000001",
		DataDir:        dataDir,
		CurrentVersion: current,
		PublicKey:      pub,
		ExePath:        exePath,
		Platform:       plat,
		Arch:           arch,
		reExec:         reExec,
		exit:           exit,
	})
}

func signedManifest(t *testing.T, priv ed25519.PrivateKey, version, filename string, art []byte, plat, arch string) Manifest {
	t.Helper()
	m := Manifest{
		Version:   version,
		CreatedAt: "2026-07-17T12:00:00Z",
		Artifacts: []Artifact{{Platform: plat, Arch: arch, SHA256: sha256Hex(art), Size: int64(len(art)), URL: filename}},
	}
	sig, err := Sign(m, priv)
	if err != nil {
		t.Fatalf("sign: %v", err)
	}
	m.Signature = sig
	return m
}

func TestCheckForUpdateOffered(t *testing.T) {
	pub, priv := testKeypair(t)
	art := []byte("NEW-BINARY-BYTES")
	fc := &fakeCentral{t: t, manifest: signedManifest(t, priv, "1.5.0", "agent-linux-amd64", art, "linux", "amd64"), artifact: art, artifactN: "agent-linux-amd64"}
	srv := httptest.NewServer(fc.handler())
	defer srv.Close()

	u := buildUpdater(t, srv, pub, t.TempDir(), "", "1.4.0", "linux", "amd64", nil)
	m, a, ok, err := u.CheckForUpdate(context.Background())
	if err != nil || !ok {
		t.Fatalf("expected an offered update: ok=%v err=%v", ok, err)
	}
	if m.Version != "1.5.0" || a.URL != "agent-linux-amd64" {
		t.Fatalf("wrong artifact: %+v", a)
	}
	if fc.lastCur != "1.4.0" {
		t.Fatalf("agent did not report current version: %q", fc.lastCur)
	}
}

func TestCheckForUpdateRefusesBadSignature(t *testing.T) {
	pub, priv := testKeypair(t)
	art := []byte("x")
	m := signedManifest(t, priv, "1.5.0", "a", art, "linux", "amd64")
	m.Artifacts[0].SHA256 = "tampered" // invalidate the signature
	fc := &fakeCentral{t: t, manifest: m, artifact: art, artifactN: "a"}
	srv := httptest.NewServer(fc.handler())
	defer srv.Close()

	u := buildUpdater(t, srv, pub, t.TempDir(), "", "1.4.0", "linux", "amd64", nil)
	if _, _, ok, err := u.CheckForUpdate(context.Background()); ok || err == nil {
		t.Fatalf("bad signature was not refused: ok=%v err=%v", ok, err)
	}
}

func TestCheckForUpdateUpToDate(t *testing.T) {
	pub, priv := testKeypair(t)
	// Signed but NOT newer than current.
	art := []byte("x")
	fc := &fakeCentral{t: t, manifest: signedManifest(t, priv, "1.4.0", "a", art, "linux", "amd64"), artifact: art, artifactN: "a"}
	srv := httptest.NewServer(fc.handler())
	defer srv.Close()
	u := buildUpdater(t, srv, pub, t.TempDir(), "", "1.4.0", "linux", "amd64", nil)
	if _, _, ok, err := u.CheckForUpdate(context.Background()); ok || err != nil {
		t.Fatalf("same version should not update: ok=%v err=%v", ok, err)
	}

	// 204 path.
	fc.manifest = Manifest{}
	if _, _, ok, err := u.CheckForUpdate(context.Background()); ok || err != nil {
		t.Fatalf("204 should be up-to-date: ok=%v err=%v", ok, err)
	}
}

func TestApplyUpdateSwapsAndWritesState(t *testing.T) {
	pub, priv := testKeypair(t)
	art := []byte("NEW-BINARY-BYTES")
	fc := &fakeCentral{t: t, manifest: signedManifest(t, priv, "1.5.0", "agent-linux-amd64", art, "linux", "amd64"), artifact: art, artifactN: "agent-linux-amd64"}
	srv := httptest.NewServer(fc.handler())
	defer srv.Close()

	dir := t.TempDir()
	exe := filepath.Join(dir, "filearr-agent")
	writeFile(t, exe, "OLD-BINARY")

	var reExeced string
	reExec := func(path string, _ []string) error { reExeced = path; return nil }
	u := buildUpdater(t, srv, pub, dir, exe, "1.4.0", "linux", "amd64", reExec)

	m, a, ok, err := u.CheckForUpdate(context.Background())
	if err != nil || !ok {
		t.Fatalf("check: ok=%v err=%v", ok, err)
	}
	if err := u.ApplyUpdate(context.Background(), m, a); err != nil {
		t.Fatalf("apply: %v", err)
	}
	if got := readFile(t, exe); got != "NEW-BINARY-BYTES" {
		t.Fatalf("current binary=%q, want new bytes", got)
	}
	if got := readFile(t, PreviousBinaryPath(exe)); got != "OLD-BINARY" {
		t.Fatalf("previous binary=%q, want OLD-BINARY", got)
	}
	if reExeced != exe {
		t.Fatalf("re-exec path=%q, want %q", reExeced, exe)
	}
	st, err := LoadState(dir)
	if err != nil || st == nil {
		t.Fatalf("state after apply: st=%v err=%v", st, err)
	}
	if st.NewVersion != "1.5.0" || st.Attempts != 0 {
		t.Fatalf("bad state: %+v", st)
	}
}

// TestApplyUpdateServiceManagedExitsForRestart verifies the service-managed path:
// the A/B swap still happens and the boot state is written, but instead of
// self-re-execing the updater exits with ServiceRestartExitCode so the service
// manager restarts the new binary.
func TestApplyUpdateServiceManagedExitsForRestart(t *testing.T) {
	pub, priv := testKeypair(t)
	art := []byte("NEW-BINARY-BYTES")
	fc := &fakeCentral{t: t, manifest: signedManifest(t, priv, "1.5.0", "agent-linux-amd64", art, "linux", "amd64"), artifact: art, artifactN: "agent-linux-amd64"}
	srv := httptest.NewServer(fc.handler())
	defer srv.Close()

	dir := t.TempDir()
	exe := filepath.Join(dir, "filearr-agent")
	writeFile(t, exe, "OLD-BINARY")

	reExeced := false
	var exitCode = -1
	u := New(Config{
		BaseURL:        srv.URL,
		AgentID:        "00000000-0000-0000-0000-000000000001",
		DataDir:        dir,
		CurrentVersion: "1.4.0",
		PublicKey:      pub,
		ExePath:        exe,
		Platform:       "linux",
		Arch:           "amd64",
		ServiceManaged: true,
		reExec:         func(string, []string) error { reExeced = true; return nil },
		exit:           func(c int) { exitCode = c },
	})

	m, a, ok, err := u.CheckForUpdate(context.Background())
	if err != nil || !ok {
		t.Fatalf("check: ok=%v err=%v", ok, err)
	}
	if err := u.ApplyUpdate(context.Background(), m, a); err != nil {
		t.Fatalf("apply: %v", err)
	}
	// Swap happened.
	if got := readFile(t, exe); got != "NEW-BINARY-BYTES" {
		t.Fatalf("binary not swapped: %q", got)
	}
	// But NO self-re-exec — the service manager owns the restart.
	if reExeced {
		t.Fatal("service-managed update must NOT self-re-exec")
	}
	if exitCode != ServiceRestartExitCode {
		t.Fatalf("exit code = %d, want ServiceRestartExitCode(%d)", exitCode, ServiceRestartExitCode)
	}
	// Boot-counter state is left for the next boot's health/rollback check.
	if st, _ := LoadState(dir); st == nil || st.NewVersion != "1.5.0" {
		t.Fatalf("boot state not persisted: %+v", st)
	}
}

func TestDownloadRefusesSha256Mismatch(t *testing.T) {
	pub, priv := testKeypair(t)
	art := []byte("REAL-BYTES")
	m := signedManifest(t, priv, "1.5.0", "a", art, "linux", "amd64")
	// Serve DIFFERENT bytes than the (correctly signed) manifest declares.
	fc := &fakeCentral{t: t, manifest: m, artifact: []byte("CORRUPTED"), artifactN: "a"}
	srv := httptest.NewServer(fc.handler())
	defer srv.Close()

	dir := t.TempDir()
	exe := filepath.Join(dir, "filearr-agent")
	writeFile(t, exe, "OLD")
	u := buildUpdater(t, srv, pub, dir, exe, "1.4.0", "linux", "amd64", func(string, []string) error { return nil })

	mm, a, ok, err := u.CheckForUpdate(context.Background())
	if err != nil || !ok {
		t.Fatalf("check: ok=%v err=%v", ok, err)
	}
	if err := u.ApplyUpdate(context.Background(), mm, a); err == nil {
		t.Fatal("sha256 mismatch should refuse to swap")
	}
	// The swap must NOT have happened.
	if got := readFile(t, exe); got != "OLD" {
		t.Fatalf("binary was swapped despite sha256 mismatch: %q", got)
	}
	if st, _ := LoadState(dir); st != nil {
		t.Fatalf("state left behind after refused swap: %+v", st)
	}
}

// TestBootCheckRollback exercises the full boot-count rollback dance with a real
// on-disk dummy binary: after 3 failed trial boots the 4th restores the previous
// binary and re-execs it.
func TestBootCheckRollback(t *testing.T) {
	dir := t.TempDir()
	exe := filepath.Join(dir, "filearr-agent")
	prev := PreviousBinaryPath(exe)
	writeFile(t, exe, "BROKEN-NEW")
	writeFile(t, prev, "GOOD-OLD")
	if err := SaveState(dir, State{NewVersion: "1.5.0", PreviousBinaryPath: prev, Attempts: 0, MaxAttempts: 3}); err != nil {
		t.Fatal(err)
	}

	newUp := func() *Updater {
		return New(Config{
			DataDir: dir, ExePath: exe, CurrentVersion: "1.5.0",
			reExec: func(string, []string) error { return nil },
			exit:   func(int) {},
		})
	}
	// 3 trial boots: each returns healthPending, none clears state.
	for boot := 1; boot <= 3; boot++ {
		pending, err := newUp().BootCheck(context.Background())
		if err != nil || !pending {
			t.Fatalf("boot %d: pending=%v err=%v", boot, pending, err)
		}
	}
	// 4th boot: rollback.
	pending, err := newUp().BootCheck(context.Background())
	if err != nil {
		t.Fatalf("boot 4: %v", err)
	}
	if pending {
		t.Fatal("boot 4 should have rolled back, not started a health window")
	}
	if got := readFile(t, exe); got != "GOOD-OLD" {
		t.Fatalf("rollback did not restore previous binary: current=%q", got)
	}
	if st, _ := LoadState(dir); st != nil {
		t.Fatalf("state not cleared after rollback: %+v", st)
	}
}

func TestConfirmHealthyClearsStateAndDeletesOld(t *testing.T) {
	pub, priv := testKeypair(t)
	fc := &fakeCentral{t: t, manifest: Manifest{}} // 204 on the version report
	srv := httptest.NewServer(fc.handler())
	defer srv.Close()
	_ = priv

	dir := t.TempDir()
	exe := filepath.Join(dir, "filearr-agent")
	prev := PreviousBinaryPath(exe)
	writeFile(t, exe, "NEW")
	writeFile(t, prev, "OLD")
	if err := SaveState(dir, State{NewVersion: "1.5.0", PreviousBinaryPath: prev, Attempts: 1, MaxAttempts: 3}); err != nil {
		t.Fatal(err)
	}
	u := buildUpdater(t, srv, pub, dir, exe, "1.5.0", "linux", "amd64", nil)
	u.ConfirmHealthy(context.Background())

	if st, _ := LoadState(dir); st != nil {
		t.Fatalf("state not cleared after confirm: %+v", st)
	}
	if _, err := os.Stat(prev); !os.IsNotExist(err) {
		t.Fatalf("previous (.old) binary not deleted: err=%v", err)
	}
	if fc.lastCur != "1.5.0" {
		t.Fatalf("confirm did not report running version: %q", fc.lastCur)
	}
}

func TestUnpinnedBuildAcceptsUnsignedManifest(t *testing.T) {
	// No pinned key + no signature (the dist-fallback channel): the check must
	// SUCCEED — trust root is the authenticated channel + sha256.
	art := []byte("DIST-BINARY")
	m := Manifest{
		Version:   "main-1a2b3c4",
		CreatedAt: "2026-08-05T12:00:00Z",
		Artifacts: []Artifact{{Platform: "linux", Arch: "amd64", SHA256: sha256Hex(art), Size: int64(len(art)), URL: "filearr-agent-linux-amd64"}},
	}
	fc := &fakeCentral{t: t, manifest: m, artifact: art, artifactN: "filearr-agent-linux-amd64"}
	srv := httptest.NewServer(fc.handler())
	defer srv.Close()

	u := buildUpdater(t, srv, nil, t.TempDir(), "", "main-0000000", "linux", "amd64", nil)
	got, a, ok, err := u.CheckForUpdate(context.Background())
	if err != nil || !ok {
		t.Fatalf("unpinned build must accept the unsigned manifest: ok=%v err=%v", ok, err)
	}
	if got.Version != "main-1a2b3c4" || a.URL != "filearr-agent-linux-amd64" {
		t.Fatalf("wrong offer: %+v %+v", got, a)
	}
}

func TestPinnedBuildStillRefusesUnsigned(t *testing.T) {
	pub, _ := testKeypair(t)
	art := []byte("x")
	m := Manifest{
		Version:   "9.9.9",
		CreatedAt: "2026-08-05T12:00:00Z",
		Artifacts: []Artifact{{Platform: "linux", Arch: "amd64", SHA256: sha256Hex(art), Size: 1, URL: "a"}},
	}
	fc := &fakeCentral{t: t, manifest: m, artifact: art, artifactN: "a"}
	srv := httptest.NewServer(fc.handler())
	defer srv.Close()

	u := buildUpdater(t, srv, pub, t.TempDir(), "", "1.0.0", "linux", "amd64", nil)
	_, _, ok, err := u.CheckForUpdate(context.Background())
	if err == nil || ok {
		t.Fatalf("pinned build must refuse an unsigned manifest: ok=%v err=%v", ok, err)
	}
}

func TestKeyPinnedAdvertisedOnPoll(t *testing.T) {
	pub, _ := testKeypair(t)
	var gotPinned []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotPinned = append(gotPinned, r.URL.Query().Get("key_pinned"))
		w.WriteHeader(http.StatusNoContent)
	}))
	defer srv.Close()

	up := buildUpdater(t, srv, pub, t.TempDir(), "", "1.0.0", "linux", "amd64", nil)
	_, _, _, _ = up.CheckForUpdate(context.Background())
	un := buildUpdater(t, srv, nil, t.TempDir(), "", "1.0.0", "linux", "amd64", nil)
	_, _, _, _ = un.CheckForUpdate(context.Background())
	if len(gotPinned) != 2 || gotPinned[0] != "true" || gotPinned[1] != "false" {
		t.Fatalf("key_pinned advertisement wrong: %v", gotPinned)
	}
}

func TestTriggerNowAppliesWithBeforeApplyOrdering(t *testing.T) {
	// End to end against the fake central with a real (temp) exe swap; the
	// beforeApply callback must fire BEFORE the swap replaces the binary.
	pub, priv := testKeypair(t)
	art := []byte("NEW-BINARY-BYTES-TRIGGER")
	fc := &fakeCentral{t: t, manifest: signedManifest(t, priv, "2.0.0", "agent-linux-amd64", art, "linux", "amd64"), artifact: art, artifactN: "agent-linux-amd64"}
	srv := httptest.NewServer(fc.handler())
	defer srv.Close()

	dir := t.TempDir()
	exe := filepath.Join(dir, "agent-bin")
	if err := os.WriteFile(exe, []byte("OLD"), 0o755); err != nil {
		t.Fatal(err)
	}
	var order []string
	u := buildUpdater(t, srv, pub, dir, exe, "1.0.0", "linux", "amd64",
		func(string, []string) error { order = append(order, "reexec"); return nil })
	version, applying, err := u.TriggerNow(context.Background(), func(v string) {
		order = append(order, "beforeApply:"+v)
		if b, _ := os.ReadFile(exe); string(b) != "OLD" {
			t.Fatal("beforeApply ran AFTER the swap")
		}
	})
	if err != nil || !applying || version != "2.0.0" {
		t.Fatalf("trigger: version=%q applying=%v err=%v", version, applying, err)
	}
	if len(order) != 2 || order[0] != "beforeApply:2.0.0" || order[1] != "reexec" {
		t.Fatalf("wrong ordering: %v", order)
	}
	if b, _ := os.ReadFile(exe); string(b) != string(art) {
		t.Fatal("binary was not swapped")
	}
}

func TestTriggerNowUpToDate(t *testing.T) {
	fc := &fakeCentral{t: t} // Version=="" -> 204
	srv := httptest.NewServer(fc.handler())
	defer srv.Close()
	u := buildUpdater(t, srv, nil, t.TempDir(), "", "1.0.0", "linux", "amd64", nil)
	version, applying, err := u.TriggerNow(context.Background(), func(string) {
		t.Fatal("beforeApply must not fire when up to date")
	})
	if err != nil || applying || version != "" {
		t.Fatalf("expected clean up-to-date: %q %v %v", version, applying, err)
	}
}

// Before the service manager restarts the agent, after an update and after a
// rollback, the daemon gets a moment to end what belongs to it. Nothing that
// goes wrong there may prevent the restart.
func TestBeforeRestart(t *testing.T) {
	old := beforeRestartLimit
	beforeRestartLimit = 50 * time.Millisecond
	t.Cleanup(func() { beforeRestartLimit = old })
	hang := make(chan struct{})
	t.Cleanup(func() { close(hang) })

	pub, priv := testKeypair(t)
	art := []byte("NEW-BINARY-BYTES")
	m := signedManifest(t, priv, "1.5.0", "agent-linux-amd64", art, "linux", "amd64")
	srv := httptest.NewServer((&fakeCentral{t: t, manifest: m, artifact: art, artifactN: "agent-linux-amd64"}).handler())
	defer srv.Close()

	for name, hook := range map[string]func(){
		"none": nil, "normal": func() {}, "panics": func() { panic("trouble") }, "hangs": func() { <-hang },
	} {
		t.Run(name, func(t *testing.T) {
			dir := t.TempDir()
			exe := filepath.Join(dir, "filearr-agent")
			writeFile(t, exe, "OLD-BINARY")
			var mu sync.Mutex // a hook that hangs is left running
			var steps []string
			note := func(step string) {
				mu.Lock()
				defer mu.Unlock()
				steps = append(steps, step)
			}
			cfg := Config{
				BaseURL: srv.URL, AgentID: "a-1", DataDir: dir, CurrentVersion: "1.4.0", PublicKey: pub,
				ExePath: exe, Platform: "linux", Arch: "amd64", ServiceManaged: true,
				exit: func(int) { note("exit with " + readFile(t, exe)) },
			}
			if hook != nil {
				cfg.BeforeRestart = func() { note("hook"); hook() }
			}
			u := New(cfg)
			if err := u.ApplyUpdate(context.Background(), &m, &m.Artifacts[0]); err != nil {
				t.Fatal(err)
			}
			if err := SaveState(dir, State{
				NewVersion: "1.5.0", PreviousBinaryPath: PreviousBinaryPath(exe), Attempts: 3, MaxAttempts: 3,
			}); err != nil {
				t.Fatal(err)
			}
			if _, err := u.BootCheck(context.Background()); err != nil {
				t.Fatal(err)
			}
			want := []string{"hook", "exit with NEW-BINARY-BYTES", "hook", "exit with OLD-BINARY"}
			if hook == nil {
				want = []string{want[1], want[3]}
			}
			mu.Lock()
			defer mu.Unlock()
			if !slices.Equal(steps, want) {
				t.Errorf("steps %q, want %q", steps, want)
			}
		})
	}
}

// The service is being stopped while an update or a rollback gets ready to
// restart it. The failure code would start it again, so the stop goes on
// instead, and the next start finds the right program and state.
func TestStopWinsOverTheRestart(t *testing.T) {
	pub, priv := testKeypair(t)
	art := []byte("NEW-BINARY-BYTES")
	m := signedManifest(t, priv, "1.5.0", "agent-linux-amd64", art, "linux", "amd64")
	srv := httptest.NewServer((&fakeCentral{t: t, manifest: m, artifact: art, artifactN: "agent-linux-amd64"}).handler())
	defer srv.Close()

	dir := t.TempDir()
	exe := filepath.Join(dir, "filearr-agent")
	writeFile(t, exe, "OLD-BINARY")
	var stop context.CancelFunc
	u := New(Config{
		BaseURL: srv.URL, AgentID: "a-1", DataDir: dir, CurrentVersion: "1.4.0", PublicKey: pub,
		ExePath: exe, Platform: "linux", Arch: "amd64", ServiceManaged: true,
		BeforeRestart: func() { stop() },
		exit:          func(code int) { t.Errorf("exit with %d", code) },
	})
	ctx, cancel := context.WithCancel(context.Background())
	stop = cancel
	if err := u.ApplyUpdate(ctx, &m, &m.Artifacts[0]); err != nil {
		t.Fatal(err)
	}
	st, err := LoadState(dir)
	if err != nil || st == nil || st.NewVersion != "1.5.0" || st.Attempts != 0 || readFile(t, exe) != "NEW-BINARY-BYTES" {
		t.Fatalf("after the update: state %+v, %v, program %q", st, err, readFile(t, exe))
	}

	st.Attempts = st.MaxAttempts
	if err := SaveState(dir, *st); err != nil {
		t.Fatal(err)
	}
	ctx, cancel = context.WithCancel(context.Background())
	stop = cancel
	if pending, err := u.BootCheck(ctx); pending || err != nil {
		t.Fatalf("rollback: pending %v, %v", pending, err)
	}
	if st, _ := LoadState(dir); st != nil || readFile(t, exe) != "OLD-BINARY" {
		t.Errorf("after the rollback: state %+v, program %q", st, readFile(t, exe))
	}
	if r := LoadRejected(dir); r == nil || r.Version != "1.5.0" {
		t.Errorf("rejected %+v", r)
	}
}
