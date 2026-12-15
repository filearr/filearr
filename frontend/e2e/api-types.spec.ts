// The interfaces in src/lib/api.ts are written by hand. Each one whose name matches a
// response model of the API may only name fields that model really has: a field the
// server renamed or dropped otherwise reads as undefined, without any error.
import { readFileSync } from "node:fs";

import { expect, test } from "@playwright/test";
import ts from "typescript";

type Schema = { $ref?: string; items?: Schema; properties?: Record<string, unknown> };
type Spec = {
  paths: Record<string, Record<string, { responses?: Record<string, { content?: Record<string, { schema?: Schema }> }> }>>;
  components: { schemas: Record<string, Schema> };
};

function interfaces(file: string): Map<string, string[]> {
  const out = new Map<string, string[]>();
  const src = ts.createSourceFile(file, readFileSync(file, "utf8"), ts.ScriptTarget.Latest, true);
  src.forEachChild((n) => {
    if (!ts.isInterfaceDeclaration(n)) return;
    out.set(n.name.text, n.members.flatMap((m) => (m.name && ts.isIdentifier(m.name) ? [m.name.text] : [])));
  });
  return out;
}

test("api.ts names only fields the API returns", async ({ request }) => {
  const spec = (await (await request.get("/api/openapi.json")).json()) as Spec;
  const models = new Set<string>();
  for (const ops of Object.values(spec.paths)) {
    for (const op of Object.values(ops)) {
      for (const [code, r] of Object.entries(op.responses ?? {})) {
        const s = r.content?.["application/json"]?.schema;
        const ref = s?.$ref ?? s?.items?.$ref;
        if (ref && code.startsWith("2")) models.add(ref.split("/").pop()!);
      }
    }
  }
  const types = interfaces("src/lib/api.ts");
  const wrong: string[] = [];
  let compared = 0;
  for (const model of models) {
    const name = [model, model.replace(/(Out|Response)$/, "")].find((n) => types.has(n));
    if (!name) continue;
    compared += 1;
    const has = Object.keys(spec.components.schemas[model].properties ?? {});
    for (const f of types.get(name)!) if (!has.includes(f)) wrong.push(`${name}.${f} (API: ${model})`);
  }
  expect(compared, "interfaces matched to a model by name").toBeGreaterThan(30);
  expect(wrong).toEqual([]);
});
