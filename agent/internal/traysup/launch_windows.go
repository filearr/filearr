//go:build windows

package traysup

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"log/slog"
	"path/filepath"
	"runtime"
	"runtime/debug"
	"strings"
	"sync"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"

	"github.com/filearr/filearr/agent/internal/tray"
)

const (
	trayArgument = "tray"
	userDesktop  = `winsta0\default` // the one a signed-in person sees

	creationFlags = windows.CREATE_NO_WINDOW | windows.CREATE_SUSPENDED | windows.CREATE_UNICODE_ENVIRONMENT

	// The tray ends when the last handle to its job closes, also when the
	// service is killed. What the tray starts, the person's browser, stays out
	// of the job and lives on.
	jobLimits = windows.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | windows.JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK

	// stopRights are for the event that asks a tray to end. It belongs to
	// SYSTEM, which may do all; people signed in at this PC may only wait for it
	// (0x100000 is SYNCHRONIZE). Only SYSTEM can make an event with these rights.
	stopRights = "O:SYD:P(A;;GA;;;SY)(A;;0x100000;;;IU)"

	askWait    = 2 * time.Second // for a tray to take its icon away and end
	killedCode = 1               // exit code of a tray that was ended by force
	killWait   = 5 * time.Second // for Windows to clean up an ended tray
)

var errClosed = errors.New("the launcher is closed")

// NewLauncher returns a Launcher that runs the tray command of program, a full
// path. Only SYSTEM may ask Windows for the token of a signed-in person.
func NewLauncher(program string, log *slog.Logger) (Launcher, error) {
	if !filepath.IsAbs(program) || strings.Contains(program, `"`) {
		return nil, fmt.Errorf("not the full path of a program: %q", program)
	}
	systemDir, err := windows.GetSystemDirectory()
	if err != nil {
		return nil, fmt.Errorf("find the system folder: %w", err)
	}
	return &launcher{
		program: program, workDir: systemDir, log: log,
		userToken: queryUserToken, stopRights: stopRights, waitForEnd: waitForEnd,
		running: map[*process]struct{}{},
	}, nil
}

type launcher struct {
	program string
	// workDir exists for everyone. The program's own folder would be held open
	// while the tray runs, in the way of an uninstall.
	workDir string
	log     *slog.Logger

	// Different in tests, which do not run as SYSTEM.
	userToken  func(session uint32) (windows.Token, error) // the caller closes the token
	stopRights string
	waitForEnd func(process windows.Handle) (exitCode int, err error)

	mu      sync.Mutex
	closed  bool
	running map[*process]struct{}
}

func queryUserToken(session uint32) (windows.Token, error) {
	var token windows.Token
	err := windows.WTSQueryUserToken(session, &token)
	return token, err
}

// Sessions lists everyone who is signed in, also in disconnected sessions. The
// error is ErrUnclear when nothing worse happened than a session that is ending.
func (l *launcher) Sessions() ([]Session, error) {
	const thisPC, version = 0, 1
	var first *windows.WTS_SESSION_INFO
	var count uint32
	if err := windows.WTSEnumerateSessions(thisPC, 0, version, &first, &count); err != nil {
		return nil, fmt.Errorf("WTSEnumerateSessions: %w", err)
	}
	defer windows.WTSFreeMemory(uintptr(unsafe.Pointer(first)))

	var list []Session
	var errs []error
	unclear := false
	for _, info := range unsafe.Slice(first, count) {
		if info.SessionID == 0 || info.State == windows.WTSListen {
			continue
		}
		logon, err := l.logonOf(info.SessionID)
		switch {
		case sessionEnding(err):
			unclear = true
		case err != nil:
			errs = append(errs, fmt.Errorf("session %d: %w", info.SessionID, err))
		case logon != "":
			list = append(list, Session{ID: info.SessionID, Logon: logon})
		}
	}
	if len(errs) == 0 && unclear {
		return list, ErrUnclear
	}
	return list, errors.Join(errs...)
}

