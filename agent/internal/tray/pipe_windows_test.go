//go:build windows

package tray

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"os"
	"os/exec"
	"reflect"
	"runtime"
	"strings"
	"testing"
	"time"
	"unsafe"

	winio "github.com/Microsoft/go-winio"
	"golang.org/x/sys/windows"

	"github.com/filearr/filearr/agent/internal/localapi"
)

// The service runs as SYSTEM; these tests run as an elevated administrator. So
// a test that needs a working server gives the pipe to its own account, and the
// rights that the service uses are tested on a pipe made by hand.

const systemSID = "S-1-5-18"

var (
	procCreateRestrictedToken = modadvapi32.NewProc("CreateRestrictedToken")
	procLogonUser             = modadvapi32.NewProc("LogonUserW")
)

func testName(t *testing.T) string {
	t.Helper()
	return `\\.\pipe\filearr-tray-test-` + randomHex(t, 8)
}

func randomHex(t *testing.T, n int) string {
	t.Helper()
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		t.Fatal(err)
	}
	return hex.EncodeToString(b)
}

func processToken(t *testing.T) windows.Token {
	t.Helper()
	var token windows.Token
	err := windows.OpenProcessToken(windows.CurrentProcess(), windows.TOKEN_QUERY|windows.TOKEN_DUPLICATE, &token)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { token.Close() })
	return token
}

func mySID(t *testing.T) string {
	t.Helper()
	user, err := processToken(t).GetTokenUser()
	if err != nil {
		t.Fatal(err)
	}
	return user.User.Sid.String()
}

// needAdministrator skips where the rights to set up the test are missing. On
// GitHub they must be there, so that a green run proves that the test ran.
func needAdministrator(t *testing.T) {
	t.Helper()
	if windows.GetCurrentProcessToken().IsElevated() {
		return
	}
	const why = "this test needs to run as an elevated administrator to set up its pipe or token"
	if os.Getenv("GITHUB_ACTIONS") == "true" {
		t.Fatal(why)
	}
	t.Skip(why)
}

// ownRights is a pipe that belongs to this account and that only it may use.
func ownRights(t *testing.T) string {
	me := mySID(t)
	return "O:" + me + "D:P(A;;GA;;;" + me + ")"
}

func startPipe(t *testing.T, name, sddl string, b Backend) (log *lockedLog, stop func()) {
	t.Helper()
	logger, log := newLog()
	s := newPipeServer(func() (net.Listener, error) { return listenPipe(name, sddl) }, b, logger)
	s.retry = 20 * time.Millisecond
	return log, start(t, s)
}

func waitUp(t *testing.T, c *Client) {
	t.Helper()
	var err error
	defer func() {
		if t.Failed() {
			t.Logf("last error: %v", err)
		}
	}()
	eventually(t, "the pipe to answer", func() bool { _, err = c.Status(context.Background()); return err == nil })
}

// impersonation makes a token that a thread can use.
func impersonation(t *testing.T, token windows.Token) windows.Token {
	t.Helper()
	var out windows.Token
	err := windows.DuplicateTokenEx(token, windows.TOKEN_QUERY|windows.TOKEN_IMPERSONATE, nil,
		windows.SecurityImpersonation, windows.TokenImpersonation, &out)
	if err != nil {
		t.Fatalf("DuplicateTokenEx: %v", err)
	}
	t.Cleanup(func() { out.Close() })
	return out
}

// as runs fn with the rights of token. fn must stay on its goroutine.
func as(token windows.Token, fn func() error) error {
	runtime.LockOSThread()
	if err := windows.SetThreadToken(nil, token); err != nil {
		runtime.UnlockOSThread()
		return fmt.Errorf("SetThreadToken: %w", err)
	}
	err := fn()
	if rerr := windows.RevertToSelf(); rerr != nil {
		return fmt.Errorf("RevertToSelf: %w", rerr) // the thread stays locked
	}
	runtime.UnlockOSThread()
	return err
}

// clientAs is a client whose connections are opened with the rights of token.
func clientAs(token windows.Token, name, owner string) *Client {
	return newClient(func(ctx context.Context) (conn net.Conn, err error) {
		err = as(token, func() error {
			var derr error
			conn, derr = dialPipe(ctx, name, owner)
			return derr
		})
		return conn, err
	})
}

// administratorsIn returns the attributes of the Administrators group.
func administratorsIn(t *testing.T, token windows.Token) (attributes uint32, found bool) {
	t.Helper()
	groups, err := token.GetTokenGroups()
	if err != nil {
		t.Fatal(err)
	}
	for _, g := range groups.AllGroups() {
		if g.Sid.IsWellKnown(windows.WinBuiltinAdministratorsSid) {
			return g.Attributes, true
		}
	}
	return 0, false
}

