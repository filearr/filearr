//go:build windows

package traysup

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"
	"unsafe"

	winio "github.com/Microsoft/go-winio"
	"golang.org/x/sys/windows"

	"github.com/filearr/filearr/agent/internal/tray"
)

// The service runs as SYSTEM and asks Windows for the token of each person.
// These tests cannot, so they use the token of their own account instead. All
// of them must pass on GitHub; none skips.

const (
	roleEnv    = "TRAYSUP_TEST_ROLE"
	browserEnv = "TRAYSUP_TEST_BROWSER" // not empty: the tray opens a browser
	deafEnv    = "TRAYSUP_TEST_DEAF"    // not empty: the tray ignores that it is asked to end
	dirEnv     = "TRAYSUP_TEST_DIR"     // where the stand-in for the tray reports
	exitEnv    = "TRAYSUP_TEST_EXIT"    // the code it ends with; empty: it keeps running
)

// TestMain doubles as the other programs: the service that is killed, the tray
// (started with the real command line) and the browser the tray opens.
func TestMain(m *testing.M) {
	role := os.Getenv(roleEnv)
	switch {
	case len(os.Args) == 4 && os.Args[1] == trayArgument && os.Args[2] == "-"+tray.StopEventFlag:
		standInTray(os.Args[3])
	case role == "service":
		standInService()
	case role == "browser":
		time.Sleep(time.Minute) // ends by itself if a test does not get to it
	default:
		os.Exit(m.Run())
	}
}

type trayReport struct {
	Browser  int // process id
	WorkDir  string
	TempDir  string
	TestVars bool // it sees the environment of the process that started it
}

func reportPath(dir string, pid int) string {
	return filepath.Join(dir, fmt.Sprintf("filearr-traysup-test-%d.json", pid))
}

func standInTray(stopEvent string) {
	fail := func(err error) {
		if err != nil {
			os.Exit(99)
		}
	}
	if code := os.Getenv(exitEnv); code != "" {
		n, err := strconv.Atoi(code)
		fail(err)
		os.Exit(n)
	}
	var r trayReport
	r.WorkDir, _ = os.Getwd()
	r.TempDir = os.TempDir()
	dir := os.Getenv(dirEnv)
	r.TestVars = dir != ""
	if !r.TestVars {
		dir = r.TempDir
	}
	if os.Getenv(browserEnv) != "" {
		cmd := exec.Command(os.Args[0])
		cmd.Env = append(os.Environ(), roleEnv+"=browser")
		fail(cmd.Start())
		r.Browser = cmd.Process.Pid
	}
	if !tray.ValidStopEvent(stopEvent) {
		os.Exit(98)
	}
	fail(writeJSON(reportPath(dir, os.Getpid()), r))
	if os.Getenv(deafEnv) != "" {
		stopEvent = ""
	}
	ctx, cancel := tray.WithStopEvent(context.Background(), stopEvent)
	defer cancel()
	select {
	case <-ctx.Done(): // ends with 0
	case <-time.After(time.Minute):
		os.Exit(97)
	}
}

func standInService() {
	fail := func(err error) {
		if err != nil {
			fmt.Println(err)
			os.Exit(1)
		}
	}
	program, err := os.Executable()
	fail(err)
	made, err := NewLauncher(program, slog.New(slog.DiscardHandler))
	fail(err)
	l := made.(*launcher)
	l.stopRights, err = rightsForMe()
	fail(err)
	p, err := l.start(sameUser)
	fail(err)
	pid, err := windows.GetProcessId(p.handle)
	fail(err)
	fmt.Println(pid)
	time.Sleep(time.Minute)
}

// sameUser starts the process with the token and environment of this one.
func sameUser(program, commandLine, workDir *uint16, flags uint32, pi *windows.ProcessInformation) error {
	si := &windows.StartupInfo{}
	si.Cb = uint32(unsafe.Sizeof(*si))
	return windows.CreateProcess(program, commandLine, nil, nil, false, flags, nil, workDir, si, pi)
}

