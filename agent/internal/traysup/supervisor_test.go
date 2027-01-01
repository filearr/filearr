package traysup

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"testing/synctest"
	"time"

	"github.com/filearr/filearr/agent/internal/tray"
)

const trouble = 1 // the exit code of a tray that failed

var (
	anna  = Session{ID: 1, Logon: "S-1-5-21-1-1001/S-1-5-5-0-100"}
	bert  = Session{ID: 2, Logon: "S-1-5-21-1-1002/S-1-5-5-0-200"}
	later = Session{ID: 1, Logon: "S-1-5-21-1-1001/S-1-5-5-0-300"} // anna signed in again
)

type fakeProcess struct {
	once     sync.Once
	done     chan struct{}
	code     int
	killed   bool
	killTime time.Duration
	killCode int // what it ends with when Run ends it
	onKill   func()
}

func (p *fakeProcess) Done() <-chan struct{} { return p.done }
func (p *fakeProcess) ExitCode() int         { return p.code }

func (p *fakeProcess) Kill() {
	if p.onKill != nil {
		p.onKill()
	}
	time.Sleep(p.killTime)
	p.once.Do(func() { p.code, p.killed = p.killCode, true; close(p.done) })
}

func (p *fakeProcess) exit(code int) { p.once.Do(func() { p.code = code; close(p.done) }) }

func (p *fakeProcess) running() bool {
	select {
	case <-p.done:
		return false
	default:
		return true
	}
}

// fakeLauncher is used from one goroutine at a time: the tests touch it only
// while Run sleeps.
type fakeLauncher struct {
	sessions    []Session
	sessionsErr error
	startErr    error
	panics      bool
	started     map[Session][]*fakeProcess
	killCode    int // of every new tray
	exitAtOnce  int // when not negative, every new tray ends with this code
}

func (l *fakeLauncher) Sessions() ([]Session, error) {
	if l.panics {
		panic("sessions")
	}
	return l.sessions, l.sessionsErr
}

func (l *fakeLauncher) Start(s Session) (Process, error) {
	p := &fakeProcess{done: make(chan struct{}), killCode: l.killCode}
	l.started[s] = append(l.started[s], p)
	if l.startErr != nil {
		p.exit(trouble)
		return nil, l.startErr
	}
	if l.exitAtOnce >= 0 {
		p.exit(l.exitAtOnce)
	}
	return p, nil
}

func (l *fakeLauncher) Close() error { return nil }

func (l *fakeLauncher) last(s Session) *fakeProcess { return l.started[s][len(l.started[s])-1] }

// bench is one service with its supervisor, in the time of a synctest bubble.
type bench struct {
	t       *testing.T
	l       *fakeLauncher
	enabled func() bool
	file    string
	log     bytes.Buffer
	stop    func() // ends Run and waits for it

	// turn passes what the test changed on to Run: for the race detector, a
	// sleep does not order the two.
	turn sync.Mutex
}

func newBench(t *testing.T, sessions ...Session) *bench {
	return &bench{
		t:       t,
		l:       &fakeLauncher{sessions: sessions, started: map[Session][]*fakeProcess{}, exitAtOnce: -1},
		enabled: func() bool { return true },
		file:    filepath.Join(t.TempDir(), "tray-hidden.json"),
	}
}

func (b *bench) run() {
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		defer close(done)
		enabled := func() bool {
			b.turn.Lock()
			defer b.turn.Unlock()
			return b.enabled()
		}
		Run(ctx, b.l, enabled, b.file, slog.New(slog.NewTextHandler(&b.log, nil)))
	}()
	b.stop = func() { cancel(); <-done }
	synctest.Wait()
}

func (b *bench) after(d time.Duration) {
	b.turn.Lock()
	b.turn.Unlock() //nolint:staticcheck // empty on purpose, see turn
	time.Sleep(d)
	synctest.Wait()
}

// expect checks how many trays were started for s and whether one runs now.
func (b *bench) expect(what string, s Session, starts int, running bool) {
	b.t.Helper()
	n, up := len(b.l.started[s]), 0
	for _, p := range b.l.started[s] {
		if p.running() {
			up++
		}
	}
	if n != starts || up > 1 || (up == 1) != running {
		b.t.Fatalf("%s: session %d has %d starts and %d running, want %d starts, running %v\nlog:\n%s",
			what, s.ID, n, up, starts, running, b.log.String())
	}
}

