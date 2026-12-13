// Thumbnail concurrency cap (P10 ruling 14). Over HTTP/1.1 (plain :8484) a
// browser opens at most ~6 sockets per origin; a results page of tiles could
// take every one of them with thumbnail loads (cache misses are rendered
// inline, so each can be slow) and stall the API calls behind them. Every
// Thumb asks this module-level queue for a slot before it sets its <img>
// `src`, so at most THUMB_CONCURRENCY thumbnails are ever in flight and the
// remaining sockets stay free for the API.
//
// A pure FIFO scheduler, DOM-free and Node-tested: `request(onGrant)` returns
// a ticket; `onGrant` runs (synchronously, at once or on a later release)
// when the ticket gets a slot. `release()` is the one exit for every case
// (load, error, abort, a removed tile): a granted ticket frees its slot for
// the oldest waiter, a waiting one leaves the queue, and a second release is a
// no-op.

export const THUMB_CONCURRENCY = 4;

export type ThumbTicket = {
  release(): void;
  /** Holds a slot now (granted and not yet released). */
  granted(): boolean;
};

export type ThumbQueue = {
  readonly max: number;
  request(onGrant: () => void): ThumbTicket;
  /** Granted tickets not yet released. */
  active(): number;
  /** Tickets waiting for a slot. */
  waiting(): number;
};

type Entry = { state: "waiting" | "granted" | "released"; onGrant: () => void };

export function createThumbQueue(max: number): ThumbQueue {
  const queue: Entry[] = [];
  let active = 0;
  let pumping = false;

  // Grants slots to the oldest waiters. Not re-entered: a grant callback that
  // releases at once (a cached image) just lets this loop continue, so a long
  // run of instant loads never deepens the stack. A throwing callback gives
  // its slot back; the first error is rethrown once the queue has moved on.
  const pump = () => {
    if (pumping) return;
    pumping = true;
    let error: unknown;
    let failed = false;
    try {
      while (active < max && queue.length > 0) {
        const e = queue.shift()!;
        e.state = "granted";
        active++;
        try {
          e.onGrant();
        } catch (err) {
          if (e.state === "granted") {
            e.state = "released";
            active--;
          }
          if (!failed) {
            failed = true;
            error = err;
          }
        }
      }
    } finally {
      pumping = false;
    }
    if (failed) throw error;
  };

  return {
    max,
    request(onGrant) {
      const e: Entry = { state: "waiting", onGrant };
      queue.push(e);
      pump();
      return {
        release() {
          if (e.state === "waiting") {
            const i = queue.indexOf(e);
            if (i >= 0) queue.splice(i, 1);
            e.state = "released";
          } else if (e.state === "granted") {
            e.state = "released";
            active--;
            pump();
          }
        },
        granted: () => e.state === "granted",
      };
    },
    active: () => active,
    waiting: () => queue.length,
  };
}

/** The app-wide queue every Thumb shares. */
export const thumbQueue: ThumbQueue = createThumbQueue(THUMB_CONCURRENCY);

/** How long an abandoned image may keep its slot while its request winds
 *  down (see createThumbSlot's drain rule). */
export const THUMB_DRAIN_MS = 5_000;

/** One grant: the URL a slot was granted for. Compared by identity, so an
 *  event from an earlier grant of the same URL (A → B → A) is told apart. */
export type ThumbGrant = { readonly url: string };

