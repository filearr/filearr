package localapi

// decide.go holds the rules for who may do what on this machine, and the
// actions that the local web page and the tray icon share. Every way in asks
// here, so the two can never disagree.

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/url"
)

// Action is something a person at the PC can ask the agent for.
type Action string

const (
	ActionPause     Action = "pause"
	ActionResume    Action = "resume"
	ActionScan      Action = "scan"
	ActionInventory Action = "inventory"
	// The next three exist only on the page, so they need the page to be on.
	ActionPage     Action = "page" // open the page signed in
	ActionSchedule Action = "schedule"
	ActionRoots    Action = "roots"
)

// Caller is the person asking. The way in fills it from what it has proved
// itself (a session, the operating system), never from what the caller says.
type Caller struct{ Admin bool }

type originKey struct{}

// WithOrigin notes in ctx where an action comes from, for the log: the local
// page or the tray icon. It must not name a person.
func WithOrigin(ctx context.Context, origin string) context.Context {
	return context.WithValue(ctx, originKey{}, origin)
}

// Origin is what WithOrigin noted, "unknown" when nothing did.
func Origin(ctx context.Context) string {
	if origin, ok := ctx.Value(originKey{}).(string); ok {
		return origin
	}
	return "unknown"
}

// Refusal is why an action does not happen. Status is the HTTP status the page
// answers with.
type Refusal struct {
	Status        int
	Code, Message string
	Keys          []string // the policy keys that decide it, if any
}

// Error makes a refusal an error for clients, which get it over the pipe.
func (r *Refusal) Error() string { return r.Message }

// Decide returns nil when who may do a now. It looks at the caller first, then
// the policy, then the state, so a caller without rights learns nothing about
// either.
func Decide(pv PolicyView, who Caller, a Action, st ControlsState) *Refusal {
	if !who.Admin && !pv.ControlAllUsers {
		return &Refusal{
			Status: http.StatusForbidden, Code: "administrators_only",
			Message: "only administrators of this computer may do this",
		}
	}
	// A page that is off because the policy is stale reports the staleness: that
	// is what has to be solved.
	if pv.Stale {
		return &Refusal{
			Status: http.StatusServiceUnavailable, Code: "policy_stale",
			Message: "the agent has not reached the server for too long, so its stored policy no longer allows changes",
		}
	}

	needsPage, allowed, key := false, false, ""
	switch a {
	case ActionPause, ActionResume, ActionScan, ActionInventory:
		allowed, key = pv.ScanControl, "local_scan_control"
	case ActionPage:
		needsPage, allowed = true, true
	case ActionSchedule:
		needsPage, allowed, key = true, pv.ScheduleControl, "local_schedule_control"
	case ActionRoots:
		needsPage, allowed, key = true, pv.RootsControl, "local_roots_control"
	default:
		return unknownAction(a)
	}
	if needsPage && !pv.WebUIEnabled {
		return pageDisabled()
	}
	if !allowed {
		return &Refusal{
			Status: http.StatusForbidden, Code: "local_control_denied",
			Message: "central policy does not allow this change from the local UI (" + key + " is off)",
			Keys:    []string{key},
		}
	}

	if (a == ActionScan || a == ActionInventory) && st.CentralSuspended {
		return &Refusal{
			Status: http.StatusConflict, Code: "central_suspended",
			Message: "this agent is suspended by central; resume it from the console first",
		}
	}
	// A pause is a standing instruction, not a mood: honour it here too, so
	// "pause" cannot be worked around by pressing "scan now".
	if a == ActionScan && st.LocalPaused {
		return &Refusal{
			Status: http.StatusConflict, Code: "scan_paused",
			Message: "scanning is paused locally; resume before triggering a scan",
		}
	}
	if a == ActionScan && st.ScanRunning {
		return &Refusal{Status: http.StatusConflict, Code: "scan_running", Message: "a scan is already running"}
	}
	if a == ActionScan && st.NoFolders {
		return &Refusal{Status: http.StatusConflict, Code: "no_folders", Message: "no folders are set up to scan"}
	}
	return nil
}

func unknownAction(a Action) *Refusal {
	return &Refusal{Status: http.StatusBadRequest, Code: "bad_request", Message: "unknown action: " + string(a)}
}

func pageDisabled() *Refusal {
	return &Refusal{Status: http.StatusServiceUnavailable, Code: "web_ui_disabled", Message: "web UI disabled by policy"}
}

func unavailable(message string) *Refusal {
	return &Refusal{Status: http.StatusServiceUnavailable, Code: "control_unavailable", Message: message}
}