// logonOf names the sign-in in a session, "" when there is none.
func (l *launcher) logonOf(session uint32) (string, error) {
	token, err := l.userToken(session)
	if errors.Is(err, windows.ERROR_NO_TOKEN) {
		return "", nil
	}
	if err != nil {
		return "", fmt.Errorf("WTSQueryUserToken: %w", err)
	}
	defer token.Close()
	user, err := token.GetTokenUser()
	if err != nil {
		return "", fmt.Errorf("read the user of the token: %w", err)
	}
	if !profileLoaded(user.User.Sid.String()) {
		return "", nil
	}
	return logonName(token)
}

// sessionEnding is true when Windows does not know a session it has just listed.
// If it is really gone, the next list is without it.
func sessionEnding(err error) bool {
	return errors.Is(err, windows.ERROR_FILE_NOT_FOUND) || errors.Is(err, windows.ERROR_CTX_WINSTATION_NOT_FOUND)
}

// profileLoaded is false for the first moments of a sign-in. A program started
// then would get the default user's TEMP and settings, and keep them.
func profileLoaded(sid string) bool {
	key, err := registry.OpenKey(registry.USERS, sid, registry.QUERY_VALUE)
	if err != nil {
		return !errors.Is(err, registry.ErrNotExist)
	}
	key.Close()
	return true
}

// logonName is the user's SID and the logon SID of the token. Windows makes a
// logon SID for every sign-in and it stays with the session until sign-out. The
// authentication id would not do: under UAC the reduced and the full token of
// one sign-in have different ones.
func logonName(token windows.Token) (string, error) {
	user, err := token.GetTokenUser()
	if err != nil {
		return "", fmt.Errorf("read the user of the token: %w", err)
	}
	groups, err := token.GetTokenGroups()
	if err != nil {
		return "", fmt.Errorf("read the groups of the token: %w", err)
	}
	for _, g := range groups.AllGroups() {
		if g.Attributes&windows.SE_GROUP_LOGON_ID == windows.SE_GROUP_LOGON_ID {
			return user.User.Sid.String() + "/" + g.Sid.String(), nil
		}
	}
	return "", errors.New("the token has no logon id")
}

// Start runs the tray in the session of s as the person signed in there.
func (l *launcher) Start(s Session) (Process, error) {
	token, err := l.userToken(s.ID)
	if err != nil {
		return nil, fmt.Errorf("WTSQueryUserToken: %w", err)
	}
	defer token.Close()
	logon, err := logonName(token)
	if err != nil {
		return nil, err
	}
	if logon != s.Logon {
		return nil, errors.New("someone else has signed in to the session")
	}
	p, err := l.start(asUser(token))
	if err != nil {
		return nil, err // not p: a nil *process is not a nil Process
	}
	return p, nil
}

// createFunc is CreateProcess or a relative of it.
type createFunc func(program, commandLine, workDir *uint16, flags uint32, pi *windows.ProcessInformation) error

// asUser creates the process with the person's token, environment and desktop.
func asUser(token windows.Token) createFunc {
	return func(program, commandLine, workDir *uint16, flags uint32, pi *windows.ProcessInformation) error {
		desktop, err := windows.UTF16PtrFromString(userDesktop)
		if err != nil {
			return err
		}
		var env *uint16
		if err := windows.CreateEnvironmentBlock(&env, token, false); err != nil {
			return fmt.Errorf("CreateEnvironmentBlock: %w", err)
		}
		defer windows.DestroyEnvironmentBlock(env)
		si := &windows.StartupInfo{Desktop: desktop}
		si.Cb = uint32(unsafe.Sizeof(*si))
		err = windows.CreateProcessAsUser(token, program, commandLine, nil, nil, false, flags, env, workDir, si, pi)
		if errors.Is(err, windows.ERROR_ACCESS_DENIED) {
			return fmt.Errorf("the person signed in may not run %s; its permissions must let Users read and execute it: %w",
				windows.UTF16PtrToString(program), err)
		}
		if err != nil {
			return fmt.Errorf("CreateProcessAsUser: %w", err)
		}
		return nil
	}
}