// rightsForMe gives an event to this account, which may do all with it. Only
// SYSTEM can use the rights of the service.
func rightsForMe() (string, error) {
	me, err := windows.GetCurrentProcessToken().GetTokenUser()
	if err != nil {
		return "", err
	}
	sid := me.User.Sid.String()
	return "O:" + sid + "D:P(A;;GA;;;" + sid + ")", nil
}

func testLauncher(t *testing.T) *launcher {
	t.Helper()
	l, _ := testLauncherWithLog(t)
	return l
}

func testLauncherWithLog(t *testing.T) (*launcher, *bytes.Buffer) {
	t.Helper()
	program, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	log := &bytes.Buffer{} // read it only after the tray has ended
	made, err := NewLauncher(program, slog.New(slog.NewTextHandler(log, nil)))
	if err != nil {
		t.Fatal(err)
	}
	l := made.(*launcher)
	l.userToken = func(uint32) (windows.Token, error) { return openOwnToken() }
	if l.stopRights, err = rightsForMe(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { l.Close() })
	return l, log
}

func openOwnToken() (windows.Token, error) {
	var token windows.Token
	err := windows.OpenProcessToken(windows.CurrentProcess(),
		windows.TOKEN_QUERY|windows.TOKEN_DUPLICATE|windows.TOKEN_ASSIGN_PRIMARY, &token)
	return token, err
}

func ownToken(t *testing.T) windows.Token {
	t.Helper()
	token, err := openOwnToken()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { token.Close() })
	return token
}

func ownLogon(t *testing.T) string {
	t.Helper()
	logon, err := logonName(ownToken(t))
	if err != nil {
		t.Fatal(err)
	}
	return logon
}

// open gives a handle to watch a process with, and ends it after the test.
func open(t *testing.T, pid int) windows.Handle {
	t.Helper()
	h, err := windows.OpenProcess(
		windows.SYNCHRONIZE|windows.PROCESS_QUERY_LIMITED_INFORMATION|windows.PROCESS_TERMINATE, false, uint32(pid))
	if err != nil {
		t.Fatalf("open process %d: %v", pid, err)
	}
	t.Cleanup(func() {
		_ = windows.TerminateProcess(h, killedCode)
		_, _ = windows.WaitForSingleObject(h, 5000)
		windows.CloseHandle(h)
	})
	return h
}

func endsWithin(t *testing.T, h windows.Handle, d time.Duration) bool {
	t.Helper()
	event, err := windows.WaitForSingleObject(h, uint32(d.Milliseconds()))
	if err != nil {
		t.Fatal(err)
	}
	return event == windows.WAIT_OBJECT_0
}

func readReport(t *testing.T, dir string, pid int) trayReport {
	t.Helper()
	path := reportPath(dir, pid)
	for deadline := time.Now().Add(30 * time.Second); ; time.Sleep(20 * time.Millisecond) {
		raw, err := os.ReadFile(path)
		var r trayReport
		if err == nil {
			err = json.Unmarshal(raw, &r)
		}
		if err == nil {
			_ = os.Remove(path)
			return r
		}
		if time.Now().After(deadline) {
			t.Fatalf("the tray did not report: %v", err)
		}
	}
}

func pidOf(t *testing.T, p *process) int {
	t.Helper()
	pid, err := windows.GetProcessId(p.handle)
	if err != nil {
		t.Fatal(err)
	}
	return int(pid)
}

var (
	kernel32                  = windows.NewLazySystemDLL("kernel32.dll")
	procIsProcessInJob        = kernel32.NewProc("IsProcessInJob")
	procGetProcessHandleCount = kernel32.NewProc("GetProcessHandleCount")
)

func inJob(t *testing.T, process, job windows.Handle) bool {
	t.Helper()
	var in int32
	if ok, _, err := procIsProcessInJob.Call(uintptr(process), uintptr(job), uintptr(unsafe.Pointer(&in))); ok == 0 {
		t.Fatalf("IsProcessInJob: %v", err)
	}
	return in != 0
}

func handleCount(t *testing.T) int {
	t.Helper()
	var n uint32
	if ok, _, err := procGetProcessHandleCount.Call(uintptr(windows.CurrentProcess()), uintptr(unsafe.Pointer(&n))); ok == 0 {
		t.Fatalf("GetProcessHandleCount: %v", err)
	}
	return int(n)
}

