import { useState } from "react";
import { api } from "./api";
import { useFetch } from "./hooks";
import { Card, ErrorBox, StateBadge, SeverityBadge, VerdictBadge, when } from "./ui";
import { CallList, Conn } from "./types";

const VERDICTS = ["", "SAFE", "WARNING", "REVIEW_REQUIRED", "EVALUATION_FAILED", "CRITICAL"];
const STATES = ["", "QUEUED", "RUNNING", "DONE", "DEAD"];
const PAGE = 15;

export default function Calls({ conn, onOpen }: { conn: Conn; onOpen: (id: string) => void }) {
  const [verdict, setVerdict] = useState("");
  const [state, setState] = useState("");
  const [q, setQ] = useState("");
  const [page, setPage] = useState(0);
  const [live, setLive] = useState(true);
  const qs = new URLSearchParams({ limit: String(PAGE), offset: String(page * PAGE) });
  if (verdict) qs.set("verdict", verdict);
  if (state) qs.set("processing_status", state);
  if (q) qs.set("q", q);
  const { data, error, loading } = useFetch(() => api<CallList>(conn, `/v1/calls?${qs}`), [conn, verdict, state, q, page], live ? 3000 : undefined);
  const pages = data ? Math.max(1, Math.ceil(data.total / PAGE)) : 1;
  return (
    <Card title="Call monitor & audit explorer" right={<label className="inline"><input type="checkbox" checked={live} onChange={(e) => setLive(e.target.checked)} /> live (3s)</label>}>
      <div className="filters">
        <input placeholder="Search call id…" value={q} onChange={(e) => { setQ(e.target.value); setPage(0); }} />
        <select value={verdict} onChange={(e) => { setVerdict(e.target.value); setPage(0); }}>
          {VERDICTS.map((v) => <option key={v} value={v}>{v || "All verdicts"}</option>)}
        </select>
        <select value={state} onChange={(e) => { setState(e.target.value); setPage(0); }}>
          {STATES.map((v) => <option key={v} value={v}>{v || "All processing states"}</option>)}
        </select>
      </div>
      <ErrorBox msg={error} />
      <table>
        <thead><tr><th>Call</th><th>Started</th><th>Msgs</th><th>Processing</th><th>Verdict</th><th>Severity</th><th>Policy</th><th>Rev</th></tr></thead>
        <tbody>
          {data?.items.map((c) => (
            <tr key={c.id} onClick={() => onOpen(c.id)} className="click">
              <td className="mono">{c.external_call_id}</td><td>{when(c.started_at)}</td><td>{c.message_count}</td>
              <td><StateBadge s={c.processing_status} /></td><td><VerdictBadge v={c.verdict} /></td>
              <td><SeverityBadge s={c.max_severity} /></td><td className="mono">{c.policy_version ?? "—"}</td><td>{c.revision ?? "—"}</td>
            </tr>
          ))}
          {!loading && data?.items.length === 0 && <tr><td colSpan={8} className="muted">No calls match the filters.</td></tr>}
        </tbody>
      </table>
      <div className="pager">
        <button disabled={page === 0} onClick={() => setPage(page - 1)}>← Prev</button>
        <span>Page {page + 1} / {pages} · {data?.total ?? 0} calls</span>
        <button disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}>Next →</button>
      </div>
    </Card>
  );
}