// makePipe makes one instance of a pipe by hand, ready for one client. Its
// handle may read the rights, which go-winio's first handle may not.
func makePipe(t *testing.T, name, sddl string) windows.Handle {
	t.Helper()
	sd, err := windows.SecurityDescriptorFromString(sddl)
	if err != nil {
		t.Fatalf("%s: %v", sddl, err)
	}
	h, err := createInstance(name, windows.FILE_FLAG_FIRST_PIPE_INSTANCE, sd)
	if err != nil {
		t.Fatalf("make a pipe with %s: %v", sddl, err)
	}
	t.Cleanup(func() { windows.CloseHandle(h) })
	return h
}

func createInstance(name string, flags uint32, sd *windows.SECURITY_DESCRIPTOR) (windows.Handle, error) {
	name16, err := windows.UTF16PtrFromString(name)
	if err != nil {
		return 0, err
	}
	sa := &windows.SecurityAttributes{SecurityDescriptor: sd}
	sa.Length = uint32(unsafe.Sizeof(*sa))
	return windows.CreateNamedPipe(name16, windows.PIPE_ACCESS_DUPLEX|flags, windows.PIPE_REJECT_REMOTE_CLIENTS,
		windows.PIPE_UNLIMITED_INSTANCES, 4096, 4096, 0, sa)
}

