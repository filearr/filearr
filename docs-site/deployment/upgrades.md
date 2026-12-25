# Upgrades & migrations

Filearr upgrades are designed to be low-drama: the database bootstrap is
idempotent, the search index is disposable and rebuildable, and migrations are
managed by Alembic.

## The golden rule: back up Postgres first

Before any upgrade, take a Postgres dump. It is the only irreplaceable store.

```bash
cd /opt/filearr
docker compose exec -T postgres pg_dump -U filearr -Fc filearr > filearr-$(date -u +%Y%m%dT%H%M%SZ).dump
```

See [Backup & restore](../operations.md#backup-and-restore) for the full
procedure and how to verify a dump.

## Docker Compose upgrade

```bash
cd /opt/filearr
git pull                                        # or fetch the new source
docker compose build --pull                     # rebuild the app/worker image
docker compose up -d                            # app auto-runs the idempotent migrate on start
```

The app container runs `scripts/init_db.py` itself on start, so `up -d` is the
whole migration step. To watch migration output explicitly (or if you set
`FILEARR_AUTO_INIT_DB=false`), run it by hand first — it is idempotent either
way:

```bash
docker compose run --rm app python scripts/init_db.py
```

## Proxmox LXC upgrade

Just re-run the deploy script — it pushes the new source, rebuilds, and runs the
idempotent bootstrap for you:

```bash
bash proxmox/deploy-proxmox.sh
```

The script verifies (via a build stamp) that the running image was actually built
from the source it just pushed, and runs a functional smoke test. If the stamp
mismatches, retry with a forced clean build: `FORCE_REBUILD=1 bash proxmox/deploy-proxmox.sh`.

## Upgrading to this release: admin, auth and agents hardening {#release-admin-hardening}

This release changes behaviour that scripts, proxies and API keys can depend
on. Read this list before you upgrade.

**Cookie-authenticated changes now need a matching Origin.** Every POST, PUT,
PATCH or DELETE made with the console's session cookie must carry an `Origin`
(or `Referer`) header naming this instance. Anything else gets
`403 origin_mismatch`. Requests with an API key (`Authorization: Bearer`) are
exempt. The bundled Caddy configurations already work. If you run your own
reverse proxy, it must either:

- keep the browser's `Host` header (or send `X-Forwarded-Host`), **and**
  send `X-Forwarded-Proto`; or
- you set `FILEARR_PUBLIC_BASE_URL` to the address you browse to
  (for example `https://filearr.example.com`).

If the console is embedded in another site, list that site's origin in
`FILEARR_ALLOWED_ORIGINS`. Symptom when this is wrong: you can sign in and
browse, but every save in the console fails with "Request refused: its Origin
does not match this Filearr instance". See
[Security → Origin check](../security.md#origin-check).

**API-key scopes expand.** `write` now implies `read`, and `admin` implies both,
at mint time and on every request. An existing key that holds only `write` can
now read. No key gains anything beyond what its highest scope already implied.

**Some routes now need an `admin` key.** A `write` key now gets 403 on:

- `GET /api/v1/system/logs`
- `/api/v1/agent-commands` (list, get, cancel)
- the fleet commands: suspend, maintenance, re-extract, reconcile, inventory,
  rehash, triggering an agent self-update, and creating, cancelling or
  promoting a release rollout

Move any automation that calls these to an `admin` key.
`GET /api/v1/system/about` still works with `read`, but omits host and agent
details for non-admins.

**The last admin cannot be removed.** Filearr refuses (`409 last_admin`) any
change that would leave no enabled account with the admin scope: demoting,
disabling or deleting it, or removing the admin scope from its role. This
includes doing it to yourself. LDAP and OIDC logins follow the same rule. They
re-apply the group-to-role map at every login, but if that would demote the
last admin, the account keeps its current role. Filearr then logs a warning and
writes a `role_demotion_refused` audit event. Fix the role map, or give another
account an admin role first.

If you are locked out anyway (for example, the only admin is a directory
account you can no longer sign in with), restore admin rights to a local
account from the database:

```bash
docker compose exec -T postgres psql -U filearr filearr -c \
  "UPDATE principals SET global_role = 'admin', disabled_at = NULL
     WHERE id = (SELECT principal_id FROM users WHERE username = 'admin');"
```

**Env-sourced directory endpoint passwords move into the database on first
save.** If `FILEARR_LDAP_DIRECTORIES` supplies the AD directory-sync endpoints
and their `bind_password`s, the first time you save the **AD directory sync**
panel in the console, the endpoint list, including those passwords (encrypted
with `FILEARR_SECRET_KEY`), is copied into the database. From then on the
console copy wins. Later changes to `FILEARR_LDAP_DIRECTORIES` are ignored
until you clear the console override.

**Stored secrets do not follow a new server.** When you change the LDAP
server URL or bind DN, or the OIDC issuer, you must re-enter the bind password
or client secret, or explicitly clear it. Otherwise the save, Test and
fetch-certificate actions are refused with `422 secret_rebind_required`.

Directory-sync endpoints follow the same idea, with these rules:

- An endpoint keeps its own stored password only while its `server` stays
  the same. Change the `server` and you must enter the password again.
- **Only an endpoint on the LDAP login server itself** (the same
  `ldap_server`) uses the global service bind DN and password when it has
  none of its own. Before this release, every endpoint without its own
  `bind_dn` or `bind_password` used the global ones, whatever its server.
  Now an endpoint on any other server binds with its own credentials or with
  none, so the global service password is never sent to another host.
- Adding an endpoint on another server without a `bind_password`, while a
  global service password is set, is refused with
  `422 secret_rebind_required`. Enter a password for that endpoint, or tick
  **Save without a password** to save it without one.

**Action:** a cross-forest endpoint that used to rely on the global service
account now syncs without credentials, and usually fails with a bind error
in the sync results. Give each such endpoint its own `bind_dn` and
`bind_password`.

Smaller API changes in the same release:

- Publishing a config group while one of its rollouts is live is refused with
  `409 rollout_active` unless the request sets `"supersede_rollout": true`.
  That cancels the live rollout in the same transaction.
- Config groups and presets accept `if_version`; a stale edit gets
  `409 version_conflict`.
- Deleting a role that is still assigned gets `409 role_in_use`.
- Commands to a still-`pending` agent get `409 agent_pending`.
- An LLM key's `path_scope` must be blank (unscoped) or an ltree path that
  starts with the library label `lib_<32 hex>`. Anything else is a 422.
- Starting the API with more than one worker (`WEB_CONCURRENCY` or
  `--workers` > 1) logs an error. Single-process is the supported deployment.

## Upgrading: file types, RAW and HEIC photos {#release-content-types}

Extraction now handles four kinds of file that used to end up on the errors list:

- TypeScript (`.ts`, `.mts`) is filed under source code instead of video, and
  git `.idx` files are no longer treated as subtitles.
- Camera RAW photos get their real dimensions, and a thumbnail from the preview
  the camera stored in the file.
- HEIC/HEIF photos get dimensions and thumbnails.
- RAR archives with a compressed comment can be listed.

Files that already failed are not retried by themselves. After the upgrade, use
**Retry all failed** on the Libraries page (or `POST /api/v1/system/retry-extracts`
with a `write` key). RAW photos that were recorded *without* an error may still
show the size of their embedded thumbnail until they are extracted again.

### Sideways photo thumbnails

Photo thumbnails now follow the rotation stored in the photo, so portrait phone
pictures are no longer shown on their side. Nothing needs to be run:

- **Libraries on the server:** each photo's old thumbnail is replaced the first
  time it is viewed. Expect the first visit to a page of photos to be slower.
  Video, audio and PDF thumbnails are kept.
- **Libraries on an agent:** the agent has to be upgraded too. It then redoes its
  photo thumbnails in the background, a few per second. Until then its old
  thumbnails keep working. Upgrade the server first, as usual.

The daily thumbnail cleanup removes the replaced files.

## Upgrading: LDAP passwords and connection security {#release-ldap-transport}

A stored LDAP password is no longer sent over a less protected connection than
the one it was saved for. You must enter the password again (or clear it) when you:

- turn off certificate verification or StartTLS, or allow plaintext;
- change the trusted CA while verification is on. This includes renewing it.

Making the connection stricter does not ask for anything. The API answers
`422 secret_rebind_required`, as it already did for a changed server.

Directory-sync endpoints follow the same rule. An endpoint with its own password
that inherits one of these settings from the login form blocks the change there:
set that option on the endpoint first (`tls_verify`, `start_tls`,
`allow_plaintext`, `tls_ca_cert_file` or `tls_ca_cert_pem`).

**Fetch from server** no longer sends the bind password to a server nobody has
checked. If the CA can only be read with the service account, it shows the
server's fingerprint and asks you to confirm it first. Scripts that call
`POST /api/v1/auth-config/ldap/fetch-cert` get `confirm_sha256` back and repeat
the call with it as `confirmed_sha256`.

Nothing changes for a configuration that is already saved.

## Upgrading: steadier scans and a lighter night {#release-review3}

**The first start takes longer.** Two database indexes are built (duplicate
lookup and permission snapshots). Scans and searches keep working meanwhile.

**The first night rebuilds the search index once more.** After that the nightly
job only checks the documents and repairs the ones that differ, so it no longer
needs room for a second copy of the index every night. To get it over with, use
**Rebuild search index** on the Jobs page.

What changes in behaviour:

- A scan no longer fails because a folder disappears while it runs. Files below a
  folder it cannot read keep their status instead of being marked missing.
- Deleted files leave the search results right after the scan.
- A busy worker is declared dead after 3 minutes, not 30 seconds
  (`FILEARR_JOB_STALL_HEARTBEAT_SECONDS`). If you set this variable yourself to a
  low value, remove it.
- An on-screen report page is stopped after 60 seconds
  (`FILEARR_REPORT_PAGE_TIMEOUT_S`); exports are not.
- A sidecar file (`.nfo`, artwork) whose own media file is gone is only attached to
  another file in the folder when one file there is clearly the main one.

**Agents.** Upgrade them after the server. On Windows, the agent service now limits
its folder under `C:\ProgramData` to SYSTEM and Administrators: it holds the
agent's private key, the catalogue of that machine, its logs and downloaded
updates. To read those files, use an elevated prompt.

## Upgrading: console updates and security headers {#release-delivery}

- **Updates reach open tabs by asking.** When the server has been updated, the
  console shows *A new version of Filearr is ready* with a **Reload** button. It no
  longer reloads by itself, which could discard a half-filled form. The first
  upgrade to this version may still need one manual reload.
- **Security headers.** The server now sends a content security policy for the
  console, `X-Content-Type-Options` and `Referrer-Policy`. Other sites can no longer
  show the console in a frame. **If a dashboard (Homarr, Organizr, Homepage) embeds
  it, set** `FILEARR_FRAME_ANCESTORS`, for example
  `'self' https://dash.example.com`.
- Downloads of backups and stored exports go straight to disk and show the
  browser's own progress.

## Upgrading: faster search updates and safer agents {#release-agent-safety}

- **Search updates are written in batches.** Each extracted file used to wait for its
  own search update, which on a large catalog kept nearly every worker slot waiting.
  Large retries, first scans and the semantic backfill finish much sooner. The change
  adds one small table; nothing needs rebuilding.
- **The semantic backfill no longer queues the same items several times over.**
  Duplicate jobs left from before the upgrade finish quickly, since each finds its
  item already done.
- **New alert: System: agent certificate expiring.** It fires when an agent cannot
  renew its certificate and less than 12 hours are left. Like the other system alerts
  it starts disabled: attach a channel and enable it under **Alerts**.
- **Agent updates are checked against the server.** A new agent version is kept only
  once the server has accepted a request from it. If the server keeps refusing it for
  15 minutes, the agent goes back to the previous version and the Agents page shows
  **update undone**. This applies from the next agent update on.
- **An agent runs one scan at a time**, including scans started by hand.
- **The map's background tiles work again.** The previous release blocked them in the
  browser for everyone who had turned them on. A tile server of your own has to use
  `https://`, or share its address with Filearr.

## Upgrading: the Health page {#release-health-page}

- **New page: Health** (administrators). It lists what needs attention, and the navigation
  shows how many things do. See [the Health page](../operations.md#health-page).
- **Reports stream straight to disk**, like backups already did, so a report over the
  whole catalog no longer has to fit in the browser's memory. A custom report is saved
  under its own name. To stop a download, use the browser's own download list.
- **The manual and the API pages load nothing from other sites.** Diagrams and the LLM API
  page (`/api/llm/v1/docs`) now work without internet access. `/api/llm/v1/redoc` is gone.
- **The Agents page loads in parts**: one failing request no longer blanks the page. The
  chosen sort order is kept when you switch between sections.
- **Open tabs ask less often** while the server is failing, and the Jobs page while
  nothing is running.
- **"Copy as Markdown" on the About page** removes folder paths, searches and credentials
  from the error list, since it is often pasted into public bug reports.

## Upgrading: faster folders and quieter scans {#release-fast-folders}

- **The first start takes longer.** The upgrade builds six database indexes, which can take
  several minutes on a catalog of more than a million files. The console is not available
  until it is done. Let it finish: an interrupted build is started again on the next start.
- **Folder pages open much faster** in large libraries, however many files the folders hold.
- **Scans write far less.** A scan used to rewrite the row of every file it saw, and made
  folder pages slow until the database had cleaned up. Now only changed files are written,
  and a scan of a large library needs a fraction of the memory.
- **"Last seen" is refreshed about once a week**, not on every scan, for a file that has
  not changed. Automation that reads `last_seen` should use the scan history for "was it
  there last night".
- **"Contains" searches in report queries and custom reports use an index.** It needs the Postgres
  extension `pg_trgm`, which is part of the standard image and is enabled automatically.
  With a database of your own where it is missing, everything works as before, only slower.
- **Custom reports may list more items.** Excluding a word or a value (`-draft`) used
  to drop every item that has no title or no such value as well. A number filter
  such as `meta.bitrate:>500` now skips items holding text there instead of failing.
- **The dashboard and the overview pages reuse slow counts** for up to a minute.
- **The console does less work in large tables and result grids**, and the map loads
  its points with much smaller requests.

Agents, from their next update:

- **`.ts`, `.mts` and `.idx` files are told apart by content**, as on the server: TypeScript
  no longer counts as video. This applies to new and changed files.
- **Files that vanished leave the agent's own index after a week.** The server's recycle
  bin is not affected.
- **Less repeated work**: thumbnails are only tried for what changed, with longer pauses
  after a failure, and reports in the agent's web page no longer hold up replication.
- **On Windows, a file the agent is reading can be deleted or renamed** by its owner.
- Pipes, sockets, devices and Windows junctions are no longer listed as files. Those already in
  the catalog are marked missing by the agent's next scan.

## Upgrading: a tidier Libraries page and Reports list {#release-tidier-console}

- **Libraries:** each row keeps **Scan** and **Browse**. Everything else, with Delete
  last, is in the **⋯** menu. Schedules are shown in your local time; point at one for the
  stored UTC expression.
- **Buttons a role may not use are no longer shown** on the Libraries page. Viewers only
  browse; users can also scan, retry and diagnose; adding, editing and deleting a library
  needs an administrator. The server always refused these, so no access changes.
- **Reports are grouped** into catalog health, space and duplicates, and permissions, with one
  line each. The full explanation is under **About this report**.
- **Clearer names:** "Targeted…" is now **Scan a folder…**, and "Reap now" on the Jobs page is
  **Clear stuck jobs**. API paths have not changed.

## Upgrading: import connections {#release-import-connections}

- **New: Sonarr, Radarr and Lidarr can report an import**, and Filearr scans that folder within
  seconds. Set it up under **Admin → Imports**. See
  [Sonarr, Radarr, Lidarr and other tools](../import-connections.md).
- **Any other tool can do the same** with one web request that names the file or folder. See
  [Other tools](../import-connections.md#other-tools).
- **Scanning a single folder is much faster in a large library.** It reads only that folder's
  part of the catalog.
- **Two scans that find the same new file no longer make one of them fail.**

## Upgrading: scheduled reports follow access limits {#release-report-access}

Nothing to do if every user of your Filearr is an admin.

- **A scheduled report now covers only what its creator may download.** Before, a user with
  write access who was limited to some folders could schedule a report over the whole catalog,
  and could change the schedules of others.
- **Check the schedules you already have.** Filearr did not record who made them, so they keep
  covering everything. Under **Reports → Scheduled reports**, delete any that a limited user
  made, and have that user create it again.
- **The Library health report counts only the files a limited user may see**, and lists only
  libraries that hold one.
- API: `POST /report-schedules` ignores `owner_principal`. The creator is the owner.

## Upgrading: warnings about unusual changes {#release-unusual-changes}

- **New: a scan that finds very many files changed at once leaves a warning** on the Health
  page, as ransomware or an accident would cause. See
  [Unusual changes](../operations.md#unusual-changes).
- Nothing to set up for the Health page. To be told, turn on the rule **System: unusual
  changes** on the Alerts page and give it a channel. Until then the Health page may say that
  nobody is told about unusual changes.
- For a library whose files are replaced all the time, such as camera recordings, raise the
  limit or set it to 0 in the library's settings.

## Upgrading: check file contents {#release-check-file-contents}

- **New: Filearr can read files again and warn when their contents changed** while size and
  date did not. Off by default. Switch it on per library under **Libraries → Edit → Check
  file contents**. See [Check file contents](../operations.md#check-file-contents).
- To be told, turn on the rule **System: changed file contents** on the Alerts page and give
  it a channel.
- API: Health findings carry `checked_url`, where **Mark as checked** posts to.

## Upgrading: room for the backup test {#release-backup-test-room}

- `scripts/verify-backup.sh` takes `PG_SPACE=disk` (or a size such as `12g`) when a backup
  does not fit in the default 4 GB of memory. See [Room for the test](../operations.md#verify-space).

## Upgrading: quicker error counts and embedding checks {#release-catalog-lookups}

- On large catalogs the count of unreadable files could time out. Health then showed **File
  reading** as not checked, and the alert job kept the database busy every minute. It is now
  counted one library at a time.
- The job that looks for files missing from semantic search uses an index instead of reading
  every file's metadata. The first start builds that index, which can take a few minutes on
  a large catalog; scans can keep writing meanwhile.

## Upgrading: file checks run once a night {#release-file-check-restarts}

- Fixed: **Check file contents** started again every hour while it was still running, and
  the earlier copies kept reading beside the new one. A night could read far longer and
  faster than `FILEARR_VERIFY_HOURS` and `FILEARR_VERIFY_RATE_MBPS` allow. Restarting the
  worker for this upgrade ends any extra copies. Results already stored are kept.
- Fixed: at the end of its time the check went past every file that was left, which took
  extra time on large catalogs, and logged them all as too large to read. It now stops, and
  the log names only files that do not fit in a whole night.
- The Jobs page no longer marks healthy long jobs, such as the nightly search check, as
  stalled after an hour.

## Upgrading: clearer file check results {#release-file-check-coverage}

- A file that does not match its checksum the first time it is checked is now a warning, not a
  problem, and is listed apart. Older versions could keep the checksum of an earlier version of
  a file, so such a file is often fine. Open it, then choose **Mark as checked**.
- Files already listed before this upgrade stay listed as problems until you mark them.
- The Health page and the log now say how many files the last run read and how many still wait
  for their first check. The numbers appear after the first run that finishes.
- The upgrade adds one small column to the database.

## Upgrading: gap reports, similar photos and saved search alerts {#release-catalog-insights}

- New [reports](../reports.md): missing episodes, missing tracks and similar photos. Similar
  photos is filled in by a new nightly job (05:15 UTC, at most 45 minutes each night). A large
  photo collection takes several nights.
- A saved search can now [alert on new files that match it](../alerts.md#saved-search-alerts).
  An administrator turns it on per search, on the Search page.
- A file renamed to another type (`notes.txt` to `notes.mkv`) now gets the new type and is read
  again. Before, it kept the old type.
- Renamed or moved **empty** files are now listed as gone and new, with a new item each. They
  all have the same contents, so Filearr could give one file's tags to another.
- A scheduled scan that could not be queued is tried again the next minute.
- The console starts even when the search server is down, and sets up search once it answers.
- New optional setting: `FILEARR_HSTS_SECONDS`, for
  [HTTPS only](../reference/configuration.md#authentication-sessions). Off by default.
- The upgrade adds two columns and one table to the database.

## Upgrading: scan failure alerts and a quicker Health page {#release-scan-alerts}

- The rule **System: scan failure** now also fires when a scan was cut off because its worker
  stopped, for example by an upgrade in the middle of a scan. Before, only the Health page
  said so. To avoid the alert, upgrade while no scan is running.
- The Health page drops a failed scan as soon as a later one succeeds, and the count beside
  **Health** updates every minute instead of every five.
- The low-disk and maintenance banners are easier to read.
- Nothing to set up, and no database change.

## Upgrading: copied folders, film copies and vanished files {#release-folder-insights}

- New [reports](../reports.md#canned-reports): copied folders, films kept more than once,
  leftover folders and vanished files. Copied folders is filled in by a new nightly job
  (07:20 UTC, about a minute per 1.5 million files, all of it in the database).
- **Copies elsewhere?** on the Browse page says how much of a folder also exists outside it.
- The Libraries page shows how much each library grew in the last 30 days. A daily job stores
  the sizes from now on; earlier days come from past scans.
- The upgrade adds two tables to the database.

## Upgrading: nightly tasks at night, and missing files in Browse {#release-local-times}

- **Nightly tasks now run at night where you live.** Their built-in times are read in the
  container's `TZ` (or `FILEARR_TIMEZONE`), not in UTC. If `TZ` is set, they move by that
  difference once. A time you changed yourself stays as it is, and so do library scan times.
  Check on the Jobs page that a long task does not start together with a big scan.
- **Browse** marks files that are gone from the disk and counts them apart.
- Rows of reports about folders open the folder in Browse.
- A disk that is slow to say how much space is free no longer holds up the console, new
  thumbnails or the start of the worker. The log names the folder that was slow.
- The Docker image and the tests now install the same versions, from `backend/uv.lock`.
- The upgrade adds one small index and one column to the database.

## Upgrading: removing missing files, keeping report rows, recently added {#release-keep-and-clean}

- **Missing files…** in Browse removes the entries of files that are gone for good. It can be
  [undone for 30 days](../operations.md#remove-missing). Nothing is removed unless you do it.
- **Keep** on a report row leaves it out until something about it changes.
- Reports that took long open at once, from a [stored result](../reports.md#keep-rows).
- **Timeline** has a second view, **Recently added**: what came in on which day, by folder.
- The upgrade adds a column, an index and four small tables to the database. The index takes
  about a minute per million files, while everything keeps working.

## Upgrading: search vectors in their own table {#release-vector-table}

Only if [semantic search](../reference/configuration.md) is or was on:

- The vectors move out of the files' metadata into a table of their own. Reports that read the
  metadata of many files are several times faster, and backups are much smaller.
- The worker moves them after the upgrade, starting within ten minutes: about ten minutes per
  million files on a fast disk, longer on a slow one. Everything works meanwhile; files that came
  in during that time become findable by meaning afterwards. The log says when it is done
  (`search vectors: … moved to their own table`).
- The database first **grows** by about 2 GB per million files and writes about 15 GB per million
  files to its log. The space that becomes free inside it is used again later; it does not shrink by
  itself.
- **Backups no longer contain the vectors.** After a restore the worker makes them again:
  30,000 files per hour with the default settings. The normal search works at once.
  `FILEARR_BACKUP_VECTORS=true` puts them into the backup.
- A document whose text changes gets a new vector. Before, it kept the old one.
- Going back to an older version means making all vectors again.

## Migration behavior (Alembic)

The bootstrap, `scripts/init_db.py`, is **idempotent** and handles every state:

- **Brand-new database** — creates the schema, stamps the Alembic baseline, runs
  migrations to head.
- **Existing database, no `alembic_version` table** (a restore from an
  unstamped dump) — **stamps the baseline**, then upgrades to head.
- **Up-to-date database** — a no-op beyond confirming head.

It then applies the Procrastinate job-queue schema (guarded — Procrastinate's own
schema step is not idempotent) and ensures the Meilisearch index exists.

Inspect state directly if you need to:

```bash
docker compose exec app alembic current   # revision the DB is at
docker compose exec app alembic heads      # revision the code expects
```

!!! note "Postgres 18 is required"
    The Alembic baseline uses `uuidv7()` server defaults, so Postgres 18+ is
    required and the migration fails fast on older Postgres.

## Rebuild the search index after field changes

Meilisearch is a disposable projection. Any upgrade that changes **indexed
fields** requires a rebuild so the projection matches the new schema:

```bash
curl -X POST http://localhost:8484/api/v1/system/rebuild-index
```

The rebuild uses a shadow-index swap, so live search stays up during it. A
notable case: enabling **path-scoped RBAC search** adds a scope attribute to the
index; until the rebuild completes, scoped non-admin users fail *closed* to empty
results (admins and API keys are unaffected).

## Downgrades

Alembic downgrades exist but are **best-effort** and can lose recycle-bin data.
Always take a fresh dump before downgrading, and rebuild the search index
afterward.
