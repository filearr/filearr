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

export type ThumbTicket = { release(): void };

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
      };
    },
    active: () => active,
    waiting: () => queue.length,
  };
}

/** The app-wide queue every Thumb shares. */
export const thumbQueue: ThumbQueue = createThumbQueue(THUMB_CONCURRENCY);
