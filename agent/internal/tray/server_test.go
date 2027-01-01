package tray

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"reflect"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/filearr/filearr/agent/internal/localapi"
)

const secretLink = "http://127.0.0.1:8686/?code=5ec2e7#controls"

// fakeBackend writes down what it was asked and by whom.
type fakeBackend struct {
	mu      sync.Mutex
	calls   []string
	refusal *localapi.Refusal
	panics  bool
}

func (b *fakeBackend) note(who localapi.Caller, what string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.calls = append(b.calls, fmt.Sprintf("%s admin=%v", what, who.Admin))
	if b.panics {
		panic("trouble with " + secretLink)
	}
}

func (b *fakeBackend) seen() []string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return slices.Clone(b.calls)
}

func (b *fakeBackend) Status(who localapi.Caller) Status {
	b.note(who, "status")
	return sampleStatus()
}

func (b *fakeBackend) Do(_ context.Context, who localapi.Caller, a localapi.Action) (string, *localapi.Refusal) {
	b.note(who, "do "+string(a))
	if b.refusal != nil {
		return "", b.refusal
	}
	return "done: " + string(a), nil
}

func (b *fakeBackend) PageLink(who localapi.Caller, tab string) (string, *localapi.Refusal) {
	b.note(who, "link "+tab)
	if b.refusal != nil {
		return "", b.refusal
	}
	return secretLink, nil
}

func sampleStatus() Status {
	at := time.Date(2026, 12, 31, 9, 0, 0, 0, time.UTC)
	return Status{
		Host: "MYPC", LastContact: at, ScanRunning: true, ScanRoot: `D:\media`, ScanSeen: 12480,
		Channels: map[string]Channel{"policy": {Failures: 3, FailingSince: at, Class: "timeout"}},
		Refused:  map[string]string{"scan": "scan_running"},
	}
}

func isAdmin(*http.Request) (localapi.Caller, error) { return localapi.Caller{Admin: true}, nil }

func ask(h http.Handler, method, path, body string) *httptest.ResponseRecorder {
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(method, path, strings.NewReader(body)))
	return rec
}

var fiveRequests = []struct{ method, path, body, call string }{
	{"GET", "/status", "", "status"},
	{"POST", "/pause", `{"paused":true}`, "do pause"},
	{"POST", "/pause", `{"paused":false}`, "do resume"},
	{"POST", "/scan", "", "do scan"},
	{"POST", "/scan", "{}", "do scan"},
	{"POST", "/inventory", "", "do inventory"},
	{"POST", "/page", `{"tab":"controls"}`, "link controls"},
	{"POST", "/page", `{"tab":"logs"}`, "link logs"},
}

func TestEachRequestReachesItsActionOnce(t *testing.T) {
	for _, rq := range fiveRequests {
		for _, admin := range []bool{true, false} {
			b := &fakeBackend{}
			h := Handler(b, func(*http.Request) (localapi.Caller, error) { return localapi.Caller{Admin: admin}, nil })
			rec := ask(h, rq.method, rq.path, rq.body)
			want := []string{fmt.Sprintf("%s admin=%v", rq.call, admin)}
			if rec.Code != http.StatusOK || !reflect.DeepEqual(b.seen(), want) {
				t.Errorf("%s %s %s: %d, calls %v, want %v", rq.method, rq.path, rq.body, rec.Code, b.seen(), want)
			}
		}
	}
}

func TestUnknownCallerReachesNothing(t *testing.T) {
	for _, rq := range fiveRequests {
		b := &fakeBackend{}
		// Even a caller value next to the error must not count.
		h := Handler(b, func(*http.Request) (localapi.Caller, error) {
			return localapi.Caller{Admin: true}, errors.New("who knows")
		})
		rec := ask(h, rq.method, rq.path, rq.body)
		if rec.Code != http.StatusForbidden || len(b.seen()) != 0 {
			t.Errorf("%s %s: %d, calls %v, want 403 and none", rq.method, rq.path, rec.Code, b.seen())
		}
	}
}

