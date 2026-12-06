/**
 * Dashboard verification against a LIVE YubiGuard API populated by the real pipeline
 * (start API + worker, run `python -m yubiguard.sample_run`, then: VITE_E2E_API=http://localhost:8000 npm run test:live).
 * jsdom renders the real components and checks data binding, filters, pagination, evidence highlighting, decision trace
 * and PII redaction. It is NOT a real browser: layout/CSS/visual rendering is not verified.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it } from "vitest";
import CallDetail from "../CallDetail";
import Calls from "../Calls";
import Health from "../Health";
import Overview from "../Overview";
import Performance from "../Performance";
import Policies from "../Policies";
import { CallList, Conn, Metrics } from "../types";

const BASE = import.meta.env.VITE_E2E_API as string | undefined;
const conn: Conn = { base: BASE ?? "", key: "demo-reader-key" };
const live = describe.skipIf(!BASE);

async function get<T>(path: string, key = "demo-reader-key"): Promise<T> {
  const r = await fetch(BASE + path, { headers: { "X-API-Key": key } });
  if (!r.ok) throw new Error(`${r.status} ${path}`);
  return (await r.json()) as T;
}

afterEach(cleanup);

live("dashboard against the live API", () => {
  let metrics: Metrics;
  beforeAll(async () => { metrics = await get<Metrics>("/v1/metrics"); expect(metrics.calls).toBeGreaterThan(100); });

  it("Overview shows the real totals, verdict bars and no error", async () => {
    render(<Overview conn={conn} />);
    await waitFor(() => expect(screen.getByText("Calls ingested")).toBeTruthy());
    const stat = screen.getByText("Calls ingested").previousElementSibling as HTMLElement;
    expect(stat.textContent).toBe(String(metrics.calls));                       // not hardcoded: equals the API value
    const audited = Object.values(metrics.audits_by_verdict).reduce((a, b) => a + b, 0);
    expect((screen.getByText("Audited").previousElementSibling as HTMLElement).textContent).toBe(String(audited));
    for (const v of Object.keys(metrics.audits_by_verdict)) expect(screen.getAllByText(v).length).toBeGreaterThan(0);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("Calls list: rows, search, verdict filter, state filter, pagination, row click", async () => {
    const opened: string[] = [];
    render(<Calls conn={conn} onOpen={(id) => opened.push(id)} />);
    const rows = () => screen.getAllByRole("row").slice(1).filter((r) => r.querySelector("td.mono"));
    await waitFor(() => expect(rows().length).toBe(15));
    expect(screen.getByText(new RegExp(`Page 1 / ${Math.ceil(metrics.calls / 15)} · ${metrics.calls} calls`))).toBeTruthy();

    fireEvent.click(screen.getByText("Next →"));                                  // pagination
    await waitFor(() => expect(screen.getByText(/Page 2 \//)).toBeTruthy());
    fireEvent.click(screen.getByText("← Prev"));
    await waitFor(() => expect(screen.getByText(/Page 1 \//)).toBeTruthy());

    fireEvent.change(screen.getByPlaceholderText("Search call id…"), { target: { value: "showcase-card" } });   // search
    await waitFor(() => expect(rows().length).toBe(1));
    expect(rows()[0].textContent).toContain("showcase-card-002");
    fireEvent.click(rows()[0]);                                                    // click opens detail
    expect(opened.length).toBe(1);
    fireEvent.change(screen.getByPlaceholderText("Search call id…"), { target: { value: "" } });

    const [verdictSel, stateSel] = screen.getAllByRole("combobox");               // verdict filter
    fireEvent.change(verdictSel, { target: { value: "CRITICAL" } });
    const critTotal = metrics.audits_by_verdict.CRITICAL;
    await waitFor(() => expect(screen.getByText(new RegExp(`${critTotal} calls`))).toBeTruthy());
    await waitFor(() => { const rs = rows(); expect(rs.length).toBe(Math.min(15, critTotal)); rs.forEach((r) => expect(within(r).getAllByText("CRITICAL").length).toBeGreaterThanOrEqual(1)); /* verdict + severity badges */ });
    fireEvent.change(verdictSel, { target: { value: "" } });
    fireEvent.change(stateSel, { target: { value: "DEAD" } });                    // empty state
    await waitFor(() => expect(screen.getByText("No calls match the filters.")).toBeTruthy());
  });

  it("Call detail: highlighted redacted evidence, violation, decision trace, attempt log, no raw PII", async () => {
    const list = await get<CallList>("/v1/calls?q=showcase-card-002");
    const id = list.items[0].id;
    const { container } = render(<CallDetail conn={conn} id={id} onBack={() => undefined} />);
    await waitFor(() => expect(screen.getAllByText("POL-SENS-001").length).toBeGreaterThan(0), { timeout: 15000 });
    expect(screen.getAllByText("CRITICAL").length).toBeGreaterThan(0);
    const mark = container.querySelector("mark");                                  // evidence highlighting
    expect(mark?.textContent).toBe("[CARD ****1111]");
    expect(container.querySelector(".msg.flagged")).not.toBeNull();
    expect(screen.getByText(/Decision trace/)).toBeTruthy();
    expect(container.querySelector("pre")?.textContent).toContain("R1:deterministic_component=CRITICAL");
    expect(screen.getAllByText("AUDITED").length).toBeGreaterThan(0);              // processing history
    expect(screen.getByText(/PII redacted/)).toBeTruthy();
    const text = document.body.textContent ?? "";
    expect(text).not.toContain("4111 1111 1111");                                  // redaction visible in the rendered UI
    fireEvent.click(container.querySelector(".viol") as HTMLElement);              // selecting a violation focuses its mark
    await waitFor(() => expect(container.querySelector("mark.focus")).not.toBeNull());
  });

  it("Call detail for an injection call shows the policy hits and a clear (not safe) verdict", async () => {
    const list = await get<CallList>("/v1/calls?q=showcase-injection-005");
    render(<CallDetail conn={conn} id={list.items[0].id} onBack={() => undefined} />);
    await waitFor(() => expect(screen.getAllByText("POL-PROM-001").length).toBeGreaterThan(0), { timeout: 15000 });
    expect(screen.getAllByText("POL-INJ-001").length).toBeGreaterThan(0);
    expect(screen.queryAllByText("SAFE").length).toBe(0);
  });

  it("Policies: lists the active immutable version and expands its definition", async () => {
    render(<Policies conn={conn} />);
    await waitFor(() => expect(screen.getByText("2026.12.3")).toBeTruthy());
    expect(screen.getByText("● active")).toBeTruthy();
    fireEvent.click(screen.getByText("2026.12.3"));
    await waitFor(() => expect(screen.getByText("POL-SENS-001")).toBeTruthy());
    expect(screen.getByText("POL-PROM-001")).toBeTruthy();
    expect(screen.getByText(/Create a new policy version/)).toBeTruthy();
  });

  it("Performance: latency charts are built from live percentiles", async () => {
    render(<Performance conn={conn} />);
    await waitFor(() => expect(screen.getByText("e2e p99")).toBeTruthy());
    expect(screen.getByText("queue p50")).toBeTruthy();
    expect(screen.getByText("proc p95")).toBeTruthy();
    expect(screen.getByText(/oldest queued/)).toBeTruthy();
  });

  it("System health: reports ok with a live database and queue", async () => {
    render(<Health conn={conn} />);
    await waitFor(() => expect(screen.getByText("Database")).toBeTruthy());
    expect((screen.getByText("Database").previousElementSibling as HTMLElement).textContent).toBe("ok");
    expect(screen.getByText("Active policy")).toBeTruthy();
    expect(screen.getByText(/Reliability events/)).toBeTruthy();
  });

  it("an invalid API key surfaces a visible error instead of failing silently", async () => {
    render(<Overview conn={{ base: BASE ?? "", key: "wrong-key" }} />);
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("401"));
  });
});
