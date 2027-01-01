package localapi

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

// What the tests in package localapi_test need from this package's own tests.
// They are outside because they use package tray, which imports this one.
// The rows themselves are PermissionRows in decide_test.go.

// RecordedControls returns controls for the row that only count what they ran.
func RecordedControls(row PermissionRow) (c *ControlSeams, ran func() int) {
	rs := &recordingSeams{state: row.State, inventoryErr: row.ServerErr}
	return rs.seams(), func() int { return seamCalls(rs) + len(rs.schedule) + len(rs.removeRoot) }
}

// AskPage sends the row's action to the local page. Only someone who may sign
// in has a session. ok is false for ActionPage, which is no request there.
func AskPage(t *testing.T, row PermissionRow) (status int, code string, ran int, ok bool) {
	t.Helper()
	path, body := actionRequest(row.Action)
	switch row.Action {
	case ActionPage:
		return 0, "", 0, false
	case ActionSchedule:
		path, body = pathControlSchedule, `{"scan_on_start":true}`
	case ActionRoots:
		path, body = pathControlRoots, `{"action":"remove","path":"/media"}`
	}
	controls, count := RecordedControls(row)
	ws := controlWebUI(t, func() PolicyView { return row.Policy }, controls)
	auth, err := newWebAuth()
	if err != nil {
		t.Fatal(err)
	}
	h := ws.buildHandler(auth)
	var rec *httptest.ResponseRecorder
	if row.Caller.Admin || row.Policy.ControlAllUsers {
		rec = post(t, h, auth, path, body)
	} else {
		r := httptest.NewRequest(http.MethodPost, path, strings.NewReader(body))
		r.Host = "127.0.0.1"
		rec = httptest.NewRecorder()
		h.ServeHTTP(rec, r)
	}
	if rec.Code != http.StatusOK {
		code = decodeErr(t, rec).Code
	}
	return rec.Code, code, count(), true
}

// StartPage runs the page under pv, with a sign-in needed, and waits until it
// listens. With the page off in pv it returns a page that does not listen.
func StartPage(t *testing.T, pv PolicyView) *WebUIServer {
	t.Helper()
	pv.AuthRequired = true
	p := startPage(t, nil)
	p.setPolicy(func(live *PolicyView) { *live = pv })
	eventuallyListens(t, p, pv.WebUIEnabled)
	return p.WebUIServer
}

func eventuallyListens(t *testing.T, p *signInPage, want bool) {
	t.Helper()
	for deadline := time.Now().Add(3 * time.Second); ; time.Sleep(5 * time.Millisecond) {
		p.liveMu.Lock()
		live := p.live != nil
		p.liveMu.Unlock()
		if live == want {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("the page listens: %v, want %v", live, want)
		}
	}
}

// OpensSignedIn reports whether a sign-in link gives a session.
func OpensSignedIn(t *testing.T, link string) bool {
	t.Helper()
	status, cookie, _ := send(t, http.MethodGet, link, "")
	return status == http.StatusSeeOther && cookie != nil
}
