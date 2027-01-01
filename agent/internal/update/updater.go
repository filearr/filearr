package update

import (
	"context"
	"crypto/ed25519"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"math/rand"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"
)

// Defaults for the poll loop and health window.
const (
	defaultInterval     = 6 * time.Hour   // long interval — updates are not urgent
	defaultTimeout      = 5 * time.Minute // per HTTP call (a download can be large)
	defaultHealthWindow = 60 * time.Second
	// defaultRefusedLimit is how long central may keep refusing a freshly
	// updated agent before the update is undone. Long enough for an expired
	// certificate to be renewed and bound again first.
	defaultRefusedLimit = 15 * time.Minute
	contactPollEvery    = 5 * time.Second
	minBackoff          = time.Minute
	// downloadTimeout bounds one artifact download. The client's own timeout is
	// meant for small answers and cut a slow line off every time.
	downloadTimeout = time.Hour
)

// DownloadSubdir is where artifacts are staged under DataDir before the swap.
const DownloadSubdir = "updates"

// ServiceRestartExitCode is the non-zero exit code the updater uses to hand a
// post-swap (or post-rollback) restart back to the service manager. It is a
// FAILURE code on purpose: systemd (Restart=on-failure) and the Windows SCM
// (OnFailure=restart) only relaunch on a non-zero exit, and launchd (KeepAlive)
// relaunches on any exit — so a single non-zero code triggers a restart on all
// three. The next boot's BootCheck then runs the health-window/rollback dance.
const ServiceRestartExitCode = 20

// beforeRestartLimit is how long Config.BeforeRestart may hold up the restart.
// A variable for the tests.
var beforeRestartLimit = 15 * time.Second

// Config wires an Updater. Zero-valued optional fields take the defaults above.
type Config struct {
	BaseURL string
	AgentID string

	// AuthFn returns the per-request bearer token (agent cert fingerprint),
	// exactly as the replicator/policy/command clients use.
	AuthFn func() string

	HTTP *http.Client

	// DataDir holds the download staging dir + the boot-counter state file.
	DataDir string
	// CurrentVersion is this running binary's version (main.Version). Compared
	// against the manifest to decide "is this newer", and reported to central.
	CurrentVersion string
	// PublicKey is the pinned release-signing key. When nil (and PublicKeys is
	// empty) the updater treats the build as unpinned. Injectable for tests.
	PublicKey ed25519.PublicKey
	// PublicKeys holds ALL pinned keys (dual-pin rotation: current + next) —
	// production passes PinnedKeys(). Combined with PublicKey when both set; a
	// manifest verifying against ANY of them is accepted.
	PublicKeys []ed25519.PublicKey

	// ExePath overrides the binary path to swap (defaults to os.Executable()).
	ExePath string
	// Platform / Arch override the artifact match keys (default: this runtime).
	Platform string
	Arch     string

	Interval     time.Duration
	HealthWindow time.Duration

	// Contact reports how this process is getting on with central. An update is
	// confirmed only once central has answered; nil skips that check.
	Contact func() Contact
	// RefusedLimit: see defaultRefusedLimit.
	RefusedLimit time.Duration
	// contactEvery is the test seam for contactPollEvery.
	contactEvery time.Duration

	// ServiceManaged marks the process as running under an OS service manager
	// (systemd/launchd/Windows SCM). When set, ApplyUpdate and a rollback exit the
	// process (with ServiceRestartExitCode) after the A/B swap instead of
	// self-re-execing, so the service manager owns the restart into the new/old
	// binary. A self-re-exec would race the manager and can leave two instances.
	ServiceManaged bool
	// BeforeRestart, if set, runs right before such an exit, which skips the
	// normal stop of the service. It gets beforeRestartLimit at most; the exit
	// follows whatever happens in it.
	BeforeRestart func()

	// InContainer marks a containerized agent (inventory.InContainer): its
	// update mechanism is pulling a new image, so a received manifest is
	// logged as "update available" and never applied. Central mirrors this
	// (the stored `container` capability suppresses the offer entirely) —
	// this is the agent-side belt to that suspender.
	InContainer bool

	Logger *slog.Logger
	Clock  func() time.Time
	Rand   *rand.Rand
	// reExec is the swap re-exec seam (overridable in tests so a swap does not
	// actually fork the test binary). nil => update.ReExec.
	reExec func(path string, argv []string) error
	// exit is called after a successful swap/rollback re-exec. nil => os.Exit.
	exit func(int)
}

