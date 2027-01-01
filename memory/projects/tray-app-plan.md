# Tray Icon for Windows Agents: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A tray icon on every Windows agent PC that shows status and, where the policies allow it, starts scans, pauses, runs an inventory and opens the local page already signed in.

**Architecture:** The Windows service starts `filearr-agent.exe tray` in every signed-in session and serves a new named pipe. The pipe and the local page share one permission function and one set of actions. The tray only draws what the service reports; it reads no files and no settings.

**Tech Stack:** Go 1.26, `github.com/Microsoft/go-winio` v0.6.2 (present), `golang.org/x/sys/windows` (present), `fyne.io/systray` **v1.12.2** (new, Apache-2.0, released 2026-06-09), Python/Pydantic policy schema, Svelte console.

**Spec:** `memory/projects/tray-app.md`

## Global Constraints

- Must build with `CGO_ENABLED=0` for windows/amd64, linux/amd64 and darwin/arm64. Windows-only code sits in `_windows.go` files, each with an `_other.go` stub where shared code calls it.
- New policies, section *Local surface*: `tray_enabled` default **on**; `local_control_all_users` default **off**.
- Menu wording exactly as in the spec. Greyed items end with the reason in brackets: `Scan now (managed by server)`.
- Status refresh 10 s; attention at 3 failures in a row on any of the channels `policy`, `commands`, `replication`; sign-in code 60 s, once; tray session 8 h; at most 3 restarts in 10 min; `tray_enabled` obeyed within a minute.
- No failure in this feature may stop the daemon: log it and go on. Recover from panics in the goroutines it adds.
- The lasting token, sign-in codes and session values never reach the tray's menu text or any log.
- No "central" in text a person sees at the PC: say "server".
- No private host names in code, tests or documents.
- Go files stay `gofmt`-clean; do not reformat files that are not touched.

## Review Focus

- An administrator under UAC has a reduced token in which the Administrators group is "deny only" → still recognised as administrator (Task 5, `TestCallerReducedAdministrator`).
- A program run by an ordinary user creates the pipe before the service does → the tray refuses to talk to it, the service logs that the name is taken and tries again (Task 5, `TestClientRefusesForeignPipe`, `TestServeRetriesTakenName`).
- The service restarts or updates while "Hide until next sign-in" is active → the icon stays hidden for that sign-in (Task 7, `TestHiddenSurvivesRestart`).
- A scan was killed and left "running" in `scan-status.json` → the tray stops saying "Scanning" (Task 3, `TestStatusIgnoresAbandonedScan`).
- Explorer restarts (common after Windows updates) → the icon returns by itself. `systray` handles `TaskbarCreated`; on the by-hand list in Task 8.

## Files

| File | Purpose |
| --- | --- |
| `agent/internal/localapi/decide.go` | who may do what; the actions the page and the pipe share |
| `agent/internal/localapi/signin.go` | one-time codes and tray sessions |
| `agent/internal/tray/wire.go` | status and reply types, pipe name, exit codes |
| `agent/internal/tray/menu.go` | status to menu text and icon, no Windows calls |
| `agent/internal/tray/server.go`, `client.go` | the five requests |
| `agent/internal/tray/pipe_windows.go` | listen, dial, who is calling, who owns the pipe |
| `agent/internal/tray/icons/` | four `.ico` files and the script that draws them |
| `agent/internal/tray/run_windows.go` | the visible icon and menu |
| `agent/internal/traysup/supervisor.go`, `launch_windows.go` | one tray per session |
| `agent/cmd/filearr-agent/traycmd.go` (+ `_windows`, `_other`) | command, status, wiring |

---

### Task 1: The two policies

**Files:** Modify `backend/filearr/policy.py`, `frontend/src/lib/agentPolicyDoc.ts`, `agent/internal/config/policy.go`, `agent/internal/localapi/server.go` (PolicyView), `agent/cmd/filearr-agent/localapi.go`, `docs-site/agents.md` (policy table). Test `backend/tests/test_agent_local_controls.py`, `frontend/tests/agentPolicyDoc.node.test.ts`, `agent/internal/config/localsettings_test.go`.

