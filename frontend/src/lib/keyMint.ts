// Key-mint helpers shared by the API-key and LLM-key panels (P8 I11, M9, M10).
// DOM-free, Node-tested (tests/keyMint.node.test.ts).

import type { MintLlmKeyRequest, ServiceAccountOut } from "./api";
import { ApiError } from "./apiErrors.ts";
import { isLtree } from "./ltreeScope.ts";
import { intOrNull } from "./numInput.ts";

/** The owner <select> value meaning "create a service account inline". */
export const NEW_ACCOUNT = "__new__";

/** Keep `current` when it is still an enabled account (or the new-account
 *  choice); otherwise the first enabled account, or "" when there is none. */
export function pickOwner(accounts: readonly ServiceAccountOut[], current: string): string {
  if (current === NEW_ACCOUNT) return current;
  if (accounts.some((a) => a.id === current && !a.disabled)) return current;
  return accounts.find((a) => !a.disabled)?.id ?? "";
}

/** A revoke/delete that 404s: someone else already removed it. */
export function isAlreadyGone(e: unknown): boolean {
  return e instanceof ApiError && e.status === 404;
}

/** "" = the role's default, else an explicit override. */
export type Override = "" | "allow" | "deny";

export interface LlmMintDraft {
  name: string;
  role: string;
  expires: number | null;
  pathScope: string;
  libraries: string[];
  contentAccess: Override;
  revealPaths: Override;
  rateLimit: number | null;
}

export type LlmMintErrors = Partial<Record<"name" | "expires" | "path_scope" | "rate_limit", string>>;

export function newLlmMintDraft(role: string): LlmMintDraft {
  return {
    name: "",
    role,
    expires: null,
    pathScope: "",
    libraries: [],
    contentAccess: "",
    revealPaths: "",
    rateLimit: null,
  };
}

const override = (o: Override): boolean | null => (o === "" ? null : o === "allow");

/** The mint body minus the owner (resolved by the panel, maybe by creating an
 *  account), or field errors. Validates BEFORE any account is created. Limits
 *  mirror backend api/llm_keys.MintRequest. */
export function buildLlmMint(d: LlmMintDraft): {
  body: Omit<MintLlmKeyRequest, "service_account_id"> | null;
  errors: LlmMintErrors;
} {
  const errors: LlmMintErrors = {};
  const name = d.name.trim();
  if (!name) errors.name = "Name the key.";
  else if (name.length > 200) errors.name = "At most 200 characters.";
  const days = intOrNull(d.expires, { min: 1, max: 3650 });
  if (d.expires !== null && days === null) errors.expires = "Expiry must be 1–3650 whole days, or blank.";
  const rate = intOrNull(d.rateLimit, { min: 1, max: 6000 });
  if (d.rateLimit !== null && rate === null) errors.rate_limit = "Requests per minute: 1–6000 whole, or blank for the default.";
  const scope = d.pathScope.trim();
  // Same rule as the server (llm_keys.MintRequest): rooted at a library label.
  if (scope && !(isLtree(scope) && /^lib_[0-9a-f]{32}(\.|$)/.test(scope))) {
    errors.path_scope = "Start with the library label (lib_<uuid hex>), then dotted labels of letters, digits, _ or -. Use Browse to pick a folder.";
  }
  if (Object.keys(errors).length) return { body: null, errors };
  return {
    body: {
      name,
      role: d.role,
      path_scope: scope || null,
      libraries: d.libraries.length ? [...new Set(d.libraries)].sort() : null,
      content_access: override(d.contentAccess),
      reveal_paths: override(d.revealPaths),
      rate_limit: rate,
      expires_days: days,
    },
    errors,
  };
}

/** Ledger 88/89: how a key panel's Mint/Create submit is run. */
export interface MintFlow<T> {
  /** A mint is already in flight. */
  busy(): boolean;
  setBusy(b: boolean): void;
  /** A minted secret is on screen and not yet dismissed ("I have saved it"). */
  unsavedSecret(): boolean;
  /** Ask before a new mint replaces the unsaved secret on screen. */
  confirmReplace(): Promise<boolean>;
  /** The panel was destroyed while the request was in flight. */
  gone(): boolean;
  /** Revoke a key whose secret can no longer be shown to anyone. */
  discard(key: T): Promise<void>;
}

export type MintOutcome<T> =
  | { kind: "skipped" }
  | { kind: "minted"; key: T }
  | { kind: "discarded"; key: T };

/** One mint at a time (a double submit would mint two keys and hide the first
 *  secret); a key on screen that was not dismissed is only replaced after a
 *  confirm; a key that lands after the panel is gone is revoked, because its
 *  show-once secret can never be displayed. `run` returns null when it stopped
 *  on validation. Errors propagate to the caller (busy is always cleared). */
export async function runMint<T>(flow: MintFlow<T>, run: () => Promise<T | null>): Promise<MintOutcome<T>> {
  if (flow.busy()) return { kind: "skipped" };
  flow.setBusy(true);
  try {
    if (flow.unsavedSecret() && !(await flow.confirmReplace())) return { kind: "skipped" };
    const key = await run();
    if (key === null) return { kind: "skipped" };
    if (flow.gone()) {
      await flow.discard(key);
      return { kind: "discarded", key };
    }
    return { kind: "minted", key };
  } finally {
    flow.setBusy(false);
  }
}
