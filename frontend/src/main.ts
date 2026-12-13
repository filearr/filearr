import { mount } from "svelte";
import App from "./App.svelte";
import "./app.css";
import { handlePreloadError } from "./lib/preloadGuard";
import * as safeStorage from "./lib/safeStorage";

// A lazy chunk that will not load (a deploy replaced it) earns one automatic
// reload; a repeat within 60 s falls through to the page's "reload Filearr"
// block (P10 ruling 6). The event is NOT preventDefault()ed: Vite then
// resolves the import to undefined, which `{:then m}<m.default />` would
// render as a TypeError. Left alone, the import rejects into the page's
// {:catch} block, which shows for the moment before the reload (or for good
// when the guard declines to reload again).
window.addEventListener("vite:preloadError", () => {
  handlePreloadError({ store: safeStorage, now: Date.now, reload: () => location.reload() });
});

const app = mount(App, { target: document.getElementById("app")! });

// Service worker + update offer (P10 ruling 5): its own small chunk, off the
// entry chunk and off the first paint; pwa/shell.ts precaches it.
if (import.meta.env.PROD) {
  void import("./lib/swUpdate.svelte").then((m) => m.startSwUpdates(), () => {});
}

export default app;
