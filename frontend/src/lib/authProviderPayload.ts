// Admin > Authentication: the provider forms (LDAP login, AD directory sync,
// OIDC) and form → PUT/test body. DOM-free so it runs on Node's test runner
// (tests/authProviderPayload.node.test.ts).
//
// The server MERGES the body into the stored GUI blob (authconfig.set_config):
//   * an omitted field is kept; `null` drops the GUI override (env applies
//     again); any other value becomes the override. So the form sends ONLY the
//     fields whose normalised value differs from what it loaded (P8 I12a) — a
//     full-form PUT would pin every env default as a GUI override.
//   * a top-level secret (ldap_bind_password, oidc_client_secret) is kept when
//     omitted, cleared by "" and replaced by any other string. A blank input is
//     omitted; "" is only ever sent by the explicit "Clear stored secret"
//     control (ruling 5, I12d).
//   * ldap_directories is replaced as a whole, but each endpoint keeps its
//     stored bind_password when the key is absent and its `server` matches a
//     stored endpoint exactly (P8 C4). That holds for an env-sourced list too:
//     the first console save copies each matching env password (encrypted)
//     into the stored config. The editor JSON never carries secrets or
//     the has_* echo keys; passwords are typed per endpoint, keyed by server.
//   * Moving a stored secret is refused here: if the field a secret is bound to
//     changes (SECRET_BINDINGS, or an endpoint's renamed server) the operator
//     must re-enter the secret or explicitly clear it, so a stored credential
//     is never presented to a new server (ruling 5). The server enforces the
//     same rule (422 secret_rebind_required); this is the friendlier early
//     check.
// The test/fetch-cert actions overlay the same body on the effective config,
// so they use this builder too.

import type { AuthTestResult } from "./api.ts";
import { numOrNull } from "./numInput.ts";

export type ProviderId = "ldap" | "directory" | "oidc";
export type FieldType = "text" | "password" | "bool" | "number" | "longtext" | "json" | "pem";

export interface FieldDef {
  key: string;
  label: string;
  type: FieldType;
  help?: string;
  /** Write-only; the server returns a has_<key> flag instead of the value. */
  secret?: boolean;
  /** Shown but owned by another provider's form (SHARED_ATTR_KEYS). */
  readonly?: boolean;
}

export interface ProviderDef {
  id: ProviderId;
  title: string;
  blurb: string;
  test?: string;
  fields: FieldDef[];
}

/** Attribute keys both the LDAP and Directory configs accept. The server
 *  overlays ldap → directory → oidc, so a value stored on the Directory side
 *  silently wins over the LDAP one (I12b). They are edited on the LDAP form
 *  only; the Directory form shows them read-only and can drop a legacy
 *  Directory-side override. */
export const SHARED_ATTR_KEYS = ["ldap_attr_display_name", "ldap_attr_upn"] as const;

/** The fields a stored secret is bound to: changing one means the secret
 *  would be sent somewhere new, so it must be re-entered or cleared. */
export const SECRET_BINDINGS: Record<string, string[]> = {
  ldap_bind_password: ["ldap_server", "ldap_bind_dn"],
  oidc_client_secret: ["oidc_issuer"],
};

