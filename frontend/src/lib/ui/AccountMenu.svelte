<!--
  The header's account menu (P9 ruling 9), at every width: one trigger — the
  signed-in name and role, or "Account" when auth is disabled — opening a kit
  Popover with the account page link, the Paths format, the Theme and Sign out.
  With auth disabled there is no account page and no session, so the menu
  holds Paths and Theme only.

  State stays with the caller: App owns the theme/share-format save (local at
  once, the account ~500 ms later), so this only reports the picks.
-->
<script lang="ts">
  import Popover from "./Popover.svelte";
  import Button from "./Button.svelte";
  import Field from "./Field.svelte";
  import Select from "./Select.svelte";
  import type { AuthPrincipal } from "../api";
  import type { Mode } from "../themeMode";
  import type { FormatPref } from "../osFormat";
  import { detectedPlatform } from "../osFormat.svelte";

  let {
    me,
    current = false,
    mode,
    pathFormat,
    onTheme,
    onPathFormat,
    onSignOut,
  }: {
    /** The signed-in principal; null when auth is disabled. */
    me: AuthPrincipal | null;
    /** The account page is the one shown. */
    current?: boolean;
    mode: Mode;
    pathFormat: FormatPref;
    onTheme: (mode: Mode) => void;
    onPathFormat: (pref: FormatPref) => void;
    onSignOut: () => void;
  } = $props();

  let open = $state(false);

  // UI-T15: human label for the detected OS, shown in the "Auto" option so the
  // user knows which spelling Auto resolves to.
  const platformLabel =
    detectedPlatform === "windows"
      ? "Windows"
      : detectedPlatform === "mac"
        ? "Mac"
        : detectedPlatform === "linux"
          ? "Linux"
          : "other";

  const MODE_LABELS: { value: Mode; label: string }[] = [
    { value: "light", label: "Light" },
    { value: "dark", label: "Dark" },
    { value: "system", label: "System" },
  ];
  // One name per menu instance, so two menus could never share a radio group.
  const group = `theme-${Math.random().toString(36).slice(2, 8)}`;
</script>

<Popover bind:open ariaLabel="Account" align="end" class="w-64">
  {#snippet trigger({ props })}
    <!-- min-h-10 below sm: a 40 px tap target on phones. -->
    <Button
      {...props}
      variant={current ? "primary" : "secondary"}
      class="min-h-10 sm:min-h-8"
      title={me ? `${me.username} · ${me.global_role} — account settings` : undefined}
    >
      {#if me}
        {me.display_name || me.username}<span class={current ? "text-accent-fg" : "text-muted"}>({me.global_role})</span>
      {:else}
        Account
      {/if}
      <span aria-hidden="true">▾</span>
    </Button>
  {/snippet}
  <div class="flex flex-col gap-3">
    {#if me}
      <!-- Closing on click: following a link inside the panel is the end of
           the menu's job, and the hash router does the rest. -->
      <a
        href="#/account"
        aria-current={current ? "page" : undefined}
        onclick={() => (open = false)}
        class="-mx-1 flex min-h-10 items-center rounded-control px-2 text-sm sm:min-h-8 {current
          ? 'font-semibold text-accent-text'
          : 'text-fg hover:bg-surface-3'}">Account</a>
    {/if}
    <Field label="Paths">
      <Select
        title="Which network-path spelling to show for Open/Copy actions. smb:// suits Linux/macOS; \\host\share (UNC) suits Windows."
        class="min-h-10 sm:min-h-8"
        value={pathFormat}
        onchange={(e) => onPathFormat((e.currentTarget as HTMLSelectElement).value as FormatPref)}
      >
        <option value="auto">Auto ({platformLabel})</option>
        <option value="url">smb:// URL</option>
        <option value="unc">Windows UNC</option>
      </Select>
    </Field>
    <!-- Native radios: arrow keys move the choice, and the group is one Tab
         stop. The input is visually hidden; its label is the segment, and
         has-[:focus-visible] carries the focus ring onto it. -->
    <fieldset>
      <legend class="mb-1 text-sm font-medium text-fg">Theme</legend>
      <div class="grid grid-cols-3 gap-1 rounded-control border border-border-strong p-0.5">
        {#each MODE_LABELS as m (m.value)}
          <label
            class="flex min-h-10 cursor-pointer items-center justify-center rounded-control text-sm sm:min-h-8 has-checked:bg-accent has-checked:font-semibold has-checked:text-accent-fg has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-accent-text {mode ===
            m.value
              ? ''
              : 'text-muted hover:bg-surface-3 hover:text-fg'}"
          >
            <input
              type="radio"
              class="sr-only"
              name={group}
              value={m.value}
              checked={mode === m.value}
              onchange={() => onTheme(m.value)}
            />{m.label}
          </label>
        {/each}
      </div>
    </fieldset>
    {#if me}
      <Button
        class="min-h-10 justify-center sm:min-h-8"
        onclick={() => {
          open = false;
          onSignOut();
        }}>Sign out</Button>
    {/if}
  </div>
</Popover>