/** One Thumb's binding to the queue: at most one current ticket, for the URL
 *  the Thumb currently wants, requested only while the tile is near its
 *  scroll root. DOM-free, so the Thumb's slot rules are Node-tested here.
 *
 *  - `want(url)`: the URL to load (null: none — the tile is gone, or between
 *    a failure and its retry). A change gives up the current grant; a URL is
 *    granted afresh every time it is wanted again (A → B → A asks again).
 *  - `setNear(near)`: leaving the margin drops a ticket still WAITING (so
 *    visible tiles are not stuck behind scrolled-past ones) and keeps a
 *    granted one (its load is under way); coming back asks again.
 *  - `started(g)`: the <img> for grant `g` now has its `src` (a request is
 *    on the wire). `stopped(g)`: that <img> was torn down and its request
 *    cancelled (src removed).
 *  - Drain rule (P10 fix wave, I1): giving up a grant whose image STARTED
 *    and has not stopped or settled keeps its slot "draining" — a removed
 *    <img> keeps downloading in Chromium unless its src is cleared — until
 *    `stopped(g)`/`settle(g)`, or THUMB_DRAIN_MS as a cap for a browser that
 *    never says. A grant that never started, or already stopped, frees its
 *    slot at once.
 *  - `settle(g)`: the image for grant `g` loaded or failed. Frees g's slot
 *    (current or draining); returns true only when `g` is the current grant,
 *    so a late event from a replaced image changes nothing else. A settled
 *    URL is not asked for again on later near flips.
 *  - `onGrant(g)` fires only for the grant still current. */
export type ThumbSlot = {
  want(url: string | null): void;
  setNear(near: boolean): void;
  started(g: ThumbGrant): void;
  stopped(g: ThumbGrant): void;
  settle(g: ThumbGrant): boolean;
};

export type ThumbSlotOptions = {
  drainMs?: number;
  /** Returns a cancel function. */
  setTimeout?: (fn: () => void, ms: number) => () => void;
};

type GrantRec = {
  grant: ThumbGrant;
  ticket: ThumbTicket;
  started: boolean;
  stopped: boolean;
  cancelDrain: (() => void) | null;
};

const defaultTimer = (fn: () => void, ms: number) => {
  const id = setTimeout(fn, ms);
  return () => clearTimeout(id);
};

export function createThumbSlot(
  queue: ThumbQueue,
  onGrant: (g: ThumbGrant) => void,
  { drainMs = THUMB_DRAIN_MS, setTimeout: timer = defaultTimer }: ThumbSlotOptions = {},
): ThumbSlot {
  let url: string | null = null;
  let near = false;
  let done = false;
  let current: GrantRec | null = null;
  // Every grant whose ticket may still hold a slot (current or draining).
  const recs = new Map<ThumbGrant, GrantRec>();

  const free = (r: GrantRec) => {
    r.cancelDrain?.();
    r.cancelDrain = null;
    r.ticket.release();
    recs.delete(r.grant);
  };
  // Give up the current grant: drain it if its image is still downloading.
  const drop = () => {
    const r = current;
    current = null;
    if (!r) return;
    if (r.ticket.granted() && r.started && !r.stopped) {
      r.cancelDrain = timer(() => free(r), drainMs);
    } else free(r);
  };
  const ask = () => {
    if (current || done || url === null || !near) return;
    const grant: ThumbGrant = { url };
    // A grant can come synchronously, inside request(), before the record
    // is stored: `stored` stays false until then, and that grant is
    // delivered right after instead.
    let stored = false;
    const ticket = queue.request(() => {
      if (stored && current?.grant === grant) onGrant(grant);
    });
    const r: GrantRec = { grant, ticket, started: false, stopped: false, cancelDrain: null };
    recs.set(grant, r);
    current = r;
    stored = true;
    if (ticket.granted()) onGrant(grant);
  };
  return {
    want(next) {
      if (next === url) return;
      drop();
      url = next;
      done = false;
      ask();
    },
    setNear(n) {
      near = n;
      if (!n) {
        if (current && !current.ticket.granted()) drop();
      } else ask();
    },
    started(g) {
      const r = recs.get(g);
      if (r) r.started = true;
    },
    stopped(g) {
      const r = recs.get(g);
      if (!r) return;
      r.stopped = true;
      if (r !== current) free(r);
    },
    settle(g) {
      const r = recs.get(g);
      if (r) free(r);
      if (!r || r !== current) return false;
      current = null;
      done = true;
      return true;
    },
  };
}