// start creates the process suspended, so that it runs nothing before it is in
// its job. Each tray has a job of its own: Windows ties a job to the session of
// its first process and refuses processes from other sessions.
func (l *launcher) start(create createFunc) (*process, error) {
	program, err := windows.UTF16PtrFromString(l.program)
	if err != nil {
		return nil, err
	}
	workDir, err := windows.UTF16PtrFromString(l.workDir)
	if err != nil {
		return nil, err
	}

	l.mu.Lock()
	defer l.mu.Unlock()
	if l.closed {
		return nil, errClosed
	}
	stop, stopName, err := newStopEvent(l.stopRights)
	if err != nil {
		return nil, err
	}
	job, err := newJob()
	if err != nil {
		windows.CloseHandle(stop)
		return nil, err
	}
	p := &process{stop: stop, job: job, done: make(chan struct{})}
	started := false
	defer func() {
		if !started {
			p.closeHandles()
		}
	}()
	// The name needs no quotes: it has no spaces.
	commandLine, err := windows.UTF16PtrFromString(
		fmt.Sprintf(`"%s" %s -%s %s`, l.program, trayArgument, tray.StopEventFlag, stopName))
	if err != nil {
		return nil, err
	}
	var pi windows.ProcessInformation
	if err := create(program, commandLine, workDir, creationFlags, &pi); err != nil {
		return nil, err
	}
	p.handle = pi.Process
	defer windows.CloseHandle(pi.Thread)
	if err := windows.AssignProcessToJobObject(job, pi.Process); err != nil {
		return nil, errors.Join(fmt.Errorf("AssignProcessToJobObject: %w", err), discard(pi.Process))
	}
	if _, err := windows.ResumeThread(pi.Thread); err != nil {
		return nil, errors.Join(fmt.Errorf("ResumeThread: %w", err), discard(pi.Process))
	}
	started = true
	l.running[p] = struct{}{}
	go l.watch(p)
	return p, nil
}

// watch waits for the end of p and cleans up after it, whatever happens.
func (l *launcher) watch(p *process) {
	p.code = killedCode
	defer func() {
		if r := recover(); r != nil {
			l.log.Error("tray icon: waiting for its end failed", "panic", fmt.Sprintf("%T", r), "stack", string(debug.Stack()))
		}
		p.closeHandles() // closing the job ends a tray that still runs
		close(p.done)
		l.mu.Lock()
		delete(l.running, p)
		l.mu.Unlock()
	}()
	// Only this goroutine closes the handle, so it is valid here without p.mu.
	code, err := l.waitForEnd(p.handle)
	if err != nil {
		l.log.Warn("tray icon: cannot wait for its end", "error", err)
		return
	}
	p.code = code
}

func waitForEnd(process windows.Handle) (exitCode int, err error) {
	if _, err := windows.WaitForSingleObject(process, windows.INFINITE); err != nil {
		return 0, fmt.Errorf("WaitForSingleObject: %w", err)
	}
	var code uint32
	if err := windows.GetExitCodeProcess(process, &code); err != nil {
		return 0, fmt.Errorf("GetExitCodeProcess: %w", err)
	}
	return int(code), nil
}

// discard ends a process that is not running yet.
func discard(handle windows.Handle) error {
	if err := windows.TerminateProcess(handle, killedCode); err != nil {
		return fmt.Errorf("TerminateProcess: %w", err)
	}
	return nil
}

