// authProviderPayload: the Admin > Authentication form → the PUT/test body
// (P8 C4, I12, M19). The PUT merges into the stored blob: an omitted field is
// kept, `null` drops a GUI override (env applies again), a top-level secret is
// kept when omitted and cleared by "". Each ldap_directories endpoint keeps its
// stored bind_password when the key is absent and its `server` is unchanged.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  buildAuthProviderPayload,
  clearTypedSecrets,
  endpointErrorKey,
  endpointRows,
  formFromConfig,
  providerDef,
  SHARED_ATTR_KEYS,
  testFailureLines,
  type AuthForm,
  type AuthPayloadResult,
} from "../src/lib/authProviderPayload.ts";

const ldap = providerDef("ldap");
const dir = providerDef("directory");
const oidc = providerDef("oidc");

const ok = (r: AuthPayloadResult) => {
  assert.equal(r.ok, true, JSON.stringify(r));
  return (r as { ok: true; payload: Record<string, unknown> }).payload;
};
const errs = (r: AuthPayloadResult) => {
  assert.equal(r.ok, false, JSON.stringify(r));
  return (r as { ok: false; errors: Record<string, string> }).errors;
};

// A GET /auth-config/ldap body: mostly env, a few GUI overrides, stored secret.
const LDAP_STORED = {
  ldap_enabled: true,
  ldap_server: "ldaps://dc1.corp.example:636",
  ldap_start_tls: true,
  ldap_allow_plaintext: false,
  ldap_tls_verify: true,
  ldap_tls_ca_cert_file: null,
  ldap_tls_ca_cert_pem: null,
  ldap_timeout: 10,
  ldap_bind_dn: "CN=svc,OU=Svc,DC=corp,DC=example",
  ldap_user_dn_template: null,
  ldap_user_base: "DC=corp,DC=example",
  ldap_user_filter: "(sAMAccountName={username})",
  ldap_attr_username: "sAMAccountName",
  ldap_attr_email: "mail",
  ldap_attr_uid: "objectGUID",
  ldap_use_memberof: false,
  ldap_username_format: "upn",
  ldap_attr_upn: "userPrincipalName",
  ldap_attr_display_name: "displayName",
  ldap_attr_memberof: "memberOf",
  ldap_group_base: null,
  ldap_group_filter: "(member={user_dn})",
  ldap_role_map: "",
  ldap_default_role: "",
  ldap_auto_provision: true,
  ldap_group_sync: false,
  has_ldap_bind_password: true,
  _source: { ldap_enabled: "gui", ldap_server: "gui", ldap_bind_dn: "gui", ldap_bind_password: "gui", ldap_timeout: "env" },
};

const DIR_STORED = {
  ldap_directory_sync_enabled: true,
  ldap_directory_user_base: null,
  ldap_directory_group_base: null,
  ldap_directory_user_filter: "(objectClass=user)",
  ldap_directory_group_filter: "(objectClass=group)",
  ldap_attr_object_sid: "objectSid",
  ldap_attr_object_guid: "objectGUID",
  ldap_attr_display_name: "displayName",
  ldap_attr_sam: "sAMAccountName",
  ldap_attr_upn: "userPrincipalName",
  ldap_attr_member_of_dir: "memberOf",
  ldap_directory_domain: null,
  ldap_directory_page_size: 500,
  ldap_directory_max_objects: 500000,
  ldap_directories: [
    { server: "ldaps://dc.acme:636", bind_dn: "cn=a", user_base: "dc=acme", label: "acme", has_bind_password: true },
    { server: "ldaps://dc.globex:636", bind_dn: "cn=g", label: "globex", has_bind_password: true },
    { server: "ldaps://dc.anon:636", label: "anon", has_bind_password: false },
  ],
  _source: { ldap_directories: "gui", ldap_directory_sync_enabled: "gui", ldap_attr_display_name: "env", ldap_attr_upn: "env" },
};

const OIDC_STORED = {
  oidc_enabled: true,
  oidc_issuer: "https://idp.example/realms/x/",
  oidc_client_id: "filearr",
  oidc_scopes: "openid profile email",
  oidc_redirect_uri: null,
  oidc_role_claim: null,
  oidc_role_map: "",
  oidc_default_role: "viewer",
  oidc_auto_provision: true,
  oidc_username_claim: "preferred_username",
  oidc_link_by_email: false,
  oidc_group_claim: null,
  oidc_login_state_ttl_minutes: 10,
  oidc_http_timeout_s: 10.0,
  has_oidc_client_secret: true,
  _source: { oidc_enabled: "gui", oidc_issuer: "gui", oidc_client_secret: "gui" },
};