**Produces:** Go `Policy.TrayEnabledValue() bool`, `Policy.LocalControlAllUsersValue() bool`; the fields `TrayEnabled`, `ControlAllUsers` on `LocalSurface` and `PolicyView`. `loadPolicyView` on an agent without a cached policy returns `TrayEnabled: true`.

- [ ] **Step 1: Failing tests.** Add both keys to the parametrised `test_local_control_keys_must_be_boolean`; add them to the sorted key list in "local-control keys live in the Local access section"; in Go:

```go
func TestTrayPolicyDefaults(t *testing.T) {
	var none Policy
	if !none.TrayEnabledValue() || none.LocalControlAllUsersValue() {
		t.Fatal("absent keys: the tray is on, control for everyone is off")
	}
	p, err := ParsePolicy([]byte(`{"tray_enabled":false,"local_control_all_users":true}`))
	if err != nil || p.TrayEnabledValue() || !p.LocalControlAllUsersValue() {
		t.Fatalf("set keys not honoured: %+v %v", p, err)
	}
}
```

- [ ] **Step 2:** Run the three test files. Expected: FAIL (422 not raised, key list differs, undefined methods).
- [ ] **Step 3: Implement.** `bool | None = None` in Python, `*bool` in Go. Console labels "Show the tray icon (Windows)" with fallback "on", and "Everyone at the PC may use the local controls" with fallback "off — Windows administrators only" and a hint that it never widens the other policies.
- [ ] **Step 4:** Run them again. Expected: PASS. **Step 5:** Commit `agent policies: tray icon and local control for everyone`.

### Task 2: One permission function, shared actions, one-time sign-in

**Files:** Create `agent/internal/localapi/decide.go`, `signin.go`, `decide_test.go`, `signin_test.go`. Modify `webcontrol.go`, `webui.go`, `assets/app.js`.

**Produces:**

```go
type Action string // "pause", "resume", "scan", "inventory", "page", "schedule", "roots"
type Caller struct{ Admin bool }
type Refusal struct { Status int; Code, Message string; Keys []string }

// nil = allowed. Order: caller, policy, state.
func Decide(pv PolicyView, who Caller, a Action, st ControlsState) *Refusal

// Decides, then runs one of pause, resume, scan, inventory. The result is the page's JSON reply.
func (c *ControlSeams) Do(ctx context.Context, pv PolicyView, who Caller, a Action) (map[string]any, *Refusal)

// tab is "controls" or "logs". byPolicy: let in only through local_control_all_users.
// Error ErrPageOff when the page is not listening.
func (ws *WebUIServer) SignInLink(tab string, byPolicy bool) (string, error)
```

Codes: existing `local_control_denied`, `central_suspended`, `scan_paused`, `scan_running`, `web_ui_disabled`; new `administrators_only` (403), `policy_stale` (503).

- [ ] **Step 1: Failing test for the rules.** `TestDecide` is a table over caller {administrator, other} × `ControlAllUsers` × `ScanControl` × `WebUIEnabled` × `Stale` × action, with these fixed rows:

| caller | policies | action | code |
| --- | --- | --- | --- |
| other | all on, `ControlAllUsers` off | every action | `administrators_only` |
| other | all on, `ControlAllUsers` on | every action | allowed |
| administrator | `ScanControl` off | pause, resume, scan, inventory | `local_control_denied` |
| administrator | `ScanControl` on, page off | scan | allowed |
| administrator | page off | page | `web_ui_disabled` |
| administrator | `Stale` | scan | `policy_stale` |
| administrator | suspended by server | scan, inventory | `central_suspended` |
| administrator | paused / running | scan | `scan_paused` / `scan_running` |

`TestPageAndDoAgree`: for every row that involves scan, pause or inventory with the page on, the POST to the page gives the same code as `Do`.

