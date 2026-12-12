<script lang="ts">
  import FeaturesPanel from "../FeaturesPanel.svelte";
  import LogsPanel from "../LogsPanel.svelte";
  import UpdatesPanel from "../UpdatesPanel.svelte";
  import { jobsContext } from "./JobsController.svelte";

  // Jobs → System: optional features for everyone; the admin-only Updates
  // and Logs panels gate themselves (access.ts). Each panel loads its own data.
  // Updates and Logs mount once Features has settled: Features grows to its
  // real height when /system/features lands, and anything already under it
  // would be pushed down (CLS). Once it has settled they mount in place.
  const c = jobsContext.get();
  let featuresSettled = $state(false);
</script>

<div class="mt-6">
  <FeaturesPanel bind:settled={featuresSettled} />
</div>

{#if featuresSettled && c.see("updates")}
  <div class="mt-6">
    <UpdatesPanel />
  </div>
{/if}

{#if featuresSettled && c.see("logs")}
  <div class="mt-6">
    <LogsPanel />
  </div>
{/if}
