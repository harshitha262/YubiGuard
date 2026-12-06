import uuid

import pytest
from fastapi.testclient import TestClient

import helpers
from helpers import drain, make_evaluator, make_settings, payload
from yubiguard.api.app import create_app
from yubiguard.policies.defaults import DEFAULT_POLICIES

pytestmark = pytest.mark.db
KEYS = "ra:A:reader,wa:A:writer,aa:A:admin,wb:B:writer,rb:B:reader,plat:platform:admin"


def H(k):
    return {"X-API-Key": k}


@pytest.fixture
def client(clean):
    s = make_settings(api_keys_spec=KEYS, api_rate_per_second=1000.0, api_rate_burst=1000, max_body_bytes=200_000)
    with TestClient(create_app(s, pool=clean)) as c:
        c.pool = clean
        yield c


def post(client, msgs, key="wa", **kw):
    return client.post("/v1/calls", json=payload(msgs, **kw), headers=H(key))


def audited_call(client, msgs, key="wa", **kw):
    r = post(client, msgs, key, **kw)
    assert r.status_code == 202, r.text
    drain(client.pool)
    return r.json()["call_id"]


# ---------------------------------------------------------------- auth / INV-010
def test_missing_or_bad_key_is_401(client):
    assert client.get("/v1/calls").status_code == 401
    assert client.get("/v1/calls", headers=H("nope")).status_code == 401
    assert client.get("/v1/calls", headers={"X-API-Key": "x" * 500}).status_code == 401


def test_role_enforcement(client):
    assert post(client, [("agent", "hi")], key="ra").status_code == 403           # reader cannot submit
    assert client.post("/v1/policies", json={"version": "x", "policies": []}, headers=H("wa")).status_code == 403
    cid = audited_call(client, [("agent", "Your EMI is due.")])
    assert client.get(f"/v1/calls/{cid}?include_raw=true", headers=H("ra")).status_code == 403
    assert client.post(f"/v1/calls/{cid}/re-evaluate", headers=H("ra")).status_code == 403


def test_inv010_cross_tenant_access_is_denied_everywhere(client):
    cid = audited_call(client, [("agent", "We guarantee 12% returns.")], key="wa")        # tenant A
    aid = client.get(f"/v1/calls/{cid}/audit", headers=H("ra")).json()["audits"][0]["id"]
    for path in (f"/v1/calls/{cid}", f"/v1/calls/{cid}/audit", f"/v1/calls/{cid}/violations",
                 f"/v1/calls/{cid}/evidence", f"/v1/calls/{cid}/status", f"/v1/audits/{aid}/verify"):
        assert client.get(path, headers=H("rb")).status_code == 404, path                 # tenant B reader
        assert client.get(path, headers=H("ra")).status_code == 200, path
    assert client.post(f"/v1/calls/{cid}/re-evaluate", headers=H("wb")).status_code == 404
    assert client.get("/v1/calls", headers=H("rb")).json()["total"] == 0
    assert client.get("/v1/metrics", headers=H("rb")).json()["calls"] == 0


def test_tenant_admin_cannot_manage_platform_policies(client):
    r = client.post("/v1/policies", json={"version": "evil-1", "policies": DEFAULT_POLICIES}, headers=H("aa"))
    assert r.status_code == 403


# ---------------------------------------------------------------- ingestion contract
def test_idempotent_post_202_then_200_then_409(client):
    p = payload([("agent", "Your EMI is due on the 5th.")], ext_id="idem-1")
    r1 = client.post("/v1/calls", json=p, headers=H("wa"))
    r2 = client.post("/v1/calls", json=p, headers=H("wa"))
    assert (r1.status_code, r2.status_code) == (202, 200)
    assert r1.json()["call_id"] == r2.json()["call_id"] and r2.json()["status"] == "DUPLICATE"
    p["messages"][0]["text"] = "tampered"
    assert client.post("/v1/calls", json=p, headers=H("wa")).status_code == 409


@pytest.mark.parametrize("mutate", [
    lambda p: p.update(external_call_id="bad id!"),
    lambda p: p.update(started_at="2026-01-01T00:00:00"),
    lambda p: p.update(messages=[]),
    lambda p: p["messages"][0].update(speaker="bot"),
    lambda p: p["messages"][0].update(text=""),
    lambda p: p.update(unexpected_field=1),
    lambda p: p.update(started_at="2999-01-01T00:00:00+00:00"),
])
def test_validation_errors_are_422_with_no_side_effects(client, mutate):
    p = payload([("agent", "hello")])
    mutate(p)
    assert client.post("/v1/calls", json=p, headers=H("wa")).status_code == 422
    assert helpers.one(client.pool, "SELECT count(*) n FROM calls")["n"] == 0


def test_conflicting_duplicate_seq_is_422(client):
    p = payload([("agent", "a")], disclosure=False)
    p["messages"] = [{"seq": 0, "speaker": "agent", "text": "a"}, {"seq": 0, "speaker": "agent", "text": "b"}]
    assert client.post("/v1/calls", json=p, headers=H("wa")).status_code == 422


