// Package traysup keeps one tray program running in every signed-in Windows
// session while the service runs.
package traysup

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"log/slog"
	"os"
	"path/filepath"
	"runtime/debug"
	"sync"
	"time"

	"github.com/filearr/filearr/agent/internal/atomicfile"
	"github.com/filearr/filearr/agent/internal/tray"
)

const (
	checkEvery = 10 * time.Second

	// A tray that ends by itself is started again at most maxRestarts times in
	// any restartWindow.
	maxRestarts   = 3
	restartWindow = 10 * time.Minute
)

// ErrUnclear is the error of Sessions when Windows lists a session that it no
// longer knows, which is normal for a moment while somebody signs out.
var ErrUnclear = errors.New("a session is ending")

// Session is one person's sign-in at this PC.
type Session struct {
	ID    uint32 // Windows gives the number of an ended session out again
	Logon string // user SID + logon id, new at every sign-in
}

// Launcher starts trays in the sessions of this PC.
type Launcher interface {
	// Sessions lists the sessions somebody is signed in to. Together with an
	// error the list may be incomplete.
	Sessions() ([]Session, error)
	Start(s Session) (Process, error)
	// Close ends the trays that still run. Nothing can be started after it.
	Close() error
}

// Process is one running tray.
type Process interface {
	Done() <-chan struct{}
	ExitCode() int // valid once Done is closed
	Kill()         // asks it to end, then forces it; waits for a few seconds at most
}

// Run keeps one tray in every session until ctx ends, and then ends them all. A
// tray that ended with tray.ExitHidden stays away for that sign-in; hiddenFile
// keeps this across restarts of the service. The caller closes l afterwards.
//
// After ctx has ended, Run returns within seconds, unless a call to Windows
// hangs: nothing can interrupt one. Who waits for Run must set a limit.
func Run(ctx context.Context, l Launcher, enabled func() bool, hiddenFile string, log *slog.Logger) {
	s := &supervisor{
		l: l, enabled: enabled, file: hiddenFile, log: log,
		trays: map[Session]*trayState{}, hidden: map[Session]bool{}, logged: map[string]string{},
	}
	s.load()
	defer s.contain("stop", func() {
		s.end(func(Session) bool { return true })
		s.save()
	})
	ticker := time.NewTicker(checkEvery)
	defer ticker.Stop()
	for ctx.Err() == nil {
		s.contain("check", func() { s.check(ctx) })
		select {
		case <-ctx.Done():
		case <-ticker.C:
		}
	}
}

type supervisor struct {
	l       Launcher
	enabled func() bool
	file    string
	log     *slog.Logger

	trays   map[Session]*trayState
	hidden  map[Session]bool
	unsaved bool // hidden differs from the file

	mu     sync.Mutex
	logged map[string]string // the last problem of each kind, to log it only once
}

type trayState struct {
	process  Process // nil: none is running
	ending   bool    // ended by us
	ended    bool    // ended by itself; the next check decides what that means
	code     int     // its exit code then
	failed   bool    // the last one did not start or ended with an error
	started  bool    // the next start is a restart
	restarts []time.Time
	warned   time.Time
}

func (s *supervisor) check(ctx context.Context) {
	if !s.enabled() {
		s.end(func(Session) bool { return true })
		s.save()
		return
	}
	sessions, err := s.l.Sessions()
	if !errors.Is(err, ErrUnclear) {
		s.report("look for signed-in sessions", err)
	}
	listed := map[Session]bool{}
	for _, sess := range sessions {
		listed[sess] = true
	}
	if err == nil {
		s.forgetOthers(listed)
	}
	// Signing out ends the tray too, and Windows may list the session for a
	// moment longer. So judge an end one check later, and only where the person
	// is still signed in then.
	s.judge(listed)
	s.reap(func(sess Session) bool { return listed[sess] })
	s.save()
	for _, sess := range sessions {
		if ctx.Err() != nil {
			return
		}
		// Session 0 belongs to the services; nobody sees it.
		if sess.ID != 0 && !s.hidden[sess] {
			s.contain("start", func() { s.ensure(sess) })
		}
	}
}

// judge takes the trays that had ended at an earlier check, in sessions still
// listed, as trouble and not as a sign-out. They may be started again.
func (s *supervisor) judge(listed map[Session]bool) {
	for sess, t := range s.trays {
		if !t.ended || !listed[sess] {
			continue
		}
		t.ended = false
		if t.code != tray.ExitOK {
			t.failed = true
			s.log.Info("tray icon: it ended unexpectedly", "session", sess.ID, "exit_code", t.code)
		}
	}
}

