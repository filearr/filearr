package localapi

import (
	"bytes"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// The sign-in link goes to the log on purpose: reading the log file is how the
// operator gets in. The Logs tab must not repeat it, because with
// auth_required=false that tab is readable without signing in, and the link
// signs in for the scan controls.
func TestLogsHideTheSignInToken(t *testing.T) {
	for _, authRequired := range []bool{true, false} {
		ws := testWebUI(t, DefaultWebAddr, func() PolicyView {
			return PolicyView{WebUIEnabled: true, AuthRequired: authRequired}
		})
		auth, _ := newWebAuth()
		var log bytes.Buffer
		ws.log = slog.New(slog.NewTextHandler(&log, nil))
		ws.announce("127.0.0.1:8686", auth)
		if !strings.Contains(log.String(), auth.token) {
			t.Fatal("the log itself must keep the link, or nobody can sign in")
		}

		source := []string{strings.TrimSpace(log.String()), "time=x msg=scan files=3"}
		before := source[0]
		ws.cfg.LogsFn = func(int) []string { return source }

		req := webReq("GET", "/api/logs", "127.0.0.1")
		if authRequired {
			req.AddCookie(&http.Cookie{Name: webSessionCookie, Value: auth.session})
		}
		rec := httptest.NewRecorder()
		ws.buildHandler(auth).ServeHTTP(rec, req)
		var got struct{ Lines []string }
		if err := json.Unmarshal(rec.Body.Bytes(), &got); err != nil || len(got.Lines) != 2 {
			t.Fatalf("auth_required=%v: %d %s", authRequired, rec.Code, rec.Body)
		}
		if strings.Contains(rec.Body.String(), auth.token) {
			t.Errorf("auth_required=%v: the Logs tab shows the sign-in token: %s", authRequired, got.Lines[0])
		}
		if !strings.Contains(got.Lines[0], "http://127.0.0.1:8686/?token=(hidden)") {
			t.Errorf("the rest of the line should stay readable: %s", got.Lines[0])
		}
		if got.Lines[1] != source[1] {
			t.Errorf("an ordinary line changed: %s", got.Lines[1])
		}
		if source[0] != before {
			t.Error("the source lines were changed in place")
		}
	}
}
