// User admin helpers (P8 I7, M7). DOM-free, Node-tested
// (tests/userPayload.node.test.ts).
//
// * The details editor PATCHes only what changed (P8 changed-fields PATCH);
//   email is editable by an admin (UserPatchIn.email). Clearing sends "" —
//   the API treats an omitted/null email as "leave alone".
// * Timeouts: blank or 0 clears the per-user override (sent as 0, the API's
//   clear sentinel) — only when an override exists.
// * `withRow` is the optimistic row edit the panel reverts on failure.

import type { AuthPrincipal } from "./api";
import { numOrNull } from "./numInput.ts";

export interface UserDetailsDraft {
  email: string;
  displayName: string;
  phone: string;
  /** number from <input type="number">, null when emptied. */
  idle: number | null;
  ttl: number | null;
}

export type UserDetailsPatch = Partial<{
  email: string;
  display_name: string;
  phone: string;
  session_inactivity_hours: number;
  session_ttl_hours: number;
}>;

export type UserDetailsErrors = Partial<Record<"email" | "idle" | "ttl", string>>;

export function detailsDraft(u: AuthPrincipal): UserDetailsDraft {
  return {
    email: u.email ?? "",
    displayName: u.display_name ?? "",
    phone: u.phone ?? "",
    idle: u.session_inactivity_hours ?? null,
    ttl: u.session_ttl_hours ?? null,
  };
}

// Deliberately loose: one @, something either side, no spaces. The server is
// the authority; this only catches typos like a missing @.
const EMAIL = /^[^\s@]+@[^\s@]+$/;

/** Stored hours (null = global) after the draft value; undefined = invalid. */
function hoursTarget(v: number | null): number | null | undefined {
  if (v === null) return null;
  const n = numOrNull(v);
  if (n === null || n < 0) return undefined;
  return n === 0 ? null : n;
}

export function buildUserDetailsPatch(
  u: AuthPrincipal,
  d: UserDetailsDraft,
): { patch: UserDetailsPatch | null; errors: UserDetailsErrors } {
  const errors: UserDetailsErrors = {};
  const patch: UserDetailsPatch = {};
  const email = d.email.trim();
  if (email && !EMAIL.test(email)) errors.email = "Enter an address like name@example.com, or leave blank.";
  else if (email !== (u.email ?? "").trim()) patch.email = email;
  const display = d.displayName.trim();
  if (display !== (u.display_name ?? "").trim()) patch.display_name = display;
  const phone = d.phone.trim();
  if (phone !== (u.phone ?? "").trim()) patch.phone = phone;
  const idle = hoursTarget(d.idle);
  if (idle === undefined) errors.idle = "Hours, 0 or more (blank or 0 clears).";
  else if (idle !== (u.session_inactivity_hours ?? null)) patch.session_inactivity_hours = idle ?? 0;
  const ttl = hoursTarget(d.ttl);
  if (ttl === undefined) errors.ttl = "Hours, 0 or more (blank or 0 clears).";
  else if (ttl !== (u.session_ttl_hours ?? null)) patch.session_ttl_hours = ttl ?? 0;
  return Object.keys(errors).length ? { patch: null, errors } : { patch, errors };
}

/** "" when the new password can be sent, else the sentence to show. */
export function resetPasswordError(password: string, confirmation: string): string {
  if (password.length < 8) return "Use at least 8 characters.";
  if (password !== confirmation) return "The passwords don't match.";
  return "";
}

/** `rows` with one row's fields replaced (same array when the id is absent). */
export function withRow<T extends { id: string }>(rows: T[], id: string, fields: Partial<T>): T[] {
  if (!rows.some((r) => r.id === id)) return rows;
  return rows.map((r) => (r.id === id ? { ...r, ...fields } : r));
}
