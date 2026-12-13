<!--
  @component
  The refresh cue: a thin pulsing accent bar across the top of a container
  whose stale content stays on screen while it reloads. Overlaid (absolute) so
  it never moves the layout, and a bar rather than an opacity dim so the
  content keeps its text contrast. The parent must be `relative` and carry
  `aria-busy={active}` itself (the bar is aria-hidden decoration).
-->
<script lang="ts">
  let { active = false }: { active?: boolean } = $props();
</script>

{#if active}
  <div
    aria-hidden="true"
    class="pointer-events-none absolute inset-x-0 top-0 z-10 h-0.5 rounded-full bg-accent motion-safe:animate-pulse"
  ></div>
{/if}
