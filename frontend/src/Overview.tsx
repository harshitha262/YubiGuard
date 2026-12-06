import { api } from "./api";
import { useFetch } from "./hooks";
import { Bars, Card, ErrorBox, Stat, fmt } from "./ui";
import { Conn, Metrics } from "./types";

const COLORS: Record<string, string> = {
  SAFE: "#2e9e5b", WARNING: "#d9a406", REVIEW_REQUIRED: "#e8772e", EVALUATION_FAILED: "#8a63d2", CRITICAL: "#d6303f",
};

export default function Overview({ conn }: { conn: Conn }) {
  const { data: m, error } = useFetch(() => api<Metrics>(conn, "/v1/metrics"), [conn], 5000);
  if (error) return <ErrorBox msg={error} />;
  if (!m) return <p>Loading…</p>;
  const total = Object.values(m.audits_by_verdict).reduce((a, b) => a + b, 0);
  const safe = m.audits_by_verdict.SAFE ?? 0;
  const crit = m.audits_by_verdict.CRITICAL ?? 0;
  const pending = (m.jobs_by_state.QUEUED ?? 0) + (m.jobs_by_state.RUNNING ?? 0);
  return (
    <>
      <div className="stats">
        <Stat label="Calls ingested" value={m.calls} />
        <Stat label="Audited" value={total} />
        <Stat label="Critical" value={crit} tone={crit ? "crit" : ""} />
        <Stat label="Safe (complete & verified)" value={safe} tone="ok" />
        <Stat label="Pending / running" value={pending} />
        <Stat label="Dead-lettered" value={m.jobs_by_state.DEAD ?? 0} tone={(m.jobs_by_state.DEAD ?? 0) ? "crit" : ""} />
        <Stat label="Violations" value={m.violations} />
        <Stat label="Retry rate" value={`${fmt(m.retry_rate * 100)}%`} />
      </div>
      <div className="grid2">
        <Card title="Verdict distribution (live)">
          <Bars colors={COLORS} data={Object.entries(m.audits_by_verdict).map(([label, value]) => ({ label, value }))} />
        </Card>
        <Card title="Violations by category / severity">
          {m.violations_by_category_severity.length === 0 ? <p className="muted">No violations recorded.</p> : (
            <Bars data={m.violations_by_category_severity.slice(0, 10).map((r) => ({ label: `${r.category} · ${r.severity}`, value: r.n }))} />
          )}
        </Card>
      </div>
    </>
  );
}
