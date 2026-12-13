// Recovering a tab that is stuck on an old build (P10 fix wave, C1).
//
// The precache holds only the shell (ruling 7), so a lazy page this tab never
// opened is fetched from the network. After a deploy the server no longer has
// that chunk, and the page is still controlled by the OLD service worker,
// which answers every reload with its precached OLD index.html while the new
// SW waits. A plain location.reload() therefore lands on the same old shell
// and the same missing chunk. That holds for tabs opened after the deploy too:
// a waiting SW only takes over once every controlled tab has closed.
//
// So every "reload to recover" (the preload guard's one automatic reload, the
// page-failed Reload, the error boundary's Reload, the update toast) goes
// through recoverFromStaleBuild: if a new SW is waiting (or turns up when we
// ask), tell it to take over (SKIP_WAITING, the message the generated SW
// listens for, as updateSW(true) sends) and reload once it controls the page;
// otherwise reload. clientsClaim makes the new SW take every open tab, and the
// tabs that were offered the update reload too (accepted, as for the toast).
//
// Loop safety: one recovery per page at a time; it reloads exactly once
// (controllerchange or the fallback timer, whichever is first). The preload
// guard's 60 s mark is written before it calls here, so a failure after the
// reload falls through to the page's block instead of recovering again.
//
// Entry-chunk code: it uses navigator.serviceWorker only, never
// virtual:pwa-register (which lives in the lazily imported swUpdate chunk).

/** How long to wait for a just-found update to finish installing. */
export const INSTALL_WAIT_MS = 5_000;
/** After SKIP_WAITING, reload anyway if control has not changed by then. */
export const ACTIVATE_FALLBACK_MS = 3_000;

export type RecoverAction = "activate" | "wait" | "reload";

/** The pure decision. `reg` is a snapshot of the SW registration (or none). */
export function recoverAction(
  reg: { waiting: boolean; installing: boolean } | null | undefined,
): RecoverAction {
  if (!reg) return "reload";
  if (reg.waiting) return "activate";
  if (reg.installing) return "wait";
  return "reload";
}

export type WorkerLike = {
  state: string;
  postMessage(message: unknown): void;
  addEventListener(type: "statechange", fn: () => void): void;
  removeEventListener(type: "statechange", fn: () => void): void;
};

export type RegLike = {
  waiting: WorkerLike | null;
  installing: WorkerLike | null;
  update(): Promise<unknown>;
};

export type RecoverDeps = {
  getRegistration(): Promise<RegLike | undefined>;
  /** Add a listener for the page's controller changing (a new SW took it). */
  onControllerChange(fn: () => void): void;
  reload(): void;
  /** Returns a cancel function. */
  setTimeout(fn: () => void, ms: number): () => void;
};

const snapshot = (reg: RegLike | undefined) =>
  reg && { waiting: reg.waiting !== null, installing: reg.installing !== null };

// Deps objects with a recovery under way (the browser uses one shared object).
const inFlight = new WeakSet<RecoverDeps>();

/** Wait until `worker` leaves "installing" (or the wait times out). */
function settleInstall(worker: WorkerLike, deps: RecoverDeps): Promise<void> {
  return new Promise((resolve) => {
    let cancel = () => {};
    const done = () => {
      worker.removeEventListener("statechange", onChange);
      cancel();
      resolve();
    };
    const onChange = () => {
      if (worker.state !== "installing") done();
    };
    worker.addEventListener("statechange", onChange);
    cancel = deps.setTimeout(done, INSTALL_WAIT_MS);
  });
}

/** Get the tab onto the newest deployed build: activate a waiting SW (and
 *  reload when it takes control), else reload. Never rejects. */
export async function recoverFromStaleBuild(deps: RecoverDeps = browserDeps()): Promise<void> {
  if (inFlight.has(deps)) return;
  inFlight.add(deps);
  let reloaded = false;
  const reloadOnce = () => {
    if (reloaded) return;
    reloaded = true;
    inFlight.delete(deps);
    deps.reload();
  };

  let reg: RegLike | undefined;
  try {
    reg = await deps.getRegistration();
  } catch {
    reg = undefined;
  }
  // Nothing waiting yet: the deploy may not have been noticed. Ask once (an
  // offline or failing check just leaves what is there).
  if (reg && recoverAction(snapshot(reg)) === "reload") {
    await Promise.race([
      reg.update().catch(() => {}),
      new Promise<void>((r) => deps.setTimeout(r, INSTALL_WAIT_MS)),
    ]);
  }
  if (reg && recoverAction(snapshot(reg)) === "wait" && reg.installing) {
    await settleInstall(reg.installing, deps);
  }

  const waiting = reg?.waiting;
  if (recoverAction(snapshot(reg)) !== "activate" || !waiting) {
    reloadOnce();
    return;
  }
  deps.onControllerChange(reloadOnce);
  deps.setTimeout(reloadOnce, ACTIVATE_FALLBACK_MS);
  try {
    waiting.postMessage({ type: "SKIP_WAITING" });
  } catch {
    reloadOnce();
  }
}

let shared: RecoverDeps | null = null;

/** The real browser: one shared deps object, so the in-flight guard spans the
 *  preload guard, every Reload button and the update toast. */
export function browserDeps(): RecoverDeps {
  shared ??= {
    getRegistration: async () =>
      "serviceWorker" in navigator
        ? ((await navigator.serviceWorker.getRegistration()) as RegLike | undefined)
        : undefined,
    onControllerChange: (fn) => {
      navigator.serviceWorker.addEventListener("controllerchange", fn, { once: true });
    },
    reload: () => location.reload(),
    setTimeout: (fn, ms) => {
      const id = window.setTimeout(fn, ms);
      return () => window.clearTimeout(id);
    },
  };
  return shared;
}
