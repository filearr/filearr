# Security features

This page describes Filearr's security surface: the auth model, RBAC, the search
tenant-scoping, the agent-plane trust model, audit logging, rate limiting, signed
agent updates, the data-safety (recycle-bin) model, and secrets posture.

## Authentication model

Filearr supports two credential carriers, side by side:

- **API keys (Bearer tokens).** Prefixed, high-entropy CSPRNG tokens, stored
  **sha256-hashed at rest** (high entropy, so no slow KDF needed). Each key has
  one or more scopes: **`read`**, **`write`**, **`admin`** (admin implies the
  others). Use them for `*arr`-style integrations and scripts:

    ```http
    Authorization: Bearer <api-key>
    ```

    Admins create and revoke them under **Admin → API keys** (name, scopes,
    optional expiry in days, and the **service account** that owns the key —
    every key belongs to one; pick an existing account or create it inline).
    **Service accounts** (Admin → Service accounts) are the non-human
    principals: one per integration, so a retired or compromised integration
    is one switch — *disable* refuses every key the account owns on the next
    request, *delete* revokes them. Keys that predate service accounts sit under
    *Pre-existing keys*. The key material is shown exactly once at creation.
    Revoking is immediate — the next request with that key gets 401.
    Every mint/revoke lands in the audit log (`API_KEY_MINTED` /
    `API_KEY_REVOKED`). The REST equivalents are `GET/POST /api/v1/api-keys`
    and `DELETE /api/v1/api-keys/{id}` (admin scope). LLM access keys are a
    separate family (Admin → LLM access keys): they carry a facade role and are
    pinned to `read` on the main API.

- **Interactive sessions.** Postgres-backed, opaque session cookies (not
  stateless JWTs — so revocation is O(1): delete the row). The cookie is
  `HttpOnly` and `SameSite` (lax by default, so OIDC callbacks work while
  state-changing requests stay CSRF-safe), and `Secure` whenever the request
  arrived over HTTPS. Lifetimes are tunable: a 30-day absolute cap, a 7-day
  idle window, and 10-minute opaque-token rotation by default.

Local passwords use **argon2id** (a slow, memory-hard KDF appropriate for
low-entropy human secrets) — a deliberately different trust model from the
sha256-at-rest API keys.

**Auth is ON by default** (`FILEARR_AUTH_ENABLED=true`): the first browser
visit shows a one-time **"create the administrator account"** screen (backed by
`POST /api/v1/auth/bootstrap`, which refuses once any user exists). Setting
`FILEARR_AUTH_ENABLED=false` opens every route — a development/trusted-LAN
convenience only. The **first admin is always a local account**, which is your
break-glass path if a federated provider locks everyone out. See
[Operations → authentication](operations.md#enabling-authentication).

### Origin check {#origin-check}

`SameSite` is not the only CSRF guard. Every POST, PUT, PATCH or DELETE that
the session cookie authenticates must carry an `Origin` header naming this
instance. A `Referer` is accepted when there is no `Origin`. Anything else is
refused with `403 {"detail": {"code": "origin_mismatch", ...}}`. Requests with
an API key are exempt. Login and bootstrap are refused only when a foreign
`Origin` is present, so a scripted login without browser headers still works.

Filearr works out its own origin from, in order:

1. `FILEARR_PUBLIC_BASE_URL`, when it is set;
2. `X-Forwarded-Proto` together with `X-Forwarded-Host` (or the `Host`
   header) from your reverse proxy;
3. the `Host` header of the request itself.

So a reverse proxy in front of Filearr must **keep the `Host` header (or send
`X-Forwarded-Host`) and send `X-Forwarded-Proto`**. If it rewrites `Host` to
the backend's address or terminates TLS without `X-Forwarded-Proto`, every
console save fails with `origin_mismatch`. Then either fix the proxy headers
or set `FILEARR_PUBLIC_BASE_URL` to the address you browse to. The bundled
Caddy configurations already send the right headers.

If the console is embedded in, or proxied under, another site, list that
site's origin(s) in `FILEARR_ALLOWED_ORIGINS` (comma-separated
`scheme://host[:port]`). Keep the list short when
`FILEARR_SESSION_COOKIE_SAMESITE=none`: every listed origin can make
state-changing requests with a signed-in user's cookie.

### Response headers and Content-Security-Policy {#response-headers}

