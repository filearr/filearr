# Review 4 (2026-12-25): what gets built

The owner approved all ten items of the review ("Start them all"). Publishing needs a
separate yes. Three branches, each with its own adversarial review.

## Batch 1: `quick-fixes`
- Browse: the listing sends `status` and `mtime`; folder and file counts say how many are
  missing. A small partial index on missing rows gives the counts, the two browse indexes
  stay as they are.
- Free space: async callers never probe on the event loop. One probe per path at a time; a
  value up to 10 minutes old is used while a slow probe runs. The age counts from the end
  of the probe. A slow probe is logged with its path. The Unraid template keeps `/config`
  on `/mnt/user`: that this path is the slow one is not proven, and backups on it may not
  fit a small pool. The docs say how to check and move it.
- Report rows about folders open Browse.
- Time zone: built-in times of maintenance tasks are read in `FILEARR_TIMEZONE`, else `TZ`,
  else UTC. Times that were changed earlier stay UTC; a time saved from now on carries the
  zone it was entered in. Library scan times do not change. When the zone of a task changes,
  the tick moves its baseline to now, so that a deploy does not start every nightly job.
- `uv.lock` is committed; image and CI install from it. uv itself is pinned.

## Batch 2: `keep-and-clean`
- Missing files: `missing_since`; a Health line; remove from the catalog per folder, by hand
  only; restore for 30 days; blocked while an unusual-change warning is open.
- Keep: a decision per report row, lapses when the row changes.
- Recently added, from `first_seen`.
- Slow whole-catalog reports are kept as a stored result with its time and a refresh button.

## Batch 3: `embedding-table`
- The search vector leaves `items.metadata` for its own table, not in the dump.

Decided against, by the owner: lossy music as waste; removing missing files by itself.

### Batch 2, decided details
- `trashed` now means one thing: a missing file somebody removed from the catalog. A file that
  turns up again therefore always comes back, also for agents (was: "user intent wins").
- `removals` row per removal; `items.deleted_at` equals its time, so restore is exact.
- Reports with `keep`/`stored` compute all rows once for callers without a scope. Took it a
  second or more: rows are kept in `report_rows` and served until the nightly run or Refresh.
  Quicker ones are computed on every open. Scoped callers and exports always run live.
- `library_id` with a capped report (largest folders) runs live: its top 500 differ.
- Recently added is a second view on the Timeline page; pages of 2000 items by id.

### Batch 3, decided details
- `item_embeddings(item_id, fp, text_hash, vector)`: vector = float32, big-endian bytes. That is
  exact, so search signatures do not change and nothing is re-indexed.
- The fingerprint moves too: "needs an embedding" = active without a row of the current model.
  After a restore without vectors the backfill therefore fills them again by itself.
- `text_hash`: a changed text gets a new vector (before: never).
- Old vectors are moved by the backfill task, in short transactions; until then both places
  are read. The migration itself moves nothing.
- The dump leaves the vectors out unless `FILEARR_BACKUP_VECTORS` is on.
- `build_doc` refuses to run without being told the vector, so no caller can forget it.