// Contact is what the health check needs to know about the link to central.
type Contact int

const (
	// ContactNone: no verdict. Nothing tried yet, or central is down, busy or
	// out of reach, none of which is this binary's doing.
	ContactNone Contact = iota
	// ContactOK: central accepted an authenticated request from this process.
	ContactOK
	// ContactRefused: central is there, but requests from this process fail.
	ContactRefused
)

// Updater performs the fetch/verify/download/swap + boot-count rollback cycle.
type Updater struct {
	cfg    Config
	keys   []ed25519.PublicKey // every pinned key (PublicKeys + PublicKey)
	client *client
	log    *slog.Logger
	clock  func() time.Time
	rnd    *rand.Rand

	// interval is the live poll cadence (starts at cfg.Interval; SetInterval
	// retunes it from policy). retick wakes Run out of its current sleep so a
	// shortened interval takes effect now rather than after the old 6h nap.
	intervalMu sync.Mutex
	interval   time.Duration
	retick     chan struct{}
}

// New builds an Updater, applying defaults.
func New(cfg Config) *Updater {
	if cfg.HTTP == nil {
		cfg.HTTP = &http.Client{Timeout: defaultTimeout}
	}
	if cfg.Interval <= 0 {
		cfg.Interval = defaultInterval
	}
	if cfg.HealthWindow <= 0 {
		cfg.HealthWindow = defaultHealthWindow
	}
	if cfg.RefusedLimit <= 0 {
		cfg.RefusedLimit = defaultRefusedLimit
	}
	if cfg.contactEvery <= 0 {
		cfg.contactEvery = contactPollEvery
	}
	if cfg.Platform == "" {
		cfg.Platform = CurrentPlatform()
	}
	if cfg.Arch == "" {
		cfg.Arch = runtime.GOARCH
	}
	if cfg.Logger == nil {
		cfg.Logger = slog.New(slog.NewTextHandler(io.Discard, nil))
	}
	if cfg.Clock == nil {
		cfg.Clock = time.Now
	}
	if cfg.Rand == nil {
		cfg.Rand = rand.New(rand.NewSource(time.Now().UnixNano()))
	}
	if cfg.AuthFn == nil {
		cfg.AuthFn = func() string { return "" }
	}
	if cfg.reExec == nil {
		cfg.reExec = ReExec
	}
	if cfg.exit == nil {
		cfg.exit = os.Exit
	}
	keys := append([]ed25519.PublicKey(nil), cfg.PublicKeys...)
	if len(cfg.PublicKey) == ed25519.PublicKeySize {
		keys = append(keys, cfg.PublicKey)
	}
	return &Updater{
		cfg:  cfg,
		keys: keys,
		client: &client{
			baseURL: strings.TrimRight(cfg.BaseURL, "/"),
			agentID: cfg.AgentID,
			authFn:  cfg.AuthFn,
			http:    cfg.HTTP,
			// Tell central whether this build can verify signatures: a pinned
			// build must never be offered the unsigned dist-fallback channel
			// (it would refuse it anyway — this avoids the noisy refusal loop).
			keyPinned: len(keys) > 0,
		},
		log:      cfg.Logger,
		clock:    cfg.Clock,
		rnd:      cfg.Rand,
		interval: cfg.Interval,
		retick:   make(chan struct{}, 1),
	}
}

// CurrentPlatform maps the Go runtime OS onto the manifest's platform vocabulary
// (windows | macos | linux). Matches enroll.DetectPlatform.
func CurrentPlatform() string {
	switch runtime.GOOS {
	case "windows":
		return "windows"
	case "darwin":
		return "macos"
	default:
		return "linux"
	}
}