export const PROVIDERS: ProviderDef[] = [
  {
    id: "ldap", title: "LDAP / Active Directory login",
    blurb: "Users sign in with their directory password via a real bind. Local accounts still work; LDAP is the fall-through.",
    test: "Test bind",
    fields: [
      { key: "ldap_enabled", label: "Enable LDAP login", type: "bool" },
      { key: "ldap_server", label: "Server URL", type: "text", help: "ldaps://dc.corp.example.com (TLS-first; ldap:// on a non-loopback host needs StartTLS)" },
      { key: "ldap_start_tls", label: "StartTLS (upgrade ldap://)", type: "bool" },
      { key: "ldap_tls_verify", label: "Verify server certificate", type: "bool" },
      { key: "ldap_tls_ca_cert_file", label: "CA cert file path (optional)", type: "text", help: "For a mounted file. To paste or fetch instead, use the CA certificate (PEM) box below." },
      { key: "ldap_tls_ca_cert_pem", label: "CA certificate (PEM)", type: "pem", help: "Paste the issuing-CA chain, or click 'Fetch from server' to pull it. No file mount needed." },
      { key: "ldap_allow_plaintext", label: "Allow plaintext (discouraged)", type: "bool" },
      { key: "ldap_timeout", label: "Timeout (seconds)", type: "number" },
      { key: "ldap_bind_dn", label: "Service bind DN", type: "text", help: "cn=svc,ou=…,dc=… — used for search-then-bind and directory enumeration" },
      { key: "ldap_bind_password", label: "Service bind password", type: "password", secret: true },
      { key: "ldap_user_base", label: "User search base", type: "text" },
      { key: "ldap_user_filter", label: "User filter", type: "text", help: "AD: (sAMAccountName={username})" },
      { key: "ldap_user_dn_template", label: "User DN template (direct-bind)", type: "text", help: "uid={username},ou=people,dc=… — alternative to search-then-bind" },
      { key: "ldap_attr_username", label: "Username attribute", type: "text", help: "AD: sAMAccountName" },
      { key: "ldap_username_format", label: "Account name style", type: "text", help: "upn (eric@domain — default) · netbios (DOMAIN\\eric via msDS-PrincipalName) · attr (bare username attribute). Applied at every login; a renamed-away account heals when the styled name is free." },
      { key: "ldap_attr_upn", label: "UPN attribute", type: "text", help: "AD: userPrincipalName — also used by the AD directory sync" },
      { key: "ldap_attr_display_name", label: "Display-name attribute", type: "text", help: "AD: displayName — synced onto the account at every login, and used by the AD directory sync" },
      { key: "ldap_attr_email", label: "Email attribute", type: "text" },
      { key: "ldap_attr_uid", label: "Stable-id attribute", type: "text", help: "AD: objectGUID · OpenLDAP: entryUUID" },
      { key: "ldap_use_memberof", label: "Read memberOf on the user entry", type: "bool" },
      { key: "ldap_attr_memberof", label: "memberOf attribute", type: "text" },
      { key: "ldap_group_base", label: "Group search base", type: "text" },
      { key: "ldap_group_filter", label: "Group filter", type: "text", help: "AD: (member={user_dn})" },
      { key: "ldap_role_map", label: "Group → role map", type: "longtext", help: "cn=admins,…=>admin;cn=staff,…=>user  (';'-separated, '=>' delimiter)" },
      { key: "ldap_default_role", label: "Default role (empty = refuse unmapped)", type: "text" },
      { key: "ldap_auto_provision", label: "Auto-provision on first login", type: "bool" },
      { key: "ldap_group_sync", label: "Sync groups to principal groups", type: "bool" },
    ],
  },
  {
    id: "directory", title: "AD directory sync",
    blurb: "Resolves the SIDs agents push in permission snapshots into named identities + group membership. Cross-forest via the endpoints list.",
    test: "Test enumeration",
    fields: [
      { key: "ldap_directory_sync_enabled", label: "Enable directory sync", type: "bool" },
      { key: "ldap_directory_user_base", label: "User base (falls back to login base)", type: "text" },
      { key: "ldap_directory_group_base", label: "Group base (falls back to login base)", type: "text" },
      { key: "ldap_directory_user_filter", label: "User filter", type: "text" },
      { key: "ldap_directory_group_filter", label: "Group filter", type: "text" },
      { key: "ldap_directory_domain", label: "Domain (NetBIOS, e.g. CORP)", type: "text", help: "Empty = derive from each object's DN" },
      { key: "ldap_attr_object_sid", label: "objectSid attribute", type: "text" },
      { key: "ldap_attr_object_guid", label: "objectGUID attribute", type: "text" },
      { key: "ldap_attr_sam", label: "sAMAccountName attribute", type: "text" },
      { key: "ldap_attr_display_name", label: "displayName attribute", type: "text", readonly: true, help: "Set under LDAP / Active Directory login." },
      { key: "ldap_attr_upn", label: "userPrincipalName attribute", type: "text", readonly: true, help: "Set under LDAP / Active Directory login." },
      { key: "ldap_attr_member_of_dir", label: "memberOf attribute", type: "text" },
      { key: "ldap_directory_page_size", label: "Page size", type: "number" },
      { key: "ldap_directory_max_objects", label: "Max objects per sync", type: "number" },
      { key: "ldap_directories", label: "Cross-forest endpoints (JSON list)", type: "json", help: '[{"server":"ldaps://dc.acme:636","bind_dn":"…","user_base":"dc=acme,dc=com","domain":"ACME","label":"acme"}] — passwords are set per endpoint below, never in the JSON. Empty = use the single config above.' },
    ],
  },
  {
    id: "oidc", title: "OIDC single sign-on",
    blurb: "Authorization-code + PKCE against any OpenID Connect provider (Entra ID, Keycloak, Authentik, Okta…).",
    test: "Fetch discovery",
    fields: [
      { key: "oidc_enabled", label: "Enable OIDC SSO", type: "bool" },
      { key: "oidc_issuer", label: "Issuer URL", type: "text", help: "https://login.microsoftonline.com/<tenant>/v2.0 — the .well-known base" },
      { key: "oidc_client_id", label: "Client ID", type: "text" },
      { key: "oidc_client_secret", label: "Client secret", type: "password", secret: true },
      { key: "oidc_scopes", label: "Scopes", type: "text", help: "must include openid" },
      { key: "oidc_redirect_uri", label: "Redirect URI (optional override)", type: "text", help: "Empty = derived from the request; must match the IdP registration" },
      { key: "oidc_role_claim", label: "Role/group claim", type: "text", help: "e.g. roles or groups" },
      { key: "oidc_role_map", label: "Claim value → role map", type: "longtext", help: "admins:admin,staff:user  (','-separated, ':' delimiter)" },
      { key: "oidc_default_role", label: "Default role (empty = refuse unmapped)", type: "text" },
      { key: "oidc_username_claim", label: "Username claim", type: "text", help: "e.g. preferred_username" },
      { key: "oidc_group_claim", label: "Group claim (for group sync)", type: "text" },
      { key: "oidc_auto_provision", label: "Auto-provision on first login", type: "bool" },
      { key: "oidc_link_by_email", label: "Link by verified email (account-takeover risk)", type: "bool" },
      { key: "oidc_login_state_ttl_minutes", label: "Login-state TTL (minutes)", type: "number" },
      { key: "oidc_http_timeout_s", label: "HTTP timeout (seconds)", type: "number" },
    ],
  },
];

