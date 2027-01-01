// Package config implements the P5-T6 agent policy poll client: the reliable
// background path that fetches the agent's central policy via
// GET /api/v1/agents/{id}/policy with ETag/If-None-Match, persists it
// offline-first, and applies it to the running daemon (reconcile cadence, scan
// settings, watch-mode gating). It is the client half of the frozen contract in
// docs/research/phase-5-distributed-agents.md §6; the opportunistic SSE
// near-instant path (layout.md) is deferred.
//
// Contract invariant: UNKNOWN policy keys must round-trip byte-for-byte. The
// persisted document stores the policy body as a raw json.RawMessage and never
// re-marshals it through the typed Policy view below — the typed view is used
// only to READ the keys the agent honors.
package config

import (
	"encoding/json"
	"sort"
	"time"
)

// DefaultOfflineGrace is the offline-grace default for the local query surface
// (P7-T4 / research §5.2, ruling R4). It REUSES Phase-5's 24h reconciliation
// threshold — this is the SAME value cmd's defaultReconcileInterval carries
// (that constant is defined as this one), NOT a second constant. Past this window
// with no fresh policy, the web UI fails closed while the CLI same-user path keeps
// answering; a policy may override the window via offline_grace_seconds.
const DefaultOfflineGrace = 24 * time.Hour

// Policy is the typed VIEW of the v1 policy keys the agent honors. Every field
// is optional; a nil/absent field means "keep the agent's local/default value"
// (the contract's absent-key semantics). Scalars are pointers so an explicitly
// present value is distinguishable from an absent one. This struct is used only
// to read a policy — persistence always round-trips the raw JSON (see PolicyDoc)
// so unknown keys survive.
type Policy struct {
	Presets                  []string `json:"presets"`
	IncludeGlobs             []string `json:"include_globs"`
	ExcludeGlobs             []string `json:"exclude_globs"`
	ContentHashMaxBytes      *int64   `json:"content_hash_max_bytes"`
	WatchMode                *bool    `json:"watch_mode"`
	ReconcileIntervalSeconds *int     `json:"reconcile_interval_seconds"`
	PollIntervalSeconds      *int     `json:"poll_interval_seconds"`

	// In-daemon scan scheduler (2026-08-03): a lone `filearr-agent run`
	// service self-schedules scans from policy — no external cron/Task
	// Scheduler required (a Windows re-install losing its scheduled task
	// silently froze a fleet member's catalog). Cron wins over interval when
	// both are set. All absent = scheduler off (containers keep their
	// entrypoint loop; nothing double-scans).
	ScanCron            *string `json:"scan_cron"`
	ScanIntervalSeconds *int    `json:"scan_interval_seconds"`
	ScanOnStart         *bool   `json:"scan_on_start"`

	// Config-group settings central merges under "group" (P10 config groups).
	Group *GroupSettings `json:"group"`

	// P7-T4 local query surface keys. Absent (nil) → the never-contacted default
	// baked into the accessors below (CLI on, web UI off, auth required, read-only).
	LocalAccessEnabled  *bool    `json:"local_access_enabled"`
	WebUIEnabled        *bool    `json:"web_ui_enabled"`
	AuthRequired        *bool    `json:"auth_required"`
	ReadOnly            *bool    `json:"read_only"`
	PathScope           []string `json:"path_scope"`
	OfflineGraceSeconds *int     `json:"offline_grace_seconds"`

	// P10-T4 agent staging-upload rate cap (bytes/sec). Absent (nil) or 0 =>
	// UNLIMITED. Read at upload START; a mid-upload change applies on the next
	// upload (documented). Additive — does not disturb the P7-T4 keys above.
	UploadRatePerSec *int64 `json:"upload_rate_bytes_per_sec"`

	// Update-manifest poll cadence (2026-08-19). Was env-only
	// (FILEARR_AGENT_UPDATE_POLL_INTERVAL, 6h default), which made a short
	// central update_window easy to miss. Absent (nil) => keep the env/default
	// cadence; the daemon live-retunes its updater on every policy apply.
	UpdatePollIntervalSeconds *int `json:"update_poll_interval_seconds"`

	// Agent-side extraction pass (agent-parity design contract, 2026-08-09).
	// All are additive and default OFF, so an existing fleet's behaviour is
	// unchanged until an operator opts in. The sub-keys are only consulted when
	// extract_enabled is true — a set sub-key with the master switch off is
	// reported as an ignored setting (see IgnoredSettings) rather than silently
	// doing nothing.
	ExtractEnabled  *bool  `json:"extract_enabled"`
	ExtractBodyText *bool  `json:"extract_body_text"`
	ExtractOCR      *bool  `json:"extract_ocr"`
	ExtractMaxBytes *int64 `json:"extract_max_bytes"`
	// ExtractEXIF is a separate opt-in even though CENTRAL runs its own EXIF pass
	// unconditionally for images, because on an agent the same pass has two costs
	// central does not pay: one exiftool subprocess per image INSIDE the scan
	// walk (a photo library is usually the largest file count on the host), and
	// GPS coordinates leaving the machine. An operator who wants dimensions and
	// document text but not location data now has a lever other than "uninstall
	// exiftool", which would also cost them camera and lens.
	ExtractEXIF *bool `json:"extract_exif"`

	// Local self-administration permission gates (2026-08-10). These decide
	// whether the agent's LOCAL web UI may change what this agent DOES — pause
	// its own scanning, edit its own schedule, manage its own scan roots. They
	// are deliberately NOT about the catalog: the local surface stays read-only
	// over items and metadata by invariant (see ReadOnly above, research §3.4),
	// and no permission here can make it writable. All three default FALSE when
	// absent, matching the Extract* family: a fleet that has never been told to
	// delegate anything keeps every scan decision central.
	LocalScanControl     *bool `json:"local_scan_control"`
	LocalScheduleControl *bool `json:"local_schedule_control"`
	LocalRootsControl    *bool `json:"local_roots_control"`

	// Windows tray icon. TrayEnabled shows it (absent = ON).
	// LocalControlAllUsers lets every signed-in user use the local controls, not
	// only Windows administrators (absent = OFF); it never widens what the
	// local_*_control gates above allow.
	TrayEnabled          *bool `json:"tray_enabled"`
	LocalControlAllUsers *bool `json:"local_control_all_users"`

	// W8-E central File Extension Similarity Taxonomy version. Central injects this
	// computed key into every policy doc; the daemon version-gates its compact
	// taxonomy fetch off it (fetch when this exceeds the cached snapshot's
	// version). Absent (nil) / never-contacted => the agent classifies against its
	// baked-in seed. Not operator-authored — central always sets the authoritative
	// value.
	TaxonomyVersion *int `json:"taxonomy_version"`
}

