// Login / bootstrap / SSO sentences. DOM-free so the rules are Node-tested.
// A bad password (401) and a disabled account (403) must not read the same, and
// an outage or lockout is never reported as "Invalid username or password."
import { ApiError, errorMessage } from "./apiErrors.ts";

/** Any failure of POST /auth/login → a sentence. */
export function loginErrorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 401) return "Invalid username or password.";
    if (err.status === 403) {
      return "This account is disabled or not allowed to sign in. Ask an administrator.";
    }
  }
  // 429 (with Retry-After), 5xx, network and everything else: the shared mapper.
  return errorMessage(err);
}

export type BootstrapFieldErrors = { username?: string; password?: string; confirm?: string };

export const MIN_PASSWORD = 8;

/** Client-side checks for the create-first-admin form; non-empty = no request. */
export function bootstrapFieldErrors(username: string, password: string, confirm: string): BootstrapFieldErrors {
  const out: BootstrapFieldErrors = {};
  if (!username.trim()) out.username = "Username is required.";
  if (password.length < MIN_PASSWORD) out.password = `Password must be at least ${MIN_PASSWORD} characters.`;
  else if (confirm !== password) out.confirm = "Passwords do not match.";
  return out;
}

const GENERIC_SSO = "Single sign-on did not complete. Please try again or use a local account.";

// Reasons emitted by backend/filearr/api/oidc.py (OIDCError.reason). Misconfiguration
// reasons share one operator-facing sentence; the rest say what the person can do.
const SSO_REASONS: Record<string, string> = {
  disabled: "Single sign-on failed: this account is disabled.",
  no_account: "Single sign-on failed: no Filearr account is linked to that identity. Ask an administrator.",
  no_role: "Single sign-on failed: your identity provider groups do not map to a Filearr role. Ask an administrator.",
  bad_state: "Single sign-on failed: the sign-in attempt was not recognised (already used?). Start again.",
  expired_state: "Single sign-on took too long and expired. Start again.",
  no_subject: "Single sign-on failed: the identity provider did not identify you.",
  invalid_id_token: "Single sign-on failed: the identity provider's response could not be verified.",
  missing_at_hash: "Single sign-on failed: the identity provider's response could not be verified.",
  token_exchange_failed: "Single sign-on failed: the identity provider refused the sign-in. Try again.",
  no_id_token: "Single sign-on failed: the identity provider sent no identity.",
  fetch_failed: "Single sign-on failed: could not reach the identity provider.",
  not_configured: "Single sign-on is not fully configured. Ask an administrator.",
  insecure_url: "Single sign-on is misconfigured (insecure provider URL). Ask an administrator.",
  issuer_mismatch: "Single sign-on is misconfigured (issuer mismatch). Ask an administrator.",
  incomplete_discovery: "Single sign-on is misconfigured (incomplete provider metadata). Ask an administrator.",
  empty_jwks: "Single sign-on is misconfigured (no signing keys). Ask an administrator.",
  no_supported_alg: "Single sign-on is misconfigured (no supported signing algorithm). Ask an administrator.",
  bad_response: "Single sign-on failed: the identity provider sent an unreadable response.",
  oversized_response: "Single sign-on failed: the identity provider sent an unreadable response.",
};

/** ``?sso_error=<reason>`` → a sentence; unknown/empty reasons get the generic one. */
export function ssoErrorMessage(reason: string | null | undefined): string {
  if (!reason) return GENERIC_SSO;
  return Object.hasOwn(SSO_REASONS, reason) ? SSO_REASONS[reason] : GENERIC_SSO;
}

/** Split ``sso_error`` out of a location.search string: the reason (or null) and
 *  the query to put back in the URL (so a reload does not repeat it). */
export function takeSsoError(search: string): { reason: string | null; search: string } {
  const params = new URLSearchParams(search);
  const reason = params.get("sso_error");
  if (reason === null) return { reason: null, search };
  params.delete("sso_error");
  const qs = params.toString();
  return { reason, search: qs ? `?${qs}` : "" };
}
