// P10 ruling 12: exports, reports, custom-report runs and backups stream to
// disk. The browser fetches each file itself through a same-origin
// ``<a download>`` (session cookie auth, no Blob, no object URL) after a probe
// that surfaces an error inline. This module is the DOM-free part: the URL
// (exactly the parameters the old blob request sent), the friendly filename,
// and the probe each endpoint takes. Node-tested.
//
// Probe per endpoint (checked against the backend):
//  - ``head``: the artifact endpoints (``/exports/{id}/download``,
//    ``/system/backups/{name}``) serve a ``FileResponse`` and answer HEAD
//    without auditing it (only a served body is a download). A failed HEAD has
//    no body, so the caller re-asks with a GET for the error detail.
//  - ``get-headers``: the report streams (``/reports/{id}``,
//    ``/custom-reports/{id}/run``) generate their body and ignore Range; a GET
//    whose body is cancelled as soon as the status line arrives. Every refusal
//    (404/403/422) is raised before the stream starts, so the status is enough.

import { reportQuery, type ReportQueryMeta } from "./reportQuery.ts";

/** Same base as api.ts ``API_BASE`` (kept literal: api.ts imports this module). */
const API_BASE = "/api/v1";

export type ExportFormat = "csv" | "ndjson" | "xml" | "xlsx";
export type ProbeStrategy = "head" | "get-headers";

export type DownloadTarget = {
  /** Path under ``API_BASE``, query included. */
  path: string;
  /** The ``download`` attribute: a fallback; the server's Content-Disposition wins. */
  filename: string;
  probe: ProbeStrategy;
};

/** The anchor's same-origin URL. */
export const downloadUrl = (t: DownloadTarget): string => `${API_BASE}${t.path}`;

/** UTC calendar day as ``YYYYMMDD`` (the backend's filename stamp). */
export function dayStamp(d: Date): string {
  return d.toISOString().slice(0, 10).replace(/-/g, "");
}

/** A report name made filesystem-safe for the fallback filename. */
export function safeFileStem(name: string): string {
  return name.replace(/[^\w.-]+/g, "_") || "report";
}

/** The query string shared by the JSON-page and download paths. */
export function reportQueryString(opts: {
  limit?: number;
  offset?: number;
  libraryId?: string;
  thresholdDays?: number;
}): string {
  const qs = new URLSearchParams();
  if (opts.limit != null) qs.set("limit", String(opts.limit));
  if (opts.offset != null) qs.set("offset", String(opts.offset));
  if (opts.libraryId) qs.set("library_id", opts.libraryId);
  if (opts.thresholdDays != null) qs.set("threshold_days", String(opts.thresholdDays));
  const s = qs.toString();
  return s ? `?${s}` : "";
}

export function exportDownload(ex: { id: string; format: string }): DownloadTarget {
  return {
    path: `/exports/${ex.id}/download`,
    filename: `filearr-export-${ex.id}.${ex.format}`,
    probe: "head",
  };
}

export function backupDownload(name: string): DownloadTarget {
  return { path: `/system/backups/${encodeURIComponent(name)}`, filename: `${name}.dump`, probe: "head" };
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
    probe: "get-headers",
  };
}

/** A custom report's streaming download (csv/ndjson/xml/xlsx). */
export function customReportDownload(id: string, name: string, format: ExportFormat, today: Date): DownloadTarget {
  return {
    path: `/custom-reports/${id}/run?format=${format}`,
    filename: `filearr-${safeFileStem(name)}-${dayStamp(today)}.${format}`,
    probe: "get-headers",
  };
}