// DefaultExtractMaxBytes is the absent-key default for extract_max_bytes
// (32 MiB), per the agent-parity design contract's policy table. It bounds the
// per-file cost of the extraction pass: a bigger file is skipped, not failed.
const DefaultExtractMaxBytes int64 = 33_554_432

// ExtractEnabledValue reports whether the agent-side extraction pass runs at
// all. The absent (never-contacted / older central) default is FALSE: a fleet
// that has never been told to extract must not start reading file CONTENT on
// its own.
func (p Policy) ExtractEnabledValue() bool {
	if p.ExtractEnabled == nil {
		return false
	}
	return *p.ExtractEnabled
}

// ExtractBodyTextValue reports whether document body text rides the extraction
// result. Absent default FALSE — body text makes replication events materially
// bigger, so it is a deliberate second opt-in on top of extract_enabled.
func (p Policy) ExtractBodyTextValue() bool {
	if p.ExtractBodyText == nil {
		return false
	}
	return *p.ExtractBodyText
}

// ExtractOCRValue reports whether images are OCR'd. Absent default FALSE. Note
// this is policy INTENT only: a host with no tesseract cannot honour it (see
// IgnoredSettings).
func (p Policy) ExtractOCRValue() bool {
	if p.ExtractOCR == nil {
		return false
	}
	return *p.ExtractOCR
}

// ExtractEXIFValue reports whether images get the deep-EXIF pass. Absent default
// FALSE — see the field comment for why this is opt-in on an agent when it is
// automatic centrally. Policy INTENT only: a host with no exiftool cannot honour
// it (see IgnoredSettings).
func (p Policy) ExtractEXIFValue() bool {
	if p.ExtractEXIF == nil {
		return false
	}
	return *p.ExtractEXIF
}