// Do decides, then runs one of pause, resume, scan and inventory. The result is
// the page's JSON reply. Causes of a failure go to the Logger.
func (c *ControlSeams) Do(ctx context.Context, pv PolicyView, who Caller, a Action) (map[string]any, *Refusal) {
	// Caller and policy come first: a refused caller causes no work at all.
	if ref := Decide(pv, who, a, ControlsState{}); ref != nil {
		return nil, ref
	}
	if c == nil {
		return nil, unavailable("local controls are not available on this agent")
	}
	switch a {
	case ActionPause, ActionResume:
		return c.setPaused(ctx, a == ActionPause)
	case ActionScan:
		if c.ScanNow == nil {
			return nil, unavailable("scan trigger is not available on this agent")
		}
	case ActionInventory:
		if c.InventoryNow == nil {
			return nil, unavailable("inventory trigger is not available on this agent")
		}
	default:
		return nil, unknownAction(a)
	}

	// A state that cannot be read does not block the action. ScanNow itself
	// refuses only while a scan is running.
	if st, err := c.state(ctx); err == nil {
		if ref := Decide(pv, who, a, st); ref != nil {
			return nil, ref
		}
	}
	if a == ActionScan {
		return c.scan(ctx)
	}
	return c.inventory(ctx)
}

// setPaused sets or clears the LOCAL scan pause.
//
// Composition with central's suspend: both gate the scheduler and scanning runs
// only when NEITHER is set. Clearing the local pause therefore does NOT resume
// an agent central suspended — and the reply says so explicitly
// (still_paused_by_central), because a resume that appears to succeed while the
// agent stays paused is the most confusing possible outcome.
func (c *ControlSeams) setPaused(ctx context.Context, paused bool) (map[string]any, *Refusal) {
	if c.SetLocalPaused == nil {
		return nil, unavailable("pause is not available on this agent")
	}
	if err := c.SetLocalPaused(ctx, paused); err != nil {
		c.logger().Error("local controls: pause failed", "from", Origin(ctx), "paused", paused, "err", err)
		return nil, &Refusal{
			Status: http.StatusInternalServerError, Code: "control_write_error",
			Message: "could not persist the pause state",
		}
	}
	c.logger().Info("local controls: scan pause changed", "from", Origin(ctx), "paused", paused)
	out := map[string]any{"ok": true, "local_paused": paused}
	if !paused {
		// Report the surviving central hold rather than implying a full resume.
		if st, err := c.state(ctx); err == nil && st.CentralSuspended {
			out["still_paused_by_central"] = true
			out["notice"] = "this agent is suspended by central; scanning stays paused until it is resumed from the console"
		}
	}
	return out, nil
}

func (c *ControlSeams) scan(ctx context.Context) (map[string]any, *Refusal) {
	if err := c.ScanNow(ctx); err != nil {
		c.logger().Error("local controls: scan trigger failed", "from", Origin(ctx), "err", err)
		return nil, &Refusal{
			Status: http.StatusInternalServerError, Code: "control_action_error", Message: "could not start a scan",
		}
	}
	c.logger().Info("local controls: scan triggered", "from", Origin(ctx))
	return map[string]any{"ok": true, "started": true}, nil
}

func (c *ControlSeams) inventory(ctx context.Context) (map[string]any, *Refusal) {
	queued, err := c.InventoryNow(ctx)
	if err != nil {
		c.logger().Warn("local controls: inventory request refused or failed", "from", Origin(ctx), "err", err)
		// The reason surfaces verbatim: the operator standing at this machine
		// needs it, not a generic failure. net/http returns a *url.Error when
		// no HTTP answer came; its own text would add the server's address.
		var noAnswer *url.Error
		if errors.As(err, &noAnswer) {
			return nil, &Refusal{
				Status: http.StatusBadGateway, Code: "server_unreachable",
				Message: "the server could not be reached: " + noAnswer.Err.Error(),
			}
		}
		// Central's own refusals: already queued, nothing configured.
		return nil, &Refusal{
			Status: http.StatusBadGateway, Code: "central_refused",
			Message: "central did not queue the inventory run: " + err.Error(),
		}
	}
	c.logger().Info("local controls: inventory run requested", "from", Origin(ctx))
	out := map[string]any{"ok": true, "queued": true}
	if id, ok := queued["id"]; ok {
		out["command_id"] = id
	}
	return out, nil
}

// state fetches the live snapshot, tolerating an unwired seam.
func (c *ControlSeams) state(ctx context.Context) (ControlsState, error) {
	if c == nil || c.State == nil {
		return ControlsState{}, nil
	}
	return c.State(ctx)
}

func (c *ControlSeams) logger() *slog.Logger {
	if c.Logger == nil {
		return slog.New(slog.NewTextHandler(io.Discard, nil))
	}
	return c.Logger
}
