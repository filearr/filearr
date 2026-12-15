import { mount } from "svelte";
import App from "./App.svelte";
import "./app.css";
import { watchForUpdates } from "./lib/appUpdate";
import { reloadOnMissingChunk } from "./lib/chunkReload";
import { watchErrors } from "./lib/errorLog";

watchErrors();
reloadOnMissingChunk();
const app = mount(App, { target: document.getElementById("app")! });
watchForUpdates();

export default app;
