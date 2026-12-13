// Shared visibility-aware poller. Every page that refreshes on a timer goes
// through here so a backgrounded tab stops hitting the API, and a tab brought
// back to the foreground catches up at once instead of waiting a full interval.
//
// The core (`createPoller`) takes its clock and visibility as deps so it runs
// under Node's test runner; only `usePolling` touches `document`, and only
// inside its body, so importing this module never needs a DOM.

export type PollerDeps = {
  setTimeout: typeof globalThis.setTimeout;
  clearTimeout: typeof globalThis.clearTimeout;
  isVisible: () => boolean;
  onVisibility: (cb: () => void) => () => void; // subscribe; returns unsubscribe
  now: () => number; // ms clock for the return-refresh rate limit
  random: () => number; // [0, 1), for the jitter
};

export type Poller = { stop(): void };

export type PollerOpts = {
  /** Call `fn` once at creation (default false: sites do their own first load). */
  immediate?: boolean;
  /** Call `fn` once when the tab becomes visible again (default true), unless
   *  it already ran within the last interval. */
  refreshOnReturn?: boolean;
  /** No jitter and no error backoff (default false). For local clocks that
   *  never touch the network, such as the Jobs elapsed-time display. */
  fixedCadence?: boolean;
};

/** Consecutive failures before the delay starts doubling (P10 ruling 13). */
export const BACKOFF_AFTER = 2;
/** The backed-off delay never exceeds this (unless the base itself does). */
export const MAX_BACKOFF_MS = 60_000;
/** Jitter: each delay is the interval ±10%. */
export const JITTER = 0.1;

/** The un-jittered delay after `failures` consecutive failures: the base up
 *  to BACKOFF_AFTER - 1 failures, then base ×2, ×4 … capped at
 *  MAX_BACKOFF_MS (a base above the cap is never shortened). */
export function effectiveInterval(baseMs: number, failures: number): number {
  if (failures < BACKOFF_AFTER) return baseMs;
  const cap = Math.max(MAX_BACKOFF_MS, baseMs);
  // Exponent clamped so a long outage never computes 2**1000 = Infinity.
  return Math.min(baseMs * 2 ** Math.min(failures - BACKOFF_AFTER + 1, 30), cap);
}

/** `ms` spread uniformly over ±JITTER by `r` in [0, 1); r = 0.5 is exact. */
export function jittered(ms: number, r: number): number {
  return ms * (1 + JITTER * (2 * r - 1));
}

// Design: a setTimeout chain rather than a fixed setInterval. Each delay is
// computed when it is armed, so jitter varies per interval (a fixed interval
// could only offset the phase), backoff takes effect on the very next tick,
// and an interval given as a function (Jobs: busy 4 s / idle 15 s) switches
// cadence without recreating the poller. The next timer is armed when the
// tick's call settles, so the delay runs from the end of one request to the
// start of the next and the backoff already counts that request's outcome.
export function createPoller(
  fn: () => unknown,
  intervalMs: number | (() => number),
  deps: PollerDeps,
  opts: PollerOpts = {},
): Poller {
  const { immediate = false, refreshOnReturn = true, fixedCadence = false } = opts;
  const base = typeof intervalMs === "function" ? intervalMs : () => intervalMs;
  let lastCall = -Infinity;
  let failures = 0;
  let stopped = false;
  let timer: ReturnType<typeof globalThis.setTimeout> | undefined;
  // A thenable result marks a call in flight: ticks and return-refreshes skip
  // until it settles, so a slow API never stacks overlapping requests.
  let inFlight = false;

  // A call that throws or rejects is a failure; anything else a success.
  const outcome = (ok: boolean) => {
    failures = ok ? 0 : failures + 1;
  };
  /** Runs `fn` unless one is in flight; returns its pending promise, if any.
   *  A synchronous throw is counted and rethrown (it still reaches the
   *  global error handler). */
  const call = (): PromiseLike<unknown> | undefined => {
    // Assumes `fn` settles: every caller sits on `send`, which has a timeout.
    if (inFlight) return undefined;
    lastCall = deps.now();
    let r: unknown;
    try {
      r = fn();
    } catch (e) {
      outcome(false);
      throw e;
    }
    if (r && typeof (r as PromiseLike<unknown>).then === "function") {
      inFlight = true;
      // The site handles its own errors; here a rejection only counts.
      const p = (r as PromiseLike<unknown>).then(
        () => {
          inFlight = false;
          outcome(true);
        },
        () => {
          inFlight = false;
          outcome(false);
        },
      );
      return p;
    }
    outcome(true);
    return undefined;
  };

  const arm = () => {
    if (stopped) return;
    let ms = base();
    if (!fixedCadence) {
      const backing = failures >= BACKOFF_AFTER;
      ms = jittered(effectiveInterval(ms, failures), deps.random());
      // Jitter never pushes a capped delay past the cap.
      if (backing) ms = Math.min(ms, Math.max(MAX_BACKOFF_MS, base()));
    }
    timer = deps.setTimeout(tick, ms);
  };
  // The chain keeps running while hidden and just skips the call: cheaper
  // and simpler than tearing it down and re-arming on every visibility flip.
  function tick() {
    timer = undefined;
    if (stopped) return;
    let pending: PromiseLike<unknown> | undefined;
    try {
      if (deps.isVisible()) pending = call();
    } finally {
      if (pending) pending.then(arm);
      else arm();
    }
  }
  // Rate-limited so rapid tab switching cannot fire `fn` on every return;
  // the data is never staler than one interval anyway. Ticks are not limited.
  const unsubscribe = deps.onVisibility(() => {
    if (refreshOnReturn && deps.isVisible() && deps.now() - lastCall >= base()) call();
  });
  arm();
  if (immediate) call();
  return {
    stop() {
      stopped = true;
      if (timer !== undefined) deps.clearTimeout(timer);
      timer = undefined;
      unsubscribe();
    },
  };
}

/** Browser wrapper: `createPoller` wired to `document.visibilityState`. */
export function usePolling(
  fn: () => unknown,
  intervalMs: number | (() => number),
  opts?: PollerOpts,
): Poller {
  return createPoller(
    fn,
    intervalMs,
    {
      // Bound to globalThis: some browsers throw "Illegal invocation" when
      // setTimeout is called detached from window.
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
      isVisible: () => document.visibilityState === "visible",
      onVisibility: (cb) => {
        document.addEventListener("visibilitychange", cb);
        return () => document.removeEventListener("visibilitychange", cb);
      },
      now: Date.now,
      random: Math.random,
    },
    opts,
  );
}