- [ ] **Step 2: Failing tests for signing in** (clock injected through `WebUIConfig.Now`):

```go
TestSignInCodeWorksOnce        // first GET 303 + cookie, second GET 401
TestSignInCodeExpires          // after 61 s: 401
TestSignInCodeNeverLogged      // log buffer contains neither code nor session value
TestTraySessionEnds            // valid at 7h59m, 401 at 8h01m; a token session is still valid
TestPolicySessionEndsWithPolicy// byPolicy session: 401 on the next request once ControlAllUsers is off
TestSignInLinkGoneAfterRestart // a link from the previous listener is refused
TestSignInLinkPointsHome       // starts with http://127.0.0.1:, also when bound to 0.0.0.0
```

- [ ] **Step 3:** `go test ./internal/localapi`. Expected: FAIL, undefined `Decide`, `SignInLink`.
- [ ] **Step 4: Implement.** Handlers call `Decide`/`Do` and keep their present replies; a page request counts as `Caller{Admin: true}` because its session already proved that. The store lives in `webAuth`, one per listener, behind a mutex, at most 64 live codes and sessions (oldest dropped). The link is `/?code=<64 hex>#controls`; `stripToken` also removes `code`. `authGate` and `mutationGate` both use one `validSession(r)`. `app.js` opens the tab named in the hash and clears the hash.
- [ ] **Step 5:** `go test ./internal/localapi`. Expected: PASS, with the existing `webcontrol_test.go` and `webui_test.go` unchanged. **Step 6:** Commit.

### Task 3: What the service reports

**Files:** Create `agent/internal/tray/wire.go`, `agent/cmd/filearr-agent/traycmd.go`, `traycmd_test.go`. Modify `agent/internal/schedule/cron.go`, `agent/cmd/filearr-agent/scansched.go`, `syncstate.go`.

**Produces:**

```go
func (c *Cron) Next(after time.Time) (time.Time, bool) // false: no match within 5 years

type Status struct {
	Host        string
	LastContact time.Time         // zero: none since the service started
	Channels    map[string]Channel // "policy", "commands", "replication"
	Maintenance, Suspended, Paused, ScanRunning bool
	ScanRoot string; ScanSeen int  // only while running and known
	LastScanEnd time.Time; LastScanResult string // "finished", "stopped", "failed", "" = never
	NextScan time.Time; OnStartOnly bool // zero and false: no schedule
	Refused  map[string]string     // action -> code from Decide, for this caller
}
type Channel struct { Failures int; Class string } // Class as in classifySyncError

func trayStatus(dataDir string, ops *opState, pv localapi.PolicyView, who localapi.Caller, now time.Time) tray.Status
```

- [ ] **Step 1: Failing tests.** `TestCronNext`: `0 22 * * *` after 21:59 → 22:00 the same day, after 22:00 → next day; `0 0 29 2 *` finds the next leap day; `0 0 31 2 *` → false; the result always satisfies `Matches`. `TestStatus…` from files in a temp dir: running scan gives root and count; a manual scan (status file says running, `scanInFlight` false, updated 1 min ago) counts as running; `TestStatusIgnoresAbandonedScan` (updated 11 min ago) does not; last scan is the newest `finished_at` in `scan-roots.json`; cron and interval both set → the earlier; `Refused` equals `Decide` for each of pause, resume, scan, inventory, page. `TestStatusHasNoSecrets`: the JSON holds only the field names above.
- [ ] **Step 2:** Run. Expected: FAIL, undefined.
- [ ] **Step 3: Implement.** `Next` skips whole days whose date does not match. The scheduler publishes its interval start in a package-level atomic (`schedBase`), so the shown time is the one it will use. `syncTracker` gets `contact() (time.Time, map[string]tray.Channel)`.
- [ ] **Step 4:** Run. Expected: PASS. **Step 5:** Commit.

### Task 4: Menu text and icon

