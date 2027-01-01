package localapi

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/url"
	"reflect"
	"strings"
	"testing"
)

// PermissionRow is one rule: who asks for what, under which policies and in
// which state, and the refusal code they get ("" = allowed).
type PermissionRow struct {
	Name   string
	Caller Caller
	Policy PolicyView
	State  ControlsState
	Action Action
	Code   string
	// ServerErr is what asking the server gives. Decide allows such a row, and
	// its Code comes from Do.
	ServerErr error
}

// PermissionRows is the table every way in must obey. It is exported so the
// tests in package localapi_test can run the same rows against the pipe.
var PermissionRows = permissionRows()

var (
	everyAction = []Action{ActionPause, ActionResume, ActionScan, ActionInventory, ActionPage, ActionSchedule, ActionRoots}
	scanActions = []Action{ActionPause, ActionResume, ActionScan, ActionInventory}
	pageActions = []Action{ActionPage, ActionSchedule, ActionRoots}
)

func permissionRows() []PermissionRow {
	admin, other := Caller{Admin: true}, Caller{}
	policy := func(change func(*PolicyView)) PolicyView {
		pv := allControlsPolicy()
		if change != nil {
			change(&pv)
		}
		return pv
	}
	allOn := policy(nil)
	everyone := policy(func(pv *PolicyView) { pv.ControlAllUsers = true })
	noScan := policy(func(pv *PolicyView) { pv.ScanControl = false })
	pageOff := policy(func(pv *PolicyView) { pv.WebUIEnabled = false })
	stale := policy(func(pv *PolicyView) { pv.Stale = true })
	// What a stale policy really looks like: the page is off with it.
	stalePageOff := policy(func(pv *PolicyView) { pv.Stale, pv.WebUIEnabled = true, false })
	staleEveryone := policy(func(pv *PolicyView) { pv.Stale, pv.ControlAllUsers = true, true })

	idle := ControlsState{}
	suspended := ControlsState{CentralSuspended: true}
	paused := ControlsState{LocalPaused: true}
	running := ControlsState{ScanRunning: true}
	noFolders := ControlsState{NoFolders: true}

	var rows []PermissionRow
	add := func(name string, who Caller, pv PolicyView, st ControlsState, code string, actions ...Action) {
		for _, a := range actions {
			rows = append(rows, PermissionRow{
				Name: name + "/" + string(a), Caller: who, Policy: pv, State: st, Action: a, Code: code,
			})
		}
	}
	add("administrator, all on", admin, allOn, idle, "", everyAction...)
	add("other, all on", other, allOn, idle, "administrators_only", everyAction...)
	add("other, open to everyone", other, everyone, idle, "", everyAction...)
	add("administrator, scan control off", admin, noScan, idle, "local_control_denied", scanActions...)
	add("administrator, scan control off", admin, noScan, idle, "", pageActions...)
	add("administrator, schedule control off", admin,
		policy(func(pv *PolicyView) { pv.ScheduleControl = false }), idle, "local_control_denied", ActionSchedule)
	add("administrator, roots control off", admin,
		policy(func(pv *PolicyView) { pv.RootsControl = false }), idle, "local_control_denied", ActionRoots)
	add("administrator, page off", admin, pageOff, idle, "", scanActions...)
	add("administrator, page off", admin, pageOff, idle, "web_ui_disabled", pageActions...)
	add("administrator, stale", admin, stale, idle, "policy_stale", everyAction...)
	add("administrator, stale and page off", admin, stalePageOff, idle, "policy_stale", everyAction...)
	add("other, stale but open to everyone", other, staleEveryone, idle, "policy_stale", everyAction...)
	add("administrator, suspended", admin, allOn, suspended, "central_suspended", ActionScan, ActionInventory)
	add("administrator, suspended", admin, allOn, suspended, "", ActionPause, ActionResume, ActionPage)
	add("administrator, paused", admin, allOn, paused, "scan_paused", ActionScan)
	add("administrator, paused", admin, allOn, paused, "", ActionResume, ActionInventory)
	add("administrator, running", admin, allOn, running, "scan_running", ActionScan)
	add("administrator, running", admin, allOn, running, "", ActionPause, ActionInventory)
	add("administrator, no folders", admin, allOn, noFolders, "no_folders", ActionScan)
	add("administrator, no folders", admin, allOn, noFolders, "", ActionPause, ActionInventory, ActionRoots)
	// The order: caller, then policy, then state.
	add("other, scan control off and suspended", other, noScan, suspended, "administrators_only", ActionScan)
	add("administrator, scan control off and suspended", admin, noScan, suspended, "local_control_denied", ActionScan)
	// What the server says counts last.
	for _, server := range []struct {
		name string
		err  error
		code string
	}{
		{"server refuses", errors.New("central returned 409: already queued"), "central_refused"},
		{"server gives no answer", noAnswer, "server_unreachable"},
	} {
		rows = append(rows, PermissionRow{
			Name: server.name, Caller: admin, Policy: allOn, Action: ActionInventory, Code: server.code, ServerErr: server.err,
		})
	}
	return rows
}

