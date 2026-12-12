// DOM-free helper for SubNav's trailing fade edge.

/** True while a horizontally scrolling strip has content past its right edge.
 *  The 1 px slack absorbs sub-pixel scroll positions at the end. */
export function hasMoreToScroll(scrollWidth: number, clientWidth: number, scrollLeft: number): boolean {
  return scrollWidth - clientWidth - scrollLeft > 1;
}
