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
  // the `src` only when granted. The slot rules live in thumbQueue's
  // createThumbSlot (Node-tested): released on load or error of the GRANT it
  // belongs to (a late event from a replaced image, even one for the same URL
  // after A → B → A, is ignored), on every abort path (the URL changes — a
  // retry asks again — or the tile is removed), and a ticket still waiting is
  // dropped when the tile scrolls out of the margin and asked for again when
  // it returns. An abandoned image gives its slot back only once its request
  // is cancelled: the <img>'s teardown clears its `src` (Chromium keeps a
  // removed image downloading otherwise) and then tells the slot, so a
  // list → grid switch never has more than 4 thumbnails on the wire.
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";
  import { thumbUrl } from "./api";
  import { RETRY_DELAY_MS, placeholderText, retryUrl, shouldRetry, thumbable } from "./thumbPolicy";
  import { createThumbSlot, thumbQueue, type ThumbGrant } from "./thumbQueue";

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

  // Near the scroll root: within 200px of the nearest ancestor that actually
  // scrolls vertically (the Search grid scrolls inside its own box, and a
  // viewport root's margin would not reach past that box's edge), else the
  // viewport. Tracked both ways while a load is pending, so a tile scrolled
  // past while still queued gives up its place (thumbSlot). An environment
  // without IntersectionObserver counts as near at once.
  let box = $state<HTMLElement | undefined>();
  function scrollRoot(el: HTMLElement): Element | null {
    for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
      const oy = getComputedStyle(n).overflowY;
      if ((oy === "auto" || oy === "scroll") && n.scrollHeight > n.clientHeight) return n;
    }
    return null;
  }
  let near = $state(false);
  const pending = $derived(wanted && !loaded && phase !== "failed");
  $effect(() => {
    if (!pending || !box) return;
    if (typeof IntersectionObserver === "undefined") {
      near = true;
      return;
    }
    const io = new IntersectionObserver((entries) => (near = entries[entries.length - 1].isIntersecting), {
      root: scrollRoot(box),
      rootMargin: "200px",
    });
    io.observe(box);
    return () => io.disconnect();
  });

  // The grant that holds a slot; the <img> renders only for it, keyed by it,
  // so its load/error handlers and its teardown are bound to that grant.
  // $state.raw: grants are compared by identity (a proxy would not match).
  let grant = $state.raw<ThumbGrant | null>(null);
  const slot = createThumbSlot(thumbQueue, (g) => {
    if (!destroyed) grant = g;
  });
  const loading = $derived(wanted && (phase === "first" || phase === "retrying"));
  $effect(() => {
    slot.setNear(near);
  });
  // One ticket per wanted URL: re-runs (releasing it, and forgetting the
  // grant, so A → B → A queues again) when the URL changes, the load leaves
  // the first/retrying phase, or the tile goes away.
  $effect(() => {
    slot.want(loading ? src : null);
    return () => {
      slot.want(null);
      grant = null;
    };
  });

  let timer: ReturnType<typeof setTimeout> | undefined;
  // An <img> being torn down (rows replaced by a new query) can still deliver
  // its load/error event after this component is destroyed; reading the
  // deriveds then is a Svelte derived_inert warning and the result is unused.
  let destroyed = false;
  // Both ignore an event from an image that is no longer the current grant.
  function onLoad(g: ThumbGrant) {
    if (!slot.settle(g) || destroyed) return;
    loadedSrc = g.url;
  }
  function onError(g: ThumbGrant) {
    if (!slot.settle(g) || destroyed) return;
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

  // The image's request is on the wire from mount; on teardown, cancel it
  // (clearing src aborts the fetch) BEFORE the slot is handed on.
  function inFlight(g: ThumbGrant): Attachment<HTMLImageElement> {
    return (img) => {
      slot.started(g);
      return () => {
        img.removeAttribute("src");
        slot.stopped(g);
      };
    };
  }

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
  {#if loading && grant !== null && grant.url === src}
    {#key grant}
      {@const g = grant}
      <img
        src={g.url}
        {@attach inFlight(g)}
        alt=""
        decoding="async"
        class="absolute inset-0 h-full w-full {fit === 'contain' ? 'object-contain' : 'object-cover'} {rounded}"
        onload={() => onLoad(g)}
        onerror={() => onError(g)}
      />
    {/key}
  {/if}
</span>
