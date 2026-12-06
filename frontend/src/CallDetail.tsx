import { useMemo, useState } from "react";
import { api } from "./api";
import { useFetch } from "./hooks";
import { Card, ErrorBox, SeverityBadge, StateBadge, VerdictBadge, fmt, when } from "./ui";
import { Audit, CallDetail as CD, Conn, StatusResp, Violation } from "./types";

function Transcript({ msgs, violations, focus }: { msgs: CD["messages"]; violations: Violation[]; focus: string | null }) {
  const bySeq = useMemo(() => {
    const m = new Map<number, { v: Violation; snippet: string; kind: string }[]>();
    violations.forEach((v) => v.evidence.forEach((e) => {
      m.set(e.message_seq, [...(m.get(e.message_seq) ?? []), { v, snippet: e.snippet_redacted, kind: e.kind }]);
    }));
    return m;
  }, [violations]);
  return (
    <div className="transcript">
      {msgs.map((m) => {
        const hits = bySeq.get(m.seq) ?? [];
        const text = m.text ?? "(purged by retention policy)";
        let node: React.ReactNode = text;
        const first = hits.find((h) => h.kind !== "ABSENCE" && text.toLowerCase().includes(h.snippet.toLowerCase()));
        if (first) {
          const i = text.toLowerCase().indexOf(first.snippet.toLowerCase());
          node = <>{text.slice(0, i)}<mark className={focus === first.v.id ? "focus" : ""}>{text.slice(i, i + first.snippet.length)}</mark>{text.slice(i + first.snippet.length)}</>;
        }
        return (
          <div key={m.seq} className={`msg ${m.speaker} ${hits.length ? "flagged" : ""}`}>
            <span className="who">#{m.seq} {m.speaker}</span>
            <span>{node}</span>
            {hits.some((h) => h.kind === "ABSENCE") && <em className="muted"> ⚑ required disclosure absent</em>}
          </div>
        );
      })}
    </div>
  );
}

export default function CallDetail({ conn, id, onBack }: { conn: Conn; id: string; onBack: () => void }) {
  const detail = useFetch(() => api<CD>(conn, `/v1/calls/${id}`), [conn, id], 4000);
  const audit = useFetch(() => api<{ audits: Audit[] }>(conn, `/v1/calls/${id}/audit`), [conn, id], 4000);
  const status = useFetch(() => api<StatusResp>(conn, `/v1/calls/${id}/status`), [conn, id], 4000);
  const [rev, setRev] = useState(0);
  const [focus, setFocus] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const audits = audit.data?.audits ?? [];
  const cur = audits[Math.min(rev, Math.max(0, audits.length - 1))];

  const reeval = async () => {
    try {
      const r = await api<{ revision: number }>(conn, `/v1/calls/${id}/re-evaluate`, { method: "POST", body: "{}" });
      setMsg(`Re-evaluation queued (revision ${r.revision}).`);
    } catch (e) { setMsg(e instanceof Error ? e.message : String(e)); }
  };
  return (
    <>
      <button onClick={onBack}>← Back to calls</button>
      <ErrorBox msg={detail.error ?? audit.error ?? status.error} />
      <h2 className="mono">{detail.data?.external_call_id ?? id}</h2>
      {cur ? (
        <div className="summary">
          <VerdictBadge v={cur.verdict} /> <SeverityBadge s={cur.max_severity} />
          <span>completeness: <b>{cur.completeness}</b></span><span>llm: <b>{cur.llm_status}</b> ({cur.llm_model ?? "—"}, {cur.llm_prompt_version ?? "—"})</span>
          <span>policy <b className="mono">{cur.policy_version}</b></span><span>eval {fmt(cur.evaluation_ms)} ms</span>
          {audits.length > 1 && (
            <select value={rev} onChange={(e) => setRev(Number(e.target.value))}>
              {audits.map((a, i) => <option key={a.id} value={i}>revision {a.revision} · {a.verdict} · {when(a.created_at)}</option>)}
            </select>
          )}
          <button onClick={reeval}>Re-evaluate</button>
        </div>
      ) : <p className="muted">No audit yet — processing: <StateBadge s={detail.data?.processing_status ?? null} /></p>}
      {msg && <p className="note">{msg}</p>}
      <div className="grid2">
        <Card title={`Transcript ${detail.data?.redacted ? "(PII redacted)" : ""}`}>
          {detail.data && <Transcript msgs={detail.data.messages} violations={cur?.violations ?? []} focus={focus} />}
        </Card>
        <div>
          <Card title={`Violations (${cur?.violations.length ?? 0})`}>
            {cur?.violations.length === 0 && <p className="muted">No violations recorded for this revision.</p>}
            {cur?.violations.map((v) => (
              <div key={v.id} className={`viol ${focus === v.id ? "sel" : ""}`} onClick={() => setFocus(v.id)}>
                <div><SeverityBadge s={v.severity} /> <b className="mono">{v.policy_id}</b> <span className="muted">v{v.policy_version} · {v.method} · {v.status} · {v.enforcement}</span></div>
                <div>{v.explanation}</div>
                {v.evidence.map((e, i) => (
                  <div key={i} className="evidence">
                    <span className="muted">evidence · msg #{e.message_seq} ({e.speaker}) · chars {e.span_start}–{e.span_end} · {e.kind}</span>
                    <code>{e.snippet_redacted}</code>
                    <span className="muted mono" title="sha256 of the exact raw span">sha256 {e.snippet_sha256.slice(0, 16)}…</span>
                  </div>
                ))}
                <div className="muted">evidence quality: {v.evidence_quality}{v.model_confidence !== null ? ` · model confidence ${fmt(v.model_confidence, 2)} (not a safety probability)` : ""}</div>
              </div>
            ))}
          </Card>
          <Card title="Decision trace">
            {cur ? <pre>{JSON.stringify(cur.decision_trace, null, 1)}</pre> : <p className="muted">—</p>}
          </Card>
        </div>
      </div>
      <Card title="Processing history & audit events (traceability)">
        {status.data?.jobs.map((j) => (
          <div key={j.id} className="job">
            <b>revision {j.revision}</b> · policy {j.policy_version} · <StateBadge s={j.state} /> · attempts {j.attempts}/{j.max_attempts}
            {j.last_error && <span className="muted"> · last error: {j.last_error}</span>}
            <table><thead><tr><th>#</th><th>worker</th><th>outcome</th><th>llm</th><th>queue wait ms</th><th>duration ms</th></tr></thead>
              <tbody>{j.attempts_log.map((a) => <tr key={a.attempt_no}><td>{a.attempt_no}</td><td className="mono">{a.worker_id}</td><td>{a.outcome}</td><td>{a.llm_status ?? "—"}</td><td>{fmt(a.queue_wait_ms)}</td><td>{fmt(a.duration_ms)}</td></tr>)}</tbody></table>
          </div>
        ))}
        <ol className="events">{status.data?.events.map((e, i) => <li key={i}><span className="mono">{e.event_type}</span> <span className="muted">{when(e.created_at)} · corr {e.correlation_id ?? "—"}</span></li>)}</ol>
      </Card>
    </>
  );
}