export function providerDef(id: ProviderId): ProviderDef {
  const p = PROVIDERS.find((x) => x.id === id);
  if (!p) throw new Error(`unknown auth provider ${id}`);
  return p;
}

/** A GET /auth-config/{provider} body: values, has_<secret> flags, _source. */
export type StoredConfig = Record<string, unknown> & { _source?: Record<string, string> };

/** The panel's edit buffer for one provider. */
export interface AuthForm {
  /** Non-secret fields as edited (json fields as text; numbers as bound). */
  values: Record<string, unknown>;
  /** Typed top-level secrets; blank = keep. */
  secrets: Record<string, string>;
  /** "Clear stored secret" ticks for top-level secrets. */
  clearSecret: Record<string, boolean>;
  /** Typed endpoint bind passwords, keyed by the endpoint's exact `server`. */
  endpointSecrets: Record<string, string>;
  /** Endpoint "clear / save without a password" ticks, keyed by `server`. */
  endpointClear: Record<string, boolean>;
  /** SHARED_ATTR_KEYS: drop the Directory-side override (sends null). */
  dropOverride: Record<string, boolean>;
}

export type FieldErrors = Record<string, string>;
export type AuthPayloadResult =
  | { ok: true; payload: Record<string, unknown> }
  | { ok: false; errors: FieldErrors };

