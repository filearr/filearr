package localapi

import (
	"bytes"
	"context"
	"errors"
	"log/slog"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// signInPage is a running page whose clock and policy the test controls.
type signInPage struct {
	*WebUIServer
	stop func() // ends Run and waits for it
	log  *lockedBuffer

	mu     sync.Mutex
	now    time.Time
	policy PolicyView
}

type lockedBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *lockedBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *lockedBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

func (p *signInPage) advance(d time.Duration) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.now = p.now.Add(d)
}

func (p *signInPage) setPolicy(change func(*PolicyView)) {
	p.mu.Lock()
	defer p.mu.Unlock()
	change(&p.policy)
}

// startPage runs a page that needs a sign-in for everything. configure may
// change the configuration before it starts.
func startPage(t *testing.T, configure func(*WebUIConfig)) *signInPage {
	t.Helper()
	p := &signInPage{now: time.Date(2026, 12, 31, 9, 0, 0, 0, time.UTC), log: &lockedBuffer{}, policy: allControlsPolicy()}
	p.policy.AuthRequired = true
	p.WebUIServer = testWebUI(t, "127.0.0.1:0", func() PolicyView {
		p.mu.Lock()
		defer p.mu.Unlock()
		return p.policy
	})
	p.WebUIServer.log = slog.New(slog.NewTextHandler(p.log, &slog.HandlerOptions{Level: slog.LevelDebug}))
	p.cfg.Controls = (&recordingSeams{}).seams()
	p.cfg.Now = func() time.Time {
		p.mu.Lock()
		defer p.mu.Unlock()
		return p.now
	}
	if configure != nil {
		configure(&p.cfg)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); _ = p.Run(ctx) }()
	p.stop = func() { cancel(); <-done }
	t.Cleanup(p.stop)
	return p
}

