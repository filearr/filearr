# P11: tests and guardrails

**Goal:** the things reviews kept finding by hand (broken pages, contrast, layout shift, drifted types, bundle growth) fail CI.
**Branch:** `claude/frontend-p11-guardrails`, on top of P10. Rulings adopted under the same standing approval as P10.

## Rulings
1. End-to-end tests run the real thing: built console, real API, worker, Postgres 18, Meilisearch. No mocks; the earlier mock
   harness drifted from the API. Seed is small and generated. One browser (Chromium).
2. They run as their own CI job. Not a gate for the image push at first run, but part of the required `ci` workflow.
3. Every route is opened at phone and desktop width in both themes: no console error, no failed API call, no axe violation,
   layout shift under 0.1, no sideways scrolling.
4. Bundle budget is a number in the repo: entry and largest page chunk, checked after the build.
5. API types: a script compares the hand-written TypeScript interfaces with the server's OpenAPI schema by field name, only
   for endpoints that declare a response model. Full generation is parked (most routes return plain dicts).
6. ESLint is parked: svelte-check plus TypeScript strict already run; a new rule set would mean a large unrelated diff.
   `svelte-ignore a11y` needs a reason, checked by a test. `npm audit` gates on high severity in shipped dependencies.

## Tasks
- [x] 1 e2e stack (`frontend/e2e/serve.py`), Playwright config, route sweep, flows
- [x] 2 Fix what the sweep finds
- [x] 3 Bundle budget, svelte-ignore reasons, npm audit, duplicate row keys (F-37, F-56)
- [x] 4 API type comparison
- [x] 5 CI job, docs for contributors, merge, publish

**Outcome (2026-12-15):** done; 112 page checks and 11 flows pass locally. The sweep found one problem (layout jump on
admin/keys at phone width, fixed). The e2e job gates the image push, because build.yml waits for the whole ci workflow.
