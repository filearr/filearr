//go:build windows

package traysup

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"

	"github.com/filearr/filearr/agent/internal/tray"
)

// The service runs as SYSTEM and asks Windows for the token of each person.
// These tests cannot, so they use the token of their own account instead. All
// of them must pass on GitHub; none skips.

const (
	roleEnv = "TRAYSUP_TEST_ROLE"
	dirEnv  = "TRAYSUP_TEST_DIR"  // where the stand-in for the tray reports
	exitEnv = "TRAYSUP_TEST_EXIT" // the code it ends with; empty: it keeps running
)

// TestMain doubles as the other programs: the service that is killed, the tray
// (started with the real command line) and the browser the tray opens.
func TestMain(m *testing.M) {
	role := os.Getenv(roleEnv)
	switch {
	case len(os.Args) == 2 && os.Args[1] == trayArgument:
		standInTray()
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

func standInTray() {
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
	if r.TestVars {
		cmd := exec.Command(os.Args[0])
		cmd.Env = append(os.Environ(), roleEnv+"=browser")
		fail(cmd.Start())
		r.Browser = cmd.Process.Pid
	} else {
		dir = r.TempDir
	}
	fail(writeJSON(reportPath(dir, os.Getpid()), r))
	time.Sleep(time.Minute)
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
	l, err := NewLauncher(program)
	fail(err)
	p, err := l.(*launcher).start(sameUser)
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

func testLauncher(t *testing.T) *launcher {
	t.Helper()
	program, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	made, err := NewLauncher(program)
	if err != nil {
		t.Fatal(err)
	}
	l := made.(*launcher)
	l.userToken = func(uint32) (windows.Token, error) { return openOwnToken() }
	t.Cleanup(func() { l.Close() })
	return l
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
	open(t, readReport(t, dir, pid).Browser) // so that it does not outlive the test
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
	if p.ExitCode() != killedCode {
		t.Errorf("exit code %d after Kill", p.ExitCode())
	}
	p.Kill() // harmless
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
	for _, none := range []error{
		windows.ERROR_NO_TOKEN, windows.ERROR_FILE_NOT_FOUND, windows.ERROR_CTX_WINSTATION_NOT_FOUND,
	} {
		l.userToken = func(uint32) (windows.Token, error) { return 0, none }
		if logon, err := l.logonOf(7); logon != "" || err != nil {
			t.Errorf("%v: got %q, %v", none, logon, err)
		}
	}
	l.userToken = func(uint32) (windows.Token, error) { return 0, windows.ERROR_ACCESS_DENIED }
	if _, err := l.logonOf(7); !errors.Is(err, windows.ERROR_ACCESS_DENIED) {
		t.Errorf("another error must be reported, got %v", err)
	}
}

func TestNewLauncherNeedsAFullPath(t *testing.T) {
	for _, program := range []string{"", "filearr-agent.exe", `C:\a" b\filearr-agent.exe`} {
		if _, err := NewLauncher(program); err == nil {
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