func TestBadRequestsReachNothing(t *testing.T) {
	for _, tc := range []struct {
		method, path, body string
		want               int
	}{
		{"POST", "/page", `{"tab":"settings"}`, 400},
		{"POST", "/page", `{"tab":""}`, 400},
		{"POST", "/page", ``, 400},
		{"POST", "/page", `{"tab":"logs","admin":true}`, 400},
		{"POST", "/pause", `{"paused":true,"admin":true}`, 400},
		{"POST", "/pause", `{}`, 400},
		{"POST", "/pause", `null`, 400},
		{"POST", "/pause", `{"paused":"yes"}`, 400},
		{"POST", "/pause", `{"paused":true}{"paused":false}`, 400},
		{"POST", "/pause", `{"paused":true}]`, 400},
		{"POST", "/pause", `{"paused":true}` + strings.Repeat(" ", 4<<10), 400},
		{"POST", "/scan", `{"force":true}`, 400},
		{"POST", "/scan", strings.Repeat(" ", 4<<10+1), 400},
		{"POST", "/inventory", `{"force":true}`, 400},
		{"GET", "/status", `{"admin":true}`, 400},
		{"HEAD", "/status", "", 405},
		{"POST", "/status", "", 405},
		{"GET", "/scan", "", 405},
		{"PUT", "/pause", `{"paused":true}`, 405},
		{"GET", "/page", "", 405},
		{"GET", "/", "", 404},
		{"GET", "/status/", "", 404},
		{"GET", "//status", "", 404},
		{"POST", "/schedule", "{}", 404},
	} {
		b := &fakeBackend{}
		rec := ask(Handler(b, isAdmin), tc.method, tc.path, tc.body)
		if rec.Code != tc.want || len(b.seen()) != 0 {
			t.Errorf("%s %s %.40q: %d, calls %v, want %d and none", tc.method, tc.path, tc.body, rec.Code, b.seen(), tc.want)
		}
	}
}

// --- the server loop, over TCP with connections that know their caller -------

// knownConn is a connection whose opener the test decides.
type knownConn struct {
	net.Conn
	who localapi.Caller
	err error
}

func (c *knownConn) caller() (localapi.Caller, error) { return c.who, c.err }

// knownListener gives the connections, in turn, the callers of the list.
type knownListener struct {
	net.Listener
	next func(net.Conn) *knownConn
}

func (l *knownListener) Accept() (net.Conn, error) {
	c, err := l.Listener.Accept()
	if err != nil {
		return nil, err
	}
	return l.next(c), nil
}

type lockedLog struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (l *lockedLog) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.buf.Write(p)
}

func (l *lockedLog) String() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.buf.String()
}

func newLog() (*slog.Logger, *lockedLog) {
	out := &lockedLog{}
	return slog.New(slog.NewTextHandler(out, &slog.HandlerOptions{Level: slog.LevelDebug})), out
}

// start runs s until the test ends. The returned function ends it earlier and
// fails the test if that takes long.
func start(t *testing.T, s *pipeServer) (stop func()) {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- s.run(ctx) }()
	stop = sync.OnceFunc(func() {
		cancel()
		select {
		case err := <-done:
			if !errors.Is(err, context.Canceled) {
				t.Errorf("run ended with %v, want context.Canceled", err)
			}
		case <-time.After(3 * time.Second):
			t.Error("run did not end with its context")
		}
	})
	t.Cleanup(stop)
	return stop
}

