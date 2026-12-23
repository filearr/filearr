<script module lang="ts">
  // UI-T9 hash routing: the Page union and hash → page mapping live in
  // lib/routes.ts so they are unit-testable.
  import type { Page, Sub } from "./lib/routes";

  // Route-level code splitting: importing all pages statically made the entry
  // chunk ~870 kB, so each page is its own chunk fetched only when its route is
  // first shown. LoginPage stays eager (it is the first paint when gated).
  // `satisfies` makes a new Page without a loader a type error.
  const pageLoaders = {
    search: () => import("./lib/SearchPage.svelte"),
    libraries: () => import("./lib/LibrariesPage.svelte"),
    admin: () => import("./lib/AdminPage.svelte"),
    jobs: () => import("./lib/JobsPage.svelte"),
    alerts: () => import("./lib/AlertsPage.svelte"),
    browse: () => import("./lib/BrowsePage.svelte"),
    timeline: () => import("./lib/TimelinePage.svelte"),
    reports: () => import("./lib/ReportsPage.svelte"),
    agents: () => import("./lib/AgentsPage.svelte"),
    taxonomy: () => import("./lib/TaxonomyPage.svelte"),
    health: () => import("./lib/HealthPage.svelte"),
    "filter-builder": () => import("./lib/FilterBuilderPage.svelte"),
    help: () => import("./lib/HelpPage.svelte"),
    about: () => import("./lib/AboutPage.svelte"),
    account: () => import("./lib/AccountPage.svelte"),
    // Dev-only gallery: Vite folds import.meta.env.DEV to a literal, so the
    // production build drops the KitPage branch and never emits its chunk.
    kit: () => (import.meta.env.DEV ? import("./lib/KitPage.svelte") : import("./lib/KitUnavailable.svelte")),
  } satisfies Record<Page, () => Promise<unknown>>;

  // One promise per page for the app's lifetime: `{#await}` gets the same
  // already-settled promise when a route is revisited, so it neither re-fetches
  // nor flashes "Loading…". A rejection stays cached too — the only recovery
  // offered is a full reload, which resets this map anyway.
  const pageModules = new Map<Page, Promise<unknown>>();
  function loadPage<P extends Page>(p: P): ReturnType<(typeof pageLoaders)[P]> {
    let mod = pageModules.get(p);
    if (!mod) {
      mod = pageLoaders[p]();
      pageModules.set(p, mod);
    }
    return mod as ReturnType<(typeof pageLoaders)[P]>;
  }
</script>

