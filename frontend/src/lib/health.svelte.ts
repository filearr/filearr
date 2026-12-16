// One health report for the whole app: the navigation count and the page read the
// same one, so they never disagree.
import { getHealth, type HealthReport } from "./api";
import { latest } from "./latest";

export const health = $state<{ report: HealthReport | null }>({ report: null });

const loader = latest((signal, refresh: boolean) => getHealth(refresh, signal));

/** Loads the report. `refresh` asks the server to run the checks now. */
export async function loadHealth(refresh = false): Promise<void> {
  const r = await loader.run(refresh);
  if (r !== undefined) health.report = r;
}

/** Signed out, or no longer an admin: the report is not theirs to see. */
export function clearHealth(): void {
  loader.cancel();
  health.report = null;
}
