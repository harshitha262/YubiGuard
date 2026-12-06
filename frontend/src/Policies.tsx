import { useState } from "react";
import { api } from "./api";
import { useFetch } from "./hooks";
import { Card, ErrorBox, SeverityBadge, when } from "./ui";
import { Conn, PolicyVersion } from "./types";

interface PolicyDef { id: string; description: string; category: string; severity: string; enforcement: string; rule: { kind: string } }
interface PolicyDoc { version: string; checksum: string; definition: { policies: PolicyDef[] } }

export default function Policies({ conn }: { conn: Conn }) {
  const list = useFetch(() => api<{ versions: PolicyVersion[] }>(conn, "/v1/policies"), [conn]);
  const [sel, setSel] = useState<string | null>(null);
  const doc = useFetch(() => (sel ? api<PolicyDoc>(conn, `/v1/policies/${sel}`) : Promise.resolve(null)), [conn, sel]);
  const [draft, setDraft] = useState("");
  const [ver, setVer] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [activate, setActivate] = useState(true);

  const create = async () => {
    try {
      const policies = JSON.parse(draft) as unknown;
      const r = await api<{ version: string }>(conn, "/v1/policies", { method: "POST", body: JSON.stringify({ version: ver, policies, activate }) });
      setMsg(`Created immutable policy version ${r.version}${activate ? " and activated it" : ""}.`);
      void list.reload();
    } catch (e) { setMsg(e instanceof Error ? e.message : String(e)); }
  };
  const loadIntoDraft = () => { if (doc.data) { setDraft(JSON.stringify(doc.data.definition.policies, null, 1)); setVer(`${doc.data.version}-next`); } };

  return (
    <>
      <Card title="Policy versions (immutable)">
        <ErrorBox msg={list.error} />
        <table><thead><tr><th>Version</th><th>Active</th><th>Policies</th><th>Checksum</th><th>Created</th></tr></thead>
          <tbody>{list.data?.versions.map((v) => (
            <tr key={v.version} className="click" onClick={() => setSel(v.version)}>
              <td className="mono">{v.version}</td><td>{v.is_active ? "● active" : ""}</td><td>{v.policy_count}</td>
              <td className="mono">{v.checksum.slice(0, 12)}…</td><td>{when(v.created_at)}</td></tr>))}</tbody></table>
      </Card>
      {doc.data && (
        <Card title={`Definition of ${doc.data.version}`} right={<button onClick={loadIntoDraft}>Use as template</button>}>
          <table><thead><tr><th>ID</th><th>Category</th><th>Severity</th><th>Enforcement</th><th>Rule</th><th>Description</th></tr></thead>
            <tbody>{doc.data.definition.policies.map((p) => (
              <tr key={p.id}><td className="mono">{p.id}</td><td>{p.category}</td><td><SeverityBadge s={p.severity} /></td><td>{p.enforcement}</td><td>{p.rule.kind}</td><td>{p.description}</td></tr>))}</tbody></table>
        </Card>
      )}
      <Card title="Create a new policy version (platform admin key required)">
        <p className="muted">New versions must pass the policy CI gate: schema validation, ReDoS screening, and every embedded test case must pass against the engine. Existing versions can never be modified, so historical audits stay traceable.</p>
        <div className="filters"><input placeholder="new version id, e.g. 2027.01.1" value={ver} onChange={(e) => setVer(e.target.value)} />
          <label className="inline"><input type="checkbox" checked={activate} onChange={(e) => setActivate(e.target.checked)} /> activate</label>
          <button onClick={create} disabled={!ver || !draft}>Create version</button></div>
        <textarea rows={8} placeholder="Paste the policies JSON array (or load a template above)" value={draft} onChange={(e) => setDraft(e.target.value)} />
        {msg && <p className="note">{msg}</p>}
      </Card>
    </>
  );
}
