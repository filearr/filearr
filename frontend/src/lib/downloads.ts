// P10 ruling 12: exports, reports, custom-report runs and backups stream to
// disk. The browser fetches each file itself through a same-origin
// ``<a download>`` (session cookie auth, no Blob, no object URL) after a probe
// that surfaces an error inline. This module is the DOM-free part: the URL
// (exactly the parameters the old blob request sent), the friendly filename,
// and which probe refusals are re-asked for their detail. Node-tested.
//
// Probe: every one of these endpoints answers HEAD (backend P10-T6) with the
// GET's dependencies and validation, and the download headers, without serving
// the file, running the report or writing a download audit event. A HEAD error
// has no body; ``shouldReaskForDetail`` picks the refusals worth one GET (whose
// body is cancelled at the status line) to fetch the server's detail.

import { API_BASE } from "./apiBase.ts";
import { reportQuery, type ReportQueryMeta } from "./reportQuery.ts";


export type ExportFormat = "csv" | "ndjson" | "xml" | "xlsx";

export type DownloadTarget = {
  /** Path under ``API_BASE``, query included. */
  path: string;
  /** The ``download`` attribute: a fallback; the server's Content-Disposition wins. */
  filename: string;
};

/** Refusals whose GET body carries a detail worth showing (state, expiry,
 *  scope, validation): re-asked once. Not 401 (the session hook already ran),
 *  429 (its Retry-After is on the HEAD), 5xx or 405: a second request there
 *  adds load and, on a transient failure, could serve and audit a download. */
const REASK = new Set([403, 404, 409, 410, 422]);
export const shouldReaskForDetail = (status: number): boolean => REASK.has(status);

/** The anchor's same-origin URL. */
export const downloadUrl = (t: DownloadTarget): string => `${API_BASE}${t.path}`;

/** UTC calendar day as ``YYYYMMDD`` (the backend's filename stamp). */
export function dayStamp(d: Date): string {
  return d.toISOString().slice(0, 10).replace(/-/g, "");
}

/** A custom report's filename stem: an ASCII slug of its name, else
 *  ``custom-<id>``. Same rule as the backend (``custom_reports.download_stem``),
 *  whose Content-Disposition is what the browser actually uses. */
export function safeFileStem(name: string, id: string): string {
  const trim = (v: string) => v.replace(/^[._]+|[._]+$/g, "");
  return trim(trim(name.replace(/[^A-Za-z0-9_.-]+/g, "_")).slice(0, 100)) || `custom-${id}`;
}

/** The query string shared by the JSON-page and download paths. */
export function reportQueryString(opts: {
  limit?: number;
  offset?: number;
  libraryId?: string;
  thresholdDays?: number;
  fresh?: boolean;
  showKept?: boolean;
}): string {
  const qs = new URLSearchParams();
  if (opts.limit != null) qs.set("limit", String(opts.limit));
  if (opts.offset != null) qs.set("offset", String(opts.offset));
  if (opts.libraryId) qs.set("library_id", opts.libraryId);
  if (opts.thresholdDays != null) qs.set("threshold_days", String(opts.thresholdDays));
  if (opts.fresh) qs.set("fresh", "true");
  if (opts.showKept) qs.set("show_kept", "true");
  const s = qs.toString();
  return s ? `?${s}` : "";
}

export function exportDownload(ex: { id: string; format: string }): DownloadTarget {
  return {
    path: `/exports/${ex.id}/download`,
    filename: `filearr-export-${ex.id}.${ex.format}`,
  };
}

export function backupDownload(name: string): DownloadTarget {
  return { path: `/system/backups/${encodeURIComponent(name)}`, filename: `${name}.dump` };
}

/** A canned report's streaming download. The query comes from ``reportQuery``
 *  (B2): ``limit`` only for a capped report, so an uncapped report's file holds
 *  the whole result, not one page. */
export function reportDownload(
  meta: ReportQueryMeta & { id: string },
  format: ExportFormat,
  opts: { libraryId?: string; thresholdDays?: number | null },
  today: Date,
): DownloadTarget {
  const q = reportQueryString(reportQuery(meta, { ...opts, mode: "export" }));
  return {
    path: `/reports/${meta.id}${q}${q ? "&" : "?"}format=${format}`,
    filename: `filearr-${meta.id}-${dayStamp(today)}.${format}`,
  };
}

/** A custom report's streaming download (csv/ndjson/xml/xlsx). */
export function customReportDownload(id: string, name: string, format: ExportFormat, today: Date): DownloadTarget {
  return {
    path: `/custom-reports/${id}/run?format=${format}`,
    filename: `filearr-${safeFileStem(name, id)}-${dayStamp(today)}.${format}`,
  };
}
