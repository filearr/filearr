<!--
  A button that opens a list of actions, on bits-ui DropdownMenu (role=menu,
  arrow keys, type-ahead, Escape, focus back to the button).

    <Menu label="More actions for Movies" items={[
      { label: "Edit…", onSelect: edit },
      { label: "Delete…", onSelect: remove, danger: true },
    ]} />

  A `danger` item sits below a line, in red text. For anything that is not a
  list of actions (filters, forms), use Popover.
-->
<script lang="ts" module>
  export type MenuItem = {
    label: string;
    onSelect: () => void;
    /** A longer explanation, as the item's tooltip. */
    title?: string;
    danger?: boolean;
    disabled?: boolean;
  };
</script>

<script lang="ts">
  import { DropdownMenu } from "bits-ui";
  import Button from "./Button.svelte";

  let { label, items, disabled = false }: {
    /** Accessible name of the button, naming what the actions apply to. */
    label: string;
    items: MenuItem[];
    disabled?: boolean;
  } = $props();
</script>

<DropdownMenu.Root>
  <DropdownMenu.Trigger {disabled}>
    {#snippet child({ props })}
      <Button {...props} size="sm" aria-label={label} title="More actions"><span aria-hidden="true">⋯</span></Button>
    {/snippet}
  </DropdownMenu.Trigger>
  <DropdownMenu.Portal>
    <DropdownMenu.Content
      align="end"
      sideOffset={4}
      collisionPadding={8}
      class="z-50 min-w-44 rounded-panel border border-border bg-surface-2 p-1 text-sm shadow-lg"
    >
      {#each items as item, i (item.label)}
        {#if item.danger && i > 0}<DropdownMenu.Separator class="my-1 h-px bg-border" />{/if}
        <DropdownMenu.Item
          disabled={item.disabled}
          onSelect={item.onSelect}
          title={item.title}
          class="flex min-h-10 cursor-pointer items-center rounded-control px-2 outline-none data-disabled:cursor-default data-disabled:opacity-50 data-highlighted:bg-surface-3 sm:min-h-8 {item.danger
            ? 'text-danger'
            : ''}">{item.label}</DropdownMenu.Item>
      {/each}
    </DropdownMenu.Content>
  </DropdownMenu.Portal>
</DropdownMenu.Root>
