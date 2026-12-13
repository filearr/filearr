// vite:preloadError recovery (P10 ruling 6), DOM-free so it runs under Node.
//
// A lazy page chunk that fails to load almost always means a deploy replaced
// the hashed file this tab still references; a reload fetches the new
// index.html and its chunk names. One automatic reload, then: if the next
// failure comes within PRELOAD_LOOP_WINDOW_MS the reload did not help (the
// chunk is really missing, or the server is down), so the page's own "reload
// Filearr" block shows instead of a reload loop. The mark is a timestamp, so it
// expires by itself: a failure after a later deploy recovers again. It is kept
// in safeStorage and in window.name (which survives a reload even when
// localStorage is blocked); with neither, there is no automatic reload.

export const PRELOAD_RELOAD_KEY = "preloadReloadAt";
export const PRELOAD_LOOP_WINDOW_MS = 60_000;

/** Reload unless the last automatic reload (`mark`, epoch ms) was under 60 s
 *  ago. A garbled or future mark never blocks recovery. */
export function shouldReload(mark: string | null, now: number): boolean {
  if (mark === null || !/^\d+$/.test(mark)) return true;
  const age = now - Number(mark);
  return age < 0 || age >= PRELOAD_LOOP_WINDOW_MS;
}

/** Somewhere the mark is kept. `write` returns true only when the value will
 *  survive a reload: safeStorage's in-memory fallback (blocked localStorage)
 *  does not, and a guard that cannot remember its reload must not reload. */
export type MarkChannel = { read(): string | null; write(value: string): boolean };

export type PreloadGuardDeps = {
  channels: readonly MarkChannel[];
  now: () => number;
  reload: () => void;
};

/** Handle one vite:preloadError. Returns true when it reloaded.
 *  Any channel's recent mark blocks the reload. The mark goes to every
 *  channel; with none that survives a reload there is no automatic reload at
 *  all (the page's reload block shows), because the next load could not tell
 *  it had already tried, and would loop. */
export function handlePreloadError({ channels, now, reload }: PreloadGuardDeps): boolean {
  const t = now();
  if (!channels.every((c) => shouldReload(c.read(), t))) return false;
  let persisted = false;
  for (const c of channels) {
    try {
      if (c.write(String(t))) persisted = true;
    } catch {
      /* this channel cannot keep it */
    }
  }
  if (!persisted) return false;
  reload();
  return true;
}

const NAME_PREFIX = `filearr:${PRELOAD_RELOAD_KEY}=`;

/** The backstop when localStorage is blocked: `window.name` survives a reload
 *  of the tab without any storage. (`history.state` would too, but the app's
 *  hash normalisation calls `replaceState(null, …)`, which wipes it.) Only an
 *  empty or already-ours name is written, so a name set by anything else is
 *  never clobbered. */
export function windowNameChannel(win: { name: string }): MarkChannel {
  return {
    read: () => (win.name.startsWith(NAME_PREFIX) ? win.name.slice(NAME_PREFIX.length) : null),
    write: (value) => {
      if (win.name !== "" && !win.name.startsWith(NAME_PREFIX)) return false;
      win.name = NAME_PREFIX + value;
      return win.name === NAME_PREFIX + value;
    },
  };
}