const edit = (f: AuthForm, values: Record<string, unknown>): AuthForm => ({ ...f, values: { ...f.values, ...values } });
const dirsJson = (list: unknown) => JSON.stringify(list, null, 2);

// ---- changed fields only (I12a) -------------------------------------------- //

test("untouched form → empty payload for every provider", () => {
  for (const [p, stored] of [[ldap, LDAP_STORED], [dir, DIR_STORED], [oidc, OIDC_STORED]] as const) {
    assert.deepEqual(ok(buildAuthProviderPayload(p, formFromConfig(p, stored), stored)), {}, p.id);
  }
});

test("only the edited fields are sent, normalised", () => {
  const f = edit(formFromConfig(ldap, LDAP_STORED), {
    ldap_user_base: "  OU=People,DC=corp,DC=example ",
    ldap_group_sync: true,
  });
  assert.deepEqual(ok(buildAuthProviderPayload(ldap, f, LDAP_STORED)), {
    ldap_user_base: "OU=People,DC=corp,DC=example",
    ldap_group_sync: true,
  });
});

test("a field null in the stored config and blank in the form is not sent", () => {
  const f = edit(formFromConfig(ldap, LDAP_STORED), { ldap_group_base: "   " });
  assert.deepEqual(ok(buildAuthProviderPayload(ldap, f, LDAP_STORED)), {});
});

test("an emptied text field is sent as \"\" (an explicit override)", () => {
  const f = edit(formFromConfig(oidc, OIDC_STORED), { oidc_default_role: "" });
  assert.deepEqual(ok(buildAuthProviderPayload(oidc, f, OIDC_STORED)), { oidc_default_role: "" });
});

// ---- numbers (I12c) -------------------------------------------------------- //

test("an emptied number is null (revert to env), never 0", () => {
  const f = edit(formFromConfig(ldap, LDAP_STORED), { ldap_timeout: null });
  assert.deepEqual(ok(buildAuthProviderPayload(ldap, f, LDAP_STORED)), { ldap_timeout: null });
});

test("a number seeded as a string compares numerically", () => {
  const f = edit(formFromConfig(dir, DIR_STORED), { ldap_directory_page_size: "500" });
  assert.deepEqual(ok(buildAuthProviderPayload(dir, f, DIR_STORED)), {});
  const g = edit(formFromConfig(dir, DIR_STORED), { ldap_directory_page_size: 1000 });
  assert.deepEqual(ok(buildAuthProviderPayload(dir, g, DIR_STORED)), { ldap_directory_page_size: 1000 });
});

// ---- top-level secrets (ruling 5, I12d) ------------------------------------ //

test("a blank secret is omitted (kept), never the sentinel and never \"\"", () => {
  const p = ok(buildAuthProviderPayload(ldap, formFromConfig(ldap, LDAP_STORED), LDAP_STORED));
  assert.equal("ldap_bind_password" in p, false);
});

test("a typed secret is sent", () => {
  const f = formFromConfig(ldap, LDAP_STORED);
  f.secrets.ldap_bind_password = "n3w";
  assert.deepEqual(ok(buildAuthProviderPayload(ldap, f, LDAP_STORED)), { ldap_bind_password: "n3w" });
});

test("the explicit clear control sends \"\"", () => {
  const f = formFromConfig(oidc, OIDC_STORED);
  f.clearSecret.oidc_client_secret = true;
  assert.deepEqual(ok(buildAuthProviderPayload(oidc, f, OIDC_STORED)), { oidc_client_secret: "" });
});

test("clear with nothing stored in the console sends nothing", () => {
  const stored = { ...OIDC_STORED, has_oidc_client_secret: true, _source: { ...OIDC_STORED._source, oidc_client_secret: "env" } };
  const f = formFromConfig(oidc, stored);
  f.clearSecret.oidc_client_secret = true;
  assert.deepEqual(ok(buildAuthProviderPayload(oidc, f, stored)), {});
});