func eventually(t *testing.T, what string, ok func() bool) {
	t.Helper()
	for deadline := time.Now().Add(5 * time.Second); !ok(); {
		if time.Now().After(deadline) {
			t.Fatalf("waited too long: %s", what)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// tcpServer starts a pipeServer on TCP. change may adjust it first.
func tcpServer(t *testing.T, b Backend, next func(net.Conn) *knownConn, change func(*pipeServer)) (addr string, log *lockedLog, stop func()) {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	logger, log := newLog()
	s := newPipeServer(func() (net.Listener, error) { return &knownListener{Listener: ln, next: next}, nil }, b, logger)
	if change != nil {
		change(s)
	}
	return ln.Addr().String(), log, start(t, s)
}

func everyoneIsAdmin(c net.Conn) *knownConn {
	return &knownConn{Conn: c, who: localapi.Caller{Admin: true}}
}

func tcpClient(addr string) *Client {
	return newClient(func(ctx context.Context) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, "tcp", addr)
	})
}

// Several requests on one connection belong to that connection's caller, also
// while another person's connection is in use.
func TestCallerBelongsToTheConnection(t *testing.T) {
	b := &fakeBackend{}
	var opened atomic.Int32
	addr, _, _ := tcpServer(t, b, func(c net.Conn) *knownConn {
		return &knownConn{Conn: c, who: localapi.Caller{Admin: opened.Add(1) == 1}}
	}, nil)

	var conns [2]net.Conn
	var readers [2]*bufio.Reader
	for i := range conns {
		c, err := net.Dial("tcp", addr)
		if err != nil {
			t.Fatal(err)
		}
		defer c.Close()
		_ = c.SetDeadline(time.Now().Add(5 * time.Second))
		conns[i], readers[i] = c, bufio.NewReader(c)
		eventually(t, "the connection to be accepted", func() bool { return int(opened.Load()) == i+1 })
	}
	for round := range 3 {
		for i, c := range conns {
			fmt.Fprint(c, "POST /scan HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n")
			resp, err := http.ReadResponse(readers[i], nil)
			if err != nil {
				t.Fatalf("round %d, connection %d: %v", round, i, err)
			}
			_, _ = io.Copy(io.Discard, resp.Body)
			calls := b.seen()
			if want := fmt.Sprintf("do scan admin=%v", i == 0); calls[len(calls)-1] != want {
				t.Errorf("round %d, connection %d: %q, want %q", round, i, calls[len(calls)-1], want)
			}
		}
	}
	if n := opened.Load(); n != 2 {
		t.Fatalf("%d connections, want 2 reused ones", n)
	}
}

func TestUnknownCallerIsLoggedOnce(t *testing.T) {
	b := &fakeBackend{}
	addr, log, _ := tcpServer(t, b, func(c net.Conn) *knownConn {
		return &knownConn{Conn: c, who: localapi.Caller{Admin: true}, err: errors.New("no token")}
	}, nil)
	for range 5 {
		_, err := tcpClient(addr).Status(context.Background())
		var ref *localapi.Refusal
		if !errors.As(err, &ref) || ref.Status != http.StatusForbidden {
			t.Fatalf("got %v, want a 403", err)
		}
	}
	if len(b.seen()) != 0 || strings.Count(log.String(), "no token") != 1 {
		t.Errorf("calls %v, log:\n%s", b.seen(), log)
	}
}

func TestPanicIsContainedAndTellsNoSecret(t *testing.T) {
	b := &fakeBackend{panics: true}
	addr, log, _ := tcpServer(t, b, everyoneIsAdmin, nil)
	c := tcpClient(addr)
	for range 3 {
		_, err := c.PageLink(context.Background(), "controls")
		var ref *localapi.Refusal
		if !errors.As(err, &ref) || ref.Status != http.StatusInternalServerError {
			t.Fatalf("got %v, want a 500", err)
		}
		if strings.Contains(err.Error(), "code=") {
			t.Errorf("the reply tells the cause: %v", err)
		}
	}
	if got := log.String(); strings.Count(got, "panic=") != 1 || !strings.Contains(got, "server_test.go") {
		t.Errorf("want one line that says where, got:\n%s", got)
	}
	b.mu.Lock()
	b.panics = false
	b.mu.Unlock()
	if _, err := c.PageLink(context.Background(), "controls"); err != nil {
		t.Errorf("the server did not go on: %v", err)
	}
	for _, secret := range []string{"code=", "5ec2e7"} {
		if strings.Contains(log.String(), secret) {
			t.Errorf("the log holds %q:\n%s", secret, log)
		}
	}
}

func TestServeRetriesAndLogsOnce(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	var tries atomic.Int32
	logger, log := newLog()
	s := newPipeServer(func() (net.Listener, error) {
		if tries.Add(1) <= 5 {
			return nil, errors.New("the name is taken")
		}
		return &knownListener{Listener: ln, next: everyoneIsAdmin}, nil
	}, &fakeBackend{}, logger)
	s.retry = time.Millisecond
	start(t, s)
	c := tcpClient(ln.Addr().String())
	eventually(t, "the server to come up", func() bool { _, err := c.Status(context.Background()); return err == nil })
	if n := strings.Count(log.String(), "the name is taken"); n != 1 {
		t.Errorf("logged %d times, want once:\n%s", n, log)
	}
}

func TestServeGoesOnAfterTheListenerBreaks(t *testing.T) {
	var current atomic.Pointer[net.Listener]
	logger, _ := newLog()
	s := newPipeServer(func() (net.Listener, error) {
		ln, err := net.Listen("tcp", "127.0.0.1:0")
		if err != nil {
			return nil, err
		}
		current.Store(&ln)
		return &knownListener{Listener: ln, next: everyoneIsAdmin}, nil
	}, &fakeBackend{}, logger)
	s.retry = time.Millisecond
	start(t, s)
	eventually(t, "the first listener", func() bool { return current.Load() != nil })
	first := current.Load()
	(*first).Close()
	eventually(t, "a working second listener", func() bool {
		now := current.Load()
		if now == first {
			return false
		}
		_, err := tcpClient((*now).Addr().String()).Status(context.Background())
		return err == nil
	})
}

// panickyListener panics instead of accepting.
type panickyListener struct{ net.Listener }

func (panickyListener) Accept() (net.Conn, error) { panic("trouble with " + secretLink) }

// A panic outside the handlers must not end the service, nor the tries.
func TestServeGoesOnAfterAPanic(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	var tries atomic.Int32
	logger, log := newLog()
	s := newPipeServer(func() (net.Listener, error) {
		switch tries.Add(1) {
		case 1, 2:
			panic("trouble with " + secretLink)
		case 3:
			broken, err := net.Listen("tcp", "127.0.0.1:0")
			return panickyListener{broken}, err
		}
		return &knownListener{Listener: ln, next: everyoneIsAdmin}, nil
	}, &fakeBackend{}, logger)
	s.retry = time.Millisecond
	start(t, s)
	c := tcpClient(ln.Addr().String())
	eventually(t, "the server to come up", func() bool { _, err := c.Status(context.Background()); return err == nil })
	got := log.String()
	if strings.Count(got, "level=ERROR") != 1 || !strings.Contains(got, "server_test.go") {
		t.Errorf("want one line that says where, got:\n%s", got)
	}
	if strings.Contains(got, "code=") {
		t.Errorf("the log holds the value of the panic:\n%s", got)
	}
}

func TestServeEndsWithOpenConnections(t *testing.T) {
	var opened atomic.Int32
	addr, _, stop := tcpServer(t, &fakeBackend{}, func(c net.Conn) *knownConn { opened.Add(1); return everyoneIsAdmin(c) }, nil)
	c, err := net.Dial("tcp", addr)
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	eventually(t, "the connection to be accepted", func() bool { return opened.Load() == 1 })
	stop()
	_ = c.SetReadDeadline(time.Now().Add(3 * time.Second))
	if _, err := c.Read(make([]byte, 1)); err == nil || errors.Is(err, context.DeadlineExceeded) || isTimeout(err) {
		t.Errorf("the connection is still open: %v", err)
	}
}

func isTimeout(err error) bool {
	var ne net.Error
	return errors.As(err, &ne) && ne.Timeout()
}

// Any signed-in user can connect, so nobody may hold connections for long or
// open any number of them.
func TestConnectionsAreBounded(t *testing.T) {
	addr, log, _ := tcpServer(t, &fakeBackend{}, everyoneIsAdmin, func(s *pipeServer) { s.patience = 2 * time.Second })
	conns := make([]net.Conn, maxConns)
	for i := range conns {
		c, err := net.Dial("tcp", addr)
		if err != nil {
			t.Fatal(err)
		}
		defer c.Close()
		// Half a request: the rest never comes.
		fmt.Fprint(c, "POST /scan HTTP/1.1\r\nHost: x\r\nContent-Length: 9\r\n")
		conns[i] = c
	}
	for range 3 {
		if _, err := tcpClient(addr).Status(context.Background()); err == nil {
			t.Errorf("connection %d was served, want it closed", maxConns+1)
		}
	}
	if n := strings.Count(log.String(), "too many connections"); n != 1 {
		t.Errorf("the limit is logged %d times, want once:\n%s", n, log)
	}
	for _, c := range conns {
		_ = c.SetReadDeadline(time.Now().Add(5 * time.Second))
		if _, err := io.Copy(io.Discard, c); isTimeout(err) {
			t.Fatal("a silent connection was not closed")
		}
	}
	eventually(t, "room for new connections", func() bool {
		_, err := tcpClient(addr).Status(context.Background())
		return err == nil
	})
}

func TestServerTimeoutsAreSet(t *testing.T) {
	s := newPipeServer(nil, &fakeBackend{}, nil)
	srv := s.httpServer(context.Background())
	if s.retry != 30*time.Second || srv.ReadHeaderTimeout <= 0 || srv.ReadTimeout <= 0 || srv.WriteTimeout <= 0 || srv.IdleTimeout <= 0 {
		t.Errorf("retry %v, header %v, read %v, write %v, idle %v", s.retry,
			srv.ReadHeaderTimeout, srv.ReadTimeout, srv.WriteTimeout, srv.IdleTimeout)
	}
}

// --- the client ---------------------------------------------------------------

func TestClientRoundTrip(t *testing.T) {
	ctx, b := context.Background(), &fakeBackend{}
	addr, log, _ := tcpServer(t, b, everyoneIsAdmin, nil)
	c := tcpClient(addr)
	if st, err := c.Status(ctx); err != nil || !reflect.DeepEqual(st, sampleStatus()) {
		t.Errorf("status: %v\n got %+v\nwant %+v", err, st, sampleStatus())
	}
	for _, a := range []localapi.Action{localapi.ActionPause, localapi.ActionResume, localapi.ActionScan, localapi.ActionInventory} {
		if text, err := c.Do(ctx, a); err != nil || text != "done: "+string(a) {
			t.Errorf("%s: %q, %v", a, text, err)
		}
	}
	if link, err := c.PageLink(ctx, "logs"); err != nil || link != secretLink {
		t.Errorf("link: %q, %v", link, err)
	}
	before := len(b.seen())
	if _, err := c.Do(ctx, localapi.ActionSchedule); err == nil || len(b.seen()) != before {
		t.Errorf("an action that is not on the pipe was sent: %v", err)
	}
	if strings.Contains(log.String(), "code=") {
		t.Errorf("the log holds the link:\n%s", log)
	}
}

func TestClientReturnsTheRefusal(t *testing.T) {
	want := &localapi.Refusal{Status: 403, Code: "local_control_denied", Message: "not allowed", Keys: []string{"local_scan_control"}}
	addr, _, _ := tcpServer(t, &fakeBackend{refusal: want}, everyoneIsAdmin, nil)
	c := tcpClient(addr)
	_, doErr := c.Do(context.Background(), localapi.ActionScan)
	_, linkErr := c.PageLink(context.Background(), "controls")
	for _, err := range []error{doErr, linkErr} {
		var got *localapi.Refusal
		if !errors.As(err, &got) || !reflect.DeepEqual(got, want) {
			t.Errorf("got %#v, want %+v", err, want)
		}
	}
}

func TestClientNeedsALink(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { fmt.Fprint(w, `{"link":""}`) }))
	defer srv.Close()
	link, err := tcpClient(srv.Listener.Addr().String()).PageLink(context.Background(), "logs")
	if err == nil || link != "" {
		t.Errorf("got %q, %v, want an error", link, err)
	}
}

