<script lang="ts">
  import type { Snippet } from "svelte";
  import Button from "./Button.svelte";
  import { reserveAttrs } from "./skeleton.ts";

  type State = "loading" | "empty" | "error";

  let {
    state,
    message,
    onRetry,
    actions,
    compact = false,
    reserve,
    class: className = "",
  }: {
    state: State;
    message?: string;
    onRetry?: () => void;
    /** Error state only: buttons in place of the single Retry, for a block
     *  that offers more than one way out (the page boundary's Try again /
     *  Reload). Takes precedence over `onRetry`. */
    actions?: Snippet;
    compact?: boolean;
    /** Loading state only: the height to hold for the content that replaces
     *  it, so its arrival does not shift the page — a px number, or Tailwind
     *  min-height classes written literally ("min-h-72 lg:min-h-48"). */
    reserve?: number | string;
    class?: string;
  } = $props();

  const defaults: Record<State, string> = {
    loading: "Loading…",
    empty: "Nothing here yet.",
    error: "Something went wrong.",
  };

  // Loading announces politely, errors assertively; an empty list is not news,
  // so it carries no live role.
  const role = $derived(state === "loading" ? "status" : state === "error" ? "alert" : undefined);
  const held = $derived(reserveAttrs(state === "loading" ? reserve : undefined));
</script>

<div
  {role}
  style={held.style}
  class="flex flex-col items-center gap-2 text-center text-sm text-muted {compact ? 'py-3' : 'py-8'}{held.class ? ` ${held.class}` : ''} {className}"
>
  <p>{message ?? defaults[state]}</p>
  {#if state === "error" && actions}
    <div class="flex flex-wrap justify-center gap-2">{@render actions()}</div>
  {:else if state === "error" && onRetry}
    <Button variant="secondary" size="sm" onclick={onRetry}>Retry</Button>
  {/if}
</div>