test("moving the LDAP bind password (server or bind DN change) needs re-entry or clear", () => {
  for (const change of [{ ldap_server: "ldaps://evil.example" }, { ldap_bind_dn: "CN=other,DC=corp,DC=example" }]) {
    const f = edit(formFromConfig(ldap, LDAP_STORED), change);
    const e = errs(buildAuthProviderPayload(ldap, f, LDAP_STORED));
    assert.match(e.ldap_bind_password, /re-enter/i);
    const typed = edit(f, {});
    typed.secrets = { ldap_bind_password: "x" };
    assert.deepEqual(ok(buildAuthProviderPayload(ldap, typed, LDAP_STORED)), { ...change, ldap_bind_password: "x" });
    const cleared = edit(f, {});
    cleared.clearSecret = { ldap_bind_password: true };
    assert.deepEqual(ok(buildAuthProviderPayload(ldap, cleared, LDAP_STORED)), { ...change, ldap_bind_password: "" });
  }
});

test("a cosmetic server edit (case, whitespace) is not a move", () => {
  const f = edit(formFromConfig(ldap, LDAP_STORED), { ldap_server: " LDAPS://DC1.corp.example:636 " });
  assert.equal(buildAuthProviderPayload(ldap, f, LDAP_STORED).ok, true);
});

test("a less protected LDAP connection needs the bind password again", () => {
  const cases: [string, Record<string, unknown>, Record<string, unknown>, boolean][] = [
    ["verification off", {}, { ldap_tls_verify: false }, true],
    ["another CA file", {}, { ldap_tls_ca_cert_file: "/x.pem" }, true],
    ["a pasted CA", {}, { ldap_tls_ca_cert_pem: "PEM" }, true],
    ["StartTLS is irrelevant on ldaps://", {}, { ldap_start_tls: false, ldap_allow_plaintext: true }, false],
    ["StartTLS off", { ldap_server: "ldap://dc" }, { ldap_start_tls: false }, true],
    ["plaintext allowed", { ldap_server: "ldap://dc" }, { ldap_allow_plaintext: true }, true],
    ["verification on, with its CA", { ldap_tls_verify: false }, { ldap_tls_verify: true, ldap_tls_ca_cert_pem: "PEM" }, false],
    ["unrelated edit", {}, { ldap_timeout: 20 }, false],
  ];
  for (const [name, before, edit, refused] of cases) {
    const stored = { ...LDAP_STORED, ...before };
    const f = formFromConfig(ldap, stored);
    Object.assign(f.values, edit);
    const r = buildAuthProviderPayload(ldap, f, stored);
    assert.equal(r.ok, !refused, name);
    if (refused) assert.match(errs(r).ldap_bind_password, /re-enter/i, name);
    f.secrets.ldap_bind_password = "typed";
    assert.equal(buildAuthProviderPayload(ldap, f, stored).ok, true, `${name}, password typed`);
  }
});

test("moving the OIDC client secret (issuer change) needs re-entry", () => {
  const f = edit(formFromConfig(oidc, OIDC_STORED), { oidc_issuer: "https://other.example/" });
  assert.match(errs(buildAuthProviderPayload(oidc, f, OIDC_STORED)).oidc_client_secret, /re-enter/i);
  const slash = edit(formFromConfig(oidc, OIDC_STORED), { oidc_issuer: "https://idp.example/realms/x" });
  assert.equal(buildAuthProviderPayload(oidc, slash, OIDC_STORED).ok, true);
});

test("no stored secret → changing the server is free", () => {
  const stored = { ...LDAP_STORED, has_ldap_bind_password: false };
  const f = edit(formFromConfig(ldap, stored), { ldap_server: "ldaps://new" });
  assert.deepEqual(ok(buildAuthProviderPayload(ldap, f, stored)), { ldap_server: "ldaps://new" });
});

// ---- ldap_directories (C4) -------------------------------------------------- //

test("C4: load → save untouched never clears an endpoint password", () => {
  const f = formFromConfig(dir, DIR_STORED);
  // The editor JSON carries no secrets and no has_* echo keys.
  assert.doesNotMatch(String(f.values.ldap_directories), /bind_password/);
  const p = ok(buildAuthProviderPayload(dir, f, DIR_STORED));
  assert.equal("ldap_directories" in p, false);
});