// CheckForUpdate fetches + verifies the manifest and returns the newer artifact
// when one is offered. ok=false means "nothing to do" (up to date, no covering
// release, or no artifact for this platform/arch). A verification failure is a
// hard error (the update is refused, never silently skipped as "up to date").
func (u *Updater) CheckForUpdate(ctx context.Context) (*Manifest, *Artifact, bool, error) {
	m, err := u.client.fetchManifest(ctx, u.cfg.CurrentVersion)
	if err != nil {
		return nil, nil, false, err
	}
	if m == nil {
		return nil, nil, false, nil // central says up to date (204)
	}
	if u.cfg.InContainer {
		// Still worth logging: the poll doubles as the version-confirmation
		// signal, and the operator's fix is a `docker pull`, not a swap.
		u.log.Warn("update available but this agent runs in a container — update by pulling the new agent image",
			"offered", m.Version, "running", u.cfg.CurrentVersion)
		return m, nil, false, nil
	}
	if err := VerifyAny(*m, u.keys); err != nil {
		if errors.Is(err, ErrNoPinnedKey) {
			// This build pins no release key, so signature verification is
			// impossible BY CONSTRUCTION — the trust root is the authenticated
			// TLS channel to the enrolled central plus the manifest sha256: the
			// exact trust the original agent-dist install script carried. A
			// pinned build never reaches here (it fails closed above) and tells
			// central so (key_pinned=true) to not even be offered unsigned bits.
			u.log.Warn("accepting update manifest WITHOUT signature verification (no pinned release key in this build)",
				"version", m.Version, "signed", m.Signature != "")
		} else {
			return nil, nil, false, fmt.Errorf("refusing update %s: %w", m.Version, err)
		}
	}
	if !ShouldApply(m.Version, u.cfg.CurrentVersion) {
		return m, nil, false, nil // verified, but not an upgrade for us
	}
	a, found := m.FindArtifact(u.cfg.Platform, u.cfg.Arch)
	if !found {
		return m, nil, false, fmt.Errorf("update %s has no artifact for %s/%s", m.Version, u.cfg.Platform, u.cfg.Arch)
	}
	return m, &a, true, nil
}

// TriggerNow runs ONE immediate check-and-apply cycle on behalf of an
// operator-triggered self_update command (console button). beforeApply — if
// non-nil — is invoked once the manifest and artifact have passed every check
// but BEFORE the download+swap: the caller must post its command result there,
// because a successful apply exits the process and never returns. Returns
// (version, applying, err); applying=false with a nil err means up to date.
func (u *Updater) TriggerNow(ctx context.Context, beforeApply func(version string)) (string, bool, error) {
	m, a, ok, err := u.CheckForUpdate(ctx)
	if err != nil {
		return "", false, err
	}
	if !ok {
		if m != nil {
			return m.Version, false, nil
		}
		return "", false, nil
	}
	if beforeApply != nil {
		beforeApply(m.Version)
	}
	if err := u.ApplyUpdate(ctx, m, a); err != nil {
		return m.Version, true, err
	}
	return m.Version, true, nil // only reachable with a stubbed exit (tests)
}