func TestTrayEndsWithParent(t *testing.T) {
	dir := t.TempDir()
	service := exec.Command(os.Args[0])
	service.Env = append(os.Environ(), roleEnv+"=service", dirEnv+"="+dir)
	out, err := service.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := service.Start(); err != nil {
		t.Fatal(err)
	}
	defer service.Process.Kill()
	line, _ := bufio.NewReader(out).ReadString('\n')
	pid, err := strconv.Atoi(strings.TrimSpace(line))
	if err != nil {
		t.Fatalf("the service did not start a tray: %q", line)
	}
	child := open(t, pid)
	readReport(t, dir, pid)
	if endsWithin(t, child, 300*time.Millisecond) {
		t.Fatal("the tray ended before its service")
	}
	if err := service.Process.Kill(); err != nil {
		t.Fatal(err)
	}
	_ = service.Wait()
	if !endsWithin(t, child, 5*time.Second) {
		t.Fatal("the tray outlived its service")
	}
}

// The browser the tray opens must survive a restart or an update of the service.
func TestBrowserOutlivesTray(t *testing.T) {
	dir := t.TempDir()
	t.Setenv(dirEnv, dir)
	t.Setenv(browserEnv, "1")
	l := testLauncher(t)
	p, err := l.start(sameUser)
	if err != nil {
		t.Fatal(err)
	}
	pid := pidOf(t, p)
	child := open(t, pid)
	browser := open(t, readReport(t, dir, pid).Browser)
	if !inJob(t, child, p.job) {
		t.Error("the tray is not in the job")
	}
	if inJob(t, browser, p.job) {
		t.Error("the browser is in the job")
	}
	if err := l.Close(); err != nil {
		t.Fatal(err)
	}
	if !endsWithin(t, child, 0) {
		t.Error("the tray still runs after Close")
	}
	if endsWithin(t, browser, time.Second) {
		t.Error("the browser ended with the tray")
	}
	if _, err := l.start(sameUser); !errors.Is(err, errClosed) {
		t.Errorf("start after Close: %v", err)
	}
}

// The real way to create the process, with the token of this account.
func TestStartAsUser(t *testing.T) {
	// The stand-in sees this only if it gets the environment of this process.
	t.Setenv(dirEnv, t.TempDir())
	env, err := ownToken(t).Environ(false)
	if err != nil {
		t.Fatal(err)
	}
	temp := ""
	for _, v := range env {
		if name, value, _ := strings.Cut(v, "="); strings.EqualFold(name, "TMP") {
			temp = value // what os.TempDir looks at first
		}
	}
	l := testLauncher(t)
	started, err := l.Start(Session{ID: 7, Logon: ownLogon(t)})
	if err != nil {
		t.Fatal(err)
	}
	p := started.(*process)
	r := readReport(t, temp, pidOf(t, p))
	if r.TestVars {
		t.Error("the tray got the environment of the service")
	}
	if !strings.EqualFold(r.WorkDir, l.workDir) {
		t.Errorf("working directory %q, want %q", r.WorkDir, l.workDir)
	}
	p.Kill()
	select {
	case <-p.Done():
	default:
		t.Fatal("Kill returned before the tray ended")
	}
	if p.ExitCode() != tray.ExitOK {
		t.Errorf("exit code %d, want the tray to end by itself when asked", p.ExitCode())
	}
	p.Kill() // harmless
}

