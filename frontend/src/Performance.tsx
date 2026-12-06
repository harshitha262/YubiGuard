import { api } from "./api";
import { useFetch } from "./hooks";
import { Bars, Card, ErrorBox, fmt } from "./ui";
import { Conn, Metrics, Pct } from "./types";

const row = (name: string, p: Pct | null) => p ? [{ label: `${name} p50`, value: p.p50 }, { label: `${name} p95`, value: p.p95 }, { label: `${name} p99`, value: p.p99 }] : [];

export default function Performance({ conn }: { conn: Conn }) {
  const { data: m, error } = useFetch(() => api<Metrics>(conn, "/v1/metrics"), [conn], 5000);
  if (error) return <ErrorBox msg={error} />;
  if (!m) return <p>Loading…</p>;
  const l = m.latency_ms;
  return (
    <>
      <div className="grid2">
        <Card title="End-to-end latency (ingest → final audit), ms"><Bars data={row("e2e", l.end_to_end)} /></Card>
        <Card title="Queue wait, ms"><Bars data={row("queue", l.queue_wait)} /></Card>
        <Card title="Processing time per audited attempt, ms"><Bars data={row("proc", l.processing)} /></Card>
        <Card title="Queue state">
          <table><tbody>
            {Object.entries(m.jobs_by_state).map(([k, v]) => <tr key={k}><td>{k}</td><td>{v}</td></tr>)}
            <tr><td>oldest queued (s)</td><td>{fmt(m.oldest_queued_seconds)}</td></tr>
            <tr><td>retry rate</td><td>{fmt(m.retry_rate * 100)}%</td></tr>
          </tbody></table>
        </Card>
      </div>
      <p className="muted">Live values computed from stored processing attempts for your tenant. Reproducible load benchmarks (with environment and simulated-LLM labels) live in <code>benchmarks/results/performance.json</code>.</p>
    </>
  );
}
