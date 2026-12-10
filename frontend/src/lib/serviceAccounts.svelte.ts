// One shared service-accounts list (P8 M9) for ServiceAccountsPanel,
// ApiKeysPanel and LlmKeysPanel: the three panels mount together on the Admin
// page and join ONE GET (refreshGate: a plain call joins the run in flight).
// Any create/patch/delete — or a key mint/revoke, which changes the key counts —
// calls `refreshServiceAccounts()` so every panel sees the same list. A failed
// load is kept in `error` for the panels to show, never swallowed.
import { friendlyError, listServiceAccounts, type ServiceAccountOut } from "./api";
import { refreshGate } from "./refreshGate";

export const serviceAccounts = $state<{ rows: ServiceAccountOut[]; loaded: boolean; error: string }>({
  rows: [],
  loaded: false,
  error: "",
});

const gate = refreshGate(async () => {
  try {
    serviceAccounts.rows = (await listServiceAccounts()).service_accounts;
    serviceAccounts.loaded = true;
    serviceAccounts.error = "";
  } catch (e) {
    serviceAccounts.error = friendlyError(e, "load service accounts");
  }
});

/** Load on mount: joins a load already in flight. */
export const loadServiceAccounts = (): Promise<void> => gate();

/** After a change: guarantees data fetched after the caller's action. */
export const refreshServiceAccounts = (): Promise<void> => gate({ force: true });

/** Put a just-created/updated account in the list now (the refresh confirms). */
export function upsertServiceAccount(row: ServiceAccountOut): void {
  const i = serviceAccounts.rows.findIndex((r) => r.id === row.id);
  if (i === -1) serviceAccounts.rows = [...serviceAccounts.rows, row];
  else serviceAccounts.rows = serviceAccounts.rows.map((r) => (r.id === row.id ? row : r));
}

/** Drop an account that is gone (deleted here, or a 404 from elsewhere). */
export function dropServiceAccount(id: string): void {
  serviceAccounts.rows = serviceAccounts.rows.filter((r) => r.id !== id);
}