// A program that the person may not run: this is how a self-update used to leave
// it. The log must tell the reason.
func TestStartWithoutTheRightToRun(t *testing.T) {
	l := testLauncher(t)
	raw, err := os.ReadFile(l.program)
	if err != nil {
		t.Fatal(err)
	}
	l.program = filepath.Join(t.TempDir(), "filearr-agent.exe")
	if err := os.WriteFile(l.program, raw, 0o600); err != nil {
		t.Fatal(err)
	}
	// Everything but the right to execute (0x20), so that the test can still
	// remove the file.
	me, err := ownToken(t).GetTokenUser()
	if err != nil {
		t.Fatal(err)
	}
	sd, err := windows.SecurityDescriptorFromString("D:P(A;;FA;;;SY)(A;;0x1f01df;;;" + me.User.Sid.String() + ")")
	if err != nil {
		t.Fatal(err)
	}
	dacl, _, err := sd.DACL()
	if err != nil {
		t.Fatal(err)
	}
	if err := windows.SetNamedSecurityInfo(l.program, windows.SE_FILE_OBJECT,
		windows.DACL_SECURITY_INFORMATION|windows.PROTECTED_DACL_SECURITY_INFORMATION, nil, nil, dacl, nil); err != nil {
		t.Fatal(err)
	}
	p, err := l.Start(Session{ID: 7, Logon: ownLogon(t)})
	if err == nil {
		p.Kill()
		t.Fatal("the program was started")
	}
	if !errors.Is(err, windows.ERROR_ACCESS_DENIED) || !strings.Contains(err.Error(), "must let Users read and execute it") {
		t.Errorf("error %v does not tell the reason", err)
	}
}

// Two trays that do not listen: both are ended by force, after one wait.
func TestDeafTraysAreKilled(t *testing.T) {
	dir := t.TempDir()
	t.Setenv(dirEnv, dir)
	t.Setenv(deafEnv, "1")
	l := testLauncher(t)
	var trays []*process
	for range 2 {
		p, err := l.start(sameUser)
		if err != nil {
			t.Fatal(err)
		}
		trays = append(trays, p)
		readReport(t, dir, pidOf(t, p))
	}
	begin := time.Now()
	if err := l.Close(); err != nil {
		t.Fatal(err)
	}
	if d := time.Since(begin); d < askWait || d >= 2*askWait {
		t.Errorf("Close took %s, want a little more than %s", d, askWait)
	}
	for _, p := range trays {
		select {
		case <-p.Done():
		default:
			t.Fatal("Close returned before the trays ended")
		}
		if p.ExitCode() != killedCode {
			t.Errorf("exit code %d, want %d", p.ExitCode(), killedCode)
		}
	}
}

// Whatever goes wrong while waiting, the tray counts as ended, it does end, and
// the log says why.
func TestWaitingFails(t *testing.T) {
	for name, wait := range map[string]func(windows.Handle) (int, error){
		"error": func(windows.Handle) (int, error) { return 0, errors.New("no wait") },
		"panic": func(windows.Handle) (int, error) { panic("no wait") },
	} {
		t.Run(name, func(t *testing.T) {
			t.Setenv(deafEnv, "1")
			t.Setenv(dirEnv, t.TempDir())
			l, log := testLauncherWithLog(t)
			var child windows.Handle
			l.waitForEnd = func(h windows.Handle) (int, error) {
				pid, err := windows.GetProcessId(h)
				if err != nil {
					return 0, err
				}
				if child, err = windows.OpenProcess(windows.SYNCHRONIZE, false, pid); err != nil {
					return 0, err
				}
				return wait(h)
			}
			p, err := l.start(sameUser)
			if err != nil {
				t.Fatal(err)
			}
			select {
			case <-p.Done():
			case <-time.After(10 * time.Second):
				t.Fatal("Done stays open")
			}
			if child == 0 {
				t.Fatalf("could not watch the tray: %s", log)
			}
			defer windows.CloseHandle(child)
			if p.ExitCode() != killedCode || !endsWithin(t, child, 5*time.Second) {
				t.Errorf("exit code %d, or the tray still runs", p.ExitCode())
			}
			if !strings.Contains(log.String(), "its end") {
				t.Errorf("not logged: %q", log)
			}
		})
	}
}

func openEvent(name string, access uint32) error {
	name16, err := windows.UTF16PtrFromString(name)
	if err != nil {
		return err
	}
	h, err := windows.OpenEvent(access, false, name16)
	if err == nil {
		windows.CloseHandle(h)
	}
	return err
}