/** The error key for one endpoint's password row. */
export const endpointErrorKey = (server: string): string => `ldap_directories[${server}]`;

export const sourceOf = (stored: StoredConfig | null | undefined, key: string): string =>
  stored?._source?.[key] ?? "env";

/** Whether a stored secret exists (GUI or env). */
export const hasSecret = (stored: StoredConfig | null | undefined, key: string): boolean =>
  Boolean(stored?.[`has_${key}`]);

/** Only a GUI-stored secret can be cleared from here; an env secret stays. */
export const canClearSecret = (stored: StoredConfig | null | undefined, key: string): boolean =>
  hasSecret(stored, key) && sourceOf(stored, key) === "gui";

type Endpoint = Record<string, unknown>;

/** An endpoint as the editor shows it: no secret, no has_* echo keys. */
function publicEndpoint(ep: Endpoint): Endpoint {
  const out: Endpoint = {};
  for (const [k, v] of Object.entries(ep)) {
    if (k === "bind_password" || k.startsWith("has_")) continue;
    out[k] = v;
  }
  return out;
}

const storedEndpoints = (stored: StoredConfig | null | undefined): Endpoint[] => {
  const v = stored?.ldap_directories;
  return Array.isArray(v) ? v.filter((e): e is Endpoint => !!e && typeof e === "object" && !Array.isArray(e)) : [];
};

/** Reads are redacted to has_bind_password (GUI and env alike); a literal
 *  bind_password only appears when the operator typed one into the JSON. */
const endpointHasPassword = (ep: Endpoint | undefined): boolean =>
  !!ep && (ep.has_bind_password === true || (typeof ep.bind_password === "string" && ep.bind_password !== ""));

const str = (v: unknown): string => (v == null ? "" : String(v));

/** Seed the form from a GET body. Secrets start blank (= keep). */
export function formFromConfig(p: ProviderDef, stored: StoredConfig): AuthForm {
  const values: Record<string, unknown> = {};
  for (const fld of p.fields) {
    if (fld.secret) continue;
    const v = stored[fld.key];
    if (fld.type === "bool") values[fld.key] = Boolean(v);
    else if (fld.type === "number") values[fld.key] = typeof v === "number" ? v : numOrNull(v);
    else if (fld.type === "json") values[fld.key] = JSON.stringify(storedEndpoints(stored).map(publicEndpoint), null, 2);
    else values[fld.key] = str(v);
  }
  return { values, secrets: {}, clearSecret: {}, endpointSecrets: {}, endpointClear: {}, dropOverride: {} };
}

/** M19: the form with every typed secret dropped (after save/test, either way). */
export function clearTypedSecrets(f: AuthForm): AuthForm {
  return { ...f, secrets: {}, endpointSecrets: {} };
}

function normalise(fld: FieldDef, raw: unknown): unknown {
  if (fld.type === "bool") return Boolean(raw);
  if (fld.type === "number") return numOrNull(raw);
  return str(raw).trim();
}

/** A secret's binding, compared loosely enough that a cosmetic edit (case,
 *  surrounding space, a trailing slash on the issuer) is not a move. */
function bindingValue(key: string, raw: unknown): string {
  const s = str(raw).trim();
  if (key === "oidc_issuer") return s.replace(/\/+$/, "");
  return s.toLowerCase();
}

