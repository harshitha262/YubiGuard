import { ReactNode } from "react";

const VERDICT_CLASS: Record<string, string> = {
  SAFE: "ok", WARNING: "warn", REVIEW_REQUIRED: "review", EVALUATION_FAILED: "fail", CRITICAL: "crit",
};
const SEV_CLASS: Record<string, string> = { NONE: "ok", LOW: "ok", MEDIUM: "warn", HIGH: "review", CRITICAL: "crit" };

export const VerdictBadge = ({ v }: { v: string | null }) =>
  v ? <span className={`badge ${VERDICT_CLASS[v] ?? ""}`}>{v.replace("_", " ")}</span> : <span className="badge muted">PENDING</span>;
export const SeverityBadge = ({ s }: { s: string | null }) =>
  s ? <span className={`badge ${SEV_CLASS[s] ?? ""}`}>{s}</span> : null;
export const StateBadge = ({ s }: { s: string | null }) => (
  <span className={`badge ${s === "DONE" ? "ok" : s === "DEAD" ? "crit" : s === "RUNNING" ? "review" : "muted"}`}>{s ?? "—"}</span>
);

export const Card = ({ title, children, right }: { title: string; children: ReactNode; right?: ReactNode }) => (
  <section className="card">
    <header><h3>{title}</h3>{right}</header>
    {children}
  </section>
);
export const ErrorBox = ({ msg }: { msg: string | null }) => (msg ? <div className="error" role="alert">{msg}</div> : null);
export const Stat = ({ label, value, tone }: { label: string; value: ReactNode; tone?: string }) => (
  <div className={`stat ${tone ?? ""}`}><div className="v">{value}</div><div className="l">{label}</div></div>
);

/** Horizontal bar chart (pure SVG, no chart dependency). */
export function Bars({ data, colors }: { data: { label: string; value: number }[]; colors?: Record<string, string> }) {
  const max = Math.max(1, ...data.map((d) => d.value));
  return (
    <svg role="img" aria-label="bar chart" width="100%" height={data.length * 28 + 6}>
      {data.map((d, i) => (
        <g key={d.label} transform={`translate(0,${i * 28 + 4})`}>
          <text x="0" y="15" className="axis">{d.label}</text>
          <rect x="170" y="2" height="18" rx="3" width={`calc((100% - 230px) * ${d.value / max})`} fill={colors?.[d.label] ?? "#4f6df5"} />
          <text x="100%" y="15" textAnchor="end" className="axis">{d.value}</text>
        </g>
      ))}
    </svg>
  );
}

export const fmt = (n: number | null | undefined, d = 1) => (n === null || n === undefined ? "—" : n.toFixed(d));
export const when = (s: string) => new Date(s).toLocaleString();