**Files:** Create `agent/internal/tray/menu.go`, `menu_test.go`, `icons/{normal,scanning,paused,attention}.ico`, `icons/make.py`.

**Produces:** `func Render(st *Status, now time.Time, notice string) Menu` (`st == nil`: the service does not answer).

```go
type Icon int // Normal, Scanning, Paused, Attention
type Item struct { ID, Text string; Enabled bool } // ID "scan", "pause", "resume", "inventory", "settings", "logs", "hide"
type Menu struct { Icon Icon; Lines [4]string; Items []Item; Tooltip string } // tooltip at most 127 characters
```

- [ ] **Step 1: Failing test** `TestRender`, one row per state, asserting the exact text:

| state | text | icon |
| --- | --- | --- |
| contact 2 min ago | `Connected, last check-in 2 min ago` | Normal |
| no contact yet, no failures | `Connecting to the server` | Normal |
| commands failed 3×, `unreachable` | `Server not reachable, last check-in 2 h ago` | Attention |
| 3×, `overloaded` / `maintenance` / `auth` | `Server is busy…` / `Server is in maintenance…` / `Server refuses this agent…` | Attention |
| only replication failed 3× | `Connected, but file changes are not being sent` | Attention |
| only policy failed 3× | `Connected, but settings are not being received` | Attention |
| 2 failures | as connected | Normal |
| scanning | `Scanning D:\media, 12,480 files so far` | Scanning |
| paused while scanning | `Paused, current scan is finishing` | Scanning |
| paused | `Scanning is paused` | Paused |
| suspended | `Suspended by the server` + pause item greyed, no resume | Paused |
| never scanned / finished / failed | `Never scanned` / `Last scan finished today 04:05` / `Last scan failed today 04:05` | Normal |
| next scan | `Next scan: today 22:00`, `No schedule`, `Next scan: when the agent starts`, on hold: `Next scan: after resuming` | |
| service silent | `The Filearr service is not answering`, only Hide usable | Attention |

Also: attention wins over scanning; each refusal code gives its bracket text (`managed by server`, `administrators only`, `local page is turned off`, `no contact with the server for too long`, `suspended by the server`, `paused`, `scan is running`); `notice` (result of an action) replaces the scan line; a 300-character folder is shortened in the middle.
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3: Implement** `Render`, and draw the icons from `frontend/public/favicon.svg` at 16, 20, 24, 32 and 48 px: plain mark; mark with moving-arrow badge; with two bars; with a triangle. Each has a light outline so it shows on light and dark taskbars. A test checks that all four embed, parse as ICO and hold the five sizes.
- [ ] **Step 4:** Run. Expected: PASS; look at the icons at 16 px on white and black. **Step 5:** Commit.

### Task 5: The pipe

**Files:** Create `agent/internal/tray/server.go`, `client.go`, `server_test.go`, `pipe_windows.go`, `pipe_windows_test.go`, `pipe_other.go`.

**Produces:**

```go
const PipeName = `\\.\pipe\filearr-agent-tray`
type Backend interface {
	Status(who localapi.Caller) Status
	Do(ctx context.Context, who localapi.Caller, a localapi.Action) (string, *localapi.Refusal) // text for the notice
	PageLink(who localapi.Caller, tab string) (string, *localapi.Refusal)
}
func Handler(b Backend, who func(*http.Request) (localapi.Caller, error)) http.Handler
func Serve(ctx context.Context, name string, b Backend, log *slog.Logger) error // retries every 30 s
func NewClient(name, ownerSID string) *Client // Status, Do, PageLink; 5 s timeout
```

Requests: `GET /status`, `POST /pause` `{"paused":bool}`, `POST /scan`, `POST /inventory`, `POST /page` `{"tab":"controls"|"logs"}`. Bodies at most 4 KiB, unknown fields refused, anything else 404/405.

