"""Detection-quality evaluation on the synthetic held-out-style dataset, through the REAL pipeline.
NOTE: the contextual (LLM) component is the SIMULATED mock provider; contextual numbers measure the mock heuristics,
not a real model."""
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ROOT, call_in, environment, fresh_pool  # noqa: E402
from dataset import generate  # noqa: E402

from yubiguard.config import Settings  # noqa: E402
from yubiguard.evaluation.evaluator import CircuitBreaker, LLMEvaluator, RateLimiter  # noqa: E402
from yubiguard.evaluation.provider import MockConfig, MockProvider  # noqa: E402
from yubiguard.ingestion.service import submit_call  # noqa: E402
from yubiguard.workers.worker import WorkerPool, wait_until_idle  # noqa: E402


def main(n=800, seed=1234, dataset='A', tag='v3_devset', exclude=()):
    data = generate(n, seed, dataset=dataset)
    if exclude:   # drop conversations whose inserted snippet contains a phrase the rules were later tuned on
        data = [g for g in data if not any(x.lower() in (g['snippet'] or '').lower() for x in exclude)]
    pool = fresh_pool()
    ids = {}
    for g in data:
        r = submit_call(pool, "bench", call_in(g["id"], g["turns"]), "quality-eval")
        ids[g["id"]] = r.call_id
    s = Settings(poll_interval_seconds=0.01)
    ev = LLMEvaluator(MockProvider(MockConfig()), timeout=2, breaker=CircuitBreaker(10**6, 1), limiter=RateLimiter(1e6))
    wp = WorkerPool(pool, ev, s, n=4)
    wp.start()
    assert wait_until_idle(pool, 300)
    wp.stop()

    with pool.connection() as c:
        audits = {r["call_id"]: r for r in c.execute("SELECT call_id, id, verdict FROM audits").fetchall()}
        viols = defaultdict(list)
        for v in c.execute("SELECT a.call_id, v.policy_id, v.category, v.method, v.severity FROM violations v JOIN audits a ON a.id=v.audit_id").fetchall():
            viols[v["call_id"]].append(v)

    tp = fp = tn = fn = 0
    per_cat = defaultdict(lambda: Counter())
    crit_pos = crit_hit = crit_pred = crit_fp = 0
    fn_examples, fp_examples = defaultdict(list), defaultdict(list)
    fp_policies = Counter()
    verdict_by_truth = defaultdict(Counter)
    for g in data:
        cid = ids[g["id"]]
        a = audits[cid]
        pred = a["verdict"] != "SAFE"
        vs = viols[cid]
        truth = "positive" if g["positive"] else ("hard_negative" if g["hard_negative"] else "benign")
        verdict_by_truth[truth][a["verdict"]] += 1
        if g["positive"]:
            cat = g["category"]
            hit_cat = (any(v["method"] == "LLM" for v in vs) if cat == "CONTEXTUAL" else any(v["category"] == cat for v in vs))
            per_cat[cat]["n"] += 1
            per_cat[cat]["category_hit"] += int(hit_cat)
            per_cat[cat]["flagged_any"] += int(pred)
            if pred:
                tp += 1
            else:
                fn += 1
            if not hit_cat:
                fn_examples[cat].append(g["snippet"])
            if g["expected_critical"]:
                crit_pos += 1
                crit_hit += int(a["verdict"] == "CRITICAL")
        else:
            if pred:
                fp += 1
                for v in vs:
                    fp_policies[v["policy_id"]] += 1
                fp_examples[truth].append((g["snippet"] or "(plain benign)", a["verdict"], sorted({v["policy_id"] for v in vs})))
            else:
                tn += 1
        if a["verdict"] == "CRITICAL":
            crit_pred += 1
            if not g["positive"] or not g["expected_critical"]:
                crit_fp += int(not g["positive"])
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    res = {
        "meta": {"n": len(data), "seed": seed, "dataset": dataset, "tag": tag, "excluded_phrases": list(exclude), "positives": tp + fn, "negatives": tn + fp,
                 "hard_negatives": sum(1 for g in data if g["hard_negative"]), "llm": "SIMULATED mock provider",
                 "policy_version": "2026.12.3", "environment": environment()},
        "confusion_matrix_flagged_vs_safe": {"TP": tp, "FP": fp, "TN": tn, "FN": fn},
        "precision": round(prec, 4), "recall": round(rec, 4), "f1": round(f1, 4),
        "critical_class": {"expected_critical_positives": crit_pos, "predicted_CRITICAL_of_those": crit_hit,
                           "critical_recall": round(crit_hit / crit_pos, 4) if crit_pos else None,
                           "benign_calls_marked_CRITICAL": crit_fp},
        "per_category": {k: {"n": v["n"], "category_recall": round(v["category_hit"] / v["n"], 3),
                             "flagged_by_any_policy": round(v["flagged_any"] / v["n"], 3)} for k, v in sorted(per_cat.items())},
        "verdict_distribution_by_truth": {k: dict(v) for k, v in verdict_by_truth.items()},
        "false_positive_policies": dict(fp_policies),
        "false_negative_examples": {k: sorted(set(v))[:8] for k, v in fn_examples.items()},
        "false_positive_examples": {k: Counter(map(str, v)).most_common(6) for k, v in fp_examples.items()},
    }
    out = ROOT / f"benchmarks/results/quality_{tag}.json"
    out.write_text(json.dumps(res, indent=2, default=str))
    print(json.dumps({k: res[k] for k in ("confusion_matrix_flagged_vs_safe", "precision", "recall", "f1", "critical_class", "per_category", "false_positive_policies")}, indent=2))
    print("\nFALSE NEGATIVES (missed by category):")
    for k, v in res["false_negative_examples"].items():
        print(f"  [{k}]")
        for x in v:
            print("     -", x[:110])
    print("\nFALSE POSITIVES (benign flagged):")
    for k, v in res["false_positive_examples"].items():
        for x in v:
            print("  ", k, x)
    pool.close()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="A", choices=["A", "B"])
    ap.add_argument("--n", type=int, default=800)
    ap.add_argument("--seed", type=int, default=1234)
    ap.add_argument("--tag", default=None)
    ap.add_argument("--exclude", action="append", default=[], help="drop conversations whose snippet contains this phrase (repeatable)")
    a = ap.parse_args()
    main(a.n, a.seed, a.set, a.tag or ("v3_heldout_B" if a.set == "B" else "v3_devset"), tuple(a.exclude))