def test_malformed_json_and_wrong_content_are_rejected_cleanly(client):
    assert client.post("/v1/calls", content=b"{not json", headers={**H("wa"), "content-type": "application/json"}).status_code == 422
    assert client.post("/v1/calls", content=b"[]", headers={**H("wa"), "content-type": "application/json"}).status_code == 422


def test_oversized_body_is_413(client):
    big = payload([("agent", "x" * 3900)] * 80)
    assert client.post("/v1/calls", json=big, headers=H("wa")).status_code in (413, 422)
    huge = {"external_call_id": "h", "started_at": "2026-01-01T00:00:00+00:00", "pad": "x" * 300_000}
    assert client.post("/v1/calls", json=huge, headers=H("wa")).status_code == 413


def test_batch_reports_per_item_outcomes(client):
    good = payload([("agent", "Your EMI is due on the 5th.")], ext_id="b-1")
    bad = {"external_call_id": "b-2", "started_at": "nope", "messages": []}
    conflict_base = payload([("agent", "orig")], ext_id="b-3")
    client.post("/v1/calls", json=conflict_base, headers=H("wa"))
    conflict = payload([("agent", "different")], ext_id="b-3")
    r = client.post("/v1/calls/batch", json={"calls": [good, good, bad, conflict]}, headers=H("wa"))
    assert r.status_code == 200
    st = [x["status"] for x in r.json()["results"]]
    assert st == ["CREATED", "DUPLICATE", "REJECTED", "CONFLICT"]
    assert helpers.one(client.pool, "SELECT count(*) n FROM calls WHERE external_call_id IN ('b-1','b-2')")["n"] == 1
    assert client.post("/v1/calls/batch", json={"calls": []}, headers=H("wa")).status_code == 422
    assert client.post("/v1/calls/batch", json={"calls": [good] * 101}, headers=H("wa")).status_code == 422


# ---------------------------------------------------------------- reads
def test_audit_violation_evidence_status_endpoints(client):
    cid = audited_call(client, [("customer", "hi"), ("agent", "We guarantee 12% returns on this bond.")])
    a = client.get(f"/v1/calls/{cid}/audit", headers=H("ra")).json()["audits"]
    assert a[0]["verdict"] == "CRITICAL" and a[0]["violations"][0]["evidence"][0]["snippet_redacted"]
    v = client.get(f"/v1/calls/{cid}/violations", headers=H("ra")).json()["violations"]
    assert any(x["policy_id"] == "POL-PROM-001" and x["policy_version"] == "2026.12.3" for x in v)
    e = client.get(f"/v1/calls/{cid}/evidence", headers=H("ra")).json()["evidence"]
    assert e and e[0]["speaker"] == "agent" and e[0]["span_end"] > e[0]["span_start"]
    st = client.get(f"/v1/calls/{cid}/status", headers=H("ra")).json()
    assert st["jobs"][0]["state"] == "DONE" and st["jobs"][0]["attempts_log"][0]["outcome"] == "AUDITED"
    assert [x["event_type"] for x in st["events"]] == ["CALL_RECEIVED", "AUDIT_COMPLETED"]
    ver = client.get(f"/v1/audits/{a[0]['id']}/verify", headers=H("ra")).json()
    assert ver["ok"] is True and "INV-001" in ver["checked"]


def test_call_detail_is_redacted_by_default_raw_requires_admin_and_is_logged(client):
    cid = audited_call(client, [("agent", "Card 4111 1111 1111 1111 noted.")])
    red = client.get(f"/v1/calls/{cid}", headers=H("ra")).json()
    assert red["redacted"] and "4111 1111 1111" not in str(red["messages"]) and "****1111" in str(red["messages"])
    raw = client.get(f"/v1/calls/{cid}?include_raw=true", headers=H("aa")).json()
    assert "4111 1111 1111 1111" in str(raw["messages"])
    st = client.get(f"/v1/calls/{cid}/status", headers=H("ra")).json()
    assert "RAW_TRANSCRIPT_ACCESSED" in [x["event_type"] for x in st["events"]]


def test_list_filters_pagination_and_injection_safety(client):
    audited_call(client, [("agent", "We guarantee 12% returns.")])
    audited_call(client, [("agent", "Your EMI is due on the 5th.")])
    assert client.get("/v1/calls?verdict=CRITICAL", headers=H("ra")).json()["total"] == 1
    assert client.get("/v1/calls?verdict=SAFE", headers=H("ra")).json()["total"] == 1
    assert client.get("/v1/calls?limit=1&offset=0", headers=H("ra")).json()["items"].__len__() == 1
    assert client.get("/v1/calls?verdict=BOGUS", headers=H("ra")).status_code == 422
    assert client.get("/v1/calls?limit=100000", headers=H("ra")).status_code == 422
    r = client.get("/v1/calls", params={"q": "'; DROP TABLE calls; --"}, headers=H("ra"))
    assert r.status_code == 200 and r.json()["total"] == 0
    assert helpers.one(client.pool, "SELECT count(*) n FROM calls")["n"] == 2
    assert client.get("/v1/calls/not-a-uuid", headers=H("ra")).status_code == 422
    assert client.get(f"/v1/calls/{uuid.uuid4()}", headers=H("ra")).status_code == 404


