// The Health page and its count in the navigation: pure rules, Node-tested.
import type { HealthCheck, HealthReport, HealthStatus } from "./api";
import type { Tone } from "./ui/tone.ts";

/** Where a check's findings are dealt with. */
const PLACES: Record<string, { href: string; label: string }> = {
  worker: { href: "#/jobs/queues", label: "Open Jobs" },
  search: { href: "#/jobs/queues", label: "Open Jobs" },
  storage: { href: "#/jobs/queues", label: "Open Jobs" },
  scans: { href: "#/libraries", label: "Open Libraries" },
  changes: { href: "#/libraries", label: "Open Libraries" },
  files: { href: "#/libraries", label: "Open Libraries" },
  agents: { href: "#/agents/fleet", label: "Open Agents" },
  backups: { href: "#/jobs/backups", label: "Open Backups" },
  alerts: { href: "#/alerts", label: "Open Alerts" },
  keys: { href: "#/about", label: "Open About" },
};

export function placeFor(key: string): { href: string; label: string } | null {
  return Object.hasOwn(PLACES, key) ? PLACES[key] : null;
}

/** A status in words, so it never rests on colour alone. */
export function statusLabel(status: HealthStatus): { text: string; tone: Tone } {
  switch (status) {
    case "ok":
      return { text: "OK", tone: "ok" };
    case "warn":
      return { text: "Check", tone: "warn" };
    case "problem":
      return { text: "Problem", tone: "danger" };
    default:
      return { text: "Unknown", tone: "neutral" };
  }
}

export type Attention = HealthCheck["findings"][number] & { key: string; title: string };

/** Every finding of every check, problems first. */
export function attentionList(report: HealthReport): Attention[] {
  const all = report.checks.flatMap((c) => c.findings.map((f) => ({ ...f, key: c.key, title: c.title })));
  const rank = (s: HealthStatus) => (s === "problem" ? 0 : 1);
  return all.sort((a, b) => rank(a.status) - rank(b.status));
}

/** The sentence under the heading. An unknown check is never "working". */
export function headline(report: HealthReport): string {
  const unknown = report.checks.filter((c) => c.status === "unknown").length;
  const blind = unknown ? `${unknown} ${unknown === 1 ? "check" : "checks"} could not run.` : "";
  if (report.attention === 0) return blind || "Everything is working.";
  const things = report.attention === 1 ? "1 thing needs" : `${report.attention} things need`;
  return `${things} attention.${blind ? ` ${blind}` : ""}`;
}

/** The count beside "Health" in the navigation; null when there is nothing to say. */
export function navBadge(report: HealthReport | null): { count: number; tone: Tone; spoken: string } | null {
  if (!report || report.attention === 0) return null;
  return {
    count: report.attention,
    tone: report.status === "problem" ? "danger" : "warn",
    spoken: report.attention === 1 ? "1 thing needs attention" : `${report.attention} things need attention`,
  };
}
