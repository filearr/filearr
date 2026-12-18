# File re-verification (design 2026-12-17, option B)

**Why:** Unraid parity on XFS cannot tell which disk holds a damaged file, and a scan only sees
size and modified date. Photos and documents cannot be downloaded again, so their contents should
be re-read now and then and compared with a stored checksum.

**Approaches:** A. every library, one rolling round (135 TB: about 250 nights at 50 MB/s, 3 h).
B. only libraries switched on (chosen; the user starts with photos and documents). C. a button per
library only (easy to forget).

**Design**
- `libraries.verify_files` (bool, default false). Switch in the library settings. Agent libraries:
  switch hidden, never checked.
- Maintenance job `verify_files` ("Check file contents"), default nightly 01:00, editable on the Jobs
  page. Each run stops after `FILEARR_VERIFY_HOURS` (3) and reads at most `FILEARR_VERIFY_RATE_MBPS`
  (50). Skipped in maintenance mode. Does nothing when no library is switched on.
- Order: never-checked first, then longest ago (the `file_checks` table since 2026-12-18; before that `items.last_verified_at`, which is
  for agent items). Active files, no symlinks, all sizes (the 1 GiB hash ceiling
  does not apply: reading the big ones is the point).
- Per file: stat first. Size or date differ from the catalog: skip (the scan's job). Then read the
  whole file (throttled inside the reading thread, gives up at the end of the window).
  - no stored `content_hash`: store it (first read is the baseline), stamp.
  - same: stamp. Old 16-character checksums compare with xxh3-64 and are upgraded.
  - different: keep the stored checksum, add a row to `damaged_files` (item, library, path, stored,
    found, found_at), stamp. One open row per item.
- An open row closes by itself when a later check matches the stored checksum again (a good copy was
  restored) or the file was changed and re-read by a scan (stored checksum no longer the one recorded).
- Health page, "Files": one finding per library with the count and up to 5 paths. "Mark as checked"
  accepts the new contents (stored checksum := found) for that library's open rows. Audited.
- Alert: event `file_damage`, seeded rule "System: changed file contents", off by default like the
  others; one event per run with the count.
- Jobs result: files checked, bytes read, first readings, changed, and how far the current round is.

**Not included:** agent libraries, repairing anything (media is read-only), per-item display.
