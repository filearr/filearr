# ---- frontend build ----
FROM node:24-slim AS frontend
WORKDIR /build
# The lockfile is REQUIRED (no glob): `npm ci` installs exactly what it pins
# and fails if it is missing or out of step with package.json.
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ .
# Release version (build.yml passes the tag, or <branch>-<sha7>); vite bakes it
# into __APP_VERSION__, the footer's fallback until /version answers. Empty on a
# bare `docker build` -> vite.config.ts treats blank as "dev". Declared after the
# dependency layers so a new version only re-runs the build itself.
ARG FILEARR_VERSION=
RUN FILEARR_VERSION="$FILEARR_VERSION" npm run build

# ---- agent distribution build ----
# Cross-compile the Go agent for every supported install target so central can
# serve first-install binaries itself (/api/v1/agent-dist — no GitHub, no ghcr
# needed on the operator's LAN). Static (CGO off), same -trimpath/-ldflags as
# agent/Dockerfile; VERSION/UPDATE_PUBLIC_KEY mirror that image's build args.
# Go cross-compilation is host-arch-independent, so this stage is pinned to the
# BUILD platform: on a multi-arch buildx run it compiles once natively instead
# of once more under qemu (the output binaries are identical either way).
FROM --platform=$BUILDPLATFORM golang:1.26-alpine AS agentdist
WORKDIR /src
COPY agent/go.mod agent/go.sum ./
RUN go mod download
COPY agent/ .
ARG VERSION=0.0.0-dev
ARG UPDATE_PUBLIC_KEY=
# The stamp must be a URL-safe token (main-1a2b3c4, v1.4.0-1a2b3c4): the dist
# bake doubles as a VIRTUAL update release, so its version rides in artifact-
# download URL paths and must pass central's _SAFE_VERSION check — no spaces.
RUN set -eu; \
    V="${VERSION%%@*}"; SHA="${VERSION#*@}"; \
    if [ "$SHA" != "$VERSION" ]; then V="$V-$(echo "$SHA" | cut -c1-7)"; fi; \
    mkdir -p /out; \
    for target in windows/amd64 linux/amd64 linux/arm64 darwin/amd64 darwin/arm64; do \
      GOOS="${target%/*}"; GOARCH="${target#*/}"; ext=""; \
      [ "$GOOS" = "windows" ] && ext=".exe"; \
      CGO_ENABLED=0 GOOS="$GOOS" GOARCH="$GOARCH" go build -trimpath \
        -ldflags "-s -w -X \"main.Version=$V\" -X \"github.com/filearr/filearr/agent/internal/update.PublicKeyBase64=$UPDATE_PUBLIC_KEY\"" \
        -o "/out/filearr-agent-$GOOS-$GOARCH$ext" ./cmd/filearr-agent; \
    done; \
    printf '%s\n' "$V" > /out/VERSION

# ---- documentation site build ----
# The mkdocs manual is baked into the image so every instance serves its own
# documentation at /docs (offline/LAN-capable). Output is arch-independent ->
# build-platform pinned, same rationale as agentdist. Base image matches the
# runtime stage so no extra base pull; mkdocs-material mirrors what the Pages
# workflow installs, and --strict mirrors its validation.
FROM --platform=$BUILDPLATFORM python:3.14.6-slim AS docs
WORKDIR /docs
RUN pip install --no-cache-dir mkdocs-material
COPY mkdocs.yml ./
COPY docs-site/ ./docs-site/
# Mermaid is vendored, not loaded from unpkg (the /docs CSP allows no
# third-party script): a pinned release, integrity-checked against the
# committed sha512 (a mismatch fails the build), then the built site is checked
# to load it and no external script.
COPY scripts/docs_mermaid.py ./scripts/
RUN python scripts/docs_mermaid.py fetch \
 && python -m mkdocs build --strict \
 && python scripts/docs_mermaid.py check site