test("C4: editing one endpoint sends the list with no bind_password keys (server keeps them)", () => {
  const f = formFromConfig(dir, DIR_STORED);
  const list = JSON.parse(String(f.values.ldap_directories));
  list[0].user_base = "dc=acme,dc=com";
  const p = ok(buildAuthProviderPayload(dir, edit(f, { ldap_directories: dirsJson(list) }), DIR_STORED));
  const sent = p.ldap_directories as Record<string, unknown>[];
  assert.equal(sent.length, 3);
  for (const ep of sent) {
    assert.equal("bind_password" in ep, false, JSON.stringify(ep));
    assert.equal("has_bind_password" in ep, false);
  }
  assert.equal(sent[0].user_base, "dc=acme,dc=com");
});

test("endpoint password: typed sets, clear sends \"\", others omitted", () => {
  const f = formFromConfig(dir, DIR_STORED);
  f.endpointSecrets["ldaps://dc.globex:636"] = "gl0bex";
  f.endpointClear["ldaps://dc.acme:636"] = true;
  const sent = ok(buildAuthProviderPayload(dir, f, DIR_STORED)).ldap_directories as Record<string, unknown>[];
  assert.equal(sent[0].bind_password, "");
  assert.equal(sent[1].bind_password, "gl0bex");
  assert.equal("bind_password" in sent[2], false);
});

test("renamed endpoint server with a stored password needs re-entry or clear", () => {
  const f = formFromConfig(dir, DIR_STORED);
  const list = JSON.parse(String(f.values.ldap_directories));
  list[1].server = "ldaps://dc2.globex:636";
  const g = edit(f, { ldap_directories: dirsJson(list) });
  const rows = endpointRows(g, DIR_STORED);
  assert.equal(rows[1].renamedFrom, "ldaps://dc.globex:636");
  const e = errs(buildAuthProviderPayload(dir, g, DIR_STORED));
  assert.match(e[endpointErrorKey("ldaps://dc2.globex:636")], /re-enter/i);
  g.endpointSecrets["ldaps://dc2.globex:636"] = "pw";
  const sent = ok(buildAuthProviderPayload(dir, g, DIR_STORED)).ldap_directories as Record<string, unknown>[];
  assert.equal(sent[1].bind_password, "pw");
  const h = edit(formFromConfig(dir, DIR_STORED), { ldap_directories: dirsJson(list) });
  h.endpointClear["ldaps://dc2.globex:636"] = true;
  const sent2 = ok(buildAuthProviderPayload(dir, h, DIR_STORED)).ldap_directories as Record<string, unknown>[];
  assert.equal(sent2[1].bind_password, "");
});

test("removing an endpoint is not a rename of the next one", () => {
  const f = formFromConfig(dir, DIR_STORED);
  const list = JSON.parse(String(f.values.ldap_directories));
  list.splice(0, 1);
  const p = ok(buildAuthProviderPayload(dir, edit(f, { ldap_directories: dirsJson(list) }), DIR_STORED));
  assert.deepEqual((p.ldap_directories as { server: string }[]).map((e) => e.server), ["ldaps://dc.globex:636", "ldaps://dc.anon:636"]);
});

test("a new endpoint without a password is fine", () => {
  const f = formFromConfig(dir, DIR_STORED);
  const list = JSON.parse(String(f.values.ldap_directories));
  list.push({ server: "ldaps://dc.new:636" });
  assert.equal(buildAuthProviderPayload(dir, edit(f, { ldap_directories: dirsJson(list) }), DIR_STORED).ok, true);
});

test("env-sourced endpoints with passwords: the server keeps them by server on the first save", () => {
  // authconfig.set_config copies each env endpoint's password (encrypted) into
  // the GUI blob when the server matches, exactly like a GUI-stored one.
  const stored = {
    ...DIR_STORED,
    ldap_directories: [{ server: "ldaps://dc.env:636", bind_dn: "cn=e", has_bind_password: true }],
    _source: { ...DIR_STORED._source, ldap_directories: "env" },
  };
  const f = formFromConfig(dir, stored);
  assert.deepEqual(ok(buildAuthProviderPayload(dir, f, stored)), {});
  const rows = endpointRows(f, stored);
  assert.equal(rows[0].storedPassword, true);
  assert.equal(rows[0].fromEnv, true);
  const list = JSON.parse(String(f.values.ldap_directories));
  list[0].label = "env";
  const g = edit(f, { ldap_directories: dirsJson(list) });
  const sent = ok(buildAuthProviderPayload(dir, g, stored)).ldap_directories as Record<string, unknown>[];
  assert.equal("bind_password" in sent[0], false); // absent = keep
  // Moving it to another server still needs re-entry.
  list[0].server = "ldaps://dc.other:636";
  const h = edit(f, { ldap_directories: dirsJson(list) });
  assert.match(errs(buildAuthProviderPayload(dir, h, stored))[endpointErrorKey("ldaps://dc.other:636")], /re-enter/i);
});

