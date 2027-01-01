//go:build windows

package traysup

import (
	"errors"
	"fmt"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
)

const (
	trayArgument = "tray"
	userDesktop  = `winsta0\default` // the one a signed-in person sees

	creationFlags = windows.CREATE_NO_WINDOW | windows.CREATE_SUSPENDED | windows.CREATE_UNICODE_ENVIRONMENT

	// The tray ends when the last handle to its job closes, also when the
	// service is killed. What the tray starts, the person's browser, stays out
	// of the job and lives on.
	jobLimits = windows.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | windows.JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK

	killedCode = 1               // exit code of a tray that was ended from here
	killWait   = 5 * time.Second // for Windows to clean up an ended tray
)

var errClosed = errors.New("the launcher is closed")

// NewLauncher returns a Launcher that runs "program tray". program is a full
// path. Only SYSTEM may ask Windows for the token of a signed-in person.
func NewLauncher(program string) (Launcher, error) {
	if !filepath.IsAbs(program) || strings.Contains(program, `"`) {
		return nil, fmt.Errorf("not the full path of a program: %q", program)
	}
	systemDir, err := windows.GetSystemDirectory()
	if err != nil {
		return nil, fmt.Errorf("find the system folder: %w", err)
	}
	return &launcher{
		program: program, workDir: systemDir,
		userToken: queryUserToken, running: map[*process]struct{}{},
	}, nil
}

type launcher struct {
	program string
	// workDir exists for everyone. The program's own folder would be held open
	// while the tray runs, in the way of an uninstall.
	workDir   string
	userToken func(session uint32) (windows.Token, error) // the caller closes the token

	mu      sync.Mutex
	closed  bool
	running map[*process]struct{}
}

func queryUserToken(session uint32) (windows.Token, error) {
	var token windows.Token
	err := windows.WTSQueryUserToken(session, &token)
	return token, err
}

// Sessions lists everyone who is signed in, also in disconnected sessions.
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
	for _, info := range unsafe.Slice(first, count) {
		if info.SessionID == 0 || info.State == windows.WTSListen {
			continue
		}
		logon, err := l.logonOf(info.SessionID)
		switch {
		case err != nil:
			errs = append(errs, fmt.Errorf("session %d: %w", info.SessionID, err))
		case logon != "":
			list = append(list, Session{ID: info.SessionID, Logon: logon})
		}
	}
	return list, errors.Join(errs...)
}

// logonOf names the sign-in in a session, "" when there is none.
func (l *launcher) logonOf(session uint32) (string, error) {
	token, err := l.userToken(session)
	if nobodySignedIn(err) {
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

func nobodySignedIn(err error) bool {
	return errors.Is(err, windows.ERROR_NO_TOKEN) ||
		// The session ended after it was listed.
		errors.Is(err, windows.ERROR_FILE_NOT_FOUND) || errors.Is(err, windows.ERROR_CTX_WINSTATION_NOT_FOUND)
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
	commandLine, err := windows.UTF16PtrFromString(`"` + l.program + `" ` + trayArgument)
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
	job, err := newJob()
	if err != nil {
		return nil, err
	}
	var pi windows.ProcessInformation
	if err := create(program, commandLine, workDir, creationFlags, &pi); err != nil {
		windows.CloseHandle(job)
		return nil, err
	}
	defer windows.CloseHandle(pi.Thread)
	if err := windows.AssignProcessToJobObject(job, pi.Process); err != nil {
		err = fmt.Errorf("AssignProcessToJobObject: %w", err)
		return nil, errors.Join(err, discard(job, pi.Process))
	}
	if _, err := windows.ResumeThread(pi.Thread); err != nil {
		err = fmt.Errorf("ResumeThread: %w", err)
		return nil, errors.Join(err, discard(job, pi.Process))
	}
	p := &process{job: job, handle: pi.Process, done: make(chan struct{})}
	l.running[p] = struct{}{}
	go func() {
		defer func() { _ = recover() }() // nothing here may end the service
		p.wait()
		l.mu.Lock()
		delete(l.running, p)
		l.mu.Unlock()
	}()
	return p, nil
}

// discard ends a process that is not running yet and closes both handles.
func discard(job, handle windows.Handle) error {
	err := windows.TerminateProcess(handle, killedCode)
	windows.CloseHandle(handle)
	windows.CloseHandle(job)
	if err != nil {
		return fmt.Errorf("TerminateProcess: %w", err)
	}
	return nil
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
	for _, p := range running {
		p.terminate()
	}
	for _, p := range running {
		p.awaitEnd()
	}
	return nil
}

// process is one tray and its job. wait closes both handles once it has ended.
type process struct {
	done chan struct{}
	code int // set before done closes

	mu     sync.Mutex // keeps the handles open while Kill uses them
	ended  bool
	job    windows.Handle
	handle windows.Handle
}

func (p *process) Done() <-chan struct{} { return p.done }
func (p *process) ExitCode() int         { return p.code }

func (p *process) Kill() {
	p.terminate()
	p.awaitEnd()
}

func (p *process) terminate() {
	p.mu.Lock()
	defer p.mu.Unlock()
	if !p.ended {
		// Fails only when the tray is ending already.
		_ = windows.TerminateProcess(p.handle, killedCode)
	}
}

func (p *process) awaitEnd() {
	select {
	case <-p.done:
	case <-time.After(killWait):
	}
}

func (p *process) wait() {
	p.code = killedCode
	// No other goroutine closes handle, so it stays valid here without mu.
	if _, err := windows.WaitForSingleObject(p.handle, windows.INFINITE); err == nil {
		var code uint32
		if windows.GetExitCodeProcess(p.handle, &code) == nil {
			p.code = int(code)
		}
	}
	p.mu.Lock()
	p.ended = true
	windows.CloseHandle(p.handle)
	windows.CloseHandle(p.job)
	p.mu.Unlock()
	close(p.done)
}
