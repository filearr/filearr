import assert from "node:assert/strict";
import { test } from "node:test";

import { copiesHeadline, copiesNotes } from "../src/lib/folderCopies.ts";

const base = {
  files: 0, copied: 0, copied_by_samples: 0, not_compared: 0, only_here: 0,
  only_here_bytes: 0, largest_only_here: [],
};

test("copiesHeadline says what is only here, and never more than was compared", () => {
  const h = (o: object) => copiesHeadline({ ...base, ...o });
  assert.equal(h({ files: 1240, copied: 1234, only_here: 6, only_here_bytes: 2048 }), "6 files (2 KB) of 1,240 are only here");
  assert.equal(h({ files: 3, copied: 2, only_here: 1, only_here_bytes: 10 }), "1 file (10 B) of 3 is only here");
  assert.equal(h({ files: 12, copied: 10, not_compared: 2 }), "All 10 files that could be compared also exist elsewhere");
  assert.equal(h({ files: 1, copied: 1 }), "The one compared file also exists elsewhere");
  assert.equal(h({ files: 2, only_here: 2, only_here_bytes: 5 }), "No copies elsewhere: 2 files (5 B) only here");
  assert.equal(h({ files: 4, not_compared: 4 }), "There is nothing to compare in this folder");
  assert.equal(h({}), "There is nothing to compare in this folder");
});

test("copiesNotes names what was not compared, or only by samples", () => {
  const notes = copiesNotes({ ...base, files: 5, copied: 3, copied_by_samples: 1, not_compared: 2 });
  assert.match(notes[0], /^2 files could not be compared/);
  assert.match(notes[1], /^1 file was compared by samples/);
  assert.equal(notes.length, 3);
  assert.deepEqual(copiesNotes(base), []);
});
