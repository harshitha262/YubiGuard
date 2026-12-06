"""Verifies the 16 invariants against (a) the actual test results and (b) the live PostgreSQL catalogue.
Usage: PYTHONPATH=src python tools/verify_invariants.py   (needs the test database; runs the whole suite once)"""
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
DB = os.environ.get("YG_TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/yubiguard_test")

# invariant -> (database objects that must exist, description)
DB_OBJECTS = {
    "INV-001": [("trigger", "trg_inv001")],
    "INV-002": [("constraint", "inv002_incomplete_not_safe"), ("constraint", "inv002_failed_llm_not_safe")],
    "INV-003": [("trigger", "trg_violation_evidence"), ("constraint", "evidence_call_id_message_seq_fkey")],
    "INV-004": [("constraint", "calls_tenant_id_external_call_id_key")],
    "INV-005": [("constraint", "audits_policy_version_fkey")],
    "INV-011": [("trigger", "trg_policy_immutable"), ("trigger", "trg_append_only")],
    "INV-012": [("constraint", "audits_call_id_policy_version_revision_key")],
    "INV-015": [("trigger", "trg_job_state")],
}
APP_ONLY = {"INV-006", "INV-007", "INV-008", "INV-009", "INV-010", "INV-013", "INV-014", "INV-016"}


def main() -> int:
    doc = (ROOT / "docs/INVARIANTS.md").read_text()
    rows = {}
    for line in doc.splitlines():
        m = re.match(r"\|\s*(INV-\d{3})\s*\|", line)
        if m:
            cols = [c.strip() for c in line.split("|")]
            names = re.findall(r"`(test_[A-Za-z0-9_]+)(?:[*…]*)`", cols[6])
            rows[m.group(1)] = names
    xml = tempfile.NamedTemporaryFile(suffix=".xml", delete=False).name
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    subprocess.run([sys.executable, "-m", "pytest", f"--junitxml={xml}", "-q"], cwd=ROOT, env=env,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=110)
    cases = []
    for tc in ET.parse(xml).getroot().iter("testcase"):
        st = "failed" if tc.find("failure") is not None or tc.find("error") is not None else (
            "skipped" if tc.find("skipped") is not None else "passed")
        cases.append((tc.get("name"), st))
    with psycopg.connect(DB) as c:
        have = {("constraint", r[0]) for r in c.execute("SELECT conname FROM pg_constraint").fetchall()}
        have |= {("trigger", r[0]) for r in c.execute("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal").fetchall()}
        append_only_tables = {r[0] for r in c.execute(
            "SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid WHERE t.tgname='trg_append_only'").fetchall()}
    bad = 0
    print(f"{'ID':8} {'tests matched':>13} {'passed':>7} {'failed':>7}  DB-level objects")
    for inv, names in sorted(rows.items()):
        matched = [(n, s) for n, s in cases if any(x in n for x in names)]
        p = sum(1 for _, s in matched if s == "passed")
        f = sum(1 for _, s in matched if s == "failed")
        objs = DB_OBJECTS.get(inv, [])
        missing = [o for o in objs if o not in have]
        if inv == "INV-011" and append_only_tables != {"audits", "violations", "evidence", "audit_events"}:
            missing.append(("trigger", f"trg_append_only on 4 tables (found {sorted(append_only_tables)})"))
        dbtxt = ("all present: " + ", ".join(o[1] for o in objs)) if objs and not missing else (
            "MISSING " + str(missing) if missing else "none (application-level: " + ("by design" if inv in APP_ONLY else "?") + ")")
        status = "OK " if matched and f == 0 and not missing else "FAIL"
        bad += status == "FAIL"
        print(f"{inv:8} {len(matched):>13} {p:>7} {f:>7}  {status} {dbtxt}")
    print(f"\nsuite: {sum(s=='passed' for _, s in cases)} passed, {sum(s=='failed' for _, s in cases)} failed, "
          f"{sum(s=='skipped' for _, s in cases)} skipped (junit testcases={len(cases)})")
    print("RESULT:", "ALL 16 INVARIANTS VERIFIED" if not bad and len(rows) == 16 else f"{bad} invariant(s) FAILED / {len(rows)} found")
    return 1 if bad or len(rows) != 16 else 0


if __name__ == "__main__":
    sys.exit(main())
