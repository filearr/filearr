// Account preference helpers shared by the header controls and the account
// page. Keys round-trip with theme.svelte.ts `applyServerPreferences`:
//   theme: { mode, accent }, share_format.  DOM-free.

export type Preferences = Record<string, unknown>;

/** Overlay ``patch`` on ``existing`` (PUT replaces the whole document, so keys
 *  this UI does not own must be carried through). Never mutates ``existing``. */
export function mergePreferences(existing: Preferences | null | undefined, patch: Preferences): Preferences {
  return { ...(existing ?? {}), ...patch };
}

export type Debounced<A extends unknown[]> = ((...args: A) => void) & { cancel: () => void };

/** Trailing-edge debounce: a burst collapses to one call with the last args. */
export function debounced<A extends unknown[]>(fn: (...args: A) => void, ms: number): Debounced<A> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const d = ((...args: A) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  }) as Debounced<A>;
  d.cancel = () => clearTimeout(timer);
  return d;
}