// ApplyUpdate downloads + sha256-verifies the artifact, writes the boot-counter
// state, performs the A/B swap, and re-execs into the new binary (then exits).
// It returns only on a pre-swap failure; on success the process is replaced.
func (u *Updater) ApplyUpdate(ctx context.Context, m *Manifest, a *Artifact) error {
	exe := u.cfg.ExePath
	if exe == "" {
		p, err := os.Executable()
		if err != nil {
			return fmt.Errorf("resolve current executable: %w", err)
		}
		exe = p
	}
	dir := filepath.Join(u.cfg.DataDir, DownloadSubdir)
	newBinary, err := u.client.downloadArtifact(ctx, m.Version, *a, dir)
	if err != nil {
		return err
	}
	u.log.Info("update downloaded + verified; swapping", "version", m.Version, "artifact", a.URL)

	// Write the boot-counter BEFORE the swap so a crash between swap and re-exec
	// still leaves a recoverable trial record (research §5.3 step 1).
	previous := PreviousBinaryPath(exe)
	if err := SaveState(u.cfg.DataDir, State{
		NewVersion:         m.Version,
		PreviousBinaryPath: previous,
		Attempts:           0,
		MaxAttempts:        DefaultMaxAttempts,
	}); err != nil {
		_ = os.Remove(newBinary)
		return err
	}
	if _, err := Apply(newBinary, exe); err != nil {
		_ = ClearState(u.cfg.DataDir) // swap did not happen — no trial pending
		_ = os.Remove(newBinary)
		return err
	}
	if u.cfg.ServiceManaged {
		// Under a service manager, exit and let it restart BinPath (now the new
		// binary). A self-re-exec would race the manager's own restart. The
		// boot-counter state is already on disk for the next boot's BootCheck.
		u.log.Info("update applied; exiting for service-managed restart", "version", m.Version, "path", exe, "exit_code", ServiceRestartExitCode)
		u.restartByService(ctx)
		return nil // the service is being stopped
	}
	u.log.Info("update applied; re-executing", "version", m.Version, "path", exe)
	if err := u.cfg.reExec(exe, os.Args); err != nil {
		// The new binary is in place but re-exec failed; the service supervisor
		// will restart us into it. Leave the state file for the boot check.
		u.log.Error("re-exec after swap failed; relying on supervisor restart", "err", err)
		return err
	}
	u.cfg.exit(0)
	return nil // unreachable in production (exit); reachable when exit is stubbed in tests
}

// restartByService ends the process so that the service manager starts the
// program that is in place now. When somebody stops the service meanwhile, the
// failure code would start it again. So the stop goes on then, and the next
// start does the rest: program and state are saved already.
func (u *Updater) restartByService(ctx context.Context) {
	u.beforeRestart()
	if ctx.Err() != nil {
		u.log.Info("the service is being stopped; the other version runs from the next start")
		return
	}
	u.cfg.exit(ServiceRestartExitCode)
}

// beforeRestart runs Config.BeforeRestart. It returns in any case: after a
// panic, and when the hook takes too long.
func (u *Updater) beforeRestart() {
	if u.cfg.BeforeRestart == nil {
		return
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		defer func() {
			if p := recover(); p != nil {
				u.log.Error("preparing the restart failed; restarting anyway", "panic", fmt.Sprintf("%T", p))
			}
		}()
		u.cfg.BeforeRestart()
	}()
	select {
	case <-done:
	case <-time.After(beforeRestartLimit):
		u.log.Warn("preparing the restart takes too long; restarting anyway", "limit", beforeRestartLimit)
	}
}

// BootCheck runs the rollback state machine at daemon start (research §5.3). It
// MUST be called before the long-running loops. Outcomes:
//
//   - no pending update -> returns (healthPending=false); boot normally.
//   - a trial is pending and within budget -> increments the boot counter,
//     returns healthPending=true; the caller runs the health window then calls
//     ConfirmHealthy on success.
//   - the trial has exhausted its budget -> restores the previous binary and
//     re-execs it (then exits); does not return.
func (u *Updater) BootCheck(ctx context.Context) (healthPending bool, err error) {
	st, err := LoadState(u.cfg.DataDir)
	if err != nil {
		// A corrupt state file must not wedge boot: log + clear + proceed.
		u.log.Error("unreadable update state; clearing and continuing", "err", err)
		_ = ClearState(u.cfg.DataDir)
		return false, nil
	}
	decision, next := Evaluate(st)
	switch decision {
	case DecisionNone:
		return false, nil
	case DecisionRollback:
		return false, u.rollBack(ctx, st, "the new version kept crashing")
	default: // DecisionHealthCheck
		if err := SaveState(u.cfg.DataDir, *next); err != nil {
			return false, err
		}
		u.log.Info("update on trial this boot", "new_version", next.NewVersion,
			"attempt", next.Attempts, "max", next.MaxAttempts)
		return true, nil
	}
}