// newStopEvent makes the event that asks one tray to end. It stays set once it
// is set. The tray finds it by name, because a process cannot inherit handles
// across sessions.
func newStopEvent(rights string) (event windows.Handle, name string, err error) {
	random := make([]byte, 16)
	if _, err := rand.Read(random); err != nil {
		return 0, "", err
	}
	name = tray.StopEventPrefix + hex.EncodeToString(random)
	event, err = createEvent(name, rights)
	return event, name, err
}

// createEvent fails when the name exists: then someone else made the event.
func createEvent(name, rights string) (windows.Handle, error) {
	sd, err := windows.SecurityDescriptorFromString(rights)
	if err != nil {
		return 0, fmt.Errorf("the rights of the stop event: %w", err)
	}
	name16, err := windows.UTF16PtrFromString(name)
	if err != nil {
		return 0, err
	}
	sa := &windows.SecurityAttributes{SecurityDescriptor: sd}
	sa.Length = uint32(unsafe.Sizeof(*sa))
	const manualReset, unset = 1, 0
	event, err := windows.CreateEvent(sa, manualReset, unset, name16)
	if err != nil {
		if event != 0 { // the one that exists already
			windows.CloseHandle(event)
		}
		return 0, fmt.Errorf("CreateEvent: %w", err)
	}
	return event, nil
}

func newJob() (windows.Handle, error) {
	job, err := windows.CreateJobObject(nil, nil)
	if err != nil {
		return 0, fmt.Errorf("CreateJobObject: %w", err)
	}
	info := &windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION{}
	info.BasicLimitInformation.LimitFlags = jobLimits
	// The address is passed as a number, which does not keep info in place.
	var pin runtime.Pinner
	pin.Pin(info)
	defer pin.Unpin()
	_, err = windows.SetInformationJobObject(job, windows.JobObjectExtendedLimitInformation,
		uintptr(unsafe.Pointer(info)), uint32(unsafe.Sizeof(*info)))
	if err != nil {
		windows.CloseHandle(job)
		return 0, fmt.Errorf("SetInformationJobObject: %w", err)
	}
	return job, nil
}

// Close ends the trays that still run, all at the same time.
func (l *launcher) Close() error {
	l.mu.Lock()
	l.closed = true
	var running []*process
	for p := range l.running {
		running = append(running, p)
	}
	l.mu.Unlock()
	endAll(running...)
	return nil
}

// endAll asks the trays to end, because only the tray itself can take its icon
// off the taskbar, and ends by force those that do not within askWait.
func endAll(trays ...*process) {
	for _, p := range trays {
		p.ask()
	}
	waitAll(trays, askWait)
	for _, p := range trays {
		p.terminate()
	}
	waitAll(trays, killWait)
}

// waitAll waits until all have ended, limit at most.
func waitAll(trays []*process, limit time.Duration) {
	timeout := time.After(limit)
	for _, p := range trays {
		select {
		case <-p.done:
		case <-timeout:
			return
		}
	}
}

// process is one tray with its job and the event that asks it to end.
type process struct {
	done chan struct{}
	code int // set before done closes

	mu     sync.Mutex // keeps the handles open while they are used
	closed bool
	stop   windows.Handle
	job    windows.Handle
	handle windows.Handle // 0 until the process exists
}

func (p *process) Done() <-chan struct{} { return p.done }
func (p *process) ExitCode() int         { return p.code }
func (p *process) Kill()                 { endAll(p) }

func (p *process) ask() {
	p.mu.Lock()
	defer p.mu.Unlock()
	if !p.closed {
		_ = windows.SetEvent(p.stop) // if it fails, force follows
	}
}

func (p *process) terminate() {
	p.mu.Lock()
	defer p.mu.Unlock()
	if !p.closed {
		// Fails only when the tray is ending already.
		_ = windows.TerminateProcess(p.handle, killedCode)
	}
}

func (p *process) closeHandles() {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.closed = true
	if p.handle != 0 {
		windows.CloseHandle(p.handle)
	}
	windows.CloseHandle(p.job)
	windows.CloseHandle(p.stop)
}