// noAnswer is what net/http returns when no HTTP answer came.
var noAnswer = &url.Error{
	Op: "Post", URL: "https://server.example/api", Err: errors.New("dial tcp: connection refused"),
}

var refusalStatus = map[string]int{
	"administrators_only":  http.StatusForbidden,
	"local_control_denied": http.StatusForbidden,
	"policy_stale":         http.StatusServiceUnavailable,
	"web_ui_disabled":      http.StatusServiceUnavailable,
	"central_suspended":    http.StatusConflict,
	"scan_paused":          http.StatusConflict,
	"scan_running":         http.StatusConflict,
	"no_folders":           http.StatusConflict,
	"central_refused":      http.StatusBadGateway,
	"server_unreachable":   http.StatusBadGateway,
}

func checkRefusal(t *testing.T, ref *Refusal, code string) {
	t.Helper()
	if code == "" {
		if ref != nil {
			t.Errorf("refused with %+v, want allowed", *ref)
		}
		return
	}
	if ref == nil {
		t.Errorf("allowed, want %s", code)
		return
	}
	if ref.Code != code || ref.Status != refusalStatus[code] || ref.Message == "" {
		t.Errorf("got %+v, want %d %s with a message", *ref, refusalStatus[code], code)
	}
}

func TestDecide(t *testing.T) {
	for _, row := range PermissionRows {
		t.Run(row.Name, func(t *testing.T) {
			want := row.Code
			if row.ServerErr != nil {
				want = ""
			}
			checkRefusal(t, Decide(row.Policy, row.Caller, row.Action, row.State), want)
		})
	}
}

// Every combination of person, policies and action: allowed exactly when all
// the conditions hold, so no mix of policies opens a way around the table.
func TestDecideEveryCombination(t *testing.T) {
	bools := []bool{false, true}
	for _, admin := range bools {
		for _, allUsers := range bools {
			for _, control := range bools {
				for _, page := range bools {
					for _, stale := range bools {
						for _, a := range everyAction {
							pv := PolicyView{
								ControlAllUsers: allUsers, WebUIEnabled: page, Stale: stale,
								ScanControl: control, ScheduleControl: control, RootsControl: control,
							}
							want := (admin || allUsers) && !stale
							switch a {
							case ActionPage:
								want = want && page
							case ActionSchedule, ActionRoots:
								want = want && page && control
							default:
								want = want && control
							}
							ref := Decide(pv, Caller{Admin: admin}, a, ControlsState{})
							if (ref == nil) != want {
								t.Errorf("admin=%v allUsers=%v control=%v page=%v stale=%v %s: %+v, want allowed=%v",
									admin, allUsers, control, page, stale, a, ref, want)
							}
						}
					}
				}
			}
		}
	}
}

func TestUnknownActionIsRefused(t *testing.T) {
	if Decide(allControlsPolicy(), Caller{Admin: true}, Action("format-disk"), ControlsState{}) == nil {
		t.Fatal("an unknown action was allowed")
	}
}

// actionRequest is the page's POST for an action.
func actionRequest(a Action) (path, body string) {
	switch a {
	case ActionPause:
		return pathControlPause, `{"paused":true}`
	case ActionResume:
		return pathControlPause, `{"paused":false}`
	case ActionScan:
		return pathControlScanNow, `{}`
	case ActionInventory:
		return pathControlInventoryNow, `{}`
	}
	return "", ""
}

func seamCalls(rs *recordingSeams) int { return len(rs.pausedCalls) + rs.scanNow + rs.inventoryNow }

