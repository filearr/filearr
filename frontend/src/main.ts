import { mount } from "svelte";
import App from "./App.svelte";
import "./app.css";
import { PRELOAD_RELOAD_KEY, handlePreloadError, windowNameChannel } from "./lib/preloadGuard";
import * as safeStorage from "./lib/safeStorage";
import { errorCapture, installErrorCapture } from "./lib/errorCapture";
import { recoverFromStaleBuild } from "./lib/swRecover";

// Window errors, unhandled rejections and chunk-load failures land in the
// tab's error log, which About's "Copy as Markdown" appends (P10 ruling 11).
// First, so it hears a preload failure before the guard below reloads.
installErrorCapture(window, errorCapture);

// A lazy chunk that will not load (a deploy replaced it) earns one automatic
// reload; a repeat within 60 s falls through to the page's "reload Filearr"
// block (P10 ruling 6). The event is NOT preventDefault()ed: Vite then
// resolves the import to undefined, which `{:then m}<m.default />` would
// render as a TypeError. Left alone, the import rejects into the page's
// {:catch} block, which shows for the moment before the reload (or for good
// when the guard declines to reload again). The reload goes through
// recoverFromStaleBuild: under the OLD service worker a plain reload would
// land on the old precached shell again, so a waiting SW is activated first.
const preloadMarks = [
  { read: () => safeStorage.get(PRELOAD_RELOAD_KEY), write: (v: string) => safeStorage.set(PRELOAD_RELOAD_KEY, v) },
  windowNameChannel(window),
];
window.addEventListener("vite:preloadError", () => {
  handlePreloadError({ channels: preloadMarks, now: Date.now, reload: () => void recoverFromStaleBuild() });
});

const app = mount(App, { target: document.getElementById("app")! });

// Service worker + update offer (P10 ruling 5): its own small chunk, off the
// entry chunk and off the first paint; pwa/shell.ts precaches it.
if (import.meta.env.PROD) {
  void import("./lib/swUpdate.svelte").then((m) => m.startSwUpdates(), () => {});
}

export default app;