- [ ] **Step 1: Failing portable tests** with a fake backend over `httptest`: each request reaches the right action once; a caller that cannot be identified gets 403 and the backend is not called; `/page` with another tab is 400; an unknown field is 400. Add the page column to the Task 2 rule table: every row now runs against page and pipe.
- [ ] **Step 2: Failing Windows tests:** `TestPipeRights` (the descriptor holds exactly the entries below), `TestCallerReducedAdministrator` (a token made with `CreateRestrictedToken` that marks Administrators deny-only → `Admin: true`), `TestCallerOrdinaryUser` (no such group → false), `TestClientRefusesForeignPipe` (owner is not the expected SID → error, no request sent), `TestServeRetriesTakenName`, `TestClientCannotCreateInstance`.
- [ ] **Step 3:** `go test ./internal/tray` and `GOOS=windows go vet ./internal/tray`. Expected: FAIL.
- [ ] **Step 4: Implement.** These points are fixed, because the obvious way is wrong:
  - Descriptor `O:SYD:P(D;;GA;;;NU)(A;;GA;;;SY)(A;;0x12019b;;;IU)`. `0x12019b` is read and write **without** the right to create another instance of the pipe; `GRGW` would include it. go-winio already refuses remote clients.
  - The client dials with `DialPipeAccessImpLevel(ctx, name, 0x12019b, PipeImpLevelIdentification)`: plain `DialPipe` asks for the refused right and connects anonymously, which hides the caller from the service.
  - Who is calling: `ImpersonateNamedPipeClient` (from `advapi32.dll`, not in `x/sys`), `OpenThreadToken`, `RevertToSelf`, on a locked OS thread; if `RevertToSelf` fails, the thread is not unlocked. Call it inside the request handler: Windows refuses it before the first bytes were read. Not by process id, which can be reused.
  - Administrator: the token's groups contain S-1-5-32-544, enabled **or** deny-only.
  - The client reads the owner with `GetSecurityInfo` on its open handle, before it sends anything, and wants S-1-5-18.
- [ ] **Step 5:** Portable tests PASS, Windows vet clean. **Step 6:** Commit.

### Task 6: The visible icon

**Files:** Create `agent/internal/tray/loop.go`, `loop_test.go`, `run_windows.go`, `agent/cmd/filearr-agent/traycmd_windows.go`, `traycmd_other.go`. Modify `agent/cmd/filearr-agent/main.go`, `agent/go.mod`.

**Produces:** `func Loop(ctx context.Context, c API, ui UI, open func(url string) error) int`, with `UI` = `Show(Menu)` and `Clicks() <-chan string`; `API` = the three `Client` methods. Exit codes `ExitHidden = 10`, `ExitOK = 0`.

