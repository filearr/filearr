<!--
  Placeholder shape for content that is still loading, so the page keeps its
  final layout while data arrives (P9 ruling 11, CLS budget 0.1).

    <Skeleton class="h-10 w-full" />            block: size it with classes
    <Skeleton variant="lines" lines={3} />       paragraph-shaped lines

  Decorative only (`aria-hidden`): the surrounding StateBlock or a
  `role="status"` carries the "Loading…" announcement. `animate-pulse` is
  stilled by the global reduced-motion rule in app.css.
-->
<script lang="ts">
  import { skeletonLineWidths } from "./skeleton.ts";

  let {
    variant = "block",
    lines = 3,
    class: className = "",
  }: {
    variant?: "block" | "lines";
    /** Number of lines for `variant="lines"`. */
    lines?: number;
    class?: string;
  } = $props();

  const widths = $derived(skeletonLineWidths(lines));
</script>

{#if variant === "lines"}
  <div aria-hidden="true" class="flex flex-col gap-2 {className}">
    {#each widths as w, i (i)}
      <div class="h-3 animate-pulse rounded-control bg-surface-3 {w}"></div>
    {/each}
  </div>
{:else}
  <div aria-hidden="true" class="animate-pulse rounded-control bg-surface-3 {className}"></div>
{/if}
