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

/** One Thumb's binding to the queue: at most one ticket, for the URL the
 *  Thumb currently wants, requested only while the tile is near its scroll
 *  root. DOM-free, so the Thumb's slot rules are Node-tested here.
 *
 *  - `want(url)`: the URL to load (null: none — the tile is gone, or between
 *    a failure and its retry). A change releases the old ticket; a URL is
 *    granted afresh every time it is wanted again (A → B → A asks again).
 *  - `setNear(near)`: leaving the margin drops a ticket still WAITING (so
 *    visible tiles are not stuck behind scrolled-past ones) and keeps a
 *    granted one (its load is under way); coming back asks again.
 *  - `settle(url)`: the image for `url` loaded or failed. Releases the slot
 *    only when `url` is the one wanted; returns whether it was, so a late
 *    event from a replaced image is ignored. A settled URL is not asked for
 *    again on later near flips.
 *  - `onGrant(url)` fires only for the URL still wanted. */
export type ThumbSlot = {
  want(url: string | null): void;
  setNear(near: boolean): void;
  settle(url: string): boolean;
};

export function createThumbSlot(queue: ThumbQueue, onGrant: (url: string) => void): ThumbSlot {
  let url: string | null = null;
  let near = false;
  let done = false;
  let ticket: ThumbTicket | null = null;
  const drop = () => {
    ticket?.release();
    ticket = null;
  };
  const ask = () => {
    if (ticket || done || url === null || !near) return;
    const u = url;
    // A grant can come synchronously, inside request(), before the ticket is
    // stored: `mine` stays null until then, and that grant is delivered
    // right after instead.
    let mine: ThumbTicket | null = null;
    const t = queue.request(() => {
      if (mine !== null && ticket === mine && url === u) onGrant(u);
    });
    mine = t;
    ticket = t;
    if (t.granted()) onGrant(u);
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
        if (ticket && !ticket.granted()) drop();
      } else ask();
    },
    settle(u) {
      if (u !== url) return false;
      drop();
      done = true;
      return true;
    },
  };
}
