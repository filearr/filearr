import assert from "node:assert/strict";
import { test } from "node:test";

import { missingHeadline, missingNotes, removalDetails, type MissingCounts } from "../src/lib/missingFiles.ts";

const base: MissingCounts = {
  files: 3, bytes: 2048, recent: 0, copied: 0, edited: 0, missing_since: "2026-09-04T12:00:00Z", keep_days: 30,
};

test("headline and notes", () => {
  assert.equal(missingHeadline({ ...base, files: 0 }), "No files are missing here.");
  assert.match(missingHeadline(base), /^The scan no longer finds 3 files \(2/);
  assert.match(missingHeadline({ ...base, files: 1 }), /finds 1 file \(/);
  assert.deepEqual(missingNotes({ ...base, files: 0 }), []);
  assert.match(missingNotes(base)[0], /a filter of the library/);
  assert.match(missingNotes(base)[1], /^No copy/);
  assert.match(missingNotes({ ...base, copied: 3 })[1], /^All of them/);
  assert.equal(missingNotes({ ...base, copied: 1 })[1], "1 still exists somewhere else with the same contents, 2 do not.");
  assert.equal(missingNotes({ ...base, missing_since: null }).length, 2);
});

test("files that went missing today have to wait", () => {
  const fresh = { ...base, files: 0, recent: 2 };
  assert.equal(missingHeadline(fresh), "No file has been missing for a day yet.");
  assert.match(missingNotes(fresh)[0], /^2 files were found missing less than a day ago/);
  // How many of the old ones have a copy is not known then.
  assert.ok(!missingNotes({ ...base, recent: 1, copied: null }).some((x) => /cop(y|ies)|else/.test(x)));
});

test("the question says what is lost", () => {
  assert.equal(removalDetails(base).length, 3);
  assert.match(removalDetails(base)[1], /30 days/);
  assert.match(removalDetails({ ...base, edited: 1 })[3], /^1 file has tags/);
});
