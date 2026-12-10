// RBAC grant-form helpers (P8 I14). DOM-free, Node-tested.
// `role_ceilings` (GET /rbac/actions) maps a role name to the actions its
// ceiling allows; a grant for an action above the subject's ceiling is a 422.

export type Ceilings = Record<string, string[]>;

/** Roles whose ceiling includes `action`, in the order given by `ceilings`. */
export function rolesAllowing(ceilings: Ceilings, action: string): string[] {
  return Object.entries(ceilings).filter(([, acts]) => acts.includes(action)).map(([r]) => r);
}

/** A user-grant over the subject's role ceiling → the sentence to show; else null.
 *  Unknown roles are not blocked (the server is the authority). */
export function ceilingProblem(ceilings: Ceilings, role: string | null | undefined, action: string): string | null {
  if (!role || !(role in ceilings)) return null;
  if (ceilings[role].includes(action)) return null;
  const ok = rolesAllowing(ceilings, action);
  return (
    `Role "${role}" cannot be granted "${action}" (above its ceiling).` +
    (ok.length ? ` Roles that can: ${ok.join(", ")}.` : "")
  );
}

/** "Allowed for: admin, user" hint under the action picker. */
export function ceilingHint(ceilings: Ceilings, action: string): string {
  const ok = rolesAllowing(ceilings, action);
  return ok.length ? `Within the ceiling of: ${ok.join(", ")}.` : "No role's ceiling includes this action.";
}
