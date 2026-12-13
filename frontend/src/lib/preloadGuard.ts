// vite:preloadError recovery (P10 ruling 6), DOM-free so it runs under Node.
//
// A lazy page chunk that fails to load almost always means a deploy replaced
// the hashed file this tab still references; a reload fetches the new
// index.html and its chunk names. One automatic reload, then: if the next
// failure comes within PRELOAD_LOOP_WINDOW_MS the reload did not help (the
// chunk is really missing, or the server is down), so the page's own "reload
// Filearr" block shows instead of a reload loop. The mark is a timestamp, so it
// expires by itself: a failure after a later deploy recovers again.

export const PRELOAD_RELOAD_KEY = "preloadReloadAt";
export const PRELOAD_LOOP_WINDOW_MS = 60_000;

/** Reload unless the last automatic reload (`mark`, epoch ms) was under 60 s
 *  ago. A garbled or future mark never blocks recovery. */
export function shouldReload(mark: string | null, now: number): boolean {
  if (mark === null || !/^\d+$/.test(mark)) return true;
  const age = now - Number(mark);
  return age < 0 || age >= PRELOAD_LOOP_WINDOW_MS;
}

export type PreloadGuardDeps = {
  store: { get(key: string): string | null; set(key: string, value: string): void };
  now: () => number;
  reload: () => void;
};

/** Handle one vite:preloadError. Returns true when it reloaded. */
export function handlePreloadError({ store, now, reload }: PreloadGuardDeps): boolean {
  const t = now();
  if (!shouldReload(store.get(PRELOAD_RELOAD_KEY), t)) return false;
  store.set(PRELOAD_RELOAD_KEY, String(t));
  reload();
  return true;
}
