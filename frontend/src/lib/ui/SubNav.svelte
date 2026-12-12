<!--
  Section navigation for a sub-routed page (`#/<page>/<sub>`). Navigation,
  not ARIA tabs: real links the hash router follows, so a section can be
  opened in a new tab and Back/Forward move between sections. Use the kit
  `Tabs` for in-page switches that are not routed.

    <SubNav label="Admin" current={sub}
      items={allowedSubs("admin", me, authDisabled).map((s) => ({ value: s, label: SUB_LABELS[s], href: subHash("admin", s) }))} />

  Below `sm` the strip never wraps into the page: it scrolls sideways, with
  a fade on the trailing edge while more links sit past it. Every item is a
  link, so keyboard users reach the hidden ones by Tab. On a card, pass the
  card's surface as `fade` so the edge blends into it.
-->
<script lang="ts">
  import { hasMoreToScroll } from "./scrollFade";

  type Item = { value: string; label: string; href: string };
  type Surface = "surface" | "surface-2" | "surface-3";

  let {
    label,
    items,
    current,
    fade = "surface",
    class: className = "",
  }: {
    /** The page's name; the landmark is named "<label> sections". */
    label: string;
    items: Item[];
    /** `value` of the section being shown. */
    current: string;
    /** Surface token behind the strip; the fade edge runs into it. */
    fade?: Surface;
    class?: string;
  } = $props();

  // Literal class names, so Tailwind sees them.
  const FADE_FROM: Record<Surface, string> = {
    surface: "from-surface",
    "surface-2": "from-surface-2",
    "surface-3": "from-surface-3",
  };

  let strip = $state<HTMLUListElement | undefined>();
  let more = $state(false);

  // Fade only while the strip overflows and is not scrolled to its end. The
  // ResizeObserver catches viewport and item changes; at `sm` and up the strip
  // wraps instead of scrolling, so it never overflows there.
  $effect(() => {
    const el = strip;
    if (!el) return;
    const update = () => {
      more = hasMoreToScroll(el.scrollWidth, el.clientWidth, el.scrollLeft);
    };
    update();
    const ro = new ResizeObserver(update);
    ro.observe(el);
    el.addEventListener("scroll", update, { passive: true });
    return () => {
      ro.disconnect();
      el.removeEventListener("scroll", update);
    };
  });
  // A changed item list can change the overflow without resizing the strip.
  $effect(() => {
    void items;
    const el = strip;
    if (el) more = hasMoreToScroll(el.scrollWidth, el.clientWidth, el.scrollLeft);
  });
</script>

<nav aria-label="{label} sections" class="relative border-b border-border {className}">
  <!-- Padding keeps the focus ring (2px + 2px offset) inside the scroll clip. -->
  <ul bind:this={strip} class="flex gap-1 overflow-x-auto pt-1 pb-2 pl-1 pr-6 sm:flex-wrap sm:overflow-visible sm:pr-1">
    {#each items as item (item.value)}
      <li class="shrink-0">
        <!-- min-h-10 below sm: a 40 px tap target on phones. -->
        <a
          href={item.href}
          aria-current={item.value === current ? "page" : undefined}
          class="inline-flex min-h-10 items-center whitespace-nowrap rounded-control px-3 py-1.5 text-sm sm:min-h-0 {item.value === current
            ? 'bg-accent font-semibold text-accent-fg'
            : 'text-muted hover:text-fg'}">{item.label}</a>
      </li>
    {/each}
  </ul>
  {#if more}
    <!-- Fade edge: decorative, so hidden from assistive tech and clicks pass through. -->
    <div aria-hidden="true" class="pointer-events-none absolute inset-y-0 right-0 mb-2 w-6 bg-linear-to-l {FADE_FROM[fade]} sm:hidden"></div>
  {/if}
</nav>
