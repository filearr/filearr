// The announce() mechanism without Svelte state, so it runs under Node's test
// runner. announce.svelte.ts binds it to the live region's text.

type Timers = {
  set: (fn: () => void, ms: number) => unknown;
  clear: (handle: unknown) => void;
};

/** Returns announce(message): clears the region now and writes `message` on a
 *  later task, so an identical repeat is a real DOM change and is re-read. A
 *  timeout (not a microtask) so the empty state reaches the DOM first. A newer
 *  call cancels a write still pending, so an older message can never land
 *  after a newer one. */
export function makeAnnouncer(
  write: (text: string) => void,
  timers: Timers = {
    set: (fn, ms) => setTimeout(fn, ms),
    clear: (h) => clearTimeout(h as ReturnType<typeof setTimeout>),
  },
): (message: string) => void {
  let pending: unknown = undefined;
  return (message: string) => {
    if (pending !== undefined) timers.clear(pending);
    write("");
    pending = timers.set(() => {
      pending = undefined;
      write(message);
    }, 0);
  };
}