<script lang="ts">
  import { onDestroy, onMount, tick, untrack } from "svelte";
  import LoginPage from "./lib/LoginPage.svelte";
  import {
    getVersion,
    authStatus,
    authMe,
    authLogout,
    putMyPreferences,
    errorMessage,
    errorStatus,
    setUnauthorizedHandler,
    type AuthMode,
    type AuthPrincipal,
    type BuildInfo,
  } from "./lib/api";
  import { buildTitle } from "./lib/about";
  import * as safeStorage from "./lib/safeStorage";
  import { safeHref } from "./lib/pathlinks";
  import { theme, applyTheme, applyServerPreferences, watchSystemTheme } from "./lib/theme.svelte";
  import type { Mode } from "./lib/themeMode";
  import { shareFormat, setShareFormat } from "./lib/osFormat.svelte";
  import type { FormatPref } from "./lib/osFormat";
  import { debounced, mergePreferences } from "./lib/preferences";
  import { routeFromHash, pageTitle, subHash, hashQuery, subChange, SUBROUTES, SUB_LABELS, type SubSeen } from "./lib/routes";
  import { canOpenPage, canOpenSub, firstAllowedSub, NEEDS_ADMIN_MESSAGE } from "./lib/access";
  import { health, loadHealth, clearHealth } from "./lib/health.svelte";
  import { navBadge } from "./lib/health";
  import { usePolling } from "./lib/polling";
  import { announcement, announce } from "./lib/announce.svelte";
  // Direct paths, not the ./lib/ui barrel: ToastHost has no bits-ui
  // dependency, and ConfirmHost (which does) is imported lazily below.
  import { describeError, logError } from "./lib/errorLog";
  import ToastHost from "./lib/ui/ToastHost.svelte";
  import { cancelAllConfirms, hasPendingConfirm } from "./lib/ui/confirm.svelte";
  import { toast } from "./lib/ui/toast.svelte";
  import StateBlock from "./lib/ui/StateBlock.svelte";
  import Skeleton from "./lib/ui/Skeleton.svelte";
  import Badge from "./lib/ui/Badge.svelte";
  import Button from "./lib/ui/Button.svelte";
  // The account menu is a kit Popover (bits-ui), so it is a lazy chunk like
  // ConfirmHost: imported eagerly it tripled the entry chunk. Requested now, in
  // parallel with the auth probe, so it is normally in before the header shows.
  const accountMenu = import("./lib/ui/AccountMenu.svelte");
  // The stand-in trigger's state, handed to the real menu when it mounts.
  let accountOpenPending = $state(false);
  let accountTriggerFocused = $state(false);
  let accountStandIn = $state<HTMLElement | undefined>();
  // Read before the {#await} swaps branches (this handler was attached first):
  // once the stand-in is removed, where focus was is gone.
  accountMenu.then(
    () => {
      accountTriggerFocused = !!accountStandIn?.contains(document.activeElement);
    },
    () => {},
  );

  const initialRoute = routeFromHash(location.hash);
  let page = $state<Page>(initialRoute.page);
  let browseLib = $state<string>(initialRoute.browseLib);
  let browsePath = $state<string>(initialRoute.browsePath);
  // P9 sub-route (`#/<page>/<sub>`) as parsed from the hash: "" for a bare
  // page or an unknown sub. The normalising effect below rewrites the hash to
  // the section actually shown.
  let sub = $state<Sub | "">(initialRoute.sub);
  // Running-build stamp (deploy-injected). Lets anyone check at a glance that
  // the page/backend match a specific deploy — pairs with the deploy verifier.
  let build = $state<BuildInfo | null>(null);
  // AGPL §13 Source link target. Prefer the runtime value from /version
  // (FILEARR_SOURCE_URL) so a fork can point users at its modified source without
  // a frontend rebuild; fall back to the Vite build-time default.
  let sourceUrl = $state<string>(__SOURCE_URL__);
  // D9: /version's source_url is server data — only a safe scheme becomes a link.
  const sourceHref = $derived(safeHref(sourceUrl));
  // P5-T1/W6-D4: the distributed-agent feature is opt-in (FILEARR_AGENTS_ENABLED);
  // gate the Agents nav entry so it only shows when the surface is live.
  let agentsEnabled = $state(false);
  getVersion()
    .then((v) => {
      build = v.build;
      if (v.source_url) sourceUrl = v.source_url;
      agentsEnabled = !!v.agents_enabled;
    })
    .catch(() => {});

  // P6-T1 auth gate. `authMode` drives whether a login wall is shown; `me` is
  // the current session principal (null when signed out). Nothing but the
  // splash renders until the first probe settles, so no page fires a request
  // the wall would have stopped. A failed probe fails CLOSED: "unreachable"
  // shows a retry screen, never the app.
  let authMode = $state<AuthMode>("disabled");
  let oidcEnabled = $state(false);
  let ldapEnabled = $state(false);
  let me = $state<AuthPrincipal | null>(null);
  let authState = $state<"probing" | "ready" | "unreachable">("probing");

  // Set by LoginPage before it leaves for the IdP; the OIDC callback lands on
  // "/", so the deep link is put back once the session is confirmed.
  const OIDC_RETURN_KEY = "oidc.returnHash";

  // Only the newest probe may write: a Retry double-click or a re-probe racing
  // the logout one must not land out of order.
  let probeSeq = 0;
  async function probeAuth() {
    const seq = ++probeSeq;
    // Retry feedback; other re-probes keep the screen (LoginPage keeps its message).
    if (authState === "unreachable") authState = "probing";
    try {
      const st = await authStatus();
      const principal = st.mode === "disabled" ? null : await authMe();
      if (seq !== probeSeq) return;
      authMode = st.mode;
      oidcEnabled = st.oidc_enabled;
      ldapEnabled = st.ldap_enabled;
      me = principal;
      // Server-side preferences follow the person across browsers: they win
      // over whatever this browser's localStorage remembers.
      if (me?.preferences) applyServerPreferences(me.preferences);
      if (me) {
        const back = safeStorage.get(OIDC_RETURN_KEY);
        if (back !== null) {
          safeStorage.remove(OIDC_RETURN_KEY);
          // Before "ready", so the default page never mounts first; replace,
          // so Back does not return to it.
          if (back.startsWith("#/")) {
            history.replaceState(null, "", location.pathname + location.search + back);
            onHashChange();
          }
        }
      }
      authState = "ready";
    } catch {
      // Network error / 5xx from either call (authMe answers a 401 with null).
      // authMode and me stay as they were: we cannot verify, so we do not open.
      if (seq === probeSeq) authState = "unreachable";
    }
  }
  probeAuth();

  // The wall shows when auth is active (enabled/bootstrap) and there is no
  // authenticated principal.
  const gated = $derived(authState === "ready" && authMode !== "disabled" && me === null);

  async function doLogout() {
    try {
      await authLogout();
      me = null;
    } catch (e) {
      // A 401 means the session was already gone: signed out either way.
      if (errorStatus(e) === 401) me = null;
      else toast(errorMessage(e), { tone: "danger" });
    }
    // Either way the server decides what is shown next.
    await probeAuth();
  }

  // Last hash that was a real route, so a stray `#main` can be undone.
  let lastRouteHash = location.hash;
  // Bumped on every hash navigation. A section change with no navigation
  // behind it (the principal changed) neither announces nor moves focus.
  let navSeq = $state(0);

  // React to nav links, back/forward and manual hash edits. Guarded so it only
  // reassigns when the derived page actually changes (avoids redundant $state
  // churn).
  function onHashChange() {
    if (location.hash === "#main") {
      // Safety net: the skip link handles its own click, so `#main` only lands
      // here if it is reached some other way. Not a route: restore the last one.
      history.replaceState(null, "", lastRouteHash || "#/search");
      return;
    }
    lastRouteHash = location.hash;
    navSeq++;
    menuOpen = false;
    const next = routeFromHash(location.hash);
    if (next.page !== page) page = next.page;
    if (next.sub !== sub) sub = next.sub;
    if (next.browseLib !== browseLib) browseLib = next.browseLib;
    if (next.browsePath !== browsePath) browsePath = next.browsePath;
  }

  // Header Theme / Paths: local immediately, and (signed in) saved to the
  // account ~500 ms after the last change, so the server value that wins on the
  // next load is the one the person last picked. Only the keys the account page
  // owns (theme, share_format) round-trip; other preference keys are carried.
  // A failed save keeps the local value and says so.
  async function saveHeaderPrefs() {
    if (!me || authMode === "disabled") return;
    const mine = me.id;
    try {
      const next = mergePreferences(me.preferences, {
        theme: { mode: theme.mode, accent: theme.accent },
        share_format: shareFormat.pref,
      });
      const p = await putMyPreferences(next);
      // Not applyServerPreferences: a newer local pick must not be rolled back
      // by this older response. Just keep the stored copy current.
      if (me && me.id === mine) me = p;
    } catch (e) {
      toast(`Couldn't save that to your account (${errorMessage(e)}). It is kept in this browser.`, { tone: "warn" });
    }
  }
  const saveHeaderPrefsSoon = debounced(() => void saveHeaderPrefs(), 500);

  function onTheme(mode: Mode) {
    theme.mode = mode;
    applyTheme();
    saveHeaderPrefsSoon();
  }

  function onPathFormat(pref: FormatPref) {
    setShareFormat(pref);
    saveHeaderPrefsSoon();
  }

  // Set while the account page's own password change is re-probing: the sessions
  // it just revoked would otherwise add a second "session expired" message to
  // the page's "Password changed" one.
  let quietExpiry = false;
  async function onPasswordChanged() {
    quietExpiry = true;
    try {
      await probeAuth();
    } finally {
      quietExpiry = false;
    }
  }

  // The section shown on a sub-routed page: the hash's sub when this principal
  // may open it, else the first one they may (access.ts). null = none at all,
  // or a page without sub-routes.
  const authOff = $derived(authMode === "disabled");
  const shownSub = $derived.by((): Sub | null => {
    if (SUBROUTES[page] === undefined) return null;
    return sub !== "" && canOpenSub(page, sub, me, authOff) ? sub : firstAllowedSub(page, me, authOff);
  });
  // A sub-routed page the principal may open but with no section they may
  // see: shown as the same "needs admin" block as a forbidden page.
  const noSubAllowed = $derived(SUBROUTES[page] !== undefined && shownSub === null);

  // Normalise a bare page or an unknown/forbidden sub to the section shown,
  // with replaceState so Back is never trapped on a URL that only redirects.
  // The hash's ?query is kept. Waits for the auth probe: `me` decides which
  // sections exist.
  $effect(() => {
    if (authState !== "ready" || gated) return;
    const target = shownSub;
    if (target === null || target === sub) return;
    const p = page;
    untrack(() => {
      history.replaceState(null, "", location.pathname + location.search + subHash(p, target) + hashQuery(location.hash));
      lastRouteHash = location.hash;
      sub = target;
    });
  });

  let mainEl = $state<HTMLElement | undefined>();
  // The title follows `gated` too, so the login wall is not titled after the
  // page behind it. Kept apart from the focus/announce effect below, which
  // must not re-run on login/logout.
  $effect(() => {
    document.title = gated ? "Sign in · Filearr" : authState === "ready" ? pageTitle(page, shownSub ?? undefined) : "Filearr";
  });
  // False until the first run, so the initial render neither steals focus nor
  // announces — only later route changes do.
  let routed = false;
  $effect(() => {
    // Only `page` should re-run this (read here, tracked): a login/logout
    // flipping `gated` is not a route change, so read the rest untracked.
    const p = page;
    untrack(() => {
      if (routed && authState === "ready" && !gated) {
        // Without this, a keyboard/screen-reader user stays on the nav link
        // after the content under it has been replaced.
        mainEl?.focus({ preventScroll: false });
        announce(pageTitle(p).replace(" · Filearr", "") + " page");
      }
    });
    routed = true;
  });

  // A section change within the same page (sub-nav click, Back/Forward)
  // announces the section and moves focus to its heading, not to <main>, so
  // focus stays near the sub-nav. Sections give their h2 id="sub-heading"
  // tabindex="-1"; until a page renders one, <main> is the fallback. The first
  // resolved section of a page (a page change, or the normalising rewrite of
  // a bare page) is part of the page change above, so it neither focuses nor
  // announces.
  // The decision is routes.ts `subChange`: leaving for a page without
  // sections makes coming back a page change; before the probe settles
  // (authMode still defaults to "disabled") and behind the wall the section
  // is provisional; a section that changes because `me` did (re-probe, role
  // change) with no hash navigation stays silent.
  let lastSub: SubSeen | null = null;
  $effect(() => {
    // All tracked, so the section shown when the app becomes ready is
    // recorded and every navigation is seen.
    const next = { page, sub: shownSub, nav: navSeq };
    const ready = authState === "ready" && !gated;
    untrack(() => {
      const r = subChange(lastSub, next, ready);
      lastSub = r.seen;
      if (!r.announce || next.sub === null) return;
      announce(SUB_LABELS[next.sub]);
      void tick().then(() => {
        const heading = document.getElementById("sub-heading");
        (heading ?? mainEl)?.focus({ preventScroll: false });
      });
    });
  });

  // The ConfirmHost chunk failed to load (offline, or a deploy replaced it):
  // without this every pending and future confirm() would await forever.
  // Called from the template's {:catch}, which runs inside a derived where
  // writing $state throws (state_unsafe_mutation), so the work is deferred a
  // microtask. Returns "" so the template renders nothing.
  function onConfirmHostFailed(): string {
    queueMicrotask(() => {
      cancelAllConfirms();
      toast("Couldn't open the confirmation dialog — reload Filearr", { tone: "danger" });
    });
    return "";
  }

  // Phone nav ("Menu" disclosure, below `sm`). Closes on navigation
  // (onHashChange), on a link click (the current page's link fires no
  // hashchange), on Escape (focus back to the button) and on a press outside.
  let menuOpen = $state(false);
  let menuButton = $state<HTMLButtonElement | undefined>();
  let menuPanel = $state<HTMLElement | undefined>();
  $effect(() => {
    if (!menuOpen) return;
    const onPointer = (e: PointerEvent) => {
      const t = e.target as Node | null;
      if (t && (menuPanel?.contains(t) || menuButton?.contains(t))) return;
      menuOpen = false;
    };
    const onKey = (e: KeyboardEvent) => {
      // Only the menu's own Escape: one another widget handled (a bits-ui
      // popover returning focus) or one pressed elsewhere is not ours.
      if (e.key !== "Escape" || e.defaultPrevented) return;
      const at = document.activeElement;
      if (!(at && (menuPanel?.contains(at) || menuButton?.contains(at)))) return;
      e.preventDefault();
      menuOpen = false;
      menuButton?.focus();
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  });

  // Signed in or auth disabled (the header only renders past the wall).
  const navItems = $derived(
    ([
      { page: "search", label: "Search", show: true },
      { page: "libraries", label: "Libraries", show: true },
      { page: "health", label: "Health", show: canOpenPage("health", me, authOff) },
      { page: "admin", label: "Admin", show: canOpenPage("admin", me, authOff) },
      { page: "jobs", label: "Jobs", show: true },
      { page: "alerts", label: "Alerts", show: true },
      { page: "timeline", label: "Timeline", show: true },
      { page: "reports", label: "Reports", show: true },
      { page: "agents", label: "Agents", show: agentsEnabled && canOpenPage("agents", me, authOff) },
      { page: "filter-builder", label: "Filter builder", show: true },
    ] satisfies { page: Page; label: string; show: boolean }[]).filter((i) => i.show),
  );

  // The count beside "Health": a fault has to be noticed without opening the page.
  const HEALTH_POLL_MS = 5 * 60_000;
  const showsHealth = $derived(authState === "ready" && !gated && canOpenPage("health", me, authOff));
  const healthBadge = $derived(showsHealth ? navBadge(health.report) : null);
  $effect(() => {
    if (!showsHealth) return;
    // The page reports a failed load; here the last known count stays.
    const poller = usePolling(() => loadHealth(), HEALTH_POLL_MS, { immediate: true });
    return () => {
      poller.stop();
      clearHealth();
    };
  });

  let stopWatchingTheme: (() => void) | undefined;
  onMount(() => {
    applyTheme();
    // System mode follows OS light/dark changes while the app is open.
    stopWatchingTheme = watchSystemTheme();
    // Fetch the ConfirmHost chunk while idle so the first confirm() opens without a network wait.
    const warm = () => void import("./lib/ui/ConfirmHost.svelte").catch(() => {});
    "requestIdleCallback" in window ? requestIdleCallback(warm) : setTimeout(warm, 2000);
    // Normalise a bare URL to the default route so refresh/bookmark is stable.
    if (!location.hash) location.replace("#/search");
    window.addEventListener("hashchange", onHashChange);
    // A lapsed session mid-use: drop to the wall. Flipping `gated` unmounts
    // <main>, so every page's pollers stop in their onDestroy.
    setUnauthorizedHandler(() => {
      // Only a running app can lose its session; a late 401 while probing or
      // unreachable must not strand the splash.
      if (authState === "ready" && authMode !== "disabled" && me) {
        // A probe that read /auth/me just before expiry must not restore me.
        probeSeq++;
        me = null;
        // The page that asked is gone; its pending confirm must not hang.
        cancelAllConfirms();
        if (!quietExpiry) toast("Your session has expired. Sign in again.", { tone: "warn" });
      }
    });
  });

  onDestroy(() => {
    window.removeEventListener("hashchange", onHashChange);
    stopWatchingTheme?.();
    saveHeaderPrefsSoon.cancel();
    setUnauthorizedHandler(null);
  });
</script>

<!-- Outside the gate: a toast raised as the wall appears (session expired,
     sign-out failed, password changed) must survive the flip, both the visual
     stack and its spoken copy in the live region. -->
<ToastHost />
<!-- The one polite live region; lib/announce.svelte.ts feeds it. Outside
     <main> so page swaps never unmount it mid-announcement. -->
<div role="status" aria-live="polite" aria-atomic="true" class="sr-only">{announcement.text}</div>
{#if authState === "probing"}
  <div class="flex min-h-screen items-center justify-center px-4">
    <p role="status" class="text-sm text-muted">Connecting…</p>
  </div>
{:else if authState === "unreachable"}
  <div class="flex min-h-screen flex-col items-center justify-center px-4">
    <h1 class="text-2xl font-bold text-accent-text">Filearr</h1>
    <StateBlock state="error" message="Can't reach the Filearr server." onRetry={probeAuth} />
  </div>
{:else if gated}
  <LoginPage mode={authMode} {oidcEnabled} {ldapEnabled} onAuthed={probeAuth} />
{:else}
<div class="mx-auto max-w-screen-2xl px-4 py-4 sm:px-6 lg:px-8">
  <!-- href kept for semantics; the click handler focuses <main> itself so the
       skip does not push a `#main` history entry. -->
  <a href="#main" onclick={(e) => { e.preventDefault(); mainEl?.focus(); }} class="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded-lg focus:bg-surface focus:px-3 focus:py-2 focus:text-sm focus:shadow">Skip to main content</a>
  <!-- 2026-08-26 (user report, phone): this row used to be a single
       non-wrapping flex line — nine nav buttons plus account / paths / theme —
       so on a 390 px screen the document was ~900 px wide, Safari zoomed out
       and every page panned sideways. Wrap instead: the nav flows onto extra
       lines and the utility controls sit on their own line under it. -->
  <!-- P9 ruling 9: at `sm` and up the primary nav is the inline row it always
       was; below it, the links fold into a "Menu" disclosure (full-width list
       under the header row). Account, Paths, Theme and Sign out live in the
       account menu at every width. -->
  <header class="flex flex-wrap items-center gap-x-3 gap-y-2 py-4">
    <h1 class="text-2xl font-bold text-accent-text">Filearr</h1>
    <!-- Real links (not buttons) so they can be opened in a new tab and the
         hash router does the navigation. aria-current + font weight mark the
         active page without relying on colour alone. -->
    <nav aria-label="Primary" class="hidden min-w-0 flex-wrap gap-1 sm:ml-4 sm:flex">
      {#each navItems as item (item.page)}
        <a
          href="#/{item.page}"
          aria-current={page === item.page ? "page" : undefined}
          class="rounded-lg px-3 py-1 text-sm {page === item.page ? 'bg-accent font-semibold text-accent-fg' : 'text-muted hover:text-accent-text'}">{item.label}{@render navCount(item.page)}</a>
      {/each}
    </nav>
    <div class="grow"></div>
    {#await accountMenu}
      <!-- Stand-in trigger while the chunk loads: same label and box, a real
           button in the Tab order. Activating it opens the menu as soon as the
           chunk arrives; focus on it moves to the real trigger. -->
      <span bind:this={accountStandIn} class="contents">
        <Button
          variant={page === "account" ? "primary" : "secondary"}
          class="min-h-10 sm:min-h-8"
          aria-haspopup="dialog"
          aria-expanded="false"
          onclick={() => (accountOpenPending = true)}>
          {#if me}{me.display_name || me.username}<span class={page === "account" ? "text-accent-fg" : "text-muted"}>({me.global_role})</span>{:else}Account{/if}<span aria-hidden="true">▾</span>
        </Button>
      </span>
    {:then m}
      <m.default
        {me}
        initialOpen={accountOpenPending}
        focusTrigger={accountTriggerFocused}
        current={page === "account"}
        mode={theme.mode}
        pathFormat={shareFormat.pref}
        {onTheme}
        {onPathFormat}
        onSignOut={doLogout}
      />
    {:catch}
      <!-- Chunk failed (offline, or a deploy replaced it): offer the reload,
           and keep a way to end the session without the menu. -->
      <Button class="min-h-10 sm:min-h-8" onclick={() => location.reload()}>Reload</Button>
      {#if me}
        <Button class="min-h-10 sm:min-h-8" onclick={doLogout}>Sign out</Button>
      {/if}
    {/await}
    <!-- Not a kit Popover: the panel is a full-width row of the header, which
         anchored positioning would fight; a plain disclosure is all it needs. -->
    <button
      bind:this={menuButton}
      type="button"
      class="relative inline-flex min-h-10 items-center gap-1.5 rounded-control border border-border-strong px-3 text-sm font-medium text-fg hover:bg-surface-3 sm:hidden"
      aria-expanded={menuOpen}
      aria-controls="primary-menu"
      onclick={() => (menuOpen = !menuOpen)}>Menu<span aria-hidden="true">{menuOpen ? "▴" : "▾"}</span>{#if healthBadge && !menuOpen}
        <span class="absolute -right-1.5 -top-2"><Badge tone={healthBadge.tone}><span aria-hidden="true">{healthBadge.count}</span><span class="sr-only">{healthBadge.spoken}</span></Badge></span>
      {/if}</button>
    <nav
      bind:this={menuPanel}
      id="primary-menu"
      aria-label="Primary"
      hidden={!menuOpen}
      class="basis-full sm:hidden">
      <ul class="flex flex-col gap-1 rounded-panel border border-border bg-surface-2 p-1">
        {#each navItems as item (item.page)}
          <li>
            <a
              href="#/{item.page}"
              aria-current={page === item.page ? "page" : undefined}
              onclick={() => (menuOpen = false)}
              class="flex min-h-10 items-center rounded-control px-3 text-sm {page === item.page ? 'bg-accent font-semibold text-accent-fg' : 'text-fg hover:bg-surface-3'}">{item.label}{@render navCount(item.page)}</a>
          </li>
        {/each}
      </ul>
    </nav>
  </header>

  <!-- Each branch awaits its own page chunk (see pageLoaders); the branches
       stay separate because every page takes different props. -->
  <!-- Page-shaped placeholder while the chunk loads (P9 ruling 11): a heading
       line and a few blocks, so the page that replaces it lands roughly where
       the skeleton stood. The skeleton is decorative; the sr-only status
       carries the announcement. -->
  {#snippet pageLoading()}
    <div class="pt-2">
      <p role="status" class="sr-only">Loading…</p>
      <Skeleton class="h-8 w-40" />
      <Skeleton variant="lines" lines={2} class="mt-3 max-w-xl" />
      <Skeleton class="mt-6 h-10 max-w-md" />
      <Skeleton class="mt-6 h-48" />
    </div>
  {/snippet}
  {#snippet pageLoadFailed()}
    <!-- Realistic cause: a deploy replaced the hashed chunk this tab still
         references. A reload picks up the new index.html and its chunk names. -->
    <div class="py-8 text-sm text-muted">
      <p>This page failed to load — Filearr may have been updated since this tab was opened.</p>
      <button class="mt-2 rounded-lg border border-border-strong px-3 py-1 text-sm"
        onclick={() => location.reload()}>Reload</button>
    </div>
  {/snippet}

  <!-- tabindex=-1: focusable by script (route change) and by the skip link,
       but not a Tab stop. outline-none: a ring round the whole page on
       programmatic focus is noise, not a cue. -->
  <!-- flow-root: a page's top margin stays inside <main> instead of
       collapsing through it, so <main> does not jump when the page replaces
       its loading skeleton. min-h-svh: the footer starts below the fold, so
       pages growing as their data arrives never push it across the screen
       (P9 ruling 11, CLS budget). -->
  {#snippet navCount(p: Page)}
    {#if p === "health" && healthBadge}
      <Badge tone={healthBadge.tone} class="ml-1.5"><span aria-hidden="true">{healthBadge.count}</span><span class="sr-only">{healthBadge.spoken}</span></Badge>
    {/if}
  {/snippet}
  <main id="main" tabindex="-1" class="flow-root min-h-svh outline-none" bind:this={mainEl}>
  <!-- A page that throws while rendering takes itself down, not the navigation.
       Keyed by page, so opening another one starts clean. -->
  {#key page}
  <svelte:boundary onerror={(e) => logError(`#/${page}`, e)}>
  {#snippet failed(e, reset)}
    <StateBlock
      state="error"
      message={`This page ran into a problem: ${describeError(e)}. The About page's "Copy as Markdown" includes the details for a bug report.`}
      onRetry={reset} />
  {/snippet}
  {#if page === "libraries"}
    {#await loadPage("libraries")}{@render pageLoading()}{:then m}<m.default {me} authDisabled={authMode === "disabled"} />{:catch}{@render pageLoadFailed()}{/await}
  {:else if !canOpenPage(page, me, authMode === "disabled") || noSubAllowed}
    <StateBlock state="empty" message={NEEDS_ADMIN_MESSAGE} />
  {:else if page === "admin"}
    {#await loadPage("admin")}{@render pageLoading()}{:then m}<m.default {me} authDisabled={authMode === "disabled"} sub={shownSub} />{:catch}{@render pageLoadFailed()}{/await}
  {:else if page === "health"}
    {#await loadPage("health")}{@render pageLoading()}{:then m}<m.default />{:catch}{@render pageLoadFailed()}{/await}
  {:else if page === "jobs"}
    {#await loadPage("jobs")}{@render pageLoading()}{:then m}<m.default {me} authDisabled={authMode === "disabled"} sub={shownSub} />{:catch}{@render pageLoadFailed()}{/await}
  {:else if page === "alerts"}
    {#await loadPage("alerts")}{@render pageLoading()}{:then m}<m.default {me} authDisabled={authMode === "disabled"} />{:catch}{@render pageLoadFailed()}{/await}
  {:else if page === "browse"}
    {#await loadPage("browse")}{@render pageLoading()}{:then m}<m.default libraryId={browseLib} path={browsePath} {me} authDisabled={authMode === "disabled"} />{:catch}{@render pageLoadFailed()}{/await}
  {:else if page === "timeline"}
    {#await loadPage("timeline")}{@render pageLoading()}{:then m}<m.default />{:catch}{@render pageLoadFailed()}{/await}
  {:else if page === "reports"}
    {#await loadPage("reports")}{@render pageLoading()}{:then m}<m.default {me} authDisabled={authMode === "disabled"} />{:catch}{@render pageLoadFailed()}{/await}
  {:else if page === "agents"}
    {#await loadPage("agents")}{@render pageLoading()}{:then m}<m.default {me} authDisabled={authMode === "disabled"} sub={shownSub} />{:catch}{@render pageLoadFailed()}{/await}
  {:else if page === "taxonomy"}
    {#await loadPage("taxonomy")}{@render pageLoading()}{:then m}<m.default {me} authDisabled={authMode === "disabled"} />{:catch}{@render pageLoadFailed()}{/await}
  {:else if page === "filter-builder"}
    {#await loadPage("filter-builder")}{@render pageLoading()}{:then m}<m.default />{:catch}{@render pageLoadFailed()}{/await}
  {:else if page === "help"}
    {#await loadPage("help")}{@render pageLoading()}{:then m}<m.default {sourceUrl} />{:catch}{@render pageLoadFailed()}{/await}
  {:else if page === "about"}
    {#await loadPage("about")}{@render pageLoading()}{:then m}<m.default />{:catch}{@render pageLoadFailed()}{/await}
  {:else if page === "kit"}
    {#await loadPage("kit")}{@render pageLoading()}{:then m}<m.default />{:catch}{@render pageLoadFailed()}{/await}
  {:else if page === "account"}
    {#if me}
      {#await loadPage("account")}{@render pageLoading()}{:then m}<m.default {me} onUpdated={(p) => (me = p)} onSignedOut={onPasswordChanged} />{:catch}{@render pageLoadFailed()}{/await}
    {:else}
      <p class="py-8 text-sm text-muted">Authentication is disabled on this deployment — there is no account to manage.</p>
    {/if}
  {:else}
    {#await loadPage("search")}{@render pageLoading()}{:then m}<m.default {me} authDisabled={authMode === "disabled"} />{:catch}{@render pageLoadFailed()}{/await}
  {/if}
  </svelte:boundary>
  {/key}
  </main>

  <!-- confirm() / toast() render here; both portal or position themselves
       over the page, so where they sit in the tree only matters for staying
       mounted across route changes. ConfirmHost is a lazy chunk: bits-ui
       roughly doubled the entry bundle when it was imported eagerly. -->
  {#if hasPendingConfirm()}
    {#await import("./lib/ui/ConfirmHost.svelte") then m}<m.default />{:catch}{onConfirmHostFailed()}{/await}
  {/if}

  <footer class="mt-12 border-t border-border py-4 text-xs text-muted">
    <span title={build ? buildTitle(build) : undefined}>
      Filearr {__APP_VERSION__}{#if build}
        <span class="font-mono text-muted"> · build {build.id.slice(0, 16)}</span>
      {/if}
    </span>
    <span class="px-1">·</span>
    <a class="underline hover:text-accent-text" href="#/help">Help</a>
    <span class="px-1">·</span>
    <!-- The running build stack: every dependency version this deployment is
         actually running, for pasting into a bug report. -->
    <a class="underline hover:text-accent-text" href="#/about">About</a>
    <span class="px-1">·</span>
    <!-- Bundled mkdocs manual served by this instance (main.py /docs mount). -->
    <a
      class="underline hover:text-accent-text"
      href="/docs/"
      target="_blank"
      rel="noopener noreferrer">Docs</a>
    <span class="px-1">·</span>
    <a
      class="underline hover:text-accent-text"
      href="/api/docs"
      target="_blank"
      rel="noopener noreferrer">API Docs</a>
    <span class="px-1">·</span>
    <!-- AGPL-3.0 §13: offer the running instance's Corresponding Source. -->
    {#if sourceHref}
      <a
        class="underline hover:text-accent-text"
        href={sourceHref}
        target="_blank"
        rel="noopener noreferrer">Source</a>
    {:else}
      <span>Source: {sourceUrl}</span>
    {/if}
    <span class="px-1">·</span>
    <span>AGPL-3.0-or-later</span>
  </footer>
</div>
{/if}