// ExtractMaxBytesOr resolves the per-file size ceiling: the policy's
// extract_max_bytes when present and positive, else def (callers pass
// DefaultExtractMaxBytes). A zero or negative policy value is treated as absent
// rather than as "unlimited" — an accidental 0 must not turn every scan into a
// full-content read of every multi-gigabyte file on the host.
func (p Policy) ExtractMaxBytesOr(def int64) int64 {
	if p.ExtractMaxBytes == nil || *p.ExtractMaxBytes <= 0 {
		return def
	}
	return *p.ExtractMaxBytes
}

// MinScanIntervalSeconds is the floor a scan interval may be set to, from EITHER
// surface. It is central's own bound (filearr.policy.PolicyModel declares
// scan_interval_seconds with ge=300), restated here so the LOCAL editing path
// validates against the identical number — a local override that central would
// have rejected with a 422 must not be accepted just because it was typed on the
// machine instead of in the console.
const MinScanIntervalSeconds = 300

// LocalScanControlValue reports whether the local web UI may pause/resume this
// agent's scanning and trigger a scan now. Absent default FALSE: the local
// surface gains a power only when central hands it over.
func (p Policy) LocalScanControlValue() bool {
	if p.LocalScanControl == nil {
		return false
	}
	return *p.LocalScanControl
}

// LocalScheduleControlValue reports whether the local web UI may edit the scan
// schedule knobs (scan_cron / scan_interval_seconds / scan_on_start). Absent
// default FALSE. Note this permission only allows filling in knobs central left
// UNSET — a key central explicitly set is locked locally (see LocalSurface's
// CentralKeys and the localapi control handlers for why).
func (p Policy) LocalScheduleControlValue() bool {
	if p.LocalScheduleControl == nil {
		return false
	}
	return *p.LocalScheduleControl
}

// LocalRootsControlValue reports whether the local web UI may add/remove scan
// roots. Absent default FALSE. Roots live in the agent's own scan.json, so this
// is genuinely local configuration — but an agent whose roots are derived from a
// config group's scan_selections is still locked, for the same
// central-re-applies-and-reverts reason.
func (p Policy) LocalRootsControlValue() bool {
	if p.LocalRootsControl == nil {
		return false
	}
	return *p.LocalRootsControl
}

// TrayEnabledValue reports whether the tray icon is shown. Absent default TRUE.
func (p Policy) TrayEnabledValue() bool {
	if p.TrayEnabled == nil {
		return true
	}
	return *p.TrayEnabled
}

// LocalControlAllUsersValue reports whether every signed-in user may use the
// local controls, not only Windows administrators. Absent default FALSE.
func (p Policy) LocalControlAllUsersValue() bool {
	if p.LocalControlAllUsers == nil {
		return false
	}
	return *p.LocalControlAllUsers
}

// TaxonomyVersionValue reports the central taxonomy version the policy advertises,
// or 0 (the seed sentinel) when absent — the version-gate the daemon compares
// against its cached taxonomy snapshot.
func (p Policy) TaxonomyVersionValue() int {
	if p.TaxonomyVersion == nil {
		return 0
	}
	return *p.TaxonomyVersion
}

// UploadRateBytesPerSec is the per-agent staging-upload token-bucket ceiling in
// bytes/sec (P10-T4, research §2.4). The never-contacted / absent / zero /
// negative value is 0 == UNLIMITED (no throttle). The command poller reads this
// from the cached policy at the START of each stage_upload and sizes the
// executor's token bucket from it; a change mid-upload applies on the next one.
func (p Policy) UploadRateBytesPerSec() int64 {
	if p.UploadRatePerSec == nil || *p.UploadRatePerSec < 0 {
		return 0
	}
	return *p.UploadRatePerSec
}

// LocalAccessAllowed reports whether the CLI/local-API listener may answer. The
// never-contacted default is TRUE (CLI default-on, research §5.2); only an
// explicit local_access_enabled=false disables it — and because that value is
// cached, the disable persists through offline periods. Freshness NEVER gates the
// CLI (its peer-credential check is offline-capable — R4 asymmetry).
func (p Policy) LocalAccessAllowed() bool {
	if p.LocalAccessEnabled == nil {
		return true
	}
	return *p.LocalAccessEnabled
}

// WebUIRequested reports the policy's web_ui_enabled value; the never-contacted
// default is FALSE (a fresh agent starts web-UI-disabled, research §5.2). This is
// the RAW policy intent — the effective capability additionally requires a fresh
// policy (see PolicyDoc.WebUIAllowed / the stale rule).
func (p Policy) WebUIRequested() bool {
	if p.WebUIEnabled == nil {
		return false
	}
	return *p.WebUIEnabled
}

