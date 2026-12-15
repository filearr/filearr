// What happens in an open tab when the server has been updated.
import { registerSW } from "virtual:pwa-register";

import { toast } from "./ui/toast.svelte.ts";

const CHECK_EVERY_MS = 60 * 60_000;

/** Offer a reload when a new version is ready. Never reload unasked: the page may
 *  hold a half-filled form. */
export function watchForUpdates(): void {
  const update = registerSW({
    onNeedRefresh() {
      toast("A new version of Filearr is ready.", {
        actionLabel: "Reload",
        onAction: () => void update(true),
      });
    },
    onRegisteredSW(_url, registration) {
      // A console tab stays open for weeks; browsers only look on navigation.
      if (registration) setInterval(() => void registration.update().catch(() => {}), CHECK_EVERY_MS);
    },
  });
}
