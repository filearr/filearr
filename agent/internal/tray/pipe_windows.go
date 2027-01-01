//go:build windows

package tray

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"runtime"
	"sync"

	winio "github.com/Microsoft/go-winio"
	"golang.org/x/sys/windows"

	"github.com/filearr/filearr/agent/internal/localapi"
)

const (
	// pipeRights: owned by SYSTEM; nobody over the network; SYSTEM may do all;
	// people signed in at this PC may read and write. 0x12019b is GRGW without
	// the right to create another instance of the pipe (0x4): with that right a
	// person could take over connections meant for the service.
	pipeRights = "O:SYD:P(D;;GA;;;NU)(A;;GA;;;SY)(A;;0x12019b;;;IU)"
	// clientAccess is what the client asks for: exactly what pipeRights gives.
	clientAccess = 0x12019b
)

var errForeignPipe = errors.New("the pipe does not belong to the Filearr service")

var (
	modadvapi32                    = windows.NewLazySystemDLL("advapi32.dll")
	procImpersonateNamedPipeClient = modadvapi32.NewProc("ImpersonateNamedPipeClient")
)

// Serve answers the tray icons on the pipe called name until ctx ends, and then
// returns the error of ctx. When the pipe cannot be opened, for example because
// another program took the name, it logs that and tries again every 30 seconds.
// Only SYSTEM can open a pipe with these rights.
func Serve(ctx context.Context, name string, b Backend, log *slog.Logger) error {
	listen := func() (net.Listener, error) { return listenPipe(name, pipeRights) }
	return newPipeServer(listen, b, log).run(ctx)
}

// listenPipe opens a new pipe and fails when the name exists. go-winio refuses
// clients from other computers by itself.
func listenPipe(name, rights string) (net.Listener, error) {
	ln, err := winio.ListenPipe(name, &winio.PipeConfig{SecurityDescriptor: rights})
	if err != nil {
		return nil, err
	}
	return pipeListener{ln}, nil
}

type pipeListener struct{ net.Listener }

func (l pipeListener) Accept() (net.Conn, error) {
	c, err := l.Listener.Accept()
	if err != nil {
		return nil, err
	}
	return &pipeConn{Conn: c}, nil
}

// pipeConn is the service's end of one connection.
type pipeConn struct {
	net.Conn
	// mu keeps the handle open while caller uses it. Windows gives the number
	// of a closed handle to the next one, which may be another person's
	// connection.
	mu     sync.Mutex
	closed bool
}

func (c *pipeConn) Close() error {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.closed = true
	return c.Conn.Close()
}

// caller names the person who opened the connection. Windows answers only after
// something was read from it, so this is for request handlers.
func (c *pipeConn) caller() (localapi.Caller, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return localapi.Caller{}, net.ErrClosed
	}
	h, err := handleOf(c.Conn)
	if err != nil {
		return localapi.Caller{}, err
	}
	token, err := clientToken(h)
	if err != nil {
		return localapi.Caller{}, err
	}
	defer token.Close()
	groups, err := token.GetTokenGroups()
	if err != nil {
		return localapi.Caller{}, fmt.Errorf("read the caller's groups: %w", err)
	}
	return localapi.Caller{Admin: hasAdministrators(groups.AllGroups())}, nil
}

func handleOf(c net.Conn) (windows.Handle, error) {
	f, ok := c.(interface{ Fd() uintptr })
	if !ok {
		return 0, errors.New("the connection has no pipe handle")
	}
	return windows.Handle(f.Fd()), nil
}

// hasAdministrators reports whether the groups of a token make its owner an
// administrator of this PC. Under UAC the group is there for denying only until
// the person confirms a prompt. They are an administrator all the same.
func hasAdministrators(groups []windows.SIDAndAttributes) bool {
	for _, g := range groups {
		if g.Attributes&(windows.SE_GROUP_ENABLED|windows.SE_GROUP_USE_FOR_DENY_ONLY) != 0 &&
			g.Sid.IsWellKnown(windows.WinBuiltinAdministratorsSid) {
			return true
		}
	}
	return false
}