// What answers is checked to be the service, but the client still does only
// what it was asked: no redirects, no proxy, no endless answers.
func TestClientIsStrict(t *testing.T) {
	var hits []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits = append(hits, r.URL.Path)
		switch r.URL.Path {
		case pathStatus:
			http.Redirect(w, r, "/elsewhere", http.StatusTemporaryRedirect)
		case pathScan:
			fmt.Fprint(w, "not json")
		case pathInventory:
			w.WriteHeader(http.StatusTeapot)
		case pathPage:
			_ = json.NewEncoder(w).Encode(linkReply{Link: strings.Repeat("x", maxReply)})
		}
	}))
	defer srv.Close()
	c := tcpClient(srv.Listener.Addr().String())
	ctx := context.Background()
	_, statusErr := c.Status(ctx)
	_, scanErr := c.Do(ctx, localapi.ActionScan)
	_, inventoryErr := c.Do(ctx, localapi.ActionInventory)
	_, pageErr := c.PageLink(ctx, "logs")
	for i, err := range []error{statusErr, scanErr, inventoryErr, pageErr} {
		var ref *localapi.Refusal
		if err == nil || errors.As(err, &ref) {
			t.Errorf("answer %d: %v, want an error that is not a refusal", i, err)
		}
	}
	if want := []string{pathStatus, pathScan, pathInventory, pathPage}; !reflect.DeepEqual(hits, want) {
		t.Errorf("requests %v, want %v", hits, want)
	}
	if c.http.Transport.(*http.Transport).Proxy != nil {
		t.Error("the client uses a proxy")
	}
	if c.http.Timeout != 5*time.Second {
		t.Errorf("timeout %v, want 5s", c.http.Timeout)
	}
}
