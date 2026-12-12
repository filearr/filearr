// Screen-reader announcements: App.svelte renders `announcement.text` in its
// single polite live region; anything (route changes now, toasts later) calls
// `announce()` instead of owning a region of its own.
import { makeAnnouncer } from "./announcer";

export const announcement = $state({ text: "" });

/** Announce `message` via the app's live region (see makeAnnouncer: clear,
 *  then set on a later task; a newer call cancels a pending older one). */
export const announce: (message: string) => void = makeAnnouncer((text) => {
  announcement.text = text;
});