// ConfirmHealthy clears the boot-counter, deletes the rollback (.old) binary,
// and reports the running version to central (the §6.3 confirmed-version
// signal). Called after the health window passes.
func (u *Updater) ConfirmHealthy(ctx context.Context) {
	st, _ := LoadState(u.cfg.DataDir)
	if st != nil && st.PreviousBinaryPath != "" {
		_ = os.Remove(st.PreviousBinaryPath)
	}
	_ = ClearRejected(u.cfg.DataDir)
	if err := ClearState(u.cfg.DataDir); err != nil {
		u.log.Warn("clear update state after healthy boot failed", "err", err)
	}
	// A best-effort manifest poll reports our now-confirmed running version. An
	// offline agent simply skips it (clean offline behavior is still "healthy").
	if _, err := u.client.fetchManifest(ctx, u.cfg.CurrentVersion); err != nil {
		u.log.Debug("post-health version report skipped (offline?)", "err", err)
	}
	u.log.Info("update confirmed healthy", "version", u.cfg.CurrentVersion)
}

// rollBack restores the previous binary and restarts into it; in production it
// returns only when there was nothing to restore, or on failure. The version is
// remembered so the poll loop does not install it again a few hours later.
func (u *Updater) rollBack(ctx context.Context, st *State, reason string) error {
	exe := u.cfg.ExePath
	if exe == "" {
		p, err := os.Executable()
		if err != nil {
			return fmt.Errorf("rollback: resolve executable: %w", err)
		}
		exe = p
	}
	u.log.Warn("update failed health checks; rolling back", "reason", reason,
		"new_version", st.NewVersion, "attempts", st.Attempts, "previous", st.PreviousBinaryPath)
	if _, err := os.Stat(st.PreviousBinaryPath); err != nil {
		// Nothing to roll back to; clear and continue on the current binary.
		u.log.Error("rollback target missing; clearing state and continuing", "err", err)
		_ = ClearState(u.cfg.DataDir)
		return nil
	}
	if err := Restore(st.PreviousBinaryPath, exe); err != nil {
		return fmt.Errorf("rollback restore: %w", err)
	}
	if err := SaveRejected(u.cfg.DataDir, Rejected{Version: st.NewVersion, Reason: reason}); err != nil {
		u.log.Warn("could not remember the rejected version; it may be installed again", "err", err)
	}
	_ = ClearState(u.cfg.DataDir)
	if u.cfg.ServiceManaged {
		// As with ApplyUpdate: hand the restart to the service manager rather
		// than self-re-execing the restored binary.
		u.log.Warn("rolled back to previous binary; exiting for service-managed restart", "exit_code", ServiceRestartExitCode)
		u.restartByService(ctx)
		return nil // the service is being stopped
	}
	if err := u.cfg.reExec(exe, os.Args); err != nil {
		return fmt.Errorf("rollback re-exec: %w", err)
	}
	u.cfg.exit(0)
	return nil // unreachable in production
}

// RunHealthWindow decides whether a freshly swapped-in binary stays. It has to
// survive HealthWindow, and then central has to accept a request from it. While
// central is merely unreachable the trial stays open and the previous binary is
// kept: an agent that is offline has proved nothing either way. If central keeps
// refusing it for RefusedLimit, the previous binary is restored. Run in a
// goroutine after BootCheck returns healthPending=true.
func (u *Updater) RunHealthWindow(ctx context.Context) {
	// Shutdown before the window closes leaves the state file, so the next boot
	// re-trials (it did not prove itself healthy).
	if !sleepFor(ctx, u.cfg.HealthWindow) {
		return
	}
	if u.cfg.Contact == nil {
		u.ConfirmHealthy(context.WithoutCancel(ctx))
		return
	}
	// It did not crash. Restarts while central is away must not use up the
	// attempts, which count crashes.
	st, err := LoadState(u.cfg.DataDir)
	if err != nil || st == nil {
		u.log.Warn("update state disappeared during the trial; keeping the current binary", "err", err)
		return
	}
	st.Attempts = 0
	if err := SaveState(u.cfg.DataDir, *st); err != nil {
		u.log.Warn("could not reset the crash counter", "err", err)
	}

	var refusedSince time.Time
	for {
		switch u.cfg.Contact() {
		case ContactOK:
			u.ConfirmHealthy(context.WithoutCancel(ctx))
			return
		case ContactRefused:
			now := u.clock()
			if refusedSince.IsZero() {
				refusedSince = now
			} else if now.Sub(refusedSince) >= u.cfg.RefusedLimit {
				if err := u.rollBack(ctx, st, "central refused the new version"); err != nil {
					u.log.Error("rollback failed; staying on the current binary", "err", err)
				}
				return
			}
		default:
			refusedSince = time.Time{}
		}
		if !sleepFor(ctx, u.cfg.contactEvery) {
			return
		}
	}
}

