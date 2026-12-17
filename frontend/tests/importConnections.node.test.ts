import assert from "node:assert/strict";
import { test } from "node:test";

import { mappingLabel, scanCommand, withMapping } from "../src/lib/importConnections.ts";

const tv = { path: "/tv", library_id: "1", folder: "TV" };

test("a suggestion says what it does", () => {
  assert.equal(mappingLabel(tv, () => "media"), "/tv → media / TV");
  assert.equal(mappingLabel({ ...tv, folder: "" }, () => "media"), "/tv → media");
});

test("the command carries the password and the address", () => {
  assert.equal(
    scanCommand("https://x/h/1", "k"),
    'curl -u "filearr:k" --data-urlencode "path=/folder/that/changed" "https://x/h/1"',
  );
});

test("assigning a folder again replaces its row", () => {
  const other = { path: "/films", library_id: "2", folder: "" };
  assert.deepEqual(withMapping([tv, other], { ...tv, folder: "Shows" }), [other, { ...tv, folder: "Shows" }]);
});
