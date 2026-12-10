<script lang="ts">
  import { authLogin, authBootstrap, oidcLoginUrl, errorStatus, type AuthMode } from "./api";
  import { bootstrapFieldErrors, loginErrorMessage, ssoErrorMessage, takeSsoError, type BootstrapFieldErrors } from "./loginErrors";
  import * as safeStorage from "./safeStorage";
  // Direct paths, not the ./ui barrel: this page is in the entry chunk, and the
  // barrel would pull bits-ui in with it (see ui/index.ts, rule 2).
  import Alert from "./ui/Alert.svelte";
  import Button from "./ui/Button.svelte";
  import Field from "./ui/Field.svelte";
  import Input from "./ui/Input.svelte";
  import { toast } from "./ui/toast.svelte";

  // `mode` is "bootstrap" (no users yet → create the first admin) or "enabled"
  // (normal login). `onAuthed` is called after a successful login/bootstrap so
  // the shell can re-probe and drop the wall.
  let {
    mode,
    onAuthed,
    oidcEnabled = false,
    ldapEnabled = false,
  }: { mode: AuthMode; onAuthed: () => void; oidcEnabled?: boolean; ldapEnabled?: boolean } = $props();

  let username = $state("");
  let password = $state("");
  let confirm = $state("");
  let fieldErrors = $state<BootstrapFieldErrors>({});
  let error = $state<string | null>(null);
  let busy = $state(false);

  // Surfaced when the page itself is being served over plain http — the session
  // cookie will not carry the Secure flag, so nudge the operator to the TLS port.
  const insecure = typeof location !== "undefined" && location.protocol === "http:";

  // Surfaced when an OIDC callback bounced back with ?sso_error=<reason>: the
  // reason token (never free text) picks a sentence; unknown ones fall back to
  // a generic one.
  const sso = takeSsoError(typeof location !== "undefined" ? location.search : "");
  const ssoError = sso.reason !== null ? ssoErrorMessage(sso.reason) : null;
  if (sso.reason !== null) {
    // Shown once: drop the param so a reload or bookmark does not repeat it,
    // and the failed round trip's saved deep link with it.
    history.replaceState(null, "", location.pathname + sso.search + location.hash);
    safeStorage.remove("oidc.returnHash");
  }

  function startSso() {
    // The callback returns to "/"; App restores this hash once signed in.
    safeStorage.set("oidc.returnHash", location.hash);
    // A real top-level navigation (not fetch) so the IdP round-trip + the
    // Set-Cookie on the callback return actually take effect.
    window.location.assign(oidcLoginUrl("/"));
  }

  const isBootstrap = $derived(mode === "bootstrap");

  async function submit(e: Event) {
    e.preventDefault();
    error = null;
    fieldErrors = {};
    if (isBootstrap) {
      fieldErrors = bootstrapFieldErrors(username, password, confirm);
      if (Object.keys(fieldErrors).length > 0) return;
    }
    busy = true;
    try {
      let warning: string | null = null;
      if (isBootstrap) {
        try {
          await authBootstrap(username.trim(), password);
        } catch (err) {
          if (errorStatus(err) === 409) {
            // Someone else created the admin first: re-probe out of bootstrap mode.
            error = "An administrator account already exists. Sign in instead.";
            onAuthed();
          } else {
            error = loginErrorMessage(err);
          }
          return;
        }
        // First admin created: log straight in to establish the session.
        try {
          warning = (await authLogin(username.trim(), password)).warning;
        } catch (err) {
          // The admin exists now: re-probe so the page leaves bootstrap mode
          // (a retry must sign in, not try to create the admin again).
          error = `The administrator was created, but signing in failed. ${loginErrorMessage(err)}`;
          onAuthed();
          return;
        }
      } else {
        warning = (await authLogin(username.trim(), password)).warning;
      }
      onAuthed();
      // After onAuthed: this page unmounts, the toast host (outside the wall) stays.
      if (warning) toast(warning, { tone: "warn" });
    } catch (err) {
      error = loginErrorMessage(err);
    } finally {
      busy = false;
    }
  }
</script>

<!-- <main>: the login wall renders outside the app shell's main landmark. -->
<main class="mx-auto mt-24 max-w-sm rounded-panel border border-border p-6 shadow-sm">
  <h1 class="mb-1 text-2xl font-bold text-accent-text">Filearr</h1>
  <p class="mb-4 text-sm text-muted">
    {isBootstrap ? "First run — create the administrator account." : "Sign in to continue."}
  </p>

  {#if insecure}
    <div class="mb-4 rounded-control bg-warn-bg px-3 py-2 text-xs text-warn">
      You are on plain <strong>http</strong>. Credentials and the session cookie
      are not protected in transit — use the TLS endpoint
      (<span class="font-mono">https://&lt;host&gt;:8443</span>) once available.
    </div>
  {/if}

  {#if ssoError}
    <Alert tone="danger" class="mb-4">{ssoError}</Alert>
  {/if}

  {#if oidcEnabled}
    <Button class="mb-3 w-full justify-center" onclick={startSso}>Sign in with SSO</Button>
    <div class="mb-3 flex items-center gap-2 text-xs text-muted">
      <span class="h-px flex-1 bg-border"></span>
      or
      <span class="h-px flex-1 bg-border"></span>
    </div>
  {/if}

  <form onsubmit={submit} class="flex flex-col gap-3">
    <Field label="Username" required error={fieldErrors.username}
      hint={ldapEnabled
        ? "Directory (AD/LDAP) sign-in is on: DOMAIN\\user, user@domain and the bare account name are all accepted."
        : undefined}>
      <Input bind:value={username} autocomplete="username" />
    </Field>
    <Field label="Password" required error={fieldErrors.password}
      hint={isBootstrap ? "Minimum 8 characters." : undefined}>
      <Input
        type="password"
        bind:value={password}
        autocomplete={isBootstrap ? "new-password" : "current-password"}
        minlength={isBootstrap ? 8 : undefined} />
    </Field>
    {#if isBootstrap}
      <Field label="Confirm password" required error={fieldErrors.confirm}
        hint="Type it again: there is no recovery for the only administrator without database access.">
        <Input type="password" bind:value={confirm} autocomplete="new-password" />
      </Field>
    {/if}

    {#if error}
      <p class="text-sm text-danger" role="alert">{error}</p>
    {/if}

    <Button class="mt-1 justify-center" type="submit" variant="primary" disabled={busy}>
      {busy ? "Please wait…" : isBootstrap ? "Create admin & sign in" : "Sign in"}
    </Button>
  </form>
</main>
