// When an open tab asks the browser for a new service worker (P10 ruling 5).
// The browser checks on navigation, but hash routing never navigates, so a tab
// left open across a deploy checks hourly and when it is shown again (at most
// every 5 minutes; sw.js is no-cache, so a check is one cheap revalidation).
// DOM-free so it runs under Node.

export const SW_CHECK_INTERVAL_MS = 60 * 60_000;
export const SW_CHECK_MIN_GAP_MS = 5 * 60_000;

export function dueForUpdateCheck(lastAt: number | null, now: number): boolean {
  if (lastAt === null) return true;
  const gap = now - lastAt;
  return gap < 0 || gap >= SW_CHECK_MIN_GAP_MS;
}
