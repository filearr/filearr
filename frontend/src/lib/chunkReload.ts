const RELOADED_AT = "filearr:chunk-reload";

/** May the page reload itself for a missing chunk? Not twice in a row: then the
 *  cause is something else, and the page's own "failed to load" message stays. */
export function mayReload(last: string | null, now: number): boolean {
  const at = Number(last);
  return !(at > 0) || now - at > 60_000;
}

/** A page chunk that no longer exists (the update replaced it) is fetched when the
 *  person opens that page, so reloading there loses nothing. */
export function reloadOnMissingChunk(): void {
  window.addEventListener("vite:preloadError", (e) => {
    let last: string | null = null;
    try {
      last = sessionStorage.getItem(RELOADED_AT);
      if (!mayReload(last, Date.now())) return;
      sessionStorage.setItem(RELOADED_AT, String(Date.now()));
    } catch {
      return; // no storage: a reload loop could not be stopped
    }
    e.preventDefault();
    location.reload();
  });
}