// AuthRequiredValue reports whether the web UI must demand its bootstrap token;
// the never-contacted default is TRUE (auth on by default). Never affects the CLI
// peer-credential check.
func (p Policy) AuthRequiredValue() bool {
	if p.AuthRequired == nil {
		return true
	}
	return *p.AuthRequired
}

// PathScopePredicates returns the flattened rel_path GLOB allow-list the agent
// applies to every local query (R2 — flattened predicates only, no rule
// evaluator). Empty = unrestricted. Returns a copy so callers cannot mutate the
// parsed policy's slice.
func (p Policy) PathScopePredicates() []string {
	if len(p.PathScope) == 0 {
		return nil
	}
	out := make([]string, len(p.PathScope))
	copy(out, p.PathScope)
	return out
}

// OfflineGrace resolves the web-UI fail-closed grace window: the policy's
// offline_grace_seconds when present and non-negative, else def (which callers
// pass as DefaultOfflineGrace). A zero policy value means "fail closed
// immediately when offline" and is honored verbatim.
func (p Policy) OfflineGrace(def time.Duration) time.Duration {
	if p.OfflineGraceSeconds == nil || *p.OfflineGraceSeconds < 0 {
		return def
	}
	return time.Duration(*p.OfflineGraceSeconds) * time.Second
}

// ParsePolicy decodes the honored-key view from a raw policy body. An empty body
// (nil or "{}") yields a zero Policy (all-absent → all-default). Unknown keys in
// raw are silently ignored here (they are preserved separately via PolicyDoc).
func ParsePolicy(raw json.RawMessage) (Policy, error) {
	var p Policy
	if len(raw) == 0 {
		return p, nil
	}
	if err := json.Unmarshal(raw, &p); err != nil {
		return Policy{}, err
	}
	return p, nil
}

// PollInterval resolves the poll cadence from the policy: the policy's
// poll_interval_seconds when present, else def; never below floor (a policy can
// retune its own cadence but not below the safety floor).
func (p Policy) PollInterval(def, floor time.Duration) time.Duration {
	if p.PollIntervalSeconds == nil {
		return def
	}
	d := time.Duration(*p.PollIntervalSeconds) * time.Second
	if d < floor {
		return floor
	}
	return d
}

// ReconcileInterval returns the policy's reconcile cadence and true when the
// policy sets a positive reconcile_interval_seconds; (0,false) means "absent —
// keep the daemon's current interval".
func (p Policy) ReconcileInterval() (time.Duration, bool) {
	if p.ReconcileIntervalSeconds == nil || *p.ReconcileIntervalSeconds <= 0 {
		return 0, false
	}
	return time.Duration(*p.ReconcileIntervalSeconds) * time.Second, true
}

// UpdatePollInterval returns the policy's update-manifest poll cadence and
// true when the policy sets a positive update_poll_interval_seconds; (0,false)
// means "absent — keep the daemon's current interval". Floored at 5 minutes so
// a typo can never turn the fleet into a manifest-hammering loop.
func (p Policy) UpdatePollInterval() (time.Duration, bool) {
	if p.UpdatePollIntervalSeconds == nil || *p.UpdatePollIntervalSeconds <= 0 {
		return 0, false
	}
	d := time.Duration(*p.UpdatePollIntervalSeconds) * time.Second
	if d < 5*time.Minute {
		d = 5 * time.Minute
	}
	return d, true
}

// WatchAllowed reports the policy's watch_mode: allowed is its value, set is
// whether the policy specifies it at all. When set is false the caller keeps its
// local watch decision (absent = keep local).
func (p Policy) WatchAllowed() (allowed, set bool) {
	if p.WatchMode == nil {
		return false, false
	}
	return *p.WatchMode, true
}

// ScanSettings is the scan-relevant slice of a scan configuration that central
// policy can override. It mirrors the cmd scanConfig's indexing knobs; the cmd
// scan path builds one from scan.json, overlays the cached policy, and feeds the
// result to the next scan.
type ScanSettings struct {
	Presets             []string
	IncludeGlobs        []string
	ExcludeGlobs        []string
	ContentCeilingBytes int64
}

