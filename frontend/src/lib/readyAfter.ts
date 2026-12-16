// Wait for something, but not for long (P10 ruling 15): resolves at the
// earlier of `p` settling (fulfilled or rejected — the caller only needs to
// know the wait is over) and `ms` elapsing. Search's first paint uses it so
// the slowest vocabulary (taxonomy, libraries, the /stats probe) can delay
// the page by at most a second; a vocabulary that lands later fills its chips
// in place. The timer is injectable for Node tests.

export interface ReadyTimer {
  set(cb: () => void, ms: number): unknown;
  clear(handle: unknown): void;
}

const realTimer: ReadyTimer = {
  set: (cb, ms) => setTimeout(cb, ms),
  clear: (h) => clearTimeout(h as ReturnType<typeof setTimeout>),
};

export function readyAfter(p: Promise<unknown>, ms: number, timer: ReadyTimer = realTimer): Promise<void> {
  return new Promise<void>((resolve) => {
    const handle = timer.set(resolve, ms);
    const done = () => {
      timer.clear(handle);
      resolve();
    };
    p.then(done, done);
  });
}