func (b *bench) logged(text string) int { return strings.Count(b.log.String(), text) }

func TestOneTrayPerSession(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, Session{ID: 0, Logon: "service"}, anna)
		b.run()
		defer b.stop()
		b.expect("at the start", anna, 1, true)
		b.l.sessions = append(b.l.sessions, bert)
		b.after(checkEvery)
		b.expect("second session", bert, 1, true)
		b.after(time.Hour)
		b.expect("an hour later", anna, 1, true)
		b.expect("an hour later", bert, 1, true)
		b.expect("the services' session", Session{ID: 0, Logon: "service"}, 0, false)
		if b.log.Len() != 0 {
			t.Errorf("normal work is logged:\n%s", b.log.String())
		}
	})
}

func TestSessionEnds(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna)
		b.run()
		defer b.stop()
		b.l.sessions = nil
		b.after(checkEvery)
		b.expect("session gone", anna, 1, false)
		b.l.sessions = []Session{later}
		b.after(checkEvery)
		b.expect("signed in again", later, 1, true)
	})
}

func TestPolicyOffAndOn(t *testing.T) {
	// A tray that we end either leaves by itself or has to be forced.
	for _, code := range []int{tray.ExitOK, trouble} {
		t.Run(fmt.Sprint(code), func(t *testing.T) { testPolicyOffAndOn(t, code) })
	}
}

func testPolicyOffAndOn(t *testing.T, killCode int) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna, bert)
		b.l.killCode = killCode
		on := true
		b.enabled = func() bool { return on }
		b.run()
		defer b.stop()
		for i := 1; i <= 6; i++ { // more often than a crashing tray is restarted
			b.expect("on", anna, i, true)
			b.expect("on", bert, i, true)
			on = false
			b.after(checkEvery)
			b.expect("off", anna, i, false)
			b.expect("off", bert, i, false)
			on = true
			b.after(checkEvery)
		}
		if b.log.Len() != 0 {
			t.Errorf("obeying the policy is logged as trouble:\n%s", b.log.String())
		}
	})
}

func TestHiddenUntilNextSignIn(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna, bert)
		b.run()
		defer b.stop()
		b.l.last(anna).exit(tray.ExitHidden)
		b.after(time.Hour)
		b.expect("hidden", anna, 1, false)
		b.expect("the other person", bert, 1, true)
		b.l.sessions = []Session{later, bert}
		b.after(checkEvery)
		b.expect("next sign-in, same session id", later, 1, true)
		if raw, err := os.ReadFile(b.file); err != nil || strings.Contains(string(raw), anna.Logon) {
			t.Errorf("the ended sign-in is still in the file: %s, %v", raw, err)
		}
	})
}

func TestHiddenSurvivesRestart(t *testing.T) {
	for _, wait := range []time.Duration{0, checkEvery} { // also when the service stops at once
		synctest.Test(t, func(t *testing.T) {
			b := newBench(t, anna, bert)
			b.run()
			b.l.last(anna).exit(tray.ExitHidden)
			b.after(wait)
			b.stop()
			b.run()
			defer b.stop()
			b.after(time.Hour)
			b.expect("hidden before the restart", anna, 1, false)
			b.expect("the other person", bert, 2, true)
			if names, _ := os.ReadDir(filepath.Dir(b.file)); len(names) != 1 {
				t.Errorf("files left behind: %v", names)
			}
		})
	}
}

// Signing out ends the tray a moment before or after the session goes.
func TestSignOutIsNoCrash(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna, bert)
		b.run()
		defer b.stop()
		b.l.last(anna).exit(trouble)
		b.l.sessions = []Session{bert}
		b.after(time.Minute)
		b.expect("signed out", anna, 1, false)
		if b.log.Len() != 0 {
			t.Errorf("a sign-out is logged as trouble:\n%s", b.log.String())
		}
	})
}

