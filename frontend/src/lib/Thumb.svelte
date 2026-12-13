<script lang="ts">
  // A small thumbnail in a fixed box (S12/P12 slice 1, P6 A22 / ruling 6).
  // The box always renders a placeholder (the category's short name), so a row
  // or tile is the same size with or without a picture. Only items the server
  // can render (thumbPolicy.thumbable, mirroring backend thumbs.py) request an
  // image, layered over the placeholder. A failed VIDEO load retries once after
  // RETRY_DELAY_MS — a video poster that is still queued is a 404 at first —
  // and a second failure leaves the placeholder; any other category's first
  // failure is final (thumbPolicy.shouldRetry). `onFail` fires once per item
  // when that placeholder is final (second failure, or not thumbable) so a
  // caller such as the detail preview can drop the box; rows keep it.
  //
  // P10 ruling 14: loads go through the app-wide thumbQueue (≤ 4 in flight),
  // so a page of tiles never takes every HTTP/1.1 socket from the API. A Thumb
  // asks for a slot only once its box is near the viewport (an
  // IntersectionObserver with a 200px margin stands in for native
  // `loading="lazy"`, which an <img> without a `src` cannot trigger), and sets
  // the `src` only when granted. The slot is released on load or error, and
  // on every abort path: the URL changes (the effect re-runs; a retry asks
  // again) or the tile is removed, queued or loading. There is no `onabort`
  // handler: after a `src` change a late abort of the old URL would release
  // the new URL's slot.
  import { onDestroy } from "svelte";
  import { thumbUrl } from "./api";
  import { RETRY_DELAY_MS, placeholderText, retryUrl, shouldRetry, thumbable } from "./thumbPolicy";
  import { thumbQueue, type ThumbTicket } from "./thumbQueue";

  interface Props {
    id: string;
    tier?: "grid" | "preview";
    size?: string; // tailwind size classes for the box, e.g. "h-10 w-10"
    rounded?: string;
    /** backend category; decides whether a thumbnail is requested at all. */
    category?: string | null;
    /** the file name; a `document` is thumbnailed only when it is a .pdf. */
    filename?: string | null;
    /** "contain" for previews that must show the whole picture. */
    fit?: "cover" | "contain";
    /** called once when the placeholder is final: the load failed (a video:
     *  its retry failed too), or the item is not thumbable (no request). */
    onFail?: () => void;
  }
  let {
    id,
    tier = "grid",
    size = "h-10 w-10",
    rounded = "rounded",
    category = null,
    filename = null,
    fit = "cover",
    onFail,
  }: Props = $props();

  const wanted = $derived(thumbable(category, filename));
  const base = $derived(thumbUrl(id, tier));

  // Per-URL load state. "waiting": the first load failed, the <img> is gone
  // until the retry; "retrying": the retry URL is loading; "failed": final.
  // Keyed by URL so an instance reused for another item starts fresh.
  type Phase = "first" | "waiting" | "retrying" | "failed";
  let load = $state<{ key: string; phase: Phase }>({ key: "", phase: "first" });
  const phase = $derived(load.key === base ? load.phase : "first");
  const src = $derived(phase === "retrying" ? retryUrl(base) : base);

  // Loaded: the placeholder text goes, so it never shows through a contained
  // (letterboxed) or transparent picture.
  let loadedSrc = $state("");
  const loaded = $derived(wanted && loadedSrc === src && (phase === "first" || phase === "retrying"));

  // Near the viewport (sticky, like native lazy: once requested, kept). An
  // environment without IntersectionObserver loads at once.
  let box = $state<HTMLElement | undefined>();
  /** The nearest scrolling ancestor (null: the viewport). */
  function scrollRoot(el: HTMLElement): Element | null {
    for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
      if (/(auto|scroll)/.test(getComputedStyle(n).overflowY)) return n;
    }
    return null;
  }
  let near = $state(false);
  $effect(() => {
    if (!wanted || near || !box) return;
    if (typeof IntersectionObserver === "undefined") {
      near = true;
      return;
    }
    // The margin must apply where the clipping happens: the Search grid
    // scrolls inside its own box, and a viewport root's margin would not
    // reach past that box's edge (tiles would load only once visible).
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          near = true;
          io.disconnect();
        }
      },
      { root: scrollRoot(box), rootMargin: "200px" },
    );
    io.observe(box);
    return () => io.disconnect();
  });

  // The URL that holds a slot; the <img> renders only for it. One ticket per
  // URL: the effect re-runs (releasing the old ticket) when `src` changes,
  // the load leaves the first/retrying phase, or the tile goes away.
  let grantedSrc = $state("");
  let ticket: ThumbTicket | undefined;
  const loading = $derived(wanted && near && (phase === "first" || phase === "retrying"));
  $effect(() => {
    if (!loading) return;
    const url = src;
    const t = thumbQueue.request(() => {
      if (!destroyed) grantedSrc = url;
    });
    ticket = t;
    return () => {
      t.release();
      if (ticket === t) ticket = undefined;
    };
  });
  function releaseSlot() {
    ticket?.release();
    ticket = undefined;
  }

  let timer: ReturnType<typeof setTimeout> | undefined;
  // An <img> being torn down (rows replaced by a new query) can still deliver
  // its load/error event after this component is destroyed; reading the
  // deriveds then is a Svelte derived_inert warning and the result is unused.
  let destroyed = false;
  function onLoad() {
    releaseSlot();
    if (!destroyed) loadedSrc = src;
  }
  function onError() {
    releaseSlot();
    if (destroyed) return;
    const key = base;
    if (phase === "first" && shouldRetry(category)) {
      load = { key, phase: "waiting" };
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (base === key) load = { key, phase: "retrying" };
      }, RETRY_DELAY_MS);
    } else {
      load = { key, phase: "failed" };
    }
  }
  onDestroy(() => {
    destroyed = true;
    clearTimeout(timer);
  });

  // Reported per URL (plain variable: bookkeeping, not render state).
  let failReported = "";
  $effect(() => {
    const key = base;
    if ((!wanted || phase === "failed") && failReported !== key) {
      failReported = key;
      onFail?.();
    }
  });
</script>

<span bind:this={box} class="relative flex shrink-0 items-center justify-center overflow-hidden bg-surface-3 {size} {rounded}">
  {#if !loaded}
    <span aria-hidden="true" class="text-2xs uppercase text-muted">{placeholderText(category)}</span>
  {/if}
  {#if loading && grantedSrc === src}
    <img
      {src}
      alt=""
      decoding="async"
      class="absolute inset-0 h-full w-full {fit === 'contain' ? 'object-contain' : 'object-cover'} {rounded}"
      onload={onLoad}
      onerror={onError}
    />
  {/if}
</span>
