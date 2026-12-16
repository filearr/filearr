<script lang="ts">
  import { fmtDuration } from "../format";
  import { elapsedSecs } from "../jobsParts";
  import { usePolling } from "../polling";

  // Live elapsed time since `start` (to `end` once it has one), in the page's
  // fmtDuration format. Each instance ticks on its own 1 s poller, which skips
  // while the tab is hidden and catches up on return; the text is recomputed
  // from the timestamps on every tick (never a counter), so it is right again
  // the moment the tab comes back. A finished span (`end` set) does not tick.
  let { start, end = null }: { start: string | number; end?: string | number | null } = $props();

  let now = $state(Date.now());

  $effect(() => {
    if (end != null) return;
    now = Date.now();
    // A local clock: no jitter and no backoff (it never touches the network).
    const ticker = usePolling(() => (now = Date.now()), 1000, { fixedCadence: true });
    return () => ticker.stop();
  });
</script>

{fmtDuration(elapsedSecs(start, end, now))}
