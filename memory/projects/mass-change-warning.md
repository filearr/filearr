# Mass-change warning (approved 2026-12-17, option B)

**Why:** a scan that finds half a library rewritten looks like any other. Ransomware and accidents should be noticed.

**Approaches:** A. counts only (a music retag is a false alarm). B. counts and a look at the first bytes of changed files
(chosen). C. learn what is normal (weeks of history, hard to explain).

**Design**
- A scan collects, at almost no cost: files that came with a known file's name plus a new ending while the original is gone;
  the number of changed and vanished files; a random sample of both.
- After the scan up to 200 sampled files are opened (first 4 KB) and compared with what their name promises.
- Problem: 20+ files with the same new ending (that are not simply renamed or compressed), or 10+ and a quarter of the changed
  files looked at no longer fit their type. Check: 100+ files and the library's limit (20 %) changed or gone.
- Vanished files that still exist on disk (a new exclusion) do not count. Moves do not count.
- One open `change_warnings` row per library, on the Health page until an administrator marks it as checked. System alert rule.
- `libraries.change_limit_pct`: null = 20, 0 = off.
- Dropped from the proposal: pausing the recycle-bin purge. It never removes missing items, so the list survives anyway.

**Not included:** agent libraries, blocking anything, changes that keep size and modified date.