// clientToken returns the token of the person at the other end of pipe. Not by
// process id: Windows gives those out again.
func clientToken(pipe windows.Handle) (windows.Token, error) {
	type result struct {
		token windows.Token
		err   error
	}
	done := make(chan result, 1)
	// A goroutine of its own, so that no other code can ever run on a thread
	// that still acts as the client: when going back fails, or on a panic, the
	// goroutine ends with its thread locked, and Go ends the thread with it.
	go func() {
		res := result{err: errors.New("asking for the caller failed")}
		defer func() {
			if recover() != nil {
				res = result{err: errors.New("asking for the caller panicked")}
			}
			done <- res
		}()
		res.token, res.err = impersonatedToken(pipe)
	}()
	res := <-done
	return res.token, res.err
}

// impersonatedToken lets the thread act as the client for a moment and keeps
// the token it then has. It may leave the goroutine locked to its thread.
func impersonatedToken(pipe windows.Handle) (windows.Token, error) {
	if err := procImpersonateNamedPipeClient.Find(); err != nil {
		return 0, err
	}
	runtime.LockOSThread()
	// Not needed for a fresh thread, but it loads what is needed afterwards
	// while the thread is still the service.
	if err := windows.RevertToSelf(); err != nil {
		return 0, fmt.Errorf("RevertToSelf: %w", err)
	}
	if ok, _, err := procImpersonateNamedPipeClient.Call(uintptr(pipe)); ok == 0 {
		runtime.UnlockOSThread() // nothing changed
		return 0, fmt.Errorf("ImpersonateNamedPipeClient: %w", err)
	}
	var token windows.Token
	// As self: the client allows only identification, so its own rights cannot
	// open anything.
	openErr := windows.OpenThreadToken(windows.CurrentThread(), windows.TOKEN_QUERY, true, &token)
	if err := windows.RevertToSelf(); err != nil {
		if openErr == nil {
			token.Close()
		}
		return 0, fmt.Errorf("RevertToSelf: %w", err)
	}
	runtime.UnlockOSThread()
	if openErr != nil {
		return 0, fmt.Errorf("OpenThreadToken: %w", openErr)
	}
	return token, nil
}

// NewClient returns a client for the pipe called name. It talks only to a pipe
// owned by ownerSID; the service's pipe belongs to SYSTEM, S-1-5-18. Anyone can
// make a pipe with the service's name while the service is not running.
func NewClient(name, ownerSID string) *Client {
	return newClient(func(ctx context.Context) (net.Conn, error) { return dialPipe(ctx, name, ownerSID) })
}

// dialPipe connects and checks the owner before anything is sent. The other end
// may learn who is calling, but may not act as them.
func dialPipe(ctx context.Context, name, ownerSID string) (net.Conn, error) {
	conn, err := winio.DialPipeAccessImpLevel(ctx, name, clientAccess, winio.PipeImpLevelIdentification)
	if err != nil {
		return nil, err
	}
	if err := checkOwner(conn, ownerSID); err != nil {
		conn.Close()
		return nil, err
	}
	return conn, nil
}

func checkOwner(conn net.Conn, want string) error {
	h, err := handleOf(conn)
	if err != nil {
		return err
	}
	sd, err := windows.GetSecurityInfo(h, windows.SE_KERNEL_OBJECT, windows.OWNER_SECURITY_INFORMATION)
	if err != nil {
		return fmt.Errorf("read the owner of the pipe: %w", err)
	}
	owner, _, err := sd.Owner()
	if err != nil {
		return fmt.Errorf("read the owner of the pipe: %w", err)
	}
	if owner == nil || owner.String() != want {
		return errForeignPipe
	}
	return nil
}
