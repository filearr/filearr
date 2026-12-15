// Runs before the first paint (a blocking script in index.html): without it a dark
// theme flashes white on every load. Kept out of index.html so the content security
// policy needs no exception for inline scripts. theme.svelte.ts takes over later;
// tests/themeMode.node.test.ts keeps the rule and the colour in step with it.
(function () {
  var mode = null;
  try {
    mode = localStorage.getItem("theme");
  } catch (e) {
    /* blocked storage: follow the system */
  }
  var dark =
    mode === "dark" ||
    (mode !== "light" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  if (!dark) return;
  document.documentElement.classList.add("dark");
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", "#020617");
})();