// OverlayScan returns s with the policy-provided keys taking precedence (policy
// wins). Only keys the policy actually specifies override; absent keys keep s.
// This is the documented precedence: central policy overrides the agent's local
// scan.json for the keys it sets, leaving the rest local.
func (p Policy) OverlayScan(s ScanSettings) ScanSettings {
	if p.Presets != nil {
		s.Presets = p.Presets
	}
	if p.IncludeGlobs != nil {
		s.IncludeGlobs = p.IncludeGlobs
	}
	if p.ExcludeGlobs != nil {
		s.ExcludeGlobs = p.ExcludeGlobs
	}
	if p.ContentHashMaxBytes != nil {
		s.ContentCeilingBytes = *p.ContentHashMaxBytes
	}
	return s
}

// PolicyDoc is the on-disk persisted policy record (<DataDir>/policy.json). It
// carries the caching metadata plus the policy body as a RAW message so unknown
// keys survive a persist→reload→re-serialize cycle byte-for-byte.
// GroupSettings is the (partial) config-group settings view the agent honors
// from the policy's "group" section. Only the keys the agent consumes are
// declared; the rest of the group document passes through unparsed.
type GroupSettings struct {
	// LogLevel (2026-08-20): central management of the process log threshold.
	// When set, the daemon live-retunes agentlog on every policy apply; absent
	// = the local flag/env/sidecar resolution stands.
	LogLevel *string `json:"log_level"`
	// Inventory (2026-08-25): the group's host-inventory block, read here ONLY
	// for display on the local web UI — central enforces it (the schedule tick
	// enqueues the commands). Unknown sub-keys are ignored, not rejected.
	Inventory *InventoryGroup `json:"inventory"`
}

// InventoryGroup mirrors central's InventoryConfig (filearr.agent_config) for
// the local Status page: what collects, where, on what schedule.
type InventoryGroup struct {
	Enabled          bool           `json:"enabled"`
	Collectors       []string       `json:"collectors"`
	ScheduleCron     string         `json:"schedule_cron"`
	ScheduleTZ       string         `json:"schedule_tz"`
	Paths            []string       `json:"paths"`
	Preset           string         `json:"preset"`
	InheritScanPaths bool           `json:"inherit_scan_paths"`
	MaxEntries       int            `json:"max_entries"`
	Permissions      map[string]any `json:"permissions"`
}

type PolicyDoc struct {
	ETag           string    `json:"etag"`
	Scope          string    `json:"scope"`
	Version        int       `json:"version"`
	AppliedVersion int       `json:"applied_version"`
	FetchedAt      time.Time `json:"fetched_at"`
	// VerifiedAt is the last time central CONFIRMED this cache is current — set on
	// a 200 (fresh body) AND a 304 (cache still current). It is the freshness
	// clock for the P7-T4 offline-grace / web-UI fail-closed rule (a 304 keeps the
	// cache fresh even though the body did not change). Zero = never confirmed
	// current → stale.
	VerifiedAt time.Time       `json:"verified_at"`
	Policy     json.RawMessage `json:"policy"`
}

// Parsed decodes the honored-key view of the stored policy body.
func (d PolicyDoc) Parsed() (Policy, error) { return ParsePolicy(d.Policy) }

// GraceExpiresAt is when the cached policy goes stale: last-confirmed-current +
// the (policy-tuned) grace window. def is the caller-supplied default window
// (DefaultOfflineGrace). A zero freshness clock (never successfully contacted)
// yields the zero time — treat as already stale (see Stale).
func (d PolicyDoc) GraceExpiresAt(def time.Duration) time.Time {
	f := d.VerifiedAt
	if f.IsZero() {
		return time.Time{}
	}
	pol, _ := d.Parsed()
	return f.Add(pol.OfflineGrace(def))
}

// Stale reports whether the cached policy is past its offline-grace window at
// now. A cache that was never confirmed current (zero freshness clock) is stale.
func (d PolicyDoc) Stale(now time.Time, def time.Duration) bool {
	f := d.VerifiedAt
	if f.IsZero() {
		return true
	}
	return now.After(d.GraceExpiresAt(def))
}

// WebUIAllowed is the EFFECTIVE local-web-UI capability P7-T5 will consume: the
// policy asked for it (web_ui_enabled=true) AND the cached policy is still fresh
// (not past offline grace). This is the asymmetric fail-closed rule (research
// §5.2 / R4): the web UI auto-disables when the policy goes stale, with no
// central push. A never-contacted agent has no web_ui_enabled=true → false.
func (d PolicyDoc) WebUIAllowed(now time.Time, def time.Duration) bool {
	pol, err := d.Parsed()
	if err != nil {
		return false // a malformed cache fails closed for the web UI
	}
	return pol.WebUIRequested() && !d.Stale(now, def)
}

