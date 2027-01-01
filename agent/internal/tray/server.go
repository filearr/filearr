package tray

// server.go is the service's side of the pipe between the service and the tray
// icon: five requests over HTTP/1.1. The service runs as SYSTEM and any
// signed-in person may connect, so a request counts only for the person the
// operating system names as the one who opened its connection.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"runtime/debug"
	"sync"
	"sync/atomic"
	"time"

	"github.com/filearr/filearr/agent/internal/localapi"
)

// PipeName is where the service listens and the tray connects.
const PipeName = `\\.\pipe\filearr-agent-tray`

const (
	pathStatus    = "/status"
	pathPause     = "/pause"
	pathScan      = "/scan"
	pathInventory = "/inventory"
	pathPage      = "/page"
)

const (
	maxBody    = 4 << 10
	maxConns   = 64               // more are closed at once; a tray uses one at a time
	retryAfter = 30 * time.Second // when the pipe cannot be opened
	patience   = 5 * time.Second  // for the headers of a request; the other limits follow from it
	logAgain   = time.Hour        // the same trouble is logged once in this time
)

// Backend answers the requests. who is the person asking, as Windows names
// them. Every method may be called by any signed-in person, so each one decides
// for itself whether who may have what they ask for.
type Backend interface {
	Status(who localapi.Caller) Status
	// Do runs pause, resume, scan or inventory and returns the text for the
	// notice. localapi.ControlSeams.Do decides before it acts.
	Do(ctx context.Context, who localapi.Caller, a localapi.Action) (string, *localapi.Refusal)
	// PageLink returns a link that opens the page signed in. tab is "controls"
	// or "logs". It MUST call localapi.Decide with ActionPage first:
	// WebUIServer.SignInLink gives a link to anyone.
	PageLink(who localapi.Caller, tab string) (string, *localapi.Refusal)
}

type pauseRequest struct {
	Paused *bool `json:"paused"` // nil: missing
}

type pageRequest struct {
	Tab string `json:"tab"`
}

type noticeReply struct {
	Notice string `json:"notice"`
}

type linkReply struct {
	Link string `json:"link"`
}

type refusalReply struct {
	Error string   `json:"error"`
	Code  string   `json:"code"`
	Keys  []string `json:"keys,omitempty"`
}

// Handler serves the five requests. who names the person behind a request; when
// it returns an error, the request reaches nothing.
func Handler(b Backend, who func(*http.Request) (localapi.Caller, error)) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		method := http.MethodPost
		switch r.URL.Path {
		case pathStatus:
			method = http.MethodGet
		case pathPause, pathScan, pathInventory, pathPage:
		default:
			writeRefusal(w, &localapi.Refusal{Status: http.StatusNotFound, Code: "not_found", Message: "no such request"})
			return
		}
		if r.Method != method {
			w.Header().Set("Allow", method)
			writeRefusal(w, &localapi.Refusal{
				Status: http.StatusMethodNotAllowed, Code: "method_not_allowed", Message: "method not allowed",
			})
			return
		}
		caller, err := who(r)
		if err != nil {
			writeRefusal(w, &localapi.Refusal{
				Status: http.StatusForbidden, Code: "caller_unknown", Message: "the agent cannot tell who is asking",
			})
			return
		}
		reply, ref := answer(b, caller, w, r)
		if ref != nil {
			writeRefusal(w, ref)
			return
		}
		writeJSON(w, http.StatusOK, reply)
	})
}

func answer(b Backend, who localapi.Caller, w http.ResponseWriter, r *http.Request) (any, *localapi.Refusal) {
	var action localapi.Action
	switch r.URL.Path {
	case pathPage:
		var req pageRequest
		if !readBody(w, r, &req) || (req.Tab != "controls" && req.Tab != "logs") {
			return nil, badRequest()
		}
		link, ref := b.PageLink(who, req.Tab)
		return linkReply{Link: link}, ref
	case pathPause:
		var req pauseRequest
		if !readBody(w, r, &req) || req.Paused == nil {
			return nil, badRequest()
		}
		action = localapi.ActionResume
		if *req.Paused {
			action = localapi.ActionPause
		}
	default:
		if !readBody(w, r, &struct{}{}) {
			return nil, badRequest()
		}
		switch r.URL.Path {
		case pathStatus:
			return b.Status(who), nil
		case pathScan:
			action = localapi.ActionScan
		case pathInventory:
			action = localapi.ActionInventory
		}
	}
	notice, ref := b.Do(r.Context(), who, action)
	return noticeReply{Notice: notice}, ref
}

func badRequest() *localapi.Refusal {
	return &localapi.Refusal{Status: http.StatusBadRequest, Code: "bad_request", Message: "malformed request"}
}

// readBody reads one small JSON object with known fields only. No body at all
// leaves dst as it is.
func readBody(w http.ResponseWriter, r *http.Request, dst any) bool {
	dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, maxBody))
	dec.DisallowUnknownFields()
	if err := dec.Decode(dst); err != nil {
		return errors.Is(err, io.EOF)
	}
	_, err := dec.Token()
	return errors.Is(err, io.EOF) // nothing may follow
}