// What signed-in people get, given to this account: it may wait for the event
// but neither set nor reset it, which both need EVENT_MODIFY_STATE.
func TestStopEventOnlyToWaitFor(t *testing.T) {
	own, err := rightsForMe()
	if err != nil {
		t.Fatal(err)
	}
	me, _, _ := strings.Cut(strings.TrimPrefix(own, "O:"), "D:")
	mine := strings.NewReplacer("O:SY", "O:"+me, ";;;IU)", ";;;"+me+")").Replace(stopRights)
	if strings.Count(mine, me) != 2 {
		t.Fatalf("unexpected rights %s", mine)
	}
	event, name, err := newStopEvent(mine)
	if err != nil {
		t.Fatal(err)
	}
	defer windows.CloseHandle(event)
	if !tray.ValidStopEvent(name) {
		t.Errorf("the tray would refuse the name %q", name)
	}
	if err := openEvent(name, windows.SYNCHRONIZE); err != nil {
		t.Errorf("wait: %v", err)
	}
	for _, access := range []uint32{windows.EVENT_MODIFY_STATE, windows.EVENT_ALL_ACCESS, windows.GENERIC_WRITE} {
		if err := openEvent(name, access); !errors.Is(err, windows.ERROR_ACCESS_DENIED) {
			t.Errorf("access %#x: %v, want access denied", access, err)
		}
	}

	first, name, err := newStopEvent(own)
	if err != nil {
		t.Fatal(err)
	}
	defer windows.CloseHandle(first)
	if h, err := createEvent(name, own); !errors.Is(err, windows.ERROR_ALREADY_EXISTS) || h != 0 {
		t.Errorf("a name that exists: %v, %v", h, err)
	}
}