// Windows may still list the session for a moment after it has ended its tray.
// That must not look like a crash, nor start a tray in a closing session.
func TestSlowSignOutIsNoCrash(t *testing.T) {
	for _, code := range []int{tray.ExitOK, trouble} {
		for _, unclear := range []bool{false, true} {
			synctest.Test(t, func(t *testing.T) {
				b := newBench(t, anna, bert)
				b.run()
				defer b.stop()
				b.l.last(anna).exit(code)
				b.after(checkEvery) // anna is still listed
				b.expect("still listed", anna, 1, false)
				if unclear {
					b.l.sessions, b.l.sessionsErr = []Session{bert}, ErrUnclear
					b.after(checkEvery)
				}
				b.l.sessions, b.l.sessionsErr = []Session{bert}, nil
				b.after(time.Minute)
				b.expect("signed out", anna, 1, false)
				b.expect("the other person", bert, 1, true)
				if b.log.Len() != 0 {
					t.Errorf("a slow sign-out is logged as trouble:\n%s", b.log.String())
				}
			})
		}
	}
}

// A tray that really ended is back after two checks, and its end is logged then.
func TestCrashIsLoggedAtTheSecondCheck(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna)
		b.run()
		defer b.stop()
		b.l.last(anna).exit(trouble)
		b.after(checkEvery)
		b.expect("first check", anna, 1, false)
		if b.log.Len() != 0 {
			t.Errorf("logged too early:\n%s", b.log.String())
		}
		b.after(checkEvery)
		b.expect("second check", anna, 2, true)
		if b.logged("ended unexpectedly") != 1 || b.logged("exit_code=1") != 1 {
			t.Errorf("log:\n%s", b.log.String())
		}
		b.after(time.Hour)
		if b.logged("ended unexpectedly") != 1 {
			t.Errorf("logged again:\n%s", b.log.String())
		}
	})
}

// Windows lists a session for a moment that it no longer knows.
func TestUnclearSession(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna, bert)
		b.run()
		defer b.stop()
		b.l.last(anna).exit(tray.ExitHidden)
		b.after(checkEvery)
		b.l.last(bert).exit(trouble)
		b.l.sessions, b.l.sessionsErr = nil, ErrUnclear
		b.after(time.Minute)
		b.expect("unclear", bert, 1, false)
		if b.log.Len() != 0 {
			t.Errorf("an unclear session is logged:\n%s", b.log.String())
		}
		b.l.sessions, b.l.sessionsErr = []Session{anna, bert}, nil
		b.after(2 * checkEvery)
		b.expect("hidden all the time", anna, 1, false)
		b.expect("clear again", bert, 2, true)
	})
}

// A session that could not be asked about must not count as ended.
func TestSessionsErrorForgetsNothing(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna, bert)
		b.run()
		defer b.stop()
		b.l.last(anna).exit(tray.ExitHidden)
		b.after(checkEvery)
		b.l.sessions, b.l.sessionsErr = []Session{later}, errors.New("session 1 and 2: busy")
		b.after(time.Minute)
		b.expect("not listed for a moment", bert, 1, true)
		b.expect("listed in spite of the error", later, 1, true)
		if n := b.logged("busy"); n != 1 {
			t.Errorf("the same error is logged %d times, want once", n)
		}
		b.l.sessions, b.l.sessionsErr = []Session{anna, bert}, nil
		b.after(checkEvery)
		b.expect("hidden all the time", anna, 1, false)
		b.l.sessionsErr = errors.New("busy")
		b.after(checkEvery)
		if n := b.logged("busy"); n != 2 {
			t.Errorf("an error that came back is logged %d times in all, want 2", n)
		}
	})
}

func TestDamagedHiddenFile(t *testing.T) {
	for _, content := range []string{"", "{", "null", `{"ID":1}`, `[{"ID":1,"Logon":"` + anna.Logon + `"},{"ID":"x"}]`} {
		synctest.Test(t, func(t *testing.T) {
			b := newBench(t, anna)
			if err := os.WriteFile(b.file, []byte(content), 0o600); err != nil {
				t.Fatal(err)
			}
			b.run()
			b.expect("file holding "+content, anna, 1, true)
			b.l.last(anna).exit(tray.ExitHidden)
			b.after(checkEvery)
			b.stop()
			b.run()
			defer b.stop()
			b.expect("hidden after that", anna, 1, false)
		})
	}
}

func TestHiddenFileIsWrittenLater(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna)
		dir := filepath.Dir(b.file)
		b.file = filepath.Join(dir, "sub", "tray-hidden.json") // its folder does not exist yet
		b.run()
		b.l.last(anna).exit(tray.ExitHidden)
		b.after(time.Minute)
		b.expect("hidden without a file", anna, 1, false)
		if b.log.Len() == 0 {
			t.Error("the failure is not logged")
		}
		if err := os.Mkdir(filepath.Dir(b.file), 0o700); err != nil {
			t.Fatal(err)
		}
		b.after(checkEvery)
		b.stop()
		b.run()
		defer b.stop()
		b.expect("after a restart", anna, 1, false)
	})
}