func writeRefusal(w http.ResponseWriter, ref *localapi.Refusal) {
	writeJSON(w, ref.Status, refusalReply{Error: ref.Message, Code: ref.Code, Keys: ref.Keys})
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

// callerConn is a connection that can name the person who opened it.
type callerConn interface {
	caller() (localapi.Caller, error)
}

type connKey struct{}

// pipeServer keeps the pipe open. The connections of the listener must be
// callerConns.
type pipeServer struct {
	listen   func() (net.Listener, error)
	backend  Backend
	log      *slog.Logger
	retry    time.Duration
	patience time.Duration

	mu     sync.Mutex
	logged map[string]time.Time // trouble -> when it was last logged
}

func newPipeServer(listen func() (net.Listener, error), b Backend, log *slog.Logger) *pipeServer {
	if log == nil {
		log = slog.New(slog.DiscardHandler)
	}
	return &pipeServer{
		listen: listen, backend: b, log: log, retry: retryAfter, patience: patience,
		logged: map[string]time.Time{},
	}
}

// worthLogging limits how often the same trouble is logged: some of it repeats
// with every try, and some of it any signed-in person can cause at will.
func (s *pipeServer) worthLogging(trouble string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if last, ok := s.logged[trouble]; ok && time.Since(last) < logAgain {
		return false
	}
	s.logged[trouble] = time.Now()
	return true
}

// run serves until ctx ends and returns its error. Trouble with the pipe is
// logged and tried again.
func (s *pipeServer) run(ctx context.Context) error {
	for ctx.Err() == nil {
		s.serve(ctx)
		select {
		case <-ctx.Done():
		case <-time.After(s.retry):
		}
	}
	return ctx.Err()
}

// serve opens the pipe and serves it until ctx ends or the pipe breaks. A panic
// counts as broken.
func (s *pipeServer) serve(ctx context.Context) {
	defer func() {
		if p := recover(); p != nil {
			s.logPanic("the pipe failed, opening it again", p)
		}
	}()
	ln, err := s.listen()
	if err != nil {
		if s.worthLogging("open: " + err.Error()) {
			s.log.Warn("tray icon: cannot open the pipe, trying again; another program may be using its name",
				"every", s.retry, "err", err)
		}
		return
	}
	defer ln.Close()
	srv := s.httpServer(ctx)
	stop := context.AfterFunc(ctx, func() { _ = srv.Close() })
	defer stop()
	// Once more at the end: a connection accepted during the first Close is
	// still open.
	defer srv.Close()
	err = srv.Serve(ln)
	if ctx.Err() == nil && s.worthLogging("serve: "+err.Error()) {
		s.log.Warn("tray icon: the pipe stopped working, opening it again", "after", s.retry, "err", err)
	}
}

func (s *pipeServer) httpServer(ctx context.Context) *http.Server {
	var open atomic.Int64
	return &http.Server{
		Handler:           s.containPanics(Handler(s.backend, s.callerOf)),
		ReadHeaderTimeout: s.patience,
		ReadTimeout:       2 * s.patience,
		WriteTimeout:      4 * s.patience, // includes the time the action takes
		IdleTimeout:       2 * s.patience,
		MaxHeaderBytes:    maxBody,
		// "OPTIONS *" gets a 404 like everything else.
		DisableGeneralOptionsHandler: true,
		BaseContext:                  func(net.Listener) context.Context { return ctx },
		ConnContext: func(ctx context.Context, c net.Conn) context.Context {
			return context.WithValue(ctx, connKey{}, c)
		},
		ConnState: func(c net.Conn, state http.ConnState) {
			switch state {
			case http.StateNew:
				if open.Add(1) > maxConns {
					if s.worthLogging("connections") {
						s.log.Warn("tray icon: too many connections at once, refusing more", "limit", maxConns)
					}
					_ = c.Close()
				}
			case http.StateClosed:
				open.Add(-1)
			}
		},
		// net/http would log what a client caused. What matters is logged here.
		ErrorLog: slog.NewLogLogger(slog.DiscardHandler, slog.LevelError),
	}
}

// callerOf asks the request's own connection, each time.
func (s *pipeServer) callerOf(r *http.Request) (localapi.Caller, error) {
	c, ok := r.Context().Value(connKey{}).(callerConn)
	if !ok {
		return localapi.Caller{}, errors.New("the connection cannot name its caller")
	}
	who, err := c.caller()
	if err != nil && s.worthLogging("caller: "+err.Error()) {
		s.log.Warn("tray icon: refused a request because Windows did not say who sent it", "err", err)
	}
	return who, err
}

// logPanic logs where something panicked, but not with what: the value could
// hold a link.
func (s *pipeServer) logPanic(what string, p any) {
	if s.worthLogging("panic: " + what) {
		s.log.Error("tray icon: "+what, "panic", fmt.Sprintf("%T", p), "stack", string(debug.Stack()))
	}
}

// containPanics answers for a handler that panicked.
func (s *pipeServer) containPanics(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		defer func() {
			p := recover()
			if p == nil {
				return
			}
			s.logPanic("a request failed", p)
			writeRefusal(w, &localapi.Refusal{
				Status: http.StatusInternalServerError, Code: "internal_error", Message: "the agent could not do this",
			})
		}()
		next.ServeHTTP(w, r)
	})
}
