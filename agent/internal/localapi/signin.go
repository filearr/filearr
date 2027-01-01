package localapi

// signin.go lets the tray icon open the page already signed in. The service
// gives out a link with a random code that works once and for 60 seconds; the
// page swaps it for a session cookie with a random value of its own. The
// lasting token and its session are never given out this way, and neither codes
// nor sessions are ever logged.

import (
	"errors"
	"fmt"
	"net"
	"net/http"
	"slices"
	"sync"
	"time"
)

const (
	signInCodeLife  = 60 * time.Second
	traySessionLife = 8 * time.Hour
	// maxSignIns bounds the codes and the sessions kept, each. The oldest goes.
	maxSignIns = 64
)

// signInTabs are the tabs a sign-in link may open.
var signInTabs = []string{"controls", "logs"}

// ErrPageOff says that there is no page to sign in to.
var ErrPageOff = errors.New("the local page is not listening")

// pass is one code or one session.
type pass struct {
	value    string
	expires  time.Time
	byPolicy bool // valid only while local_control_all_users is on
}

// signInStore holds the live codes and sessions of ONE listener, so a restart
// of the page ends them all.
type signInStore struct {
	mu       sync.Mutex
	codes    []pass
	sessions []pass
}

// prune drops what has expired or has lost its policy. Callers hold mu.
func (s *signInStore) prune(now time.Time, allUsers bool) {
	ended := func(p pass) bool { return !now.Before(p.expires) || (p.byPolicy && !allUsers) }
	s.codes = slices.DeleteFunc(s.codes, ended)
	s.sessions = slices.DeleteFunc(s.sessions, ended)
}

// find compares with every entry in constant time. It returns -1 for none.
func find(list []pass, value string) int {
	at := -1
	for i := range list {
		if constantTimeEq(list[i].value, value) {
			at = i
		}
	}
	return at
}

// addPass appends p and drops the oldest entries above the limit.
func addPass(list []pass, p pass) []pass {
	list = append(list, p)
	if extra := len(list) - maxSignIns; extra > 0 {
		list = slices.Delete(list, 0, extra)
	}
	return list
}

func (s *signInStore) newCode(now time.Time, byPolicy bool) (string, error) {
	code, err := randHex(32)
	if err != nil {
		return "", err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	s.codes = addPass(s.codes, pass{value: code, expires: now.Add(signInCodeLife), byPolicy: byPolicy})
	return code, nil
}

// redeem uses up code and returns a new session, or false when the code is
// unknown, used, expired or no longer allowed.
func (s *signInStore) redeem(code string, now time.Time, allUsers bool) (string, bool) {
	session, err := randHex(32)
	if err != nil {
		return "", false
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	s.prune(now, allUsers)
	i := find(s.codes, code)
	if i < 0 {
		return "", false
	}
	byPolicy := s.codes[i].byPolicy
	s.codes = slices.Delete(s.codes, i, i+1)
	s.sessions = addPass(s.sessions, pass{value: session, expires: now.Add(traySessionLife), byPolicy: byPolicy})
	return session, true
}

func (s *signInStore) validSession(session string, now time.Time, allUsers bool) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.prune(now, allUsers)
	return find(s.sessions, session) >= 0
}

// pageListener is the listener that serves now.
type pageListener struct {
	addr net.Addr
	auth webAuth
}

func (ws *WebUIServer) setLive(l *pageListener) {
	ws.liveMu.Lock()
	defer ws.liveMu.Unlock()
	ws.live = l
}

// clearLive forgets l, unless a newer listener has taken its place.
func (ws *WebUIServer) clearLive(l *pageListener) {
	ws.liveMu.Lock()
	defer ws.liveMu.Unlock()
	if ws.live == l {
		ws.live = nil
	}
}

// SignInLink returns a link that opens the page signed in, once and within 60
// seconds. tab is "controls" or "logs". byPolicy: the person is let in only
// through local_control_all_users, so the session ends with that policy.
// The error is ErrPageOff when the page is not listening.
//
// It does not ask whether the person may have the link: the caller does that
// first, with Decide and ActionPage.
func (ws *WebUIServer) SignInLink(tab string, byPolicy bool) (string, error) {
	if !slices.Contains(signInTabs, tab) {
		return "", fmt.Errorf("unknown tab %q", tab)
	}
	ws.liveMu.Lock()
	defer ws.liveMu.Unlock()
	if ws.live == nil {
		return "", ErrPageOff
	}
	code, err := ws.live.auth.signIns.newCode(ws.now(), byPolicy)
	if err != nil {
		return "", err
	}
	return "http://" + pageHost(ws.live.addr) + "/?code=" + code + "#" + tab, nil
}

// pageHost is how a browser on this PC reaches the listener: the address it is
// bound to, or 127.0.0.1 when it is bound to all of them.
func pageHost(addr net.Addr) string {
	host, port, err := net.SplitHostPort(addr.String())
	if err != nil {
		return addr.String()
	}
	if ip := net.ParseIP(host); ip != nil && ip.IsUnspecified() {
		host = "127.0.0.1"
	}
	return net.JoinHostPort(host, port)
}

// redeemCode swaps the code in a sign-in link for a new session. Only a GET
// counts: a program that looks at the link with HEAD must not use it up.
func (ws *WebUIServer) redeemCode(auth webAuth, r *http.Request) (string, bool) {
	code := r.URL.Query().Get("code")
	if r.Method != http.MethodGet || code == "" {
		return "", false
	}
	return auth.signIns.redeem(code, ws.now(), ws.policy().ControlAllUsers)
}

// validSession reports whether the request carries a live session: the lasting
// one that the bootstrap token gives, or one from a sign-in link.
func (ws *WebUIServer) validSession(auth webAuth, r *http.Request) bool {
	c, err := r.Cookie(webSessionCookie)
	if err != nil {
		return false
	}
	return hasLastingSession(auth, r) ||
		auth.signIns.validSession(c.Value, ws.now(), ws.policy().ControlAllUsers)
}

// hasLastingSession reports whether the request carries the session that the
// bootstrap token gives.
func hasLastingSession(auth webAuth, r *http.Request) bool {
	c, err := r.Cookie(webSessionCookie)
	return err == nil && constantTimeEq(c.Value, auth.session)
}

func (ws *WebUIServer) now() time.Time {
	if ws.cfg.Now == nil {
		return time.Now()
	}
	return ws.cfg.Now()
}