// LocalSurface is the resolved local-query-surface posture derived from a cached
// policy document at a point in time — the single computation the daemon's
// localapi gate consumes (mapped onto localapi.PolicyView by the cmd wiring).
type LocalSurface struct {
	// LocalAccessEnabled gates the CLI/local-API listener (persists an explicit
	// disable through offline; never freshness-gated).
	LocalAccessEnabled bool
	// WebUIEnabled is the EFFECTIVE web-UI capability (policy intent AND fresh).
	WebUIEnabled bool
	// AuthRequired gates the web UI bootstrap-token exchange.
	AuthRequired bool
	// Predicates is the flattened path-scope allow-list, applied stale or fresh
	// (the most-restrictive last-known scope is simply the cached one — R2/§4.4).
	Predicates []string
	// Stale is true once the cache is past its offline-grace window.
	Stale bool
	// GraceExpiresAt is when the cache goes stale (zero if never contacted).
	GraceExpiresAt time.Time
	// Version is the cached policy version (for the health probe).
	Version int
	// Scope is the scope string of the winning policy document ("global",
	// "group:x", "agent:<uuid>") — rendered next to a centrally-managed value so
	// the local operator knows WHICH document to go edit.
	Scope string

	// --- local self-administration (2026-08-10) ---------------------------
	// ScanControl / ScheduleControl / RootsControl are the three permission
	// gates the local web UI's control endpoints consult. All default false.
	ScanControl     bool
	ScheduleControl bool
	RootsControl    bool
	// TrayEnabled shows the tray icon; ControlAllUsers opens the local controls
	// to every signed-in user.
	TrayEnabled     bool
	ControlAllUsers bool
	// CentralKeys is the set of top-level keys the winning policy document
	// EXPLICITLY set (from PolicyKeys, so unknown keys are included too). A key
	// in here is LOCKED for local editing: central re-applies its value on every
	// poll, so a local edit to the same key would silently revert within a poll
	// interval — refusing the edit and saying who owns the key is strictly more
	// honest than accepting one that will not survive.
	CentralKeys map[string]bool
}

// CentrallySet reports whether the winning policy document explicitly set key —
// the "managed by central, locked locally" test.
func (s LocalSurface) CentrallySet(key string) bool { return s.CentralKeys[key] }

// LocalSurface resolves the local-query-surface posture for now using def as the
// offline-grace default. It is the authoritative agent-side interpretation of the
// P7-T4 keys: CLI default-on, web UI default-off + fail-closed-when-stale, scope
// applied verbatim (stale or fresh).
func (d PolicyDoc) LocalSurface(now time.Time, def time.Duration) LocalSurface {
	pol, _ := d.Parsed()
	central := map[string]bool{}
	for _, k := range d.PolicyKeys() {
		central[k] = true
	}
	return LocalSurface{
		LocalAccessEnabled: pol.LocalAccessAllowed(),
		WebUIEnabled:       d.WebUIAllowed(now, def),
		AuthRequired:       pol.AuthRequiredValue(),
		Predicates:         pol.PathScopePredicates(),
		Stale:              d.Stale(now, def),
		GraceExpiresAt:     d.GraceExpiresAt(def),
		Version:            d.Version,
		Scope:              d.Scope,
		ScanControl:        pol.LocalScanControlValue(),
		ScheduleControl:    pol.LocalScheduleControlValue(),
		RootsControl:       pol.LocalRootsControlValue(),
		TrayEnabled:        pol.TrayEnabledValue(),
		ControlAllUsers:    pol.LocalControlAllUsersValue(),
		CentralKeys:        central,
	}
}

// PolicyKeys returns the sorted top-level keys present in the raw policy body
// (including unknown ones) — used by the `policy` CLI to show what central set.
func (d PolicyDoc) PolicyKeys() []string {
	if len(d.Policy) == 0 {
		return nil
	}
	var m map[string]json.RawMessage
	if err := json.Unmarshal(d.Policy, &m); err != nil {
		return nil
	}
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

// normalizeRaw coerces an empty/absent policy body to an empty object so the
// persisted document always holds valid JSON.
func normalizeRaw(raw json.RawMessage) json.RawMessage {
	if len(raw) == 0 {
		return json.RawMessage("{}")
	}
	return raw
}
