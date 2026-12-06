import { useState } from "react";
import Calls from "./Calls";
import CallDetail from "./CallDetail";
import Health from "./Health";
import Overview from "./Overview";
import Performance from "./Performance";
import Policies from "./Policies";
import { Conn } from "./types";

const TABS = ["Overview", "Calls", "Policies", "Performance", "System health"] as const;
type Tab = (typeof TABS)[number];

export default function App() {
  const [key, setKey] = useState(sessionStorage.getItem("yg_key") ?? "");
  const [base, setBase] = useState(sessionStorage.getItem("yg_base") ?? "");
  const [conn, setConn] = useState<Conn | null>(key ? { base, key } : null);
  const [tab, setTab] = useState<Tab>("Overview");
  const [open, setOpen] = useState<string | null>(null);

  const connect = () => {
    sessionStorage.setItem("yg_key", key);
    sessionStorage.setItem("yg_base", base);
    setConn({ base, key });
  };
  return (
    <div className="app">
      <header className="top">
        <h1>YubiGuard <span>voice-agent audit console</span></h1>
        <div className="conn">
          <input placeholder="API base (blank = same origin)" value={base} onChange={(e) => setBase(e.target.value)} />
          <input type="password" placeholder="X-API-Key" value={key} onChange={(e) => setKey(e.target.value)} />
          <button onClick={connect}>Connect</button>
        </div>
      </header>
      {!conn ? <p className="note">Enter an API key to load live data (demo keys are listed in the README).</p> : (
        <>
          <nav>{TABS.map((t) => <button key={t} className={t === tab && !open ? "active" : ""} onClick={() => { setTab(t); setOpen(null); }}>{t}</button>)}</nav>
          <main>
            {open ? <CallDetail conn={conn} id={open} onBack={() => setOpen(null)} /> :
              tab === "Overview" ? <Overview conn={conn} /> :
              tab === "Calls" ? <Calls conn={conn} onOpen={setOpen} /> :
              tab === "Policies" ? <Policies conn={conn} /> :
              tab === "Performance" ? <Performance conn={conn} /> : <Health conn={conn} />}
          </main>
        </>
      )}
      <footer>Transcript auditing only — not a live-audio system. Evaluator output is advisory; deterministic critical findings are never downgraded.</footer>
    </div>
  );
}