- [ ] **Step 1: Failing tests** with fake `API` and `UI` and `testing/synctest`: status asked at once and every 10 s; asked again right after an action; the notice disappears at the next regular refresh; "settings" opens the returned link and nothing when refused; a link that does not start with `http://127.0.0.1:` or `http://[::1]:` is not opened; "hide" returns 10; a slow service does not block clicks on Hide.
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3: Implement.** `run_windows.go` adapts `systray` to `UI`; rebuild menu items only when their text changes, or an open menu flickers. Open links with `ShellExecute`. The command `tray` skips `setupRuntime` (an ordinary user cannot read the agent's folder or log there) and is hidden from the help. On other systems it returns "the tray icon is only available on Windows". A named mutex per session keeps it to one tray.
- [ ] **Step 4:** Tests PASS; the three cross-builds of `ci.yml` succeed with `CGO_ENABLED=0`; note the growth of the exe in the commit. **Step 5:** Commit.

### Task 7: One tray per session

**Files:** Create `agent/internal/traysup/supervisor.go`, `supervisor_test.go`, `launch_windows.go`, `launch_windows_test.go`, `launch_other.go`.

**Produces:**

```go
type Session struct { ID uint32; Logon string } // Logon: user SID + logon id, new at every sign-in
type Launcher interface {
	Sessions() ([]Session, error)
	Start(s Session) (Process, error)
	Close() error
}
type Process interface { Done() <-chan struct{}; ExitCode() int; Kill() }
func Run(ctx context.Context, l Launcher, enabled func() bool, hiddenFile string, log *slog.Logger) // checks every 10 s
```

- [ ] **Step 1: Failing tests** with a fake launcher and `testing/synctest`: one tray per session, none in session 0; a new session gets one within 10 s; policy off kills all, on starts them again; exit 10 is not restarted for that `Logon` but is for the next one in the same session id; `TestHiddenSurvivesRestart` (a second `Run` with the same `hiddenFile`); a crash is restarted, the fourth within 10 minutes is not and logs one warning, and it may start again after the 10 minutes; an error from `Sessions` or `Start` is logged and tried again; `Run` kills all trays before it returns.
- [ ] **Step 2: Failing Windows test** `TestTrayEndsWithParent`: a helper process creates the job and a child, is killed, and the child ends within 5 s.
- [ ] **Step 3: Implement.** `WTSEnumerateSessions` + `WTSQueryUserToken` (which gives the person's ordinary, reduced token) + `CreateEnvironmentBlock` + `CreateProcessAsUser` with desktop `winsta0\default`, `CREATE_NO_WINDOW | CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT`, no inherited handles, and the full quoted path of the program. Assign the process to a job with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, then resume it; if assigning fails, kill it. `hiddenFile` is `tray-hidden.json` in the data folder and keeps only sessions that still exist.
- [ ] **Step 4:** Portable tests PASS, `GOOS=windows go vet ./...` clean. **Step 5:** Commit.

### Task 8: Put it together, Windows tests, manual

**Files:** Modify `agent/cmd/filearr-agent/daemon.go`, `localwebui.go`, `.github/workflows/ci.yml`, `docs-site/agents.md`, `docs/ops/agents.md`, `agent/README.md`. Create `agent/cmd/filearr-agent/tray_windows_test.go`.

**Consumes:** `trayStatus`, `ControlSeams.Do`, `WebUIServer.SignInLink`, `tray.Serve`, `traysup.Run`.

**Produces:** `startTray(ctx, cfg, ops, seams, web, policy, log) <-chan struct{}`, called only on Windows under the service manager; `startWebUI` also returns its `*localapi.WebUIServer` (nil when it could not start).

- [ ] **Step 1: Failing tests:** `TestTrayWorksWithPageOff` (nil or stopped web server: status and scan work, page link gives `web_ui_disabled`); `TestTrayPanicDoesNotStopTheDaemon`; on Windows `TestUpdateWithTrayRunning` and `TestUninstallWithTrayRunning` (a running copy of the program in the job; after closing the job, `update.Apply` and `RemoveBinaryDeferred` succeed and leave no file in use).
- [ ] **Step 2: Implement** `startTray`; `Stop` waits for it, so all trays are closed before the service reports that it has stopped.
- [ ] **Step 3:** Add `./internal/localapi ./internal/tray ./internal/traysup ./cmd/filearr-agent` to the Windows test job. Tests of these packages that never ran on Windows and fail for reasons of their own are fixed, not skipped.
- [ ] **Step 4: Manual.** Section "Tray icon (Windows)" in `docs-site/agents.md`: the menu, who may do what (the table from the spec), both policies, how to turn it off, 8-hour sessions.
- [ ] **Step 5: Whole check.** Go tests and vet, the three cross-builds, backend suite in one process, `ruff`, frontend steps of CI, strict manual build. Then a draft pull request on GitHub, whose Windows job must be green. This makes the code public before release and needs the owner's yes.
- [ ] **Step 6: By hand on a real PC, before release:** administrator and ordinary user; sign out and in; fast user switching; remote desktop; light and dark taskbar; Explorer restarted; Hide, then restart the service; policy off and on; service stopped; update through the server with the tray running; uninstall.
- [ ] **Step 7:** Review of the whole branch by a fresh reviewer, fix what it finds, then ask the owner about publishing.
