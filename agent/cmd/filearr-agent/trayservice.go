package main

// The service's side of the Windows tray icon: it answers the icons, keeps one
// running for everyone signed in, and ends them before the service does.

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"path/filepath"
	"runtime/debug"
	"sync"
	"time"

	"github.com/filearr/filearr/agent/internal/install"
	"github.com/filearr/filearr/agent/internal/localapi"
	"github.com/filearr/filearr/agent/internal/tray"
	"github.com/filearr/filearr/agent/internal/traysup"
	"github.com/filearr/filearr/agent/internal/update"
)

const (
	// trayHiddenFile lists the sign-ins whose icon is hidden.
	trayHiddenFile = "tray-hidden.json"
	// trayActionLimit ends an action that hangs, such as a request to the server.
	trayActionLimit = time.Minute
	// trayStopLimit is how long the end of the service waits for the icons. They
	// need about 7 seconds when one has to be ended by force.
	trayStopLimit = 10 * time.Second
)

// trayBackend answers the requests of the tray icons.
type trayBackend struct {
	ctx     context.Context // the daemon's: actions end with it, not with their request
	dataDir string
	ops     *opState
	seams   *localapi.ControlSeams
	web     *localapi.WebUIServer // nil: the page could not start
	policy  func() localapi.PolicyView
	log     *slog.Logger
}

func newTrayBackend(
	ctx context.Context, dataDir string, ops *opState, seams *localapi.ControlSeams,
	web *localapi.WebUIServer, policy func() localapi.PolicyView, log *slog.Logger,
) *trayBackend {
	quick := *seams
	// The page's own state includes the shared folders of this PC, and Windows
	// may take longer to list those than the icon waits for an answer.
	quick.State = func(context.Context) (localapi.ControlsState, error) {
		return actionState(readScanReport(dataDir, time.Now()), ops, noFolders(dataDir, true)), nil
	}
	return &trayBackend{ctx: ctx, dataDir: dataDir, ops: ops, seams: &quick, web: web, policy: policy, log: log}
}

func (b *trayBackend) Status(who localapi.Caller) tray.Status {
	return trayStatus(b.dataDir, b.ops, b.policy(), who, time.Now())
}

// trayNotices is what the person reads when an action worked.
var trayNotices = map[localapi.Action]string{
	localapi.ActionPause:     "Scanning paused",
	localapi.ActionResume:    "Scanning resumed",
	localapi.ActionScan:      "Scan started",
	localapi.ActionInventory: "Inventory requested from the server",
}

// Do does not use the context of the request: the icon waits only 5 seconds, and
// its giving up must not cut off what the server may have accepted already.
func (b *trayBackend) Do(_ context.Context, who localapi.Caller, a localapi.Action) (string, *localapi.Refusal) {
	origin := "tray icon (signed-in user)"
	if who.Admin {
		origin = "tray icon (administrator)"
	}
	ctx, cancel := context.WithTimeout(localapi.WithOrigin(b.ctx, origin), trayActionLimit)
	defer cancel()
	reply, ref := b.seams.Do(ctx, b.policy(), who, a)
	if ref != nil {
		return "", ref
	}
	if reply["still_paused_by_central"] == true {
		return "No longer paused here, but still suspended by the server", nil
	}
	return trayNotices[a], nil
}

func (b *trayBackend) PageLink(who localapi.Caller, tab string) (string, *localapi.Refusal) {
	if ref := localapi.Decide(b.policy(), who, localapi.ActionPage, localapi.ControlsState{}); ref != nil {
		return "", ref
	}
	err := localapi.ErrPageOff
	if b.web != nil {
		var link string
		// Someone who is no administrator is let in by the policy for everyone,
		// so their session ends with it.
		if link, err = b.web.SignInLink(tab, !who.Admin); err == nil {
			return link, nil
		}
	}
	if errors.Is(err, localapi.ErrPageOff) {
		return "", &localapi.Refusal{
			Status: http.StatusServiceUnavailable, Code: "web_ui_disabled", Message: "the local page is not running",
		}
	}
	b.log.Warn("tray icon: no sign-in link", "err", err)
	return "", &localapi.Refusal{
		Status: http.StatusInternalServerError, Code: "internal_error", Message: "no sign-in link",
	}
}

// startTray answers the tray icons and keeps them running until ctx ends. The
// channel closes once all icons are gone. Nothing that goes wrong here reaches
// the rest of the service: it is logged, and then there is no icon.
func startTray(
	ctx context.Context, cfg *config, ops *opState, seams *localapi.ControlSeams,
	web *localapi.WebUIServer, policy func() localapi.PolicyView, log *slog.Logger,
) <-chan struct{} {
	return startTrayWith(ctx, cfg, ops, seams, web, policy, log, install.RestrictProgram, traysup.NewLauncher)
}