Filearr itself sets the security headers on every response, so they apply
on the plain `:8484` port as well as behind Caddy:
`X-Content-Type-Options: nosniff`,
`Referrer-Policy: strict-origin-when-cross-origin`, `X-Frame-Options: DENY`,
a `Permissions-Policy` that turns off camera, microphone, geolocation,
payment and USB, and `Cross-Origin-Opener-Policy: same-origin`. The bundled
Caddy adds only `Strict-Transport-Security`, and only on its real-certificate
(`Caddyfile.acme`) sites. Which header comes from where, and what a reverse
proxy of your own must not do: [Docker Compose → Security
headers](deployment/docker-compose.md#security-headers).

The console is also served with an enforcing `Content-Security-Policy`:
scripts, styles, fonts, connections and workers come only from Filearr
itself, and nothing may frame it. Images may also load from any `https:`
host, so a custom map tile server works. The API docs page (`/api/docs`)
and the bundled manual (`/docs`) allow only their own inline scripts, by
hash.

`FILEARR_CSP_MODE` switches the policy if a browser extension or a proxy
that injects scripts breaks the console:

| Value | Effect |
|---|---|
| `enforce` (default) | `Content-Security-Policy`: violations are blocked. |
| `report-only` | `Content-Security-Policy-Report-Only`: violations are only logged in the browser console. Use it to find what is being blocked. |
| `off` | No CSP header. The other headers are still sent. |

A custom map tile server must be on `https://` (or the same address as
Filearr): a plain `http://` tile host is blocked by `enforce`.

### Federated login (optional)

- **OIDC SSO** — Authlib relying party (authorization-code + PKCE, JWKS ID-token
  validation). Env-configured; role mapping evaluated at every login; JIT
  provisioning and optional group sync. Email-based account linking is **off by
  default** (an account-takeover surface) and only ever links on an IdP-asserted
  `email_verified=true` exact match.
- **LDAP / Active Directory** — bind auth via ldap3, TLS-first (StartTLS upgrade
  for non-loopback `ldap://`, refused without TLS unless an operator explicitly
  allows plaintext). Direct-bind or search-then-bind, group→role mapping, and
  optional group sync. **Login-name formats:** `DOMAIN\user`, `user@domain` and
  the bare account name are all accepted — the as-typed form is tried first (so
  a `userPrincipalName` filter keeps working), then the stripped bare name
  against your `ldap_user_filter` (AD: `(sAMAccountName={username})`). The
  domain qualifier is dropped, not selected from — login talks to one
  directory, so no domain picker is needed; a wrong-domain typo simply fails
  the bind.

**How an LDAP account is named in Filearr** (`ldap_username_format`, GUI-
editable under Admin → Authentication): by default the account is named after
the directory source — the **UPN** (`eric@holzhueter.us`) — so it never collides
with a same-named local account (the old behaviour produced `eric2`) and shows
at a glance where it came from. `netbios` names it `DOMAIN\user` (from AD's
`msDS-PrincipalName`); `attr` keeps the bare username attribute. The style is
applied at **every** login: an account named under another style is renamed to
the styled name when that name is free, so an existing `eric2` heals itself on
its next login. The login form accepts any of the forms regardless.

Admin → Users shows a federated account's **identity source** when you expand
it: server/issuer, stable subject (objectGUID/entryUUID), DN, UPN, NetBIOS and
account names, the directory groups seen at the last login, the role the group
map produced, and the last login time. That role is **re-applied at every LDAP
login** — a role changed by hand in the Users table holds only until the user
next signs in through the directory; to change it durably, change the
group→role map (or the user's group membership).

Both fail **closed**: a half-configured provider's endpoints 404 rather than
500ing, and an unmapped user is refused when you leave the default role empty.

**Configure from the console or from env.** As of 2026-08-20, LDAP login, the AD
directory sync, and OIDC SSO — including the group→role maps — are editable at
**Admin → Authentication**, not only via `FILEARR_LDAP_*` / `FILEARR_OIDC_*`. A
value saved in the GUI **overrides** the matching env var per field (env stays
the bootstrap/fallback, and every field shows its source). Secrets (bind
password, client secret, each cross-forest endpoint's password) are AES-GCM
encrypted at rest under `FILEARR_SECRET_KEY` — the same scheme as alert-channel
secrets — and are **write-only**: the API returns a `has_*` flag, never the
value, and an untouched field keeps the stored secret. Each screen has a **Test**
action that validates the *form* values before you save — an LDAP service-bind +
sample enumeration, and an OIDC discovery + JWKS fetch — so a typo'd base DN or
issuer surfaces immediately rather than at a user's first failed login. Writes
are audited (`auth_config_changed`, field names only — never values).

**LDAPS trust — paste or pull the CA.** For an internal AD PKI you need to trust
the CA that signed the domain controller's LDAPS certificate. Two console
options besides a mounted `FILEARR_LDAP_TLS_CA_CERT_FILE` path:

- **Paste PEM** into the *CA certificate (PEM)* box — the issuing-CA chain in
  PEM form (`-----BEGIN CERTIFICATE-----`…). Filearr validates it parses, stores
  it, and hands it to ldap3 in memory (`ca_certs_data`) — no file to mount.
- **Fetch from server** connects to the LDAPS host and pulls the certificate
  chain it presents. AD DCs commonly present **only their leaf** — in that case
  the console completes the chain itself by following the certificate's AIA
  *CA Issuers* pointers (each certificate carries the location of its issuer's
  certificate). Three strategies per hop: **http(s)** AIA URIs (DER, PEM and
  PKCS#7 payloads, bounded in depth and size); **`ldap:///`** AIA URIs — the
  AD CS *default* publication — resolved against the same DC using the
  service-bind credentials from the form (AD refuses anonymous directory
  reads, so fill in the bind DN/password before fetching); and the AD CS
  **CertEnroll** web-enrollment convention guessed from the issuer DN
  (`http://<caHost>/CertEnroll/<caHost>_<CAName>.crt`), which needs no
  credentials at all. Certificates obtained any of these ways are tagged
  **via AIA** in the listing.
  Because the first connection is unvalidated (trust-on-first-use), the console
  shows every certificate's subject, issuer and **SHA-256 fingerprint** for you
  to verify out-of-band before trusting; it then pre-fills the box with the
  issuing-CA chain (leaf excluded, so it survives certificate renewal). Review,
  then Save. Verification stays on (`ldap_tls_verify=true`) throughout — the
  fetched CA becomes the trust anchor, it does not disable checking.
  Cross-forest endpoints can each carry their own `tls_ca_cert_pem`.
- **`scripts/fetch-ldaps-ca.sh [-D bind_dn -w password] <host[:port]> [out.pem]`**
  does the same from a shell (openssl + curl, ldapsearch for the ldap path):
  pulls the presented chain, walks AIA pointers (all three strategies above)
  until rooted, prints each certificate's fingerprint for verification, and
  writes the ready-to-paste CA bundle (leaf excluded). `-D`/`-w` supply the
  service bind for `ldap:///` AIA URIs; without them the CertEnroll fallback
  still resolves a stock AD CS PKI credential-free.

### Pulling and extracting the CA chain by hand {#ldaps-ca-extract}

If you'd rather obtain the root/intermediate certificates yourself (or need to
verify what **Fetch from server** showed), the same chain is reachable with
standard tools. Filearr wants **PEM** (`-----BEGIN CERTIFICATE-----`); Windows
CAs usually hand you **DER** (`.cer`), so a conversion step is included.

**1. Pull the chain the DC presents** (port 636, or 3269 for a Global Catalog):

```bash
openssl s_client -connect dc01.corp.example.com:636 -showcerts </dev/null 2>/dev/null \
  | awk '/BEGIN CERTIFICATE/,/END CERTIFICATE/' > chain.pem

# What did we get? One subject/issuer pair per certificate:
openssl crl2pkcs7 -nocrl -certfile chain.pem | openssl pkcs7 -print_certs -noout
```

**2. Split it** into individual certificates:

```bash
csplit -sz -f cert- -b '%02d.pem' chain.pem '/BEGIN CERTIFICATE/' '{*}'
```

`cert-00.pem` is the **leaf** (the DC's own certificate — don't paste that one;
it changes on renewal). `cert-01.pem` onward are the issuing CA and, if the DC
sends it, the root. **Many AD DCs send only the leaf** (the schannel LDAPS
listener frequently omits intermediates) — the console's *Fetch from server*
and `scripts/fetch-ldaps-ca.sh` both handle that automatically by walking the
AIA pointers; to do it by hand, use step 3b (no Windows box needed) or step 4.

**3b. Follow the leaf's AIA pointer.** The leaf certificate itself says where
its issuing CA's certificate lives — the *Authority Information Access*
extension's `CA Issuers` URI:

```bash
openssl x509 -in cert-00.pem -noout -issuer -ext authorityInfoAccess

curl -o issuing.cer "http://<the CA Issuers URI printed above>"
# AIA files may be DER, PKCS#7 or already-PEM — try in order:
openssl x509 -inform der -in issuing.cer -out issuing.pem 2>/dev/null \
  || openssl pkcs7 -print_certs -inform der -in issuing.cer -out issuing.pem 2>/dev/null \
  || cp issuing.cer issuing.pem
openssl x509 -in issuing.pem -noout -subject -issuer -fingerprint -sha256
```

If that certificate's `subject` ≠ `issuer` there's another tier above it —
repeat the AIA extraction on `issuing.pem` until you reach the self-signed
root. **If the URI printed is `ldap:///…?cACertificate?…`** (the AD CS
default), curl can't help anonymously — AD refuses unauthenticated directory
reads. Either read it with a service bind:

```bash
LDAPTLS_REQCERT=never ldapsearch -LLL -o ldif-wrap=no -x \
  -H ldaps://dc01.corp.example.com:636 -D "cn=svc,dc=corp" -w '…' \
  -b "<the DN from the URI, percent-decoded>" -s base cACertificate \
  | awk -F':: ' '/^cACertificate/ {print $2}' | base64 -d > issuing.cer
```

or try the credential-free AD CS web-enrollment convention —
`http://<caHost>/CertEnroll/<caHostFQDN>_<CAName>.crt` (the CA name is the
issuer CN; with default `<Domain>-<HOST>-CA` naming the host is embedded in
it). If the leaf carries no AIA extension at all (or nothing is reachable),
use step 4.

**3. Fingerprint** each CA cert and compare against the console's
**Fetch from server** dialog (or your PKI documentation) before trusting:

```bash
openssl x509 -in cert-01.pem -noout -subject -issuer -fingerprint -sha256
```

**4. Pull the CA certificates from AD CS directly** (authoritative source —
works even when the DC omits the chain). On the CA or any domain-joined box:

```cmd
:: On the CA host itself — exports the CA's own certificate (DER .cer):
certutil -ca.cert issuing.cer

:: From any domain-joined machine, naming the CA explicitly:
certutil -config "CA01.corp.example.com\Corp-Issuing-CA" -ca.cert issuing.cer

:: Root CAs the domain trusts are also published in AD:
certutil -store -enterprise Root
```

Or export from the local trust store with PowerShell (Base64 = PEM body):

```powershell
Get-ChildItem Cert:\LocalMachine\CA |
  Where-Object Subject -like '*Corp-Issuing-CA*' |
  ForEach-Object { Export-Certificate -Cert $_ -FilePath issuing.cer }
certutil -encode issuing.cer issuing.pem
```

**5. Convert DER → PEM** (skip if `certutil -encode` already did it):

```bash
openssl x509 -inform der -in issuing.cer -out issuing.pem
```

**6. Bundle** — issuing (intermediate) CA first, root last — and paste the
result into the *CA certificate (PEM)* box (or point
`FILEARR_LDAP_TLS_CA_CERT_FILE` at the file):

```bash
cat issuing.pem root.pem > ldaps-ca.pem
```

A bundle with only the issuing CA is sufficient for verification; including the
root as well is harmless and survives an issuing-CA rollover review. PKCS#7
(`.p7b`) exports can be unpacked with
`openssl pkcs7 -inform der -in bundle.p7b -print_certs -out chain.pem`, and a
PFX/PKCS#12 with
`openssl pkcs12 -in bundle.pfx -cacerts -nokeys -out chain.pem` — never paste a
private key; Filearr only wants public CA certificates.

## Searching and inspecting file permissions {#permission-search}

Agents that run the `permissions` collector (W7) store a normalized ACL
snapshot per file. Since 2026-08-23 that data is reachable in two more places
besides the permission reports:

- **Item detail → Permissions** — owner, group, the ACE list (allow/deny,
  rights, inherited entries collapsed by default), whether the file is
  world-readable, and when/which agent collected it. Every principal is a link
  to "find everything this principal can read". A central-scanned item (no
  agent) says so rather than showing nothing — permissions are collected by
  agents only.
- **Search → Filters → Access** — a principal type-ahead (`/search?principal=`,
  repeatable = OR; names and SIDs exactly as the `/search/principals` facet
  returns them) and a world-readable tri-state (`world_readable=true|false`).
  The projection is three derived index fields (`perm_principals` = principals
  with an allow entry plus the owner, minus any with a deny entry;
  `perm_world` = Everyone / Authenticated Users / POSIX other; `perm_owner`),
  refreshed whenever a new snapshot lands and rebuilt in full by
  `rebuild-index`. Items without a collected ACL never match a principal.

!!! note "Upgrading to this build"
    The three fields are new filterable attributes — settings drift. Run
    **Rebuild index** (Admin → System, or `POST /system/rebuild-index`) once
    after deploying so existing documents carry them; until then the Access
    filter only matches items re-indexed since the upgrade.

### Share permissions vs file permissions {#share-vs-file-permissions}

An SMB share has its own ACL, and access *through* the share is the
**intersection** of the share ACL and the file's own ACL — the more
restrictive layer wins (Windows' Effective Access dialog reports "Access
limited by: Share, File Permissions"). Since 2026-08-26 the Windows agent's
`permissions` collector appends the ACL of every local share that covers a
path (entries tagged `source: share` with the share name), and central
reconciles the two layers:

- **Read tiers.** Three questions are answered per layer and for the effective
  result: can an **anonymous** caller read it (Everyone / ANONYMOUS LOGON /
  POSIX *other*), can **any signed-in account** (adds Authenticated Users),
  or only **named principals**. *Authenticated Users is not "world"* — a
  file it can read is `authenticated`, not `anonymous`; the earlier
  world-readable flag conflated the two.
- **`world_readable` / `exposure` search filters and the `perm_exposure`
  facet** use the *effective* tier — through the share when share ACEs were
  collected, otherwise the file's own ACL. The **share ≠ file permissions**
  filter (`share_mismatch=true`) lists files whose layers disagree.
- **Item detail → Permissions** shows the effective tier, whether the share
  and the file agree, and every ACE with its layer (file / share *name*).
- **Report `permissions_share_vs_fs`** is the review list: each mismatched
  path with both layers' tiers, the effective tier and a note saying which
  layer is wider and what that means.

Worked example: `\\xenon\video\BlueIris\plates\51C71.jpg` — the share
`video` grants *Everyone: Read*; the file's NTFS ACL grants Authenticated
Users, SYSTEM, Administrators and Users. Effective through the share:
**signed-in accounts** (anonymous is denied by the file layer, exactly as
Effective Access for ANONYMOUS LOGON shows). The file is *not*
world-readable; the report flags it as "share is wider than the files".

!!! note "Rebuild the index after upgrading"
    `perm_exposure` and `perm_share_mismatch` are new filterable attributes and
    the meaning of `perm_world` changed — run one **Rebuild index** (Jobs
    page) after deploying so existing documents carry the new projection.

## AD/LDAP directory sync — attributing permissions to accounts {#directory-sync}

The permissions collector reads Windows ACLs, which name a principal by **SID**
(`S-1-5-21-…`). A domain-joined agent resolves the SID to `DOMAIN\name` where it
can, but a non-joined agent — or one that can't reach a DC — pushes the bare
SID. To turn those SIDs into named identities, central runs a **directory sync**
(this is a central-only feature; agents never talk to your DC for this):

1. **Enumeration.** With `FILEARR_LDAP_DIRECTORY_SYNC_ENABLED=true` and a service
   bind, central enumerates AD users and groups (reusing the same TLS-first
   `ldap_*` transport as login), capturing each object's `objectSid`,
   `objectGUID`, `sAMAccountName`, `displayName`, `userPrincipalName` and
   `memberOf`. Stored in `directory_objects` (the directory of record).
2. **Reconciliation.** Every SID that actually appears in a permission snapshot
   is matched against the directory and, on a hit, written to `principal_aliases`
   (tagged `source='ldap'`) as `SID → DOMAIN\name (Full Name)`. The permission
   reports already resolve through that table, so an ACE now reads
   `CORP\jsmith (John Smith)` instead of a raw SID — **no report change, and the
   stored snapshot stays verbatim** (the mapping is presentation, never a rewrite
   of evidence). A manual alias override (`source='manual'`) is never clobbered
   by a sync; a since-deleted account is kept as a tombstone so its ACLs still
   attribute to `name (deleted)`.
3. **Group expansion.** `directory_objects.member_of_sids` (resolved during the
   sync) lets `GET /permissions/effective-access?expand_groups=true` (default)
   grow a caller's identity closure by their AD group membership — nested groups
   included — so a grant to a group correctly attributes to its members.

The sync runs on a schedule (**Sync AD/LDAP directory**, default 03:40 daily,
editable on the Jobs page) and on demand (`POST /api/v1/directory/sync`).
`GET /api/v1/directory/status` reports how many snapshot SIDs resolve vs remain
unresolved (an unresolved count points at a missing base DN, a foreign forest,
or a deleted account); `GET /api/v1/directory/objects` browses the directory.
AD groups also map to Filearr roles at login via
[`FILEARR_LDAP_ROLE_MAP`](#roles), so directory membership drives both access
attribution *and* RBAC. All of it fails **closed**: disabled by default, and a
missing service bind refuses enumeration rather than pulling a partial tree.

### Multi-domain and cross-forest {#directory-multiforest}

- **Multiple domains in one forest** are covered by pointing the endpoint's
  `server` at a **Global Catalog** (`ldaps://dc:3269`), whose subtree spans every
  child domain; each object's own DN yields its domain, so `CORP\a` and
  `SALES\b` come out correctly attributed from a single bind.
- **Separate (cross-forest) directories** each need their **own bind** — there is
  no transitive enumeration across a trust. Configure a list of endpoints in
  `FILEARR_LDAP_DIRECTORIES` (JSON), each with its own `server`, `bind_dn`,
  `bind_password`, bases and `domain`; omitted keys fall back to the global
  `ldap_*` config, **except the service bind**. Only an endpoint whose
  `server` is the login `ldap_server` inherits the global `bind_dn` and
  `bind_password`. Any other endpoint binds with its own credentials, or with
  none, so the stored service password is never sent to another host. Adding
  such an endpoint without a password, while a global service password is
  set, is refused with `422 secret_rebind_required`. Every endpoint feeds the one `directory_objects` table —
  Windows SIDs are globally unique, so there is no collision, and each row is
  tagged with the endpoint that produced it.
- **Fault isolation:** an unreachable forest records a per-endpoint error and is
  skipped; the others still sync, and — critically — **tombstoning is scoped to
  the endpoints that actually synced**, so a DC outage in forest B never marks
  forest A's (or B's own) objects deleted. `POST /api/v1/directory/sync` returns
  `status: done` with a non-empty `errors[]` in that partial case.

## RBAC: groups, path grants, and ltree scoping

Beyond the coarse read/write/admin scopes, Filearr has **path-scoped RBAC**:

- **Principals** are users or service accounts; **groups** collect principals.
- A **path grant** ties a principal or group to a path scope and an action set.
  The item's scope is encoded as an `ltree` value derived from its
  `(library, relative path)`, and grants are matched by ltree ancestry — so a
  grant on a folder covers everything beneath it.
- A non-admin principal with no grants sees **nothing** (fail-closed); an admin
  bypasses scoping entirely.

!!! note "ltree columns are real extension types"
    The scope columns are backed by the Postgres `ltree` extension type (with a
    GiST ancestor index), with a text fallback where the extension is
    unavailable. This matters operationally — see the
    [ltree bind-cast class](operations.md#the-ltree-bind-cast-42804-error-class)
    in the runbook.

## Tenant-scoped search

RBAC extends into Meilisearch. A scoped (non-admin) principal's search is
constrained by a **server-side proxy filter**: the API injects the principal's
compiled scope filter into the Meilisearch query body (a principal with no grants
compiles to a filter that matches nothing). Because enforcement is server-side,
there is no client-visible tenant token to leak, and there is a configurable
ceiling on the compiled filter length — an over-large grant set is **refused**
(the admin must consolidate grants) rather than silently coarsened.

Note the Meilisearch tenant-token CVE pin discussed in
[Setup requirements](setup.md#dependency-versions).

## Agent-plane authentication

The agent plane (replication, reconcile, policy, commands) has its own auth,
selected by `FILEARR_AGENT_AUTH_MODE`:

| Mode | How identity is proven | Notes |
|---|---|---|
| `fingerprint` *(default, interim)* | The agent's bound cert fingerprint as a bearer token | The only durable per-agent secret before mTLS. **Caveat:** the fingerprint rotates on cert renewal, so a long-lived fleet must re-pin or migrate to mTLS. |
| `mtls-header` | A TLS-terminating proxy verifies the client cert and forwards the verified SAN | Identity is the SAN (`== agent_id`), which survives cert rotation — the drift caveat dies. Requires the proxy shared secret; the bearer path is refused. |
| `both` | Proxy header when present (hard-fails on a bad secret/SAN), else bearer | The zero-downtime transition mode. |

The mTLS path relies on a TLS-terminating proxy (Caddy's `agents.<domain>` site)
that verifies the client cert against the step-ca root and forwards a **verified**
identity as trusted headers, guarded by `FILEARR_PROXY_SHARED_SECRET`. The
mTLS-header modes fail **closed** when that secret is unset.

**Flip sequence (zero downtime):** set `both` → migrate each agent to the mTLS
site (the Go client presents its enrolled cert automatically) → set
`mtls-header`.

### Enrollment tokens

Enrollment tokens are **single-use** and **short-TTL** (default 60 minutes) —
the token is the single human-copy-paste weak link, so its blast-radius window is
deliberately small. The raw token is shown once and only its hash is stored.

## Audit log

Login, logout, session lifecycle, grant changes, and every agent mutation
(`agent_token_minted`, `agent_registered`, `agent_cert_bound`, `agent_revoked`,
`agent_ca_ott_minted`, …) are **always** recorded to a security-events table
(Admin → Audit, or `GET /api/v1/audit`, admin scope). Raw tokens and secrets
never appear in the log.

Every login outcome names the **authentication method** that handled it. The
event type already separates providers (`login_success` = local password,
`ldap_login`, `oidc_login`); each success row also carries `details.method`
(`local` / `ldap` / `oidc`), and a `login_failure` row records
`details.methods_attempted` — e.g. `["local", "ldap"]` when local auth missed
and the directory fall-through was tried too — plus `details.ldap_error` (a
short reason token) when the directory itself refused. The same information is
written to the application log (`filearr.auth`, visible in the Jobs → Logs
panel): success lines include the username and method; failure lines
deliberately name only the method chain and source IP, never the attempted
username (the Logs panel is read-scope, and a failed "username" is sometimes a
mistyped password — the admin-only audit feed keeps the full record).

High-volume **read** auditing (a per-query event) is **off by default** (low
value outside multi-tenant SaaS) and toggled with `FILEARR_AUDIT_READS`. Retention
is split: noisy login-failure rows purge sooner than higher-value events.

!!! info "Download / export / verify are audited unconditionally"
    Actions that move data out of Filearr — downloads, exports, and verify — are
    recorded regardless of the read-audit toggle, so there is always a trail of
    what left the system.

## Rate limiting (brute-force lockout)

Login is protected by a **Postgres-backed** limiter (survives restarts, shared
across workers). It tracks **two independent buckets** per attempt: the submitted
username (catches a distributed brute force — many IPs, one account) and the
source IP. Either bucket crossing the threshold locks it, and the lock is checked
*before* the slow argon2 verify runs. Defaults: 3 failures / 120-second window →
300-second lock, returning `429 + Retry-After`.

### Client IPs behind a reverse proxy {#client-ips-behind-a-proxy}

The per-IP bucket, every security-audit row and every session record the
*caller's* address. Behind a reverse proxy that address is only available from
`X-Forwarded-For` — a header any client can forge against the directly
published app port — so Filearr honours it only when the request demonstrably
came through a proxy you trust:

- **The bundled Caddy sidecar** stamps `X-Filearr-Proxy-Trust` with
  `FILEARR_PROXY_SHARED_SECRET` on every proxied request. When the app and
  Caddy share that secret (the Proxmox deploy and the Unraid full tier set it
  on both), real client IPs appear with no further configuration.
- **A third-party proxy** (SWAG, NPM, Traefik, nginx): list its address(es)
  in `FILEARR_TRUSTED_PROXIES=10.0.0.5,172.18.0.0/16`. The chain is walked
  from the right, skipping trusted hops; the first untrusted hop is the
  client.

Without either of these the proxy's own address is recorded (you will see the
Caddy container IP on every login in the audit log). The per-username bucket
is unspoofable either way.

## Outbound webhooks (SSRF guard)

Alert and report-delivery webhooks are the only place Filearr makes outbound
HTTP requests to operator-supplied URLs, so they are fenced: the target host is
resolved and **every** DNS answer vetted before the request; private,
loopback, link-local (cloud metadata) and reserved addresses are refused by
default; the socket is pinned to the vetted IP (DNS-rebinding defence);
redirects are never followed; responses are size- and time-capped; and the
`generic` payload format is HMAC-signed. Reaching a LAN receiver is an explicit
choice: `FILEARR_WEBHOOK_ALLOWED_CIDRS` lists exact targets, or
`FILEARR_WEBHOOK_ALLOW_PRIVATE_CIDRS=true` admits RFC1918/ULA (loopback and
link-local stay denied). Details: [Alerts & notifications](alerts.md#channels).

## Signed agent updates

Agent self-update integrity does **not** trust central. Releases are Ed25519-signed
with a key that lives only on your signing machine (or hardware token); the public
key is pinned into each agent binary at build time; a mismatched sha256 or an
invalid signature refuses the update. Who takes a release is gated by the
`auto_update` key in a [configuration group](agents.md#two-groupings), and a
crash-looping new binary is **automatically rolled back** by boot counting. See
[Agents → self-update](agents.md#self-update-with-signed-releases).

Three complementary trust layers:

- **Pinned Ed25519 manifest signatures** — the operator authorized this exact
  update, valid even against a compromised central or CI. Binaries can pin
  **two comma-separated keys** (current + next) so key rotation rolls through
  the normal update channel instead of a fleet rebuild.
- **Sigstore build provenance** — every published image is attested keylessly
  by the release workflow (`actions/attest-build-provenance`: Fulcio-signed,
  Rekor-logged, no private key in custody). Anyone can verify a pull came from
  this repo's workflow: `gh attestation verify oci://ghcr.io/filearr/filearr:latest
  -R filearr/filearr`. The first-install agent binaries are baked inside the
  attested image, inheriting its provenance.
- **Unpinned builds** (installed via the central install scripts) accept
  central's dist update channel over their authenticated TLS session plus
  sha256 — the same trust their original install carried; pinned builds refuse
  unsigned bits entirely (fail-closed).

## Data-safety model (recycle bin / tombstones)

Scans **never hard-delete** (architecture invariant 4). A file gone from disk is
tombstoned `missing`; a user-deleted item becomes `trashed` and waits for a
scheduled recycle-bin purge (retention `FILEARR_RECYCLE_RETENTION_DAYS`, default
30 days). Only `active` items appear in search and browse. A `missing` item
returns to `active` automatically if a later scan sees the file again — identity
is `(library, relative path)`, so re-appearance re-attaches. See
[Operations → recycle-bin recovery](operations.md#recycle-bin-tombstone-recovery).

## Secrets management posture

- **What lives where.** Secrets (`FILEARR_SECRET_KEY`, `MEILI_MASTER_KEY`,
  `POSTGRES_PASSWORD`, `FILEARR_CA_PROVISIONER_JWK`, `FILEARR_PROXY_SHARED_SECRET`,
  the Cloudflare token) live in the container `.env` / compose `env_file` only —
  never in a committed compose file, and on Proxmox never in the (non-secret)
  `deploy.conf`.
- **Channel secrets are encrypted at rest.** Alert-channel credentials (SMTP
  password, webhook HMAC secret) are AES-GCM encrypted with an envelope key
  derived from `FILEARR_SECRET_KEY`, which is held **outside** Postgres — so a
  stolen database dump exposes no channel credentials. When the key is unset the
  alert-channels API returns 503 rather than storing plaintext.
- **Signing keys never touch the server.** The agent-release signing private key
  lives only on your signing machine; central only ever holds public/pinned
  material.
- **What is never logged.** The CA provisioner JWK, the proxy shared secret,
  raw enrollment tokens, agent enroll secrets, channel secrets, and OTTs are
  never written to logs — only *that* a key is missing/malformed, or a token's
  `jti`, is recorded.
- **`FILEARR_SECRET_KEY` is never auto-rotated** — rotating it would orphan
  already-encrypted channel secrets.

## Roles

A **role** is the coarse permission bundle attached to every user (and to
federated role mapping). Filearr ships three **builtin** roles — `admin`,
`user`, `viewer` — and lets an admin define custom ones in **Admin → Roles**.
Each role carries two things:

- **API scopes** — `read`, `write`, `admin`. The server normalises them:
  `write` implies `read`, and `admin` implies everything. A role that has the
  **admin scope bypasses path grants entirely** (the RBAC ceiling and grants
  are not consulted); this is shown as a "bypasses path grants" badge.
- **Ceiling actions** — the *maximum* set of RBAC actions (search metadata,
  download, edit, …) that a path grant may hand a member of this role. Path
  grants only ever **narrow** a user within the ceiling; they never widen it.
  A `viewer` with a "download" grant on a folder still cannot download if
  "download" is outside the viewer ceiling.

Custom roles are created from scratch or **cloned** from an existing role
(scopes and ceiling copied, then edited). Role names are stable slugs
(`[a-z0-9][a-z0-9_-]{1,31}`); the display name and description are free text.
Guardrails: builtin roles cannot be deleted, a role that is still assigned to
users cannot be deleted (reassign them first), and the builtin `admin` role can
never lose its admin scope — so you cannot lock yourself out by editing it.
More generally, Filearr refuses (`409 last_admin`) any change that would leave
no enabled account with the admin scope, including LDAP and OIDC logins whose
role map would demote the last admin (the account keeps its role, and a
`role_demotion_refused` audit event records it). For recovery if you are locked
out anyway, see [Upgrades → upgrading to this
release](deployment/upgrades.md#release-admin-hardening).

The **Compare roles** view shows a matrix of every scope and action against
every role, plus who currently holds each role, so you can pick the least
privileged role that still has every ✓ a person needs.

Custom roles are valid targets for the **federated role maps** too:
`FILEARR_OIDC_ROLE_MAP=filearr-curators:curator` and
`FILEARR_LDAP_ROLE_MAP=cn=curators,…=>curator` assign them at login exactly
like the builtins. When a user matches several mapped roles the
highest-privilege one wins — a role with the admin scope first, then
write over read, then the wider ceiling, then the builtin order. A map entry
that names a role which does **not** exist (deleted, or not created yet) is
skipped with a warning in the log and never minted as an empty role; the user
falls back to the remaining matches or to the provider's default role.

!!! warning "A role change signs the user out"
    Changing a user's role revokes all of that user's sessions immediately;
    they sign back in with the new permissions. This is deliberate — a session
    never carries stale authority.

## Session timeouts

Interactive sessions have two independent limits:

- **Idle (inactivity) timeout** — a session that makes no request for this many
  hours expires. Every request extends the window.
- **Absolute lifetime (TTL)** — a hard cap measured from sign-in, regardless of
  activity.

Both are resolved with the precedence **user > global > env**:

1. **Env defaults** — `FILEARR_SESSION_INACTIVITY_HOURS` and
   `FILEARR_SESSION_TTL_HOURS` (7 days idle / 30 days absolute out of the box).
2. **Global runtime override** — **Admin → Sessions → Session timeouts
   (global)**. Set in hours (decimals allowed, within the server's min/max);
   *Reset to default* (or saving `0`) clears the override back to env. No
   restart needed.
3. **Per-user override** — **Admin → Users → …** on a user row. Blank or `0`
   clears the override so the global/env value applies again.

Idle-timeout changes take effect **live** for existing sessions (their idle
window is re-evaluated on the next request). Absolute-lifetime changes apply to
**new** sessions only — an already-issued session keeps the cap it was created
with. Every user can see the values that apply to them on the Account page.

## Your account

The **Account** page (top-right menu) is self-service for the signed-in user:

- **Profile** — display name and contact details (email, phone). Local
  accounts can also change their **username**; federated accounts get their
  identity from the provider.
- **Password** — local accounts change their password here (current password
  required). A password change **signs you out everywhere**: every other
  session is revoked, so a leaked old credential cannot keep a session alive.
- **Appearance** — theme and layout preferences are stored server-side with
  your account, so they follow you across browsers and devices instead of
  living in one browser's local storage.
- **Sessions & timeouts** — the idle and absolute timeouts in effect for you,
  labelled with where each value comes from (env default, global override, or
  a per-user override set by an admin), plus your active sessions with
  per-session revoke and *Log out everywhere*.