func TestPageAndDoAgree(t *testing.T) {
	compared := 0
	for _, row := range PermissionRows {
		path, body := actionRequest(row.Action)
		if path == "" || !row.Policy.WebUIEnabled {
			continue
		}
		compared++
		t.Run(row.Name, func(t *testing.T) {
			viaDo := &recordingSeams{state: row.State, inventoryErr: row.ServerErr}
			reply, ref := viaDo.seams().Do(context.Background(), row.Policy, row.Caller, row.Action)
			checkRefusal(t, ref, row.Code)

			viaPage := &recordingSeams{state: row.State, inventoryErr: row.ServerErr}
			ws := controlWebUI(t, func() PolicyView { return row.Policy }, viaPage.seams())
			auth, _ := newWebAuth()
			h := ws.buildHandler(auth)

			if row.Code == "administrators_only" {
				// Nobody gives this person a session, so the page stops them
				// one step earlier.
				r := webReq(http.MethodPost, path, "127.0.0.1")
				rec := httptest.NewRecorder()
				h.ServeHTTP(rec, r)
				if rec.Code != http.StatusUnauthorized {
					t.Errorf("POST without a session = %d, want 401", rec.Code)
				}
			} else if rec := post(t, h, auth, path, body); ref != nil {
				got := decodeErr(t, rec)
				if rec.Code != ref.Status || got.Code != ref.Code || got.Error != ref.Message || !reflect.DeepEqual(got.Keys, ref.Keys) {
					t.Errorf("page: %d %+v, Do: %+v", rec.Code, got, *ref)
				}
			} else {
				want, _ := json.Marshal(reply)
				if rec.Code != http.StatusOK || strings.TrimSpace(rec.Body.String()) != string(want) {
					t.Errorf("page: %d %s, Do: %s", rec.Code, rec.Body, want)
				}
			}

			wantCalls := 0
			if row.Code == "" {
				wantCalls = 1
			}
			if seamCalls(viaDo) != wantCalls || seamCalls(viaPage) != wantCalls {
				t.Errorf("actions run: Do %d, page %d, want %d each", seamCalls(viaDo), seamCalls(viaPage), wantCalls)
			}
		})
	}
	if compared == 0 {
		t.Fatal("no row was compared")
	}
}

func TestDoWorksWithThePageOff(t *testing.T) {
	pv := allControlsPolicy()
	pv.WebUIEnabled = false
	for _, a := range scanActions {
		rs := &recordingSeams{}
		reply, ref := rs.seams().Do(context.Background(), pv, Caller{Admin: true}, a)
		if ref != nil || reply["ok"] != true || seamCalls(rs) != 1 {
			t.Errorf("%s: reply %v, refusal %+v, %d calls", a, reply, ref, seamCalls(rs))
		}
	}
}

// Do runs only the four actions the page and the tray share.
func TestDoRunsOnlySharedActions(t *testing.T) {
	for _, a := range append([]Action{"format-disk"}, pageActions...) {
		rs := &recordingSeams{}
		if _, ref := rs.seams().Do(context.Background(), allControlsPolicy(), Caller{Admin: true}, a); ref == nil || ref.Status != http.StatusBadRequest {
			t.Errorf("%s: %+v, want a 400", a, ref)
		}
		if seamCalls(rs) != 0 {
			t.Errorf("%s ran something", a)
		}
	}
}

func TestDoWithoutSeams(t *testing.T) {
	var none *ControlSeams
	for _, c := range []*ControlSeams{none, {}} {
		for _, a := range scanActions {
			_, ref := c.Do(context.Background(), allControlsPolicy(), Caller{Admin: true}, a)
			if ref == nil || ref.Code != "control_unavailable" || ref.Status != http.StatusServiceUnavailable {
				t.Errorf("%s: %+v, want control_unavailable", a, ref)
			}
		}
	}
}

// A state that cannot be read does not block the actions. Starting a scan then
// still fails when one is running, but nothing else is checked again. This is
// how the page always behaved.
func TestDoWhenTheStateCannotBeRead(t *testing.T) {
	for _, a := range scanActions {
		rs := &recordingSeams{}
		c := rs.seams()
		c.State = func(context.Context) (ControlsState, error) {
			return ControlsState{CentralSuspended: true, LocalPaused: true}, errors.New("disk trouble")
		}
		reply, ref := c.Do(context.Background(), allControlsPolicy(), Caller{Admin: true}, a)
		if ref != nil || seamCalls(rs) != 1 {
			t.Errorf("%s: refusal %+v, %d calls", a, ref, seamCalls(rs))
		}
		if _, ok := reply["notice"]; ok {
			t.Errorf("%s: a notice from a state that could not be read: %v", a, reply)
		}
	}
}

