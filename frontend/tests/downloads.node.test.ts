// P10 ruling 12: exports, reports, custom-report runs and backups stream to
// disk through a same-origin anchor after a probe. These are the DOM-free
// parts: the URL each download hits (exactly the parameters the old blob
// request sent), the friendly filename, and which probe each endpoint takes.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  backupDownload,
  customReportDownload,
  dayStamp,
  downloadUrl,
  exportDownload,
  reportDownload,
  reportQueryString,
  safeFileStem,
  shouldReaskForDetail,
} from "../src/lib/downloads.ts";
import { API_BASE } from "../src/lib/api.ts";

const day = new Date("2026-12-13T08:00:00Z");

test("dayStamp is the UTC calendar day, digits only", () => {
  assert.equal(dayStamp(day), "20261213");
});

test("reportQueryString keeps the old order and drops empties", () => {
  assert.equal(reportQueryString({}), "");
  assert.equal(
    reportQueryString({ limit: 50, offset: 0, libraryId: "L1", thresholdDays: 30 }),
    "?limit=50&offset=0&library_id=L1&threshold_days=30",
  );
  assert.equal(reportQueryString({ libraryId: "" }), "");
});

test("API_BASE is one literal shared by api.ts and downloads.ts", () => {
  assert.equal(API_BASE, "/api/v1");
});

test("exportDownload: artifact URL", () => {
  const t = exportDownload({ id: "e1", format: "csv" });
  assert.deepEqual(t, { path: "/exports/e1/download", filename: "filearr-export-e1.csv" });
  assert.equal(downloadUrl(t), "/api/v1/exports/e1/download");
});

test("backupDownload: name is path-encoded", () => {
  const t = backupDownload("filearr-20261213T000000Z");
  assert.equal(t.path, "/system/backups/filearr-20261213T000000Z");
  assert.equal(t.filename, "filearr-20261213T000000Z.dump");
  assert.equal(backupDownload("a/b c").path, "/system/backups/a%2Fb%20c");
});

const uncapped = { id: "largest_files", is_capped: false, default_limit: 1000, supports_library: true, supports_threshold: true };
const capped = { ...uncapped, id: "top_n", is_capped: true, default_limit: 25 };

test("reportDownload: uncapped export carries no limit; format last", () => {
  const t = reportDownload(uncapped, "csv", {}, day);
  assert.deepEqual(t, {
    path: "/reports/largest_files?format=csv",
    filename: "filearr-largest_files-20261213.csv",
  });
});

test("reportDownload: filters and cap ride exactly as the blob request sent them", () => {
  const t = reportDownload(capped, "xlsx", { libraryId: "L1", thresholdDays: 90 }, day);
  assert.equal(t.path, "/reports/top_n?limit=25&library_id=L1&threshold_days=90&format=xlsx");
  assert.equal(t.filename, "filearr-top_n-20261213.xlsx");
});

test("reportDownload: an out-of-range threshold is dropped (reportQuery rules)", () => {
  const t = reportDownload(uncapped, "ndjson", { thresholdDays: 0 }, day);
  assert.equal(t.path, "/reports/largest_files?format=ndjson");
});

test("customReportDownload: format only; the server's name slug as the fallback", () => {
  const t = customReportDownload("r1", "Big files / 2026", "xml", day);
  assert.deepEqual(t, {
    path: "/custom-reports/r1/run?format=xml",
    filename: "filearr-Big_files_2026-20261213.xml",
  });
});

// Same cases as backend custom_reports.download_stem (test_custom_reports_p11).
test("safeFileStem: ASCII slug, trimmed of ._, capped at 100, else custom-<id>", () => {
  assert.equal(safeFileStem("Big files / 2026", "r1"), "Big_files_2026");
  assert.equal(safeFileStem("Отчёт", "r1"), "custom-r1");
  assert.equal(safeFileStem("///", "r1"), "custom-r1");
  assert.equal(safeFileStem("", "r1"), "custom-r1");
  assert.equal(safeFileStem("..a.b..", "r1"), "a.b");
  assert.equal(safeFileStem("x".repeat(150), "r1"), "x".repeat(100));
});

test("shouldReaskForDetail: only refusals whose body is worth a GET", () => {
  for (const s of [403, 404, 409, 410, 422]) assert.equal(shouldReaskForDetail(s), true, String(s));
  for (const s of [400, 401, 405, 429, 500, 502, 503]) assert.equal(shouldReaskForDetail(s), false, String(s));
});