// startTrayWith is startTray with its calls to Windows, for the tests.
func startTrayWith(
	ctx context.Context, cfg *config, ops *opState, seams *localapi.ControlSeams,
	web *localapi.WebUIServer, policy func() localapi.PolicyView, log *slog.Logger,
	restrict func(program string) error, newLauncher func(program string, log *slog.Logger) (traysup.Launcher, error),
) <-chan struct{} {
	return runTrayParts(ctx, log,
		trayPart{"answer the icons", func(ctx context.Context) error {
			return tray.Serve(ctx, tray.PipeName, newTrayBackend(ctx, cfg.DataDir, ops, seams, web, policy, log), log)
		}},
		trayPart{"show the icons", func(ctx context.Context) error {
			// Here and not earlier: a call to Windows can hang, and then only the
			// icons may wait for it.
			runTrayPart(ctx, log, trayPart{"set the permissions of the program", func(context.Context) error {
				restrictUpdatedProgram(cfg.DataDir, restrict, log)
				return nil
			}})
			program, err := os.Executable()
			if err != nil {
				return err
			}
			launcher, err := newLauncher(program, log)
			if err != nil {
				return err
			}
			defer launcher.Close()
			enabled := func() bool { return policy().TrayEnabled }
			traysup.Run(ctx, launcher, enabled, filepath.Join(cfg.DataDir, trayHiddenFile), log)
			return nil
		}},
	)
}

type trayPart struct {
	name string
	run  func(context.Context) error
}

// runTrayParts runs the parts side by side. The channel closes when all have
// ended.
func runTrayParts(ctx context.Context, log *slog.Logger, parts ...trayPart) <-chan struct{} {
	var wg sync.WaitGroup
	for _, part := range parts {
		wg.Go(func() { runTrayPart(ctx, log, part) })
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		wg.Wait()
	}()
	return done
}

// runTrayPart runs one part. When it fails or panics, that is logged.
func runTrayPart(ctx context.Context, log *slog.Logger, part trayPart) {
	defer func() {
		if p := recover(); p != nil {
			// Not its value, which could hold a link.
			log.Error("tray icon: a part of it failed", "part", part.name,
				"panic", fmt.Sprintf("%T", p), "stack", string(debug.Stack()))
		}
	}()
	if err := part.run(ctx); err != nil && ctx.Err() == nil {
		log.Warn("tray icon: cannot "+part.name, "err", err)
	}
}

// trayIcons is the handle on the tray for those who have to end it: the end of
// the service, and the updater, which exists before the tray starts. The zero
// value has nothing running.
type trayIcons struct {
	mu     sync.Mutex
	cancel context.CancelFunc
	done   <-chan struct{}
	ended  bool
}

// start runs begin, such as startTray, unless the end came first.
func (t *trayIcons) start(ctx context.Context, begin func(context.Context) <-chan struct{}) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.ended {
		return
	}
	ctx, t.cancel = context.WithCancel(ctx)
	t.done = begin(ctx)
}

// end ends the icons and waits for that, limit at most: a call to Windows can
// hang. It reports whether they are gone. While it waits, waiting (may be nil)
// hears at once and then every second what time is left.
func (t *trayIcons) end(limit time.Duration, waiting func(step uint32, left time.Duration)) bool {
	t.mu.Lock()
	t.ended = true
	cancel, done := t.cancel, t.done
	t.mu.Unlock()
	if done == nil {
		return true
	}
	cancel()
	select {
	case <-done:
		return true
	default:
	}
	until := time.Now().Add(limit)
	timeout := time.After(limit)
	second := time.NewTicker(time.Second)
	defer second.Stop()
	for step := uint32(1); ; step++ {
		if left := time.Until(until); waiting != nil && left > 0 {
			waiting(step, left)
		}
		select {
		case <-done:
			return true
		case <-timeout:
			return false
		case <-second.C:
		}
	}
}

// restrictUpdatedProgram sets the permissions of the program while an update is
// on trial. The update put it in place with those of the download folder, which
// shut out the people signed in, and the icons run as them. At other times the
// permissions stay as an administrator may have set them.
func restrictUpdatedProgram(dataDir string, restrict func(path string) error, log *slog.Logger) {
	st, err := update.LoadState(dataDir)
	if err != nil {
		log.Warn("cannot tell whether an update is on trial; leaving the permissions of the program as they are", "err", err)
		return
	}
	if st == nil {
		return
	}
	program, err := os.Executable()
	if err == nil {
		err = restrict(program)
	}
	if err != nil {
		log.Warn("could not set the permissions of the updated program; the tray icon may be missing", "path", program, "err", err)
	}
}