// The person gets a short message; the cause goes to the log.
func TestDoFailures(t *testing.T) {
	boom := errors.New("boom")
	for _, tc := range []struct {
		action  Action
		code    string
		status  int
		visible bool // the cause is part of the message
	}{
		{ActionPause, "control_write_error", 500, false},
		{ActionResume, "control_write_error", 500, false},
		{ActionScan, "control_action_error", 500, false},
		{ActionInventory, "central_refused", 502, true},
	} {
		t.Run(string(tc.action), func(t *testing.T) {
			var log bytes.Buffer
			c := &ControlSeams{
				Logger:         slog.New(slog.NewTextHandler(&log, nil)),
				SetLocalPaused: func(context.Context, bool) error { return boom },
				ScanNow:        func(context.Context) error { return boom },
				InventoryNow:   func(context.Context) (map[string]any, error) { return nil, boom },
			}
			reply, ref := c.Do(context.Background(), allControlsPolicy(), Caller{Admin: true}, tc.action)
			if ref == nil || reply != nil || ref.Code != tc.code || ref.Status != tc.status {
				t.Fatalf("reply %v, refusal %+v, want %d %s", reply, ref, tc.status, tc.code)
			}
			if strings.Contains(ref.Message, "boom") != tc.visible {
				t.Errorf("message: %s", ref.Message)
			}
			if !strings.Contains(log.String(), "boom") {
				t.Errorf("the cause is missing from the log: %s", log.String())
			}
		})
	}
}

// The person reads what went wrong, without the address of the server.
func TestInventoryWithoutAnAnswer(t *testing.T) {
	rs := &recordingSeams{inventoryErr: fmt.Errorf("asking: %w", noAnswer)}
	_, ref := rs.seams().Do(context.Background(), allControlsPolicy(), Caller{Admin: true}, ActionInventory)
	checkRefusal(t, ref, "server_unreachable")
	if want := "the server could not be reached: dial tcp: connection refused"; ref != nil && ref.Message != want {
		t.Errorf("message %q, want %q", ref.Message, want)
	}
}

// A refused caller must not cause any work, not even reading the state.
func TestDoRefusesBeforeReadingTheState(t *testing.T) {
	read := false
	c := (&recordingSeams{}).seams()
	c.State = func(context.Context) (ControlsState, error) { read = true; return ControlsState{}, nil }
	if _, ref := c.Do(context.Background(), allControlsPolicy(), Caller{}, ActionScan); ref == nil || read {
		t.Fatalf("refusal %+v, state read: %v", ref, read)
	}
}

// The log tells the tray from the page, for what worked and what did not.
func TestDoLogsWhereItCameFrom(t *testing.T) {
	for _, fail := range []error{nil, errors.New("boom")} {
		for _, a := range scanActions {
			var log bytes.Buffer
			c := &ControlSeams{
				Logger:         slog.New(slog.NewTextHandler(&log, nil)),
				SetLocalPaused: func(context.Context, bool) error { return fail },
				ScanNow: func(ctx context.Context) error {
					if got := Origin(ctx); got != "tray icon" {
						t.Errorf("the seam hears %q", got)
					}
					return fail
				},
				InventoryNow: func(context.Context) (map[string]any, error) { return nil, fail },
			}
			_, _ = c.Do(WithOrigin(context.Background(), "tray icon"), allControlsPolicy(), Caller{Admin: true}, a)
			if strings.Count(log.String(), `from="tray icon"`) != 1 {
				t.Errorf("%s, error %v: %s", a, fail, log.String())
			}
		}
	}
}

// Without a logger of their own the controls use the page's.
func TestPageLogsControlsToItsOwnLogger(t *testing.T) {
	var log bytes.Buffer
	seams := (&recordingSeams{}).seams()
	ws, err := NewWebUI(WebUIConfig{
		Policy: allControlsPolicy, Controls: seams, Logger: slog.New(slog.NewTextHandler(&log, nil)),
	})
	if err != nil {
		t.Fatal(err)
	}
	auth, _ := newWebAuth()
	if rec := post(t, ws.buildHandler(auth), auth, pathControlScanNow, `{}`); rec.Code != http.StatusOK {
		t.Fatalf("scan = %d %s", rec.Code, rec.Body)
	}
	if !strings.Contains(log.String(), `from="local page"`) {
		t.Errorf("log: %s", log.String())
	}
	if seams.Logger != nil {
		t.Error("the caller's seams were changed")
	}
}
