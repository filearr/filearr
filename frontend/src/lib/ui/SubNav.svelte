<!--
  Section navigation for a sub-routed page (`#/<page>/<sub>`). Navigation,
  not ARIA tabs: real links the hash router follows, so a section can be
  opened in a new tab and Back/Forward move between sections. Use the kit
  `Tabs` for in-page switches that are not routed.

    <SubNav label="Admin" current={sub}
      items={allowedSubs("admin", me, authDisabled).map((s) => ({ value: s, label: SUB_LABELS[s], href: subHash("admin", s) }))} />

  Below `sm` the strip never wraps into the page: it scrolls sideways, with
  a fade on the trailing edge hinting that more links sit past it. Every
  item is a link, so keyboard users reach the hidden ones by Tab.
-->
<script lang="ts">
  type Item = { value: string; label: string; href: string };

  let {
    label,
    items,
    current,
    class: className = "",
  }: {
    /** The page's name; the landmark is named "<label> sections". */
    label: string;
    items: Item[];
    /** `value` of the section being shown. */
    current: string;
    class?: string;
  } = $props();
</script>

<nav aria-label="{label} sections" class="relative border-b border-border {className}">
  <!-- Padding keeps the focus ring (2px + 2px offset) inside the scroll clip. -->
  <ul class="flex gap-1 overflow-x-auto pt-1 pb-2 pl-1 pr-6 sm:flex-wrap sm:overflow-visible sm:pr-1">
    {#each items as item (item.value)}
      <li class="shrink-0">
        <a
          href={item.href}
          aria-current={item.value === current ? "page" : undefined}
          class="inline-flex items-center whitespace-nowrap rounded-control px-3 py-1.5 text-sm {item.value === current
            ? 'bg-accent font-semibold text-accent-fg'
            : 'text-muted hover:text-fg'}">{item.label}</a>
      </li>
    {/each}
  </ul>
  <!-- Fade edge: decorative, so hidden from assistive tech and clicks pass through. -->
  <div aria-hidden="true" class="pointer-events-none absolute inset-y-0 right-0 mb-2 w-6 bg-gradient-to-l from-surface sm:hidden"></div>
</nav>
