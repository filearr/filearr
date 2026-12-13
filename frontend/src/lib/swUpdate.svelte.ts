/// <reference types="vite-plugin-pwa/vanillajs" />
// Service-worker updates are offered, not forced (P10 ruling 5).
//
// The generated SW does not skip waiting: a deploy installs the new SW beside
// the running one, and this tab keeps the code it started with (an open form
// never has its code swapped underneath it). onNeedRefresh shows a persistent
// toast; its Reload action tells the waiting SW to take over, and
// virtual:pwa-register reloads the page once it controls it.
//
// Cross-tab, by design: accepting the update in one tab activates the new SW,
// which (clientsClaim) takes over every open Filearr tab, and each tab that was
// offered the update reloads on that controller change (prompt mode, plus the
// listener armed in onNeedRefresh). Not a guarantee for every tab: one that
// was never offered the update (its onNeedRefresh had not fired yet, or its
// swUpdate chunk never loaded) keeps running the old code it already has,
// now under the new SW, until it reloads or a missing chunk sends it through
// recoverFromStaleBuild.
//
// The toast's Reload, the preload guard and the in-page Reload buttons share
// one path, lib/swRecover.ts (entry chunk): activate the waiting SW if there
// is one, else reload.
import { registerSW } from "virtual:pwa-register";
import { toast } from "./ui/toast.svelte.ts";
import { SW_CHECK_INTERVAL_MS, dueForUpdateCheck } from "./swUpdateCheck.ts";
import { recoverFromStaleBuild } from "./swRecover.ts";

export const UPDATE_MESSAGE = "A new version of Filearr is available";

/** Register the SW and offer updates. main.ts imports this module only in
 *  production builds (dev serves no service worker). */
export function startSwUpdates(): void {
  if (!("serviceWorker" in navigator)) return;
  // One offer per page: a second waiting SW (two deploys while the tab stays
  // open) is taken over by the same Reload, which activates the newest.
  let offered = false;
  let lastCheck: number | null = null;
  // Reload once the new SW controls this page, whichever tab accepted it.
  // virtual:pwa-register reloads only when this tab started under an SW
  // (workbox-window's isUpdate), so a tab opened on a first visit would see
  // Reload do nothing; listening here covers both (a second reload() in the
  // same task is a no-op). Armed when the update is offered, so every offered
  // tab follows (see the cross-tab note above).
  let reloading = false;
  const reload = () => {
    if (reloading) return;
    reloading = true;
    location.reload();
  };
  // Accepting goes through the shared recover path: SKIP_WAITING to the
  // waiting SW (the message updateSW(true) sends), reload on the controller
  // change; with no waiting SW (another tab already took the update), a plain
  // reload is all that is left to do.
  registerSW({
    onNeedRefresh() {
      if (offered) return;
      offered = true;
      navigator.serviceWorker.addEventListener("controllerchange", reload);
      // An action makes the toast persistent (kit rule): it stays until the
      // person reloads or dismisses it.
      toast(UPDATE_MESSAGE, { actionLabel: "Reload", onAction: () => void recoverFromStaleBuild() });
    },
    onRegisteredSW(_url, registration) {
      if (!registration) return;
      // Registering just checked; hash routing never navigates, so look again
      // hourly and when the tab comes back (throttled).
      lastCheck = Date.now();
      const check = () => {
        const now = Date.now();
        if (!dueForUpdateCheck(lastCheck, now)) return;
        lastCheck = now;
        if (registration.installing || !navigator.onLine) return;
        registration.update().catch(() => {
          /* offline or server down: the next check tries again */
        });
      };
      setInterval(check, SW_CHECK_INTERVAL_MS);
      document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "visible") check();
      });
    },
  });
}