// Windows refuses to replace a file that someone has open.
func TestWriteJSONWaitsForAReader(t *testing.T) {
	path := filepath.Join(t.TempDir(), "tray-hidden.json")
	if err := os.WriteFile(path, []byte("[]"), 0o600); err != nil {
		t.Fatal(err)
	}
	reader, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	time.AfterFunc(50*time.Millisecond, func() { reader.Close() })
	if err := writeJSON(path, []int{1}); err != nil {
		t.Fatal(err)
	}
	if got, err := os.ReadFile(path); err != nil || string(got) != "[1]" {
		t.Errorf("%q, %v", got, err)
	}
}

func TestCrashIsRestartedThreeTimes(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna, bert)
		b.run()
		defer b.stop()
		b.after(time.Hour) // the first start is not a restart, however long ago
		for i := 1; i <= 3; i++ {
			b.l.last(anna).exit(trouble)
			b.after(2 * checkEvery)
			b.expect("after a crash", anna, i+1, true)
		}
		if n := b.logged("level=WARN"); n != 0 {
			t.Errorf("%d warnings before the limit", n)
		}
		b.l.last(anna).exit(trouble)
		b.after(restartWindow - 5*checkEvery)
		b.expect("within the 10 minutes", anna, 4, false)
		b.expect("the other person", bert, 1, true)
		if n := b.logged("level=WARN"); n != 1 {
			t.Errorf("%d warnings at the limit, want 1:\n%s", n, b.log.String())
		}
		b.after(2 * checkEvery)
		b.expect("after the 10 minutes", anna, 5, true)
	})
}

// It crashes at every start, for a day.
func TestEndlessCrashes(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna)
		b.l.exitAtOnce = trouble
		b.run()
		defer b.stop()
		b.after(24 * time.Hour)
		if n := len(b.l.started[anna]); n < 400 || n > 1+3*144 {
			t.Errorf("%d starts in a day", n)
		}
		if n := b.logged("level=WARN"); n < 100 || n > 144 {
			t.Errorf("%d warnings in a day", n)
		}
	})
}

// Exit code 0: another tray already runs in that session, for example.
func TestNormalEndIsNoCrash(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna)
		b.l.exitAtOnce = tray.ExitOK
		b.run()
		defer b.stop()
		b.after(restartWindow)
		b.expect("within the 10 minutes", anna, 4, false)
		b.l.exitAtOnce = -1
		b.after(2 * checkEvery)
		b.expect("after the 10 minutes", anna, 5, true)
		if b.log.Len() != 0 {
			t.Errorf("a normal end is logged:\n%s", b.log.String())
		}
	})
}

func TestStartErrorIsTriedAgain(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna)
		b.l.startErr = errors.New("no memory")
		b.run()
		defer b.stop()
		b.expect("failed", anna, 1, false)
		if b.logged("no memory") != 1 {
			t.Errorf("not logged:\n%s", b.log.String())
		}
		b.l.startErr = nil
		b.after(checkEvery)
		b.expect("tried again", anna, 2, true)
	})
}

func TestPanicsAreContained(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna)
		b.l.panics = true
		b.run()
		b.after(time.Hour)
		if n := b.logged("level=ERROR"); n != 1 {
			t.Errorf("the same panic is logged %d times, want once", n)
		}
		b.l.panics = false
		b.after(checkEvery)
		b.expect("after the panics", anna, 1, true)
		b.l.last(anna).onKill = func() { panic("kill") }
		b.stop() // must return
		b.l.last(anna).exit(trouble)
	})
}

func TestStopKillsAll(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		b := newBench(t, anna, bert)
		b.run()
		b.l.last(anna).killTime, b.l.last(bert).killTime = 5*time.Second, 5*time.Second
		begin := time.Now()
		b.stop()
		if d := time.Since(begin); d != 5*time.Second {
			t.Errorf("stopping took %s, want both at the same time", d)
		}
		for _, s := range []Session{anna, bert} {
			b.expect("stopped", s, 1, false)
			if !b.l.last(s).killed {
				t.Errorf("session %d was not ended by Run", s.ID)
			}
		}
	})
}
