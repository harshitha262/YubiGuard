import { api } from "./api";
import { useFetch } from "./hooks";
import { Card, ErrorBox, Stat } from "./ui";
import { Conn, Health as H, Metrics } from "./types";

export default function Health({ conn }: { conn: Conn }) {
  const h = useFetch(() => api<H>(conn, "/v1/health"), [conn], 3000);
  const m = useFetch(() => api<Metrics>(conn, "/v1/metrics"), [conn], 5000);
  const d = h.data;
  return (
    <>
      <ErrorBox msg={h.error ?? m.error} />
      {d && (
        <div className="stats">
          <Stat label="Status" value={d.status.toUpperCase()} tone={d.status === "ok" ? "ok" : "crit"} />
          <Stat label="Database" value={d.db} tone={d.db === "ok" ? "ok" : "crit"} />
          <Stat label="Queued / running" value={`${d.queue.queued} / ${d.queue.running}`} />
          <Stat label="Dead-lettered" value={d.queue.dead} tone={d.queue.dead ? "crit" : ""} />
          <Stat label="LLM outages (5 min)" value={d.llm_unavailable_events_5m} tone={d.llm_unavailable_events_5m ? "crit" : "ok"} />
          <Stat label="LLM circuit" value={d.llm_circuit ?? "n/a (workers external)"} />
          <Stat label="Active policy" value={d.active_policy ?? "none"} />
          <Stat label="Version" value={d.version} />
        </div>
      )}
      <Card title="Reliability events (persisted, cross-process)">
        {m.data && Object.keys(m.data.reliability_events).length === 0 && <p className="muted">No reliability events recorded.</p>}
        <table><tbody>{Object.entries(m.data?.reliability_events ?? {}).map(([k, v]) => <tr key={k}><td className="mono">{k}</td><td>{v}</td></tr>)}</tbody></table>
      </Card>
      <Card title="API-process counters (this API instance only)">
        <table><tbody>{Object.entries(m.data?.process.counters ?? {}).map(([k, v]) => <tr key={k}><td className="mono">{k}</td><td>{v}</td></tr>)}</tbody></table>
      </Card>
    </>
  );
}