/** Sorted-key JSON, so value-equal objects compare equal. */
function canon(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canon).join(",")}]`;
  if (v && typeof v === "object") {
    const o = v as Record<string, unknown>;
    return `{${Object.keys(o).sort().map((k) => `${JSON.stringify(k)}:${canon(o[k])}`).join(",")}}`;
  }
  return JSON.stringify(v ?? null);
}

type ParsedEndpoints = { ok: true; list: Endpoint[] } | { ok: false; error: string };

function parseEndpoints(text: unknown): ParsedEndpoints {
  const s = str(text).trim();
  if (!s) return { ok: true, list: [] };
  let v: unknown;
  try {
    v = JSON.parse(s);
  } catch {
    return { ok: false, error: "Invalid JSON." };
  }
  if (!Array.isArray(v)) return { ok: false, error: "Must be a JSON list of endpoints: [{\"server\": …}, …]." };
  const seen = new Set<string>();
  for (const [i, ep] of v.entries()) {
    if (!ep || typeof ep !== "object" || Array.isArray(ep)) return { ok: false, error: `Entry ${i + 1} is not an object.` };
    const server = (ep as Endpoint).server;
    if (typeof server !== "string" || !server.trim()) return { ok: false, error: `Entry ${i + 1} needs a "server".` };
    if (seen.has(server)) return { ok: false, error: `Server ${server} is listed twice.` };
    seen.add(server);
  }
  return { ok: true, list: v as Endpoint[] };
}

export interface EndpointRow {
  server: string;
  /** A stored password (console or env) the server keeps when nothing is typed. */
  storedPassword: boolean;
  /** The stored endpoint at this position, with a password, whose server was
   *  renamed to this one: its password does NOT follow (needs re-entry). */
  renamedFrom: string | null;
  /** The kept password comes from the environment; the first console save
   *  copies it (encrypted) into the stored config. */
  fromEnv: boolean;
}

/** One row per endpoint in the editor JSON (none while it does not parse). */
export function endpointRows(f: AuthForm, stored: StoredConfig | null | undefined): EndpointRow[] {
  const parsed = parseEndpoints(f.values.ldap_directories);
  if (!parsed.ok) return [];
  const before = storedEndpoints(stored);
  const fromEnv = sourceOf(stored, "ldap_directories") !== "gui";
  const beforeBy = new Map(before.map((e) => [str(e.server), e]));
  const nowServers = new Set(parsed.list.map((e) => str(e.server)));
  return parsed.list.map((ep, i) => {
    const server = str(ep.server);
    const match = beforeBy.get(server);
    const prev = before[i];
    const prevServer = prev ? str(prev.server) : "";
    const renamed =
      !match && !!prev && endpointHasPassword(prev) && prevServer !== server && !nowServers.has(prevServer);
    return {
      server,
      storedPassword: endpointHasPassword(match),
      renamedFrom: renamed ? prevServer : null,
      fromEnv: fromEnv && endpointHasPassword(match),
    };
  });
}

function buildEndpoints(
  f: AuthForm,
  stored: StoredConfig,
  errors: FieldErrors,
): { send: false } | { send: true; list: Endpoint[] } {
  const parsed = parseEndpoints(f.values.ldap_directories);
  if (!parsed.ok) {
    errors.ldap_directories = parsed.error;
    return { send: false };
  }
  const rows = endpointRows(f, stored);
  let secretAction = false;
  const pending: FieldErrors = {};
  const list = parsed.list.map((raw, i) => {
    const row = rows[i];
    const ep: Endpoint = {};
    for (const [k, v] of Object.entries(raw)) if (!k.startsWith("has_")) ep[k] = v;
    if ("bind_password" in ep) {
      secretAction = true; // explicit in the JSON: the operator's call
      return ep;
    }
    const typed = f.endpointSecrets[row.server] ?? "";
    if (f.endpointClear[row.server] && (row.storedPassword || row.renamedFrom)) {
      ep.bind_password = "";
      secretAction = true;
    } else if (typed) {
      ep.bind_password = typed;
      secretAction = true;
    } else if (row.renamedFrom) {
      pending[endpointErrorKey(row.server)] =
        `Renamed from ${row.renamedFrom}: re-enter the bind password (a stored password never follows a new server), or tick "Save without a password".`;
    }
    return ep;
  });
  const before = storedEndpoints(stored).map(publicEndpoint);
  const changed = secretAction || canon(list.map(publicEndpoint)) !== canon(before);
  if (!changed) return { send: false };
  Object.assign(errors, pending);
  return { send: true, list };
}

/** LDAP settings whose change would send the stored bind password over a less
 *  protected connection. Mirrors authconfig.weakened_transport. */
function connectionWeakened(now: Record<string, unknown>, stored: StoredConfig): boolean {
  const on = (o: Record<string, unknown>, k: string) => Boolean(o[k]);
  if (!str(now.ldap_server).trim().toLowerCase().startsWith("ldaps://")) {
    if (on(stored, "ldap_start_tls") && !on(now, "ldap_start_tls")) return true;
    if (!on(stored, "ldap_allow_plaintext") && on(now, "ldap_allow_plaintext")) return true;
  }
  if (!on(stored, "ldap_tls_verify")) return false;
  return (
    !on(now, "ldap_tls_verify") ||
    ["ldap_tls_ca_cert_file", "ldap_tls_ca_cert_pem"].some((k) => str(now[k]).trim() !== str(stored[k]).trim())
  );
}

function reentryMessage(key: string, clearable: boolean): string {
  const what = key === "oidc_client_secret" ? "the issuer" : "the server or bind DN";
  const secret = key === "oidc_client_secret" ? "client secret" : "bind password";
  const clear = clearable ? `, or tick "Clear stored secret"` : "";
  return `You changed ${what}: re-enter the ${secret} (a stored secret is never sent to a new server)${clear}.`;
}

/** Form → PUT/test body: only the fields that differ from `stored`, secrets
 *  per ruling 5. Nothing changed → `{}` (the caller skips the PUT). */
export function buildAuthProviderPayload(p: ProviderDef, f: AuthForm, stored: StoredConfig): AuthPayloadResult {
  const errors: FieldErrors = {};
  const payload: Record<string, unknown> = {};

  for (const fld of p.fields) {
    if (fld.secret) continue;
    if (fld.readonly) {
      if (f.dropOverride[fld.key] && sourceOf(stored, fld.key) === "gui") payload[fld.key] = null;
      continue;
    }
    if (fld.type === "json") {
      const r = buildEndpoints(f, stored, errors);
      if (r.send) payload[fld.key] = r.list;
      continue;
    }
    const now = normalise(fld, f.values[fld.key]);
    if (canon(now) !== canon(normalise(fld, stored[fld.key]))) payload[fld.key] = now;
  }

  for (const fld of p.fields) {
    if (!fld.secret) continue;
    const typed = f.secrets[fld.key] ?? "";
    const clear = !!f.clearSecret[fld.key] && canClearSecret(stored, fld.key);
    if (clear) payload[fld.key] = ""; // the explicit control wins (the input is disabled)
    else if (typed) payload[fld.key] = typed;
    else if (hasSecret(stored, fld.key)) {
      const moved = (SECRET_BINDINGS[fld.key] ?? []).some(
        (b) => bindingValue(b, f.values[b]) !== bindingValue(b, stored[b]),
      );
      const clearable = canClearSecret(stored, fld.key);
      if (moved) errors[fld.key] = reentryMessage(fld.key, clearable);
      else if (fld.key === "ldap_bind_password" && connectionWeakened(f.values, stored))
        errors[fld.key] =
          "You changed how the LDAP connection is protected: re-enter the bind password (a stored password is never sent over a less protected connection)" +
          (clearable ? ', or tick "Clear stored secret".' : ".");
    }
  }

  if (Object.keys(errors).length) return { ok: false, errors };
  return { ok: true, payload };
}

/** F1: the lines a failed Test shows, each marked ✓/✗ — never a bare "✗".
 *  The directory test has no top-level error and reports per endpoint. */
export function testFailureLines(t: AuthTestResult): string[] {
  if (t.endpoints?.length) {
    return t.endpoints.map((ep) =>
      ep.ok
        ? `✓ ${ep.label}: ${ep.users ?? 0} users, ${ep.groups ?? 0} groups`
        : `✗ ${ep.label}: ${ep.error?.trim() || "failed (no reason given)"}`,
    );
  }
  const e = t.error?.trim();
  return [`✗ ${e || "The test failed; the server gave no reason."}`];
}