test("a failed test always says why (F1)", () => {
  assert.deepEqual(testFailureLines({ ok: false, error: "bind failed: invalidCredentials" }), [
    "✗ bind failed: invalidCredentials",
  ]);
  // The directory test reports per endpoint and has no top-level error.
  assert.deepEqual(
    testFailureLines({
      ok: false,
      endpoints: [
        { label: "corp", ok: false, error: "LDAPSocketOpenError: unreachable" },
        { label: "acme", ok: true, users: 3, groups: 1 },
      ],
    }),
    ["✗ corp: LDAPSocketOpenError: unreachable", "✓ acme: 3 users, 1 groups"],
  );
  assert.deepEqual(testFailureLines({ ok: false, endpoints: [{ label: "x", ok: false }] }), [
    "✗ x: failed (no reason given)",
  ]);
  assert.deepEqual(testFailureLines({ ok: false }), ["✗ The test failed; the server gave no reason."]);
});

test("invalid endpoint JSON is a field error", () => {
  const f = formFromConfig(dir, DIR_STORED);
  for (const bad of ["{", "{}", '[{"label":"x"}]', '[{"server":"a"},{"server":"a"}]']) {
    assert.ok(errs(buildAuthProviderPayload(dir, edit(f, { ldap_directories: bad }), DIR_STORED)).ldap_directories, bad);
  }
});

test("an explicit bind_password in the JSON is passed through", () => {
  const f = formFromConfig(dir, DIR_STORED);
  const list = JSON.parse(String(f.values.ldap_directories));
  list[2].bind_password = "typed-in-json";
  const sent = ok(buildAuthProviderPayload(dir, edit(f, { ldap_directories: dirsJson(list) }), DIR_STORED))
    .ldap_directories as Record<string, unknown>[];
  assert.equal(sent[2].bind_password, "typed-in-json");
});

// ---- shared attribute keys (I12b) ------------------------------------------- //

test("the shared attribute keys are read-only on the Directory form", () => {
  assert.deepEqual([...SHARED_ATTR_KEYS].sort(), ["ldap_attr_display_name", "ldap_attr_upn"]);
  for (const k of SHARED_ATTR_KEYS) {
    assert.equal(dir.fields.find((x) => x.key === k)?.readonly, true);
    assert.notEqual(ldap.fields.find((x) => x.key === k)?.readonly, true);
  }
  const f = edit(formFromConfig(dir, DIR_STORED), { ldap_attr_upn: "mail" });
  assert.deepEqual(ok(buildAuthProviderPayload(dir, f, DIR_STORED)), {});
});

test("a directory-side override of a shared key is removed only on request", () => {
  const stored = { ...DIR_STORED, ldap_attr_upn: "mail", _source: { ...DIR_STORED._source, ldap_attr_upn: "gui" } };
  const f = formFromConfig(dir, stored);
  assert.deepEqual(ok(buildAuthProviderPayload(dir, f, stored)), {});
  f.dropOverride.ldap_attr_upn = true;
  assert.deepEqual(ok(buildAuthProviderPayload(dir, f, stored)), { ldap_attr_upn: null });
});

// ---- M19 -------------------------------------------------------------------- //

test("clearTypedSecrets drops every typed secret, keeps the rest", () => {
  const f = formFromConfig(dir, DIR_STORED);
  f.endpointSecrets["ldaps://dc.acme:636"] = "x";
  f.secrets.anything = "y";
  f.endpointClear["ldaps://dc.acme:636"] = true;
  const g = clearTypedSecrets(f);
  assert.deepEqual(g.secrets, {});
  assert.deepEqual(g.endpointSecrets, {});
  assert.deepEqual(g.endpointClear, { "ldaps://dc.acme:636": true });
  assert.equal(g.values, f.values);
});