// makeServicePipe makes a pipe with the rights the service uses. Giving it to
// SYSTEM needs a privilege that administrators have but must switch on.
func makeServicePipe(t *testing.T, name string) windows.Handle {
	t.Helper()
	needAdministrator(t)
	var h windows.Handle
	err := winio.RunWithPrivilege(winio.SeRestorePrivilege, func() error {
		h = makePipe(t, name, pipeRights)
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	return h
}

func TestPipeRights(t *testing.T) {
	h := makeServicePipe(t, testName(t))
	sd, err := windows.GetSecurityInfo(h, windows.SE_KERNEL_OBJECT,
		windows.OWNER_SECURITY_INFORMATION|windows.DACL_SECURITY_INFORMATION)
	if err != nil {
		t.Fatal(err)
	}
	owner, _, err := sd.Owner()
	if err != nil || owner.String() != systemSID {
		t.Errorf("owner %v (%v), want %s", owner, err, systemSID)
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
		kind := map[uint8]string{windows.ACCESS_ALLOWED_ACE_TYPE: "allow", windows.ACCESS_DENIED_ACE_TYPE: "deny"}[ace.Header.AceType]
		sid := (*windows.SID)(unsafe.Pointer(&ace.SidStart))
		got = append(got, fmt.Sprintf("%s %s %#x flags=%d", kind, sid, uint32(ace.Mask), ace.Header.AceFlags))
	}
	runtime.KeepAlive(sd)
	// Windows stores GA as the full rights of a pipe, 0x1f01ff.
	want := []string{
		"deny S-1-5-2 0x1f01ff flags=0",   // over the network
		"allow S-1-5-18 0x1f01ff flags=0", // SYSTEM
		"allow S-1-5-4 0x12019b flags=0",  // signed in at this PC
	}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("rights:\n got %q\nwant %q", got, want)
	}
}

// The service's own way of listening accepts those rights too, and an
// administrator who is not SYSTEM cannot add an instance.
func TestListenWithTheServiceRights(t *testing.T) {
	needAdministrator(t)
	name := testName(t)
	var ln net.Listener
	err := winio.RunWithPrivilege(winio.SeRestorePrivilege, func() (err error) {
		ln, err = listenPipe(name, pipeRights)
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	if h, err := createInstance(name, 0, nil); !errors.Is(err, windows.ERROR_ACCESS_DENIED) {
		if err == nil {
			windows.CloseHandle(h)
		}
		t.Errorf("a second instance: %v, want access denied", err)
	}
}

// The rights of signed-in users, given to this account, allow a connection but
// no further instance of the pipe.
func TestClientCannotCreateInstance(t *testing.T) {
	me := mySID(t)
	// Without the network entry: how this test was started must not matter.
	mine := strings.NewReplacer("O:SY", "O:"+me, "(D;;GA;;;NU)", "", ";;;IU)", ";;;"+me+")").Replace(pipeRights)
	if strings.Count(mine, me) != 2 || strings.Contains(mine, "NU") {
		t.Fatalf("unexpected rights %s", mine)
	}
	try := func(sddl string) (name string, err error) {
		name = testName(t)
		makePipe(t, name, sddl)
		h, err := createInstance(name, 0, nil)
		if err == nil {
			windows.CloseHandle(h)
		}
		return name, err
	}
	name, err := try(mine)
	if !errors.Is(err, windows.ERROR_ACCESS_DENIED) {
		t.Errorf("a client made an instance: %v, want access denied", err)
	}
	conn, err := dialPipe(context.Background(), name, me)
	if err != nil {
		t.Fatalf("the same rights must allow a connection: %v", err)
	}
	conn.Close()
	// It is this one right that decides.
	if _, err := try(strings.Replace(mine, "0x12019b", "0x12019f", 1)); err != nil {
		t.Errorf("with the right to create instances: %v", err)
	}
}

// A person under UAC: the Administrators group can only deny them things.
func TestCallerReducedAdministrator(t *testing.T) {
	needAdministrator(t)
	admins, err := windows.CreateWellKnownSid(windows.WinBuiltinAdministratorsSid)
	if err != nil {
		t.Fatal(err)
	}
	disable := windows.SIDAndAttributes{Sid: admins}
	var reduced windows.Token
	r, _, e := procCreateRestrictedToken.Call(uintptr(processToken(t)), 0, 1, uintptr(unsafe.Pointer(&disable)),
		0, 0, 0, 0, uintptr(unsafe.Pointer(&reduced)))
	if r == 0 {
		t.Fatalf("CreateRestrictedToken: %v", e)
	}
	defer reduced.Close()
	if a, found := administratorsIn(t, reduced); !found || a&windows.SE_GROUP_USE_FOR_DENY_ONLY == 0 || a&windows.SE_GROUP_ENABLED != 0 {
		t.Fatalf("the test's token is not reduced: found %v, attributes %#x", found, a)
	}

	name, b := testName(t), &fakeBackend{}
	startPipe(t, name, ownRights(t), b)
	waitUp(t, clientAs(impersonation(t, reduced), name, mySID(t)))
	for _, call := range b.seen() {
		if call != "status admin=true" {
			t.Errorf("got %q, want an administrator", call)
		}
	}
}

func TestAdministratorByGroup(t *testing.T) {
	sid := func(kind windows.WELL_KNOWN_SID_TYPE) *windows.SID {
		s, err := windows.CreateWellKnownSid(kind)
		if err != nil {
			t.Fatal(err)
		}
		return s
	}
	users := windows.SIDAndAttributes{Sid: sid(windows.WinBuiltinUsersSid), Attributes: windows.SE_GROUP_ENABLED}
	admins := func(attributes uint32) windows.SIDAndAttributes {
		return windows.SIDAndAttributes{Sid: sid(windows.WinBuiltinAdministratorsSid), Attributes: attributes}
	}
	for _, tc := range []struct {
		name   string
		groups []windows.SIDAndAttributes
		want   bool
	}{
		{"none", nil, false},
		{"ordinary user", []windows.SIDAndAttributes{users}, false},
		{"enabled", []windows.SIDAndAttributes{users, admins(windows.SE_GROUP_ENABLED | windows.SE_GROUP_OWNER)}, true},
		{"deny only", []windows.SIDAndAttributes{users, admins(windows.SE_GROUP_USE_FOR_DENY_ONLY)}, true},
		{"switched off", []windows.SIDAndAttributes{users, admins(0)}, false},
	} {
		if got := hasAdministrators(tc.groups); got != tc.want {
			t.Errorf("%s: %v, want %v", tc.name, got, tc.want)
		}
	}
}

// ordinaryUser signs in a new account without special rights, as a person
// sitting at the PC would be.
func ordinaryUser(t *testing.T) windows.Token {
	t.Helper()
	if os.Getenv("GITHUB_ACTIONS") != "true" {
		t.Skip("this test adds a Windows account, so it runs only on GitHub's throwaway machine")
	}
	name, password := "filearr"+randomHex(t, 4), "Aa1!"+randomHex(t, 5)
	if out, err := exec.Command("net", "user", name, password, "/add").CombinedOutput(); err != nil {
		t.Fatalf("add an account: %v %s", err, out)
	}
	t.Cleanup(func() {
		if out, err := exec.Command("net", "user", name, "/delete").CombinedOutput(); err != nil {
			t.Errorf("delete the account: %v %s", err, out)
		}
	})
	name16, _ := windows.UTF16PtrFromString(name)
	domain16, _ := windows.UTF16PtrFromString(".")
	password16, _ := windows.UTF16PtrFromString(password)
	const interactive, defaultProvider = 2, 0
	var token windows.Token
	r, _, e := procLogonUser.Call(uintptr(unsafe.Pointer(name16)), uintptr(unsafe.Pointer(domain16)),
		uintptr(unsafe.Pointer(password16)), interactive, defaultProvider, uintptr(unsafe.Pointer(&token)))
	if r == 0 {
		t.Fatalf("LogonUser: %v", e)
	}
	t.Cleanup(func() { token.Close() })
	if _, found := administratorsIn(t, token); found {
		t.Fatal("the new account is an administrator")
	}
	return impersonation(t, token)
}

func TestCallerOrdinaryUser(t *testing.T) {
	user := ordinaryUser(t)
	name, b := testName(t), &fakeBackend{}
	startPipe(t, name, ownRights(t)+"(A;;0x12019b;;;IU)", b)
	waitUp(t, clientAs(user, name, mySID(t)))
	for _, call := range b.seen() {
		if call != "status admin=false" {
			t.Errorf("got %q, want an ordinary user", call)
		}
	}
	// The next caller is judged on its own.
	waitUp(t, NewClient(name, mySID(t)))
	if calls := b.seen(); calls[len(calls)-1] != "status admin=true" {
		t.Errorf("after the ordinary user: %q, want an administrator", calls[len(calls)-1])
	}
}

// With exactly the service's rights, a signed-in person can connect and see
// that SYSTEM owns the pipe, and cannot add an instance.
func TestOrdinaryUserAtTheServicePipe(t *testing.T) {
	user := ordinaryUser(t)
	name := testName(t)
	makeServicePipe(t, name)
	err := as(user, func() error {
		h, err := createInstance(name, 0, nil)
		if err == nil {
			windows.CloseHandle(h)
		}
		return err
	})
	if !errors.Is(err, windows.ERROR_ACCESS_DENIED) {
		t.Errorf("a second instance: %v, want access denied", err)
	}
	err = as(user, func() error {
		conn, err := dialPipe(context.Background(), name, systemSID)
		if err == nil {
			conn.Close()
		}
		return err
	})
	if err != nil {
		t.Errorf("connect: %v", err)
	}
}

// A client that hides who it is gets nothing.
func TestAnonymousClientIsRefused(t *testing.T) {
	name, b := testName(t), &fakeBackend{}
	startPipe(t, name, ownRights(t), b)
	waitUp(t, NewClient(name, mySID(t)))
	before := len(b.seen())
	hidden := newClient(func(ctx context.Context) (net.Conn, error) { return winio.DialPipeContext(ctx, name) })
	_, err := hidden.Status(context.Background())
	var ref *localapi.Refusal
	if !errors.As(err, &ref) || ref.Code != "caller_unknown" || len(b.seen()) != before {
		t.Errorf("got %v and %d calls, want caller_unknown and none", err, len(b.seen())-before)
	}
}

func TestClientRefusesForeignPipe(t *testing.T) {
	name := testName(t)
	// This account owns the pipe, not SYSTEM.
	ln, err := winio.ListenPipe(name, &winio.PipeConfig{SecurityDescriptor: ownRights(t)})
	if err != nil {
		t.Fatal(err)
	}
	received := make(chan int, 1)
	go func() {
		n := 0
		defer func() { received <- n }()
		conn, err := ln.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		_ = conn.SetReadDeadline(time.Now().Add(2 * time.Second))
		n, _ = conn.Read(make([]byte, 512))
	}()
	_, err = NewClient(name, systemSID).PageLink(context.Background(), "controls")
	if !errors.Is(err, errForeignPipe) {
		t.Errorf("got %v, want %v", err, errForeignPipe)
	}
	ln.Close()
	if n := <-received; n != 0 {
		t.Errorf("the other program received %d bytes", n)
	}
}

func TestServeRetriesTakenName(t *testing.T) {
	name := testName(t)
	squatter, err := winio.ListenPipe(name, &winio.PipeConfig{SecurityDescriptor: ownRights(t)})
	if err != nil {
		t.Fatal(err)
	}
	defer squatter.Close()
	log, _ := startPipe(t, name, ownRights(t), &fakeBackend{})
	eventually(t, "the log to say so", func() bool { return log.String() != "" })
	time.Sleep(200 * time.Millisecond) // several more tries
	if got := strings.TrimSpace(log.String()); strings.Contains(got, "\n") || !strings.Contains(got, "another program") {
		t.Errorf("want one line about the name, got:\n%s", got)
	}
	squatter.Close()
	waitUp(t, NewClient(name, mySID(t)))
}

func TestPipeIsGoneAfterServe(t *testing.T) {
	name := testName(t)
	_, stop := startPipe(t, name, ownRights(t), &fakeBackend{})
	waitUp(t, NewClient(name, mySID(t)))
	conn, err := dialPipe(context.Background(), name, mySID(t))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	stop()
	_ = conn.SetReadDeadline(time.Now().Add(3 * time.Second))
	if _, err := conn.Read(make([]byte, 1)); err == nil || isTimeout(err) {
		t.Errorf("the connection is still open: %v", err)
	}
}
