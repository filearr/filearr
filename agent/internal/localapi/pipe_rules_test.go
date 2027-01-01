package localapi_test

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/filearr/filearr/agent/internal/localapi"
	"github.com/filearr/filearr/agent/internal/tray"
)

// rowBackend answers the pipe with this package's rules, actions and links.
type rowBackend struct {
	row      localapi.PermissionRow
	controls *localapi.ControlSeams
	page     *localapi.WebUIServer
}

func (b *rowBackend) Status(localapi.Caller) tray.Status { return tray.Status{} }

func (b *rowBackend) Do(ctx context.Context, who localapi.Caller, a localapi.Action) (string, *localapi.Refusal) {
	_, ref := b.controls.Do(ctx, b.row.Policy, who, a)
	return "", ref
}

func (b *rowBackend) PageLink(who localapi.Caller, tab string) (string, *localapi.Refusal) {
	if ref := localapi.Decide(b.row.Policy, who, localapi.ActionPage, localapi.ControlsState{}); ref != nil {
		return "", ref
	}
	link, err := b.page.SignInLink(tab, !who.Admin)
	if err != nil {
		return "", &localapi.Refusal{Status: http.StatusServiceUnavailable, Code: "no_link", Message: err.Error()}
	}
	return link, nil
}

// pipeRequest is the pipe's request for an action. Schedule and folders are
// changed on the page only.
func pipeRequest(a localapi.Action) (path, body string, ok bool) {
	switch a {
	case localapi.ActionPause:
		return "/pause", `{"paused":true}`, true
	case localapi.ActionResume:
		return "/pause", `{"paused":false}`, true
	case localapi.ActionScan:
		return "/scan", "", true
	case localapi.ActionInventory:
		return "/inventory", "", true
	case localapi.ActionPage:
		return "/page", `{"tab":"controls"}`, true
	}
	return "/" + string(a), "{}", false
}

// Every rule holds on the page and on the pipe.
func TestPageAndPipeObeyTheRules(t *testing.T) {
	for _, row := range localapi.PermissionRows {
		t.Run(row.Name, func(t *testing.T) {
			if status, code, ran, ok := localapi.AskPage(t, row); ok {
				want := row.Code
				switch {
				case want == "administrators_only":
					want = "unauthorized" // no session, so the page stops them one step earlier
				case !row.Policy.WebUIEnabled:
					want = "web_ui_disabled" // nothing works on a page that is off
				}
				check(t, "page", want, status, code, ran)
			}

			b := &rowBackend{row: row}
			controls, count := localapi.RecordedControls(row.State)
			b.controls = controls
			path, body, onPipe := pipeRequest(row.Action)
			if row.Action == localapi.ActionPage {
				b.page = localapi.StartPage(t, row.Policy)
			}
			h := tray.Handler(b, func(*http.Request) (localapi.Caller, error) { return row.Caller, nil })
			rec := httptest.NewRecorder()
			h.ServeHTTP(rec, httptest.NewRequest(http.MethodPost, path, strings.NewReader(body)))
			var reply struct{ Code, Link string }
			if err := json.Unmarshal(rec.Body.Bytes(), &reply); err != nil {
				t.Fatalf("pipe: %d %s", rec.Code, rec.Body)
			}
			ran := count()
			if !onPipe {
				if rec.Code != http.StatusNotFound || ran != 0 {
					t.Errorf("pipe: %d, %d actions, want 404 and none", rec.Code, ran)
				}
				return
			}
			if row.Action == localapi.ActionPage && rec.Code == http.StatusOK && localapi.OpensSignedIn(t, reply.Link) {
				ran++
			}
			check(t, "pipe", row.Code, rec.Code, reply.Code, ran)
		})
	}
}

// check wants the action done once when code is "", and refused otherwise.
func check(t *testing.T, way, want string, status int, code string, ran int) {
	t.Helper()
	wantRan := 0
	if want == "" {
		wantRan = 1
	}
	if code != want || (status == http.StatusOK) != (want == "") || ran != wantRan {
		t.Errorf("%s: %d %q, %d actions, want code %q and %d", way, status, code, ran, want, wantRan)
	}
}