// Exactly the service's rights, as Windows stores them.
func TestStopEventRights(t *testing.T) {
	if !windows.GetCurrentProcessToken().IsElevated() {
		const why = "making an event for SYSTEM needs an elevated administrator"
		if os.Getenv("GITHUB_ACTIONS") == "true" {
			t.Fatal(why)
		}
		t.Skip(why)
	}
	var event windows.Handle
	err := winio.RunWithPrivilege(winio.SeRestorePrivilege, func() (err error) {
		event, _, err = newStopEvent(stopRights)
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	defer windows.CloseHandle(event)
	sd, err := windows.GetSecurityInfo(event, windows.SE_KERNEL_OBJECT,
		windows.OWNER_SECURITY_INFORMATION|windows.DACL_SECURITY_INFORMATION)
	if err != nil {
		t.Fatal(err)
	}
	control, _, err := sd.Control()
	if err != nil || control&windows.SE_DACL_PROTECTED == 0 {
		t.Errorf("the rights are not protected: %#x, %v", control, err)
	}
	owner, _, err := sd.Owner()
	if err != nil || owner.String() != "S-1-5-18" {
		t.Errorf("owner %v, %v, want SYSTEM", owner, err)
	}
	dacl, _, err := sd.DACL()
	if err != nil || dacl == nil {
		t.Fatalf("no access list: %v", err)
	}
	var got []string
	for i := range uint32(dacl.AceCount) {
		var ace *windows.ACCESS_ALLOWED_ACE
		if err := windows.GetAce(dacl, i, &ace); err != nil {
			t.Fatal(err)
		}
		sid := (*windows.SID)(unsafe.Pointer(&ace.SidStart))
		got = append(got, fmt.Sprintf("type %d %s %#x", ace.Header.AceType, sid, uint32(ace.Mask)))
	}
	runtime.KeepAlive(sd)
	want := []string{"type 0 S-1-5-18 0x1f0003", "type 0 S-1-5-4 0x100000"} // all to SYSTEM, waiting to signed-in people
	if !slices.Equal(got, want) {
		t.Errorf("rights:\n got %q\nwant %q", got, want)
	}
}

func TestStartRefusesAnotherSignIn(t *testing.T) {
	p, err := testLauncher(t).Start(Session{ID: 7, Logon: "S-1-5-21-1-1001/S-1-5-5-0-1"})
	if err == nil || p != nil {
		t.Fatalf("got %v, %v", p, err)
	}
}

func TestExitCodeIsPassedOn(t *testing.T) {
	l := testLauncher(t)
	for _, code := range []int{tray.ExitOK, tray.ExitHidden} {
		t.Setenv(exitEnv, strconv.Itoa(code))
		p, err := l.start(sameUser)
		if err != nil {
			t.Fatal(err)
		}
		select {
		case <-p.Done():
		case <-time.After(30 * time.Second):
			t.Fatal("the tray did not end")
		}
		if p.ExitCode() != code {
			t.Errorf("exit code %d, want %d", p.ExitCode(), code)
		}
	}
}

func TestSessionsNamesTheSignIn(t *testing.T) {
	l, want := testLauncher(t), ownLogon(t)
	user, logon, ok := strings.Cut(want, "/")
	if !ok || !strings.HasPrefix(user, "S-1-") || !strings.HasPrefix(logon, "S-1-5-5-") {
		t.Fatalf("logon %q is not a user SID and a logon SID", want)
	}
	if !profileLoaded(user) || profileLoaded("S-1-5-21-1-1-1-1001") {
		t.Error("profileLoaded is wrong about this account or about one that does not exist")
	}
	list, err := l.Sessions()
	if err != nil {
		t.Fatal(err)
	}
	t.Logf("%d sessions besides session 0", len(list))
	for _, s := range list {
		if s.ID == 0 || s.Logon != want {
			t.Errorf("session %+v, want logon %q", s, want)
		}
	}
	got, err := l.logonOf(7)
	if err != nil || got != want {
		t.Errorf("logonOf: %q, %v, want %q", got, err, want)
	}
}

func TestNobodySignedIn(t *testing.T) {
	l := testLauncher(t)
	l.userToken = func(uint32) (windows.Token, error) { return 0, windows.ERROR_NO_TOKEN }
	if logon, err := l.logonOf(7); logon != "" || err != nil {
		t.Errorf("nobody signed in: got %q, %v", logon, err)
	}
	// The sign-in may still be there, so this must not look like "nobody".
	for _, gone := range []error{windows.ERROR_FILE_NOT_FOUND, windows.ERROR_CTX_WINSTATION_NOT_FOUND} {
		l.userToken = func(uint32) (windows.Token, error) { return 0, gone }
		if _, err := l.logonOf(7); !sessionEnding(err) {
			t.Errorf("%v: got %v", gone, err)
		}
		if list, err := l.Sessions(); len(list) != 0 || (err != nil && !errors.Is(err, ErrUnclear)) {
			t.Errorf("%v: Sessions gave %v, %v", gone, list, err)
		}
	}
	l.userToken = func(uint32) (windows.Token, error) { return 0, windows.ERROR_ACCESS_DENIED }
	if _, err := l.logonOf(7); !errors.Is(err, windows.ERROR_ACCESS_DENIED) {
		t.Errorf("another error must be reported, got %v", err)
	}
}

func TestNewLauncherNeedsAFullPath(t *testing.T) {
	for _, program := range []string{"", "filearr-agent.exe", `C:\a" b\filearr-agent.exe`} {
		if _, err := NewLauncher(program, slog.New(slog.DiscardHandler)); err == nil {
			t.Errorf("%q was accepted", program)
		}
	}
}

// The service asks for the sessions every 10 seconds for months.
func TestNoHandleLeaks(t *testing.T) {
	l := testLauncher(t)
	t.Setenv(exitEnv, "0")
	work := func(rounds int) {
		for range rounds {
			if _, err := l.Sessions(); err != nil {
				t.Fatal(err)
			}
			if _, err := l.logonOf(7); err != nil {
				t.Fatal(err)
			}
			if _, err := l.Start(Session{ID: 7, Logon: "another"}); err == nil {
				t.Fatal("started for another sign-in")
			}
			p, err := l.start(sameUser)
			if err != nil {
				t.Fatal(err)
			}
			select {
			case <-p.Done():
			case <-time.After(30 * time.Second):
				t.Fatal("the tray did not end")
			}
			failing := func(_, _, _ *uint16, _ uint32, _ *windows.ProcessInformation) error { return errors.New("no") }
			if _, err := l.start(failing); err == nil {
				t.Fatal("started without a process")
			}
		}
	}
	work(5) // Go and Windows keep some handles from the first rounds
	before := handleCount(t)
	const rounds = 40
	work(rounds)
	// Go's own threads come and go; a leak adds at least one per round.
	if grown := handleCount(t) - before; grown >= rounds/2 {
		t.Errorf("%d more handles after %d rounds", grown, rounds)
	}
}
