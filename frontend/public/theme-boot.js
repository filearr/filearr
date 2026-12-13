/* First paint in the right theme (P10 ruling 9). A blocking classic script in
 * <head>, before the CSS: paints the theme the app's renderTheme() will paint,
 * so a dark preference never flashes light while the app loads. External file,
 * not inline, so the CSP's script-src 'self' holds. Plain ES5, no modules: it
 * is served as-is from public/.
 *
 * Same inputs and rules as src/lib/theme.svelte.ts + themeMode.ts: the "theme"
 * key in localStorage (light | dark | system; anything else is system), and in
 * system mode the OS preference. Colours are each theme's --surface
 * (THEME_COLOR). tests/themeBoot.node.test.ts runs this file against
 * resolveTheme() for every combination. */
(function () {
  var mode = null;
  try {
    mode = window.localStorage.getItem("theme");
  } catch (e) {
    mode = null;
  }
  if (mode !== "light" && mode !== "dark") mode = "system";
  var osDark = false;
  try {
    osDark = !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
  } catch (e) {
    osDark = false;
  }
  var resolved = mode === "system" ? (osDark ? "dark" : "light") : mode;
  var root = document.documentElement;
  root.classList.toggle("dark", resolved === "dark");
  root.style.colorScheme = resolved;
  var color = resolved === "dark" ? "#020617" : "#ffffff";
  var metas = document.querySelectorAll('meta[name="theme-color"]');
  for (var i = 0; i < metas.length; i++) metas[i].setAttribute("content", color);
})();
