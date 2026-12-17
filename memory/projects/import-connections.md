# Import connections (approved 2026-12-16, option A)

**Why:** a file Sonarr, Radarr or Lidarr imports should be searchable within seconds, not after the next scan.

**Approaches:** A. receive their webhook (chosen: one address and key to paste). B. a script in each app calling the
targeted-scan API (scripts to maintain, key can edit the catalog). C. poll their history (slower, we would store their keys).

**Design**
- `import_connections`: name, key hash, enabled, folder mappings (their path -> library + subfolder), last message, unmatched
  folders with a suggestion. The key only reaches `POST|PUT /api/v1/import-hooks/{id}` (Basic password, Bearer or X-Api-Key).
- A path under a library's root or native prefix matches without a mapping. Longest mapping wins. Agent libraries: never.
- Messages (checked against the apps' source, 2026-12): Download, Rename, Retag, EpisodeFileDelete, MovieFileDelete,
  SeriesDelete, MovieDelete, ArtistDelete, AlbumDelete. The folder of every named file is scanned; others are ignored.
- `pending_scans` (library, folder) debounces 15 s. The row is removed BEFORE the scan starts, so a later message always causes
  another pass. Waits while another scan of the library runs, in maintenance mode, and (a few times) for a file a network
  mount does not show yet.
- A scoped scan loads only its folder. A folder the app says it deleted is only marked missing if its parent is there.
- The message deletes nothing by itself; the normal scan stays the safety net.

**Not included:** Plex, Jellyfin, agent libraries, changing files.
