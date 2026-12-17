import assert from "node:assert/strict";
import { test } from "node:test";

import { mappingLabel, withMapping } from "../src/lib/importConnections.ts";

const tv = { path: "/tv", library_id: "1", folder: "TV" };

test("a suggestion says what it does", () => {
  assert.equal(mappingLabel(tv, () => "media"), "/tv → media / TV");
  assert.equal(mappingLabel({ ...tv, folder: "" }, () => "media"), "/tv → media");
});

test("assigning a folder again replaces its row", () => {
  const other = { path: "/films", library_id: "2", folder: "" };
  assert.deepEqual(withMapping([tv, other], { ...tv, folder: "Shows" }), [other, { ...tv, folder: "Shows" }]);
});
