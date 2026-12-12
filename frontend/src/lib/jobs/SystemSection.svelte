<script lang="ts">
  import FeaturesPanel from "../FeaturesPanel.svelte";
  import LogsPanel from "../LogsPanel.svelte";
  import UpdatesPanel from "../UpdatesPanel.svelte";
  import { jobsContext } from "./JobsController.svelte";

  // Jobs → System: optional features for everyone; the admin-only Updates
  // and Logs panels gate themselves (access.ts). Each panel loads its own data.
  const c = jobsContext.get();
</script>

<div class="mt-6">
  <FeaturesPanel />
</div>

{#if c.see("updates")}
  <div class="mt-6">
    <UpdatesPanel />
  </div>
{/if}

{#if c.see("logs")}
  <div class="mt-6">
    <LogsPanel />
  </div>
{/if}