// sleepFor waits for d; false when ctx ended first.
func sleepFor(ctx context.Context, d time.Duration) bool {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-t.C:
		return true
	}
}

// Interval is the live poll cadence.
func (u *Updater) Interval() time.Duration {
	u.intervalMu.Lock()
	defer u.intervalMu.Unlock()
	return u.interval
}

// SetInterval live-retunes the poll cadence (the update_poll_interval_seconds
// policy key). A non-positive d is ignored. When the cadence changes, Run is
// woken from its current sleep and re-polls immediately, then continues on the
// new cadence — so tightening the interval to fit an update window does not
// wait out the previous sleep.
func (u *Updater) SetInterval(d time.Duration) {
	if d <= 0 {
		return
	}
	u.intervalMu.Lock()
	changed := d != u.interval
	u.interval = d
	u.intervalMu.Unlock()
	if changed {
		select {
		case u.retick <- struct{}{}:
		default:
		}
	}
}

// Run is the long-interval poll loop for the daemon: check for an update every
// Interval (±10% jitter), applying one when offered. A fetch/apply failure backs
// off (capped) and never exits; only ctx cancellation returns. A SetInterval
// change interrupts the current sleep.
func (u *Updater) Run(ctx context.Context) error {
	backoff := time.Duration(0)
	for {
		if err := ctx.Err(); err != nil {
			return err
		}
		err := u.checkAndApply(ctx)
		var wait time.Duration
		if err != nil {
			if backoff == 0 {
				backoff = minBackoff
			} else {
				backoff *= 2
			}
			// Never sooner than a healthy agent would ask again.
			backoff = min(backoff, u.Interval())
			u.log.Warn("update check failed; backing off", "backoff", backoff.String(), "err", err)
			wait = backoff
		} else {
			backoff = 0
			wait = u.jittered(u.Interval())
		}
		if !u.sleepOrRetick(ctx, wait) {
			return ctx.Err()
		}
	}
}

// sleepOrRetick sleeps for d unless the context ends (false) or SetInterval
// changed the cadence (true — the caller re-polls now).
func (u *Updater) sleepOrRetick(ctx context.Context, d time.Duration) bool {
	if d <= 0 {
		return ctx.Err() == nil
	}
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-t.C:
		return true
	case <-u.retick:
		return true
	}
}

func (u *Updater) checkAndApply(ctx context.Context) error {
	m, a, ok, err := u.CheckForUpdate(ctx)
	if err != nil {
		return err
	}
	if !ok {
		return nil
	}
	// Only the automatic path skips it: the console button and the command line
	// may still install it.
	if rej := LoadRejected(u.cfg.DataDir); rej != nil && rej.Version == m.Version {
		u.log.Warn("skipping an update that was rolled back earlier; use \"update now\" to try it again",
			"version", m.Version, "reason", rej.Reason)
		return nil
	}
	u.log.Info("update available", "version", m.Version, "current", u.cfg.CurrentVersion)
	return u.ApplyUpdate(ctx, m, a)
}

func (u *Updater) jittered(d time.Duration) time.Duration {
	if d <= 0 {
		return d
	}
	delta := float64(d) * 0.1
	return d + time.Duration((u.rnd.Float64()*2-1)*delta)
}