def test_reevaluate_endpoint_creates_revision(client):
    cid = audited_call(client, [("agent", "Your EMI is due on the 5th.")])
    r = client.post(f"/v1/calls/{cid}/re-evaluate", headers=H("wa"))
    assert r.status_code == 202 and r.json()["revision"] == 2
    drain(client.pool)
    assert len(client.get(f"/v1/calls/{cid}/audit", headers=H("ra")).json()["audits"]) == 2
    assert client.post(f"/v1/calls/{cid}/re-evaluate", json={"policy_version": "nope"}, headers=H("wa")).status_code == 404


# ---------------------------------------------------------------- policies
def test_policy_create_activate_and_immutability(client):
    ver = f"v-{uuid.uuid4().hex[:6]}"
    r = client.post("/v1/policies", json={"version": ver, "policies": DEFAULT_POLICIES}, headers=H("plat"))
    assert r.status_code == 201, r.text
    assert client.post("/v1/policies", json={"version": ver, "policies": DEFAULT_POLICIES}, headers=H("plat")).status_code == 409
    vs = client.get("/v1/policies", headers=H("ra")).json()["versions"]
    assert [v["version"] for v in vs if v["is_active"]] == [ver]
    cid = audited_call(client, [("agent", "Your EMI is due on the 5th.")])
    assert client.get(f"/v1/calls/{cid}/audit", headers=H("ra")).json()["audits"][0]["policy_version"] == ver
    client.post("/v1/policies", json={"version": ver + "b", "policies": DEFAULT_POLICIES, "activate": False}, headers=H("plat"))
    assert [v["version"] for v in client.get("/v1/policies", headers=H("ra")).json()["versions"] if v["is_active"]] == [ver]
    with client.pool.connection() as c:                                           # restore baseline for later tests
        c.execute("UPDATE policy_sets SET is_active=false WHERE is_active")
        c.execute("UPDATE policy_sets SET is_active=true WHERE version='2026.12.3'")


def test_policy_ci_gate_rejects_failing_redos_and_malformed_policies(client):
    bad = [dict(p) for p in DEFAULT_POLICIES[:3]]
    bad[0] = {**bad[0], "test_cases": [{"messages": [["agent", "Totally harmless text"]], "expect_violation": True},
                                       {"messages": [["agent", "other harmless"]], "expect_violation": False}]}
    r = client.post("/v1/policies", json={"version": "bad-1", "policies": bad}, headers=H("plat"))
    assert r.status_code == 422 and "policy_self_test_failed" in str(r.json())
    redos = [{**DEFAULT_POLICIES[2], "rule": {"kind": "agent_pattern", "patterns": ["(a+)+$"]}}]
    assert client.post("/v1/policies", json={"version": "bad-2", "policies": redos}, headers=H("plat")).status_code == 422
    assert client.post("/v1/policies", json={"version": "bad-3", "policies": [{"id": "x"}]}, headers=H("plat")).status_code == 422
    assert helpers.one(client.pool, "SELECT count(*) n FROM policy_sets WHERE version LIKE 'bad-%%'")["n"] == 0


# ---------------------------------------------------------------- observability
def test_metrics_health_and_correlation_id(client):
    audited_call(client, [("agent", "We guarantee 12% returns.")])
    m = client.get("/v1/metrics", headers=H("ra")).json()
    assert m["calls"] == 1 and m["audits_by_verdict"] == {"CRITICAL": 1} and m["latency_ms"]["end_to_end"]["p50"] >= 0
    assert m["jobs_by_state"] == {"DONE": 1} and m["retry_rate"] == 0.0
    h = client.get("/v1/health")
    assert h.status_code == 200 and h.json()["db"] == "ok" and h.json()["active_policy"] == "2026.12.3"
    r = client.get("/v1/health", headers={"x-correlation-id": "trace-abc-123"})
    assert r.headers["x-correlation-id"] == "trace-abc-123"
    assert client.get("/v1/health", headers={"x-correlation-id": "bad id\n!"}).headers["x-correlation-id"] != "bad id\n!"


def test_health_reports_degraded_when_llm_outage_events_recent(client):
    r = post(client, [("agent", "Your EMI is due on the 5th.")])
    drain(client.pool, evaluator=make_evaluator(__import__("yubiguard.evaluation.provider", fromlist=["x"]).MockConfig(mode="always_outage")))
    h = client.get("/v1/health").json()
    assert h["status"] == "degraded" and h["llm_unavailable_events_5m"] >= 1                 # INV-007
    assert client.get("/v1/metrics", headers=H("ra")).json()["reliability_events"]["LLM_UNAVAILABLE"] >= 1


def test_api_rate_limiting_returns_429(clean):
    s = make_settings(api_keys_spec="rl:A:reader", api_rate_per_second=1.0, api_rate_burst=3)
    with TestClient(create_app(s, pool=clean)) as c:
        codes = [c.get("/v1/calls", headers=H("rl")).status_code for _ in range(8)]
    assert codes.count(200) == 3 and codes.count(429) == 5