// ensure starts a tray in sess unless one is running, its end is not judged yet
// or too many have ended.
func (s *supervisor) ensure(sess Session) {
	t := s.trays[sess]
	if t == nil {
		t = &trayState{}
		s.trays[sess] = t
	}
	if t.process != nil || t.ended {
		return
	}
	now := time.Now()
	if t.started {
		for len(t.restarts) > 0 && now.Sub(t.restarts[0]) >= restartWindow {
			t.restarts = t.restarts[1:]
		}
		if len(t.restarts) >= maxRestarts {
			if t.failed && now.Sub(t.warned) >= restartWindow {
				t.warned = now
				s.log.Warn("tray icon: it keeps failing, waiting before the next try", "session", sess.ID)
			}
			return
		}
		t.restarts = append(t.restarts, now)
	}
	t.started, t.failed = true, true // until it is known to run
	p, err := s.l.Start(sess)
	if err != nil {
		s.log.Info("tray icon: it did not start", "session", sess.ID, "error", err)
		return
	}
	t.process, t.failed = p, false
}

// reap notes which trays no longer run, in the sessions that match.
func (s *supervisor) reap(match func(Session) bool) {
	for sess, t := range s.trays {
		if t.process == nil || !match(sess) {
			continue
		}
		select {
		case <-t.process.Done():
		default:
			continue
		}
		code := t.process.ExitCode()
		t.process = nil
		switch {
		case code == tray.ExitHidden:
			s.hidden[sess], s.unsaved = true, true
			delete(s.trays, sess)
		case t.ending:
			delete(s.trays, sess)
		default:
			t.ended, t.code = true, code
		}
	}
}

// end ends the trays of the sessions that match, all at the same time, and
// forgets them. One that refuses to end stays listed for the next check.
func (s *supervisor) end(match func(Session) bool) {
	var wg sync.WaitGroup
	for sess, t := range s.trays {
		if !match(sess) {
			continue
		}
		if t.process == nil {
			delete(s.trays, sess)
			continue
		}
		t.ending = true
		wg.Go(func() { s.contain("end", t.process.Kill) })
	}
	wg.Wait()
	s.reap(match)
}

// forgetOthers drops what is known about sign-ins that are over.
func (s *supervisor) forgetOthers(listed map[Session]bool) {
	s.end(func(sess Session) bool { return !listed[sess] })
	for sess := range s.hidden {
		if !listed[sess] {
			delete(s.hidden, sess)
			s.unsaved = true
		}
	}
}

func (s *supervisor) load() {
	raw, err := os.ReadFile(s.file)
	if errors.Is(err, fs.ErrNotExist) {
		return
	}
	var list []Session
	if err == nil {
		err = json.Unmarshal(raw, &list)
	}
	if err != nil {
		s.log.Info("tray icon: the list of hidden icons is not readable, starting a new one", "error", err)
		return
	}
	for _, sess := range list {
		s.hidden[sess] = true
	}
}

// save writes the hidden sign-ins if they changed. After a failure the next
// check tries again.
func (s *supervisor) save() {
	if !s.unsaved {
		return
	}
	list := make([]Session, 0, len(s.hidden))
	for sess := range s.hidden {
		list = append(list, sess)
	}
	err := writeJSON(s.file, list)
	s.report("remember which icons are hidden", err)
	s.unsaved = err != nil
}

// writeJSON replaces the file as a whole, also while someone reads it.
func writeJSON(path string, v any) error {
	raw, err := json.Marshal(v)
	if err != nil {
		return err
	}
	f, err := os.CreateTemp(filepath.Dir(path), filepath.Base(path)+".*.tmp")
	if err != nil {
		return err
	}
	if _, err = f.Write(raw); err == nil {
		err = f.Sync()
	}
	if err = errors.Join(err, f.Close()); err == nil {
		err = atomicfile.Replace(f.Name(), path)
	}
	if err != nil {
		_ = os.Remove(f.Name())
	}
	return err
}

// contain runs fn and keeps a panic in it from ending the service.
func (s *supervisor) contain(what string, fn func()) {
	defer func() {
		p := recover()
		if p == nil {
			s.changed("panic: "+what, "")
			return
		}
		kind := fmt.Sprintf("%T", p)
		if s.changed("panic: "+what, kind) {
			s.log.Error("tray icon: a step failed", "step", what, "panic", kind, "stack", string(debug.Stack()))
		}
	}()
	fn()
}

// report logs err unless the same step failed in the same way last time.
func (s *supervisor) report(what string, err error) {
	text := ""
	if err != nil {
		text = err.Error()
	}
	if s.changed(what, text) && err != nil {
		s.log.Warn("tray icon: cannot "+what, "error", err)
	}
}

// changed notes the state of a step and reports whether it is a new one.
func (s *supervisor) changed(what, state string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	old := s.logged[what]
	s.logged[what] = state
	return old != state
}
