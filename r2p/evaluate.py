"""End-to-end evaluation on the labelled synthetic inbox.

Runs every document through the real pipeline (extract -> match -> record), in
arrival order, then compares with the labels written by the generator.

Metrics
  * field-level extraction accuracy (invoices and CoCs)
  * decision accuracy (PASS / HOLD / BLOCK)
  * per-reason precision / recall
  * false-auto-approve rate: share of invoices that SHOULD be stopped but were PASSED.
    This is the number a controller cares about most.
  * straight-through rate: share of invoices cleared with no human touch
  * latency per document

Usage: python -m r2p.evaluate [--extractor template|ollama]
"""
from __future__ import annotations

import argparse
import json
import platform
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .extract import get_extractor
from .generate import OUT, build
from .match import Policy
from .pipeline import process
from .store import Store

ROOT = Path(__file__).resolve().parent.parent


def _flatten(d, prefix=""):
    out = {}
    if isinstance(d, dict):
        for k, v in d.items():
            out.update(_flatten(v, f"{prefix}{k}."))
    elif isinstance(d, list):
        for i, v in enumerate(d):
            out.update(_flatten(v, f"{prefix}{i}."))
    else:
        out[prefix[:-1]] = d
    return out


def run(extractor_name: str = "template", data_dir: Path = OUT, write: bool = True) -> dict:
    if not (data_dir / "labels.jsonl").exists():
        build(out=data_dir)
    labels = [json.loads(l) for l in (data_dir / "labels.jsonl").read_text().splitlines()]
    store = Store(data_dir / "r2p.db")
    store.reset_ap_tables()
    extractor = get_extractor(extractor_name)
    policy = Policy.load()

    field_hits, field_total = Counter(), Counter()
    status_pairs, latencies = [], []
    reason_tp, reason_fp, reason_fn = Counter(), Counter(), Counter()
    failures = []
    by_scenario = defaultdict(lambda: [0, 0])

    for row in labels:
        out = process(data_dir / "docs" / row["doc"], store, extractor, policy)
        latencies.append(out.extraction.seconds)
        truth = _flatten(row["truth"])
        got = _flatten(json.loads(out.extraction.data.model_dump_json())) if out.extraction.data else {}
        for k, v in truth.items():
            field_total[row["type"]] += 1
            field_hits[row["type"]] += int(str(got.get(k)) == str(v))
        if row["type"] != "invoice":
            continue
        pred_status = out.result.status.value if out.result else "HOLD"  # extraction failure -> human
        pred_reasons = {r.value for r in out.result.reasons} if out.result else {"EXTRACTION_FAILED"}
        exp_reasons = set(row["expected_reasons"])
        status_pairs.append((row["expected_status"], pred_status))
        ok = pred_status == row["expected_status"] and pred_reasons == exp_reasons
        by_scenario[row["scenario"]][0] += int(ok)
        by_scenario[row["scenario"]][1] += 1
        for r in pred_reasons & exp_reasons:
            reason_tp[r] += 1
        for r in pred_reasons - exp_reasons:
            reason_fp[r] += 1
        for r in exp_reasons - pred_reasons:
            reason_fn[r] += 1
        if not ok:
            failures.append({"doc": row["doc"], "scenario": row["scenario"], "expected": row["expected_status"],
                             "expected_reasons": sorted(exp_reasons), "got": pred_status,
                             "got_reasons": sorted(pred_reasons)})
    store.close()

    n = len(status_pairs)
    should_stop = [p for p in status_pairs if p[0] != "PASS"]
    metrics = {
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "extractor": extractor_name,
        "python": platform.python_version(),
        "documents": len(labels),
        "invoices": n,
        "field_accuracy": {t: round(field_hits[t] / field_total[t], 4) for t in field_total},
        "decision_accuracy": round(sum(e == p for e, p in status_pairs) / n, 4),
        "false_auto_approve_rate": round(sum(p == "PASS" for _, p in should_stop) / max(1, len(should_stop)), 4),
        "false_hold_rate": round(sum(p != "PASS" for e, p in status_pairs if e == "PASS") /
                                 max(1, sum(e == "PASS" for e, _ in status_pairs)), 4),
        "straight_through_rate": round(sum(p == "PASS" for _, p in status_pairs) / n, 4),
        "latency_ms_p50": round(statistics.median(latencies) * 1000, 1),
        "latency_ms_p95": round(sorted(latencies)[int(0.95 * (len(latencies) - 1))] * 1000, 1),
        "per_reason": {r: {"precision": round(reason_tp[r] / max(1, reason_tp[r] + reason_fp[r]), 3),
                           "recall": round(reason_tp[r] / max(1, reason_tp[r] + reason_fn[r]), 3),
                           "support": reason_tp[r] + reason_fn[r]}
                       for r in sorted(set(reason_tp) | set(reason_fp) | set(reason_fn))},
        "per_scenario_exact": {s: f"{a}/{b}" for s, (a, b) in sorted(by_scenario.items())},
        "confusion": dict(Counter(f"{e}->{p}" for e, p in status_pairs)),
        "failures": failures[:25],
    }
    if write:
        (ROOT / "eval").mkdir(exist_ok=True)
        (ROOT / "eval" / f"results_{extractor_name}.json").write_text(json.dumps(metrics, indent=2))
        (ROOT / "eval" / f"results_{extractor_name}.md").write_text(to_markdown(metrics))
    return metrics


def to_markdown(m: dict) -> str:
    rows = "\n".join(f"| {r} | {v['precision']:.3f} | {v['recall']:.3f} | {v['support']} |"
                     for r, v in m["per_reason"].items())
    scen = "\n".join(f"| {s} | {v} |" for s, v in m["per_scenario_exact"].items())
    fails = "\n".join(f"- `{f['doc']}` ({f['scenario']}): expected {f['expected']} {f['expected_reasons']}, "
                      f"got {f['got']} {f['got_reasons']}" for f in m["failures"]) or "- none"
    fa = ", ".join(f"{k}: {v:.1%}" for k, v in m["field_accuracy"].items())
    return f"""# Eval results ({m['extractor']} extractor)

Run: {m['run_at']} | {m['documents']} documents | {m['invoices']} invoices | synthetic data (see `r2p/generate.py`)

| Metric | Value |
|---|---|
| Field extraction accuracy | {fa} |
| Decision accuracy (PASS/HOLD/BLOCK) | {m['decision_accuracy']:.1%} |
| **False auto-approve rate** | **{m['false_auto_approve_rate']:.1%}** |
| False hold rate | {m['false_hold_rate']:.1%} |
| Straight-through (no-touch) rate | {m['straight_through_rate']:.1%} |
| Latency per document p50 / p95 | {m['latency_ms_p50']} ms / {m['latency_ms_p95']} ms |

## Per reason code

| Reason | Precision | Recall | Support |
|---|---|---|---|
{rows}

## Exact match by scenario (status AND reason set)

| Scenario | Correct |
|---|---|
{scen}

## Failures (first 25)

{fails}
"""


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--extractor", default="template", choices=["template", "ollama"])
    a = ap.parse_args()
    m = run(a.extractor)
    print(to_markdown(m))