# ---- backend runtime ----
# python:3.14.6-slim: every pinned C-extension dep ships cp314 wheels
# (verified against PyPI 2026-07-27); patch-pinned like the rest of the stack.
FROM python:3.14.6-slim AS runtime
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# libmagic + libmediainfo for python-magic / pymediainfo; ffmpeg provides ffprobe.
# P3-T6 OCR: tesseract-ocr (engine) + poppler-utils (pdftoppm, scanned-PDF raster).
# P3-T11 EXIF/GPS: libimage-exiftool-perl (the real exiftool binary; subprocess
# only, never linked in-process). These binaries are runtime-only — the OCR pass is
# per-library opt-in (default OFF) and the EXIF pass runs for images.
# P12-T5 PDF thumbnails: NO apt package needed -- the pypdfium2 wheel bundles
# libpdfium (the PDFium C library) inside the wheel, so page-1 render works with
# the pip install alone (deliberately unlike libvips/poppler, which would each add
# an apt dependency + an independent CVE surface).
RUN apt-get update && apt-get install -y --no-install-recommends \
      libmagic1 libmediainfo0v5 ffmpeg \
      tesseract-ocr poppler-utils libimage-exiftool-perl \
    && rm -rf /var/lib/apt/lists/*

# BK-T3: pg_dump for the in-app backup ("Back up now" on the Jobs page).
# Debian trixie ships postgresql-client-17 at most, and pg_dump must be >= the
# SERVER's major version (18.4 here) or it can emit an archive missing
# catalogue constructs it does not understand — a dump that restores "fine" and
# is quietly incomplete, which is the exact failure class BK-T1 exists to
# eliminate. So the client comes from PGDG, pinned to 18 to match the compose
# Postgres. The task ALSO checks `pg_dump --version` against `SHOW
# server_version_num` at runtime and refuses rather than writing a partial
# dump, because this pin and the server can drift apart on an operator's stack.
# Key via the keyring file (not apt-key, removed in Debian 12+).
RUN set -eu; \
    apt-get update; \
    apt-get install -y --no-install-recommends curl ca-certificates gnupg; \
    install -d /usr/share/postgresql-common/pgdg; \
    curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
      -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc; \
    echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] \
https://apt.postgresql.org/pub/repos/apt $(. /etc/os-release && echo "$VERSION_CODENAME")-pgdg main" \
      > /etc/apt/sources.list.d/pgdg.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends postgresql-client-18; \
    apt-get purge -y --auto-remove curl gnupg; \
    rm -rf /var/lib/apt/lists/*; \
    pg_dump --version

WORKDIR /app
COPY backend/pyproject.toml ./
RUN uv pip install --system -r pyproject.toml
# P8-T3 (2026-08-19): the apprise alert channel ships IN the image. It stays an
# optional extra for bare-Python installs (pyproject `[apprise]`), but every
# supported deployment (compose, Unraid, Proxmox) runs this image, and a
# channel type the console offers must work without a rebuilt image. Pinned
# via the extra's `==`; ~30 MB of pure-Python deps.
RUN uv pip install --system "apprise==1.12.0"
COPY backend/ .
COPY --from=frontend /build/dist ./static
# Bundled documentation served by the /docs StaticFiles mount in main.py.
COPY --from=docs /docs/site ./docs-site-html
# First-install agent binaries served by /api/v1/agent-dist (FILEARR_AGENT_DIST_DIR
# overrides; the API 404s gracefully when the directory is absent in dev).
COPY --from=agentdist /out ./agent-dist
# Operator lifecycle script served templated by /api/v1/agent-dist/
# manage-windows-agent.ps1 (dev checkouts fall back to the repo scripts/ dir).
COPY scripts/manage-windows-agent.ps1 ./agentscripts/manage-windows-agent.ps1

ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app
# Build identity for /version (filearr.buildinfo): CI passes the commit, ref
# and build time; a local `docker build` without them falls through to the
# runtime fallback (still non-null). Declared late so a new commit only
# invalidates this metadata layer, not the dependency layers above.
ARG BUILD_COMMIT=
ARG BUILD_REF=
ARG BUILD_DATE=
ENV FILEARR_BUILD_COMMIT=$BUILD_COMMIT FILEARR_BUILD_REF=$BUILD_REF FILEARR_BUILD_DATE=$BUILD_DATE
# Same release version as the frontend stage, reported by /version app_version
# (buildinfo.app_version). An empty value is treated as unset there, so a bare
# `docker build` still reports the package __version__.
ARG FILEARR_VERSION=
ENV FILEARR_VERSION=$FILEARR_VERSION
EXPOSE 8000
# Entrypoint auto-runs the idempotent scripts/init_db.py bootstrap for the APP
# command only (waits for Postgres; FILEARR_AUTO_INIT_DB=false opts out) — an
# Unraid/compose first start needs no manual console step. Worker/watcher
# command overrides skip it and pass straight through to exec.
#
# UR-T2 (2026-08-12) added a THIRD shape: the single-word command `all` runs the
# bootstrap once and then supervises uvicorn AND the worker as children of one
# process (unraid/filearr.xml uses it via Post Arguments). CMD below is
# deliberately unchanged — merged mode is strictly opt-in, and compose keeps its
# separate app/worker services so `--scale worker=N` still works.
RUN chmod +x scripts/docker-entrypoint.sh
ENTRYPOINT ["/app/scripts/docker-entrypoint.sh"]
# app:    uvicorn filearr.main:app
# worker: procrastinate --app=filearr.worker.proc_app worker
# both:   all
CMD ["uvicorn", "filearr.main:app", "--host", "0.0.0.0", "--port", "8000"]