// link waits for the page to listen and asks for a sign-in link.
func (p *signInPage) link(t *testing.T, tab string, byPolicy bool) string {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for {
		link, err := p.SignInLink(tab, byPolicy)
		if err == nil {
			return link
		}
		if !errors.Is(err, ErrPageOff) || time.Now().After(deadline) {
			t.Fatalf("no sign-in link: %v", err)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func (p *signInPage) waitOff(t *testing.T) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for {
		if _, err := p.SignInLink("controls", false); errors.Is(err, ErrPageOff) {
			return
		}
		if time.Now().After(deadline) {
			t.Fatal("still giving out links")
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// send requests link with the given session and returns the status, the session
// cookie that was set and the redirect target. It does not follow redirects.
func send(t *testing.T, method, link, session string) (status int, cookie *http.Cookie, location string) {
	t.Helper()
	req, err := http.NewRequest(method, link, nil)
	if err != nil {
		t.Fatal(err)
	}
	if session != "" {
		req.AddCookie(&http.Cookie{Name: webSessionCookie, Value: session})
	}
	client := &http.Client{
		Timeout:       3 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	resp, err := client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	for _, c := range resp.Cookies() {
		if c.Name == webSessionCookie {
			cookie = c
		}
	}
	return resp.StatusCode, cookie, resp.Header.Get("Location")
}

// signIn opens the link and returns the session.
func signIn(t *testing.T, link string) string {
	t.Helper()
	status, cookie, _ := send(t, http.MethodGet, link, "")
	if status != http.StatusSeeOther || cookie == nil {
		t.Fatalf("sign-in = %d, cookie %v, want 303 and a cookie", status, cookie)
	}
	return cookie.Value
}

func wantStatus(t *testing.T, what, link, session string, want int) {
	t.Helper()
	if got, _, _ := send(t, http.MethodGet, link, session); got != want {
		t.Errorf("%s = %d, want %d", what, got, want)
	}
}

func apiOf(link string) string {
	u, _ := url.Parse(link)
	return "http://" + u.Host + "/api/status"
}

func codeOf(link string) string {
	u, _ := url.Parse(link)
	return u.Query().Get("code")
}

func (p *signInPage) lastingToken() (token, session string) {
	p.liveMu.Lock()
	defer p.liveMu.Unlock()
	return p.live.auth.token, p.live.auth.session
}

func TestSignInCodeWorksOnce(t *testing.T) {
	p := startPage(t, nil)
	link := p.link(t, "controls", false)
	if code := codeOf(link); len(code) != 64 || !strings.HasSuffix(link, "/?code="+code+"#controls") {
		t.Fatalf("link = %s, want /?code=<64 hex>#controls", link)
	}
	if logs := p.link(t, "logs", false); !strings.HasSuffix(logs, "#logs") || codeOf(logs) == codeOf(link) {
		t.Fatalf("second link = %s", logs)
	}

	status, cookie, location := send(t, http.MethodGet, link, "")
	if status != http.StatusSeeOther || location != "/" {
		t.Fatalf("first use = %d to %q, want 303 to /", status, location)
	}
	if cookie == nil || !cookie.HttpOnly || cookie.SameSite != http.SameSiteStrictMode || cookie.Path != "/" {
		t.Fatalf("session cookie missing or not hardened: %+v", cookie)
	}
	token, lasting := p.lastingToken()
	if cookie.Value == lasting || cookie.Value == token || cookie.Value == codeOf(link) || len(cookie.Value) != 64 {
		t.Fatal("the session must be a random value of its own")
	}
	wantStatus(t, "signed-in request", apiOf(link), cookie.Value, http.StatusOK)
	wantStatus(t, "second use", link, "", http.StatusUnauthorized)
	wantStatus(t, "the code as a session", apiOf(link), codeOf(link), http.StatusUnauthorized)
}

// A session from a code may also change things, not only read.
func TestSignInSessionMayControl(t *testing.T) {
	p := startPage(t, nil)
	link := p.link(t, "controls", false)
	u, _ := url.Parse(link)
	req, _ := http.NewRequest(http.MethodPost, "http://"+u.Host+pathControlPause, strings.NewReader(`{"paused":true}`))
	req.AddCookie(&http.Cookie{Name: webSessionCookie, Value: signIn(t, link)})
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("pause = %d, want 200", resp.StatusCode)
	}
}

func TestSignInCodeUsedByManyAtOnce(t *testing.T) {
	p := startPage(t, nil)
	link := p.link(t, "controls", false)
	var in atomic.Int32
	var wg sync.WaitGroup
	for range 20 {
		wg.Go(func() {
			if resp, err := http.DefaultTransport.RoundTrip(mustGet(link)); err == nil {
				resp.Body.Close()
				if resp.StatusCode == http.StatusSeeOther {
					in.Add(1)
				}
			}
		})
	}
	wg.Wait()
	if in.Load() != 1 {
		t.Fatalf("%d of 20 got in with one code, want 1", in.Load())
	}
}

func mustGet(link string) *http.Request {
	req, err := http.NewRequest(http.MethodGet, link, nil)
	if err != nil {
		panic(err)
	}
	return req
}

func TestSignInCodeExpires(t *testing.T) {
	p := startPage(t, nil)
	early, late := p.link(t, "controls", false), p.link(t, "controls", false)
	p.advance(59 * time.Second)
	signIn(t, early)
	p.advance(2 * time.Second)
	wantStatus(t, "code after 61 s", late, "", http.StatusUnauthorized)
}

// A program that only looks at the link (HEAD) must not use it up.
func TestSignInCodeSurvivesHead(t *testing.T) {
	p := startPage(t, nil)
	link := p.link(t, "controls", false)
	if status, cookie, _ := send(t, http.MethodHead, link, ""); status != http.StatusUnauthorized || cookie != nil {
		t.Fatalf("HEAD = %d, cookie %v", status, cookie)
	}
	signIn(t, link)
}

func TestSignInCodeNeverLogged(t *testing.T) {
	p := startPage(t, nil)
	link := p.link(t, "controls", false)
	session := signIn(t, link)
	wantStatus(t, "signed-in request", apiOf(link), session, http.StatusOK)
	wantStatus(t, "second use", link, "", http.StatusUnauthorized)
	p.stop()
	log := p.log.String()
	if !strings.Contains(log, "local web UI listening") {
		t.Fatalf("the log was not captured: %s", log)
	}
	if strings.Contains(log, codeOf(link)) || strings.Contains(log, session) {
		t.Errorf("the log shows a code or a session: %s", log)
	}
}

func TestTraySessionEnds(t *testing.T) {
	p := startPage(t, nil)
	link := p.link(t, "controls", false)
	traySession := signIn(t, link)
	token, _ := p.lastingToken()
	tokenSession := signIn(t, strings.Replace(link, "code="+codeOf(link), "token="+token, 1))

	p.advance(7*time.Hour + 59*time.Minute)
	wantStatus(t, "tray session at 7h59m", apiOf(link), traySession, http.StatusOK)
	p.advance(2 * time.Minute)
	wantStatus(t, "tray session at 8h01m", apiOf(link), traySession, http.StatusUnauthorized)
	wantStatus(t, "token session at 8h01m", apiOf(link), tokenSession, http.StatusOK)
}

func TestPolicySessionEndsWithPolicy(t *testing.T) {
	p := startPage(t, nil)
	p.setPolicy(func(pv *PolicyView) { pv.ControlAllUsers = true })
	link := p.link(t, "controls", true)
	byPolicy := signIn(t, link)
	admin := signIn(t, p.link(t, "controls", false))
	unused := p.link(t, "controls", true)
	wantStatus(t, "session while the policy is on", apiOf(link), byPolicy, http.StatusOK)

	p.setPolicy(func(pv *PolicyView) { pv.ControlAllUsers = false })
	wantStatus(t, "session once the policy is off", apiOf(link), byPolicy, http.StatusUnauthorized)
	wantStatus(t, "code once the policy is off", unused, "", http.StatusUnauthorized)
	wantStatus(t, "administrator's session", apiOf(link), admin, http.StatusOK)

	p.setPolicy(func(pv *PolicyView) { pv.ControlAllUsers = true })
	wantStatus(t, "ended session with the policy on again", apiOf(link), byPolicy, http.StatusUnauthorized)
	wantStatus(t, "refused code with the policy on again", unused, "", http.StatusUnauthorized)
}

func TestSignInLinkGoneAfterRestart(t *testing.T) {
	p := startPage(t, nil)
	old := p.link(t, "controls", false)
	oldSession := signIn(t, p.link(t, "controls", false))

	p.setPolicy(func(pv *PolicyView) { pv.WebUIEnabled = false })
	p.waitOff(t)
	p.setPolicy(func(pv *PolicyView) { pv.WebUIEnabled = true })
	fresh := p.link(t, "controls", false)

	u, _ := url.Parse(fresh)
	wantStatus(t, "code from before the restart", "http://"+u.Host+"/?code="+codeOf(old), "", http.StatusUnauthorized)
	wantStatus(t, "session from before the restart", apiOf(fresh), oldSession, http.StatusUnauthorized)
	signIn(t, fresh)

	p.stop()
	if link, err := p.SignInLink("controls", false); !errors.Is(err, ErrPageOff) || link != "" {
		t.Errorf("after Run ended: %q, %v, want ErrPageOff", link, err)
	}
}

func TestSignInLinkBeforeRun(t *testing.T) {
	ws := testWebUI(t, DefaultWebAddr, enabledPolicyFn())
	if _, err := ws.SignInLink("controls", false); !errors.Is(err, ErrPageOff) {
		t.Fatalf("err = %v, want ErrPageOff", err)
	}
}

func TestSignInLinkPointsHome(t *testing.T) {
	local := startPage(t, nil).link(t, "controls", false)
	wide := startPage(t, func(c *WebUIConfig) { c.Addr, c.AllowRemote = "0.0.0.0:0", true }).link(t, "controls", false)
	for _, link := range []string{local, wide} {
		if !strings.HasPrefix(link, "http://127.0.0.1:") {
			t.Errorf("link = %s, want http://127.0.0.1:…", link)
		}
		signIn(t, link)
	}
}

func TestPageHost(t *testing.T) {
	for in, want := range map[string]string{
		"127.0.0.1:8686": "127.0.0.1:8686",
		"0.0.0.0:8686":   "127.0.0.1:8686",
		"[::]:8686":      "127.0.0.1:8686",
		"[::1]:8686":     "[::1]:8686", // 127.0.0.1 would not answer
	} {
		addr, err := net.ResolveTCPAddr("tcp", in)
		if err != nil {
			t.Fatal(err)
		}
		if got := pageHost(addr); got != want {
			t.Errorf("pageHost(%s) = %s, want %s", in, got, want)
		}
	}
}

func TestSignInLinkKnowsOnlyTwoTabs(t *testing.T) {
	p := startPage(t, nil)
	p.link(t, "logs", false)
	for _, tab := range []string{"", "search", "controls&x=1"} {
		if link, err := p.SignInLink(tab, false); err == nil || errors.Is(err, ErrPageOff) {
			t.Errorf("tab %q: %q, %v", tab, link, err)
		}
	}
}

// Asking again and again must not fill the memory: the oldest code goes.
func TestSignInKeepsAtMost64(t *testing.T) {
	p := startPage(t, nil)
	first := p.link(t, "controls", false)
	var last string
	for range maxSignIns {
		last = p.link(t, "controls", false)
	}
	wantStatus(t, "oldest of 65 codes", first, "", http.StatusUnauthorized)
	signIn(t, last)

	firstSession := signIn(t, p.link(t, "controls", false))
	var lastSession string
	for range maxSignIns {
		lastSession = signIn(t, p.link(t, "controls", false))
	}
	wantStatus(t, "oldest of 65 sessions", apiOf(first), firstSession, http.StatusUnauthorized)
	wantStatus(t, "newest session", apiOf(first), lastSession, http.StatusOK)
}

func TestStripTokenRemovesTheCode(t *testing.T) {
	u, _ := url.Parse("/roots?a=1&code=x&token=y")
	if got := stripToken(u); got != "/roots?a=1" {
		t.Errorf("stripToken = %s", got)
	}
}

// Every tab a link can name must be one the page can open.
func TestSignInTabsExistOnThePage(t *testing.T) {
	html, err := os.ReadFile("assets/index.html")
	if err != nil {
		t.Fatal(err)
	}
	for _, tab := range signInTabs {
		if !strings.Contains(string(html), `id="tab-`+tab+`"`) {
			t.Errorf("the page has no tab %q", tab)
		}
	}
}

// A browser signed in with the lasting token keeps that session: the tray's own
// would end after 8 hours. The code is used up all the same.
func TestSignInLinkKeepsTheLastingSession(t *testing.T) {
	p := startPage(t, nil)
	link := p.link(t, "controls", false)
	_, lasting := p.lastingToken()
	status, cookie, location := send(t, http.MethodGet, link, lasting)
	if status != http.StatusSeeOther || location != "/" || cookie != nil {
		t.Errorf("link with the lasting session = %d to %q, cookie %v, want 303 to / and no new cookie", status, location, cookie)
	}
	wantStatus(t, "second use of the code", link, "", http.StatusUnauthorized)
	wantStatus(t, "the lasting session", apiOf(link), lasting, http.StatusOK)
}

// With auth_required off everyone may read, but changing something still needs a
// session that is alive.
func TestEndedTraySessionMayOnlyRead(t *testing.T) {
	p := startPage(t, nil)
	p.setPolicy(func(pv *PolicyView) { pv.AuthRequired, pv.ControlAllUsers = false, true })
	link := p.link(t, "controls", true)
	pause := func(session string) int {
		t.Helper()
		u, _ := url.Parse(link)
		req, _ := http.NewRequest(http.MethodPost, "http://"+u.Host+pathControlPause, strings.NewReader(`{"paused":true}`))
		req.AddCookie(&http.Cookie{Name: webSessionCookie, Value: session})
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		resp.Body.Close()
		return resp.StatusCode
	}
	check := func(when, session string, want int) {
		t.Helper()
		if got := pause(session); got != want {
			t.Errorf("pause %s = %d, want %d", when, got, want)
		}
		wantStatus(t, "reading "+when, apiOf(link), session, http.StatusOK)
	}
	byPolicy := signIn(t, link)
	check("while the policy is on", byPolicy, http.StatusOK)
	p.setPolicy(func(pv *PolicyView) { pv.ControlAllUsers = false })
	check("once the policy is off", byPolicy, http.StatusUnauthorized)

	admin := signIn(t, p.link(t, "controls", false))
	check("as an administrator", admin, http.StatusOK)
	p.advance(8*time.Hour + time.Second)
	check("after 8 hours", admin, http.StatusUnauthorized)
}
