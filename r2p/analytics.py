"""AP analytics for the UI: money protected, supplier scorecard, invoice flow, and a policy what-if simulator.

The simulator re-runs the SAME deterministic matcher over the labelled synthetic inbox with different
tolerances. "Should stop" means the controller's standard (the labels, written for the default policy)
says the invoice needs a person. Looser tolerances raise straight-through but let some of those pass
(false auto-approve). Tighter tolerances stop clean invoices (false holds = AP rework).
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pandas as pd

from .match import MatchContext, Policy, match_invoice
from .models import CoC, Invoice, MatchResult, Status
from .store import Store


def results_frame(store: Store) -> pd.DataFrame:
    cols, rows = store.query("SELECT invoice_number, supplier_name, po_number, total, status, reasons, result "
                             "FROM invoices")
    df = pd.DataFrame(rows, columns=cols)
    if df.empty:
        return df
    proven = []
    for raw, status, total in zip(df.result, df.status, df.total):
        if status == Status.BLOCK.value:
            proven.append(0.0)
        else:
            res = MatchResult.model_validate(json.loads(raw))
            proven.append(sum(l.payable_amount for l in res.lines))
    df["proven_payable"] = proven
    # money the rules stopped from going out: billed minus what PO / receipt / inspection prove
    df["overpayment_prevented"] = (df.total - df.proven_payable).clip(lower=0).where(df.status != "PASS", 0.0)
    return df.drop(columns="result")


def supplier_scorecard(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    g = df.groupby("supplier_name")
    out = pd.DataFrame({
        "invoices": g.size(),
        "straight_through": g.apply(lambda x: (x.status == "PASS").mean(), include_groups=False),
        "exceptions": g.apply(lambda x: (x.status != "PASS").sum(), include_groups=False),
        "dollars_held": g.apply(lambda x: x.loc[x.status != "PASS", "total"].sum(), include_groups=False),
        "overpayment_prevented": g.overpayment_prevented.sum(),
        "top_reason": g.reasons.agg(lambda r: (r[r != ""].str.split(",").explode().mode().iat[0]
                                               if (r != "").any() else "—")),
    })
    return out.sort_values("straight_through").reset_index()


FLOW_NAMES = {Status.PASS: "Auto-cleared", Status.HOLD: "Hold for review", Status.BLOCK: "Blocked"}


def flow_links(df: pd.DataFrame) -> tuple[list[str], list[int], list[int], list[float]]:
    """Sankey links: Inbox -> PASS/HOLD/BLOCK -> primary reason, weighted by invoice dollars."""
    labels = ["Invoices in"]
    idx = {}

    def node(name):
        if name not in idx:
            idx[name] = len(labels)
            labels.append(name)
        return idx[name]

    src, dst, val = [], [], []
    for status, sub in df.groupby("status"):
        s = node(FLOW_NAMES[Status(status)])
        src.append(0), dst.append(s), val.append(float(sub.total.sum()))
        if status != "PASS":
            first = sub.reasons.str.split(",").str[0]
            for reason, amt in sub.groupby(first).total.sum().items():
                src.append(s), dst.append(node(reason.replace("_", " ").title())), val.append(float(amt))
    return labels, src, dst, val


# ------------------------------------------------------------------ what-if simulator
def load_inbox(data_dir: Path) -> tuple[list[dict], MatchContext]:
    labels = [json.loads(l) for l in (data_dir / "labels.jsonl").read_text().splitlines()]
    base = Store(data_dir / "r2p.db").context()
    base.cocs = [CoC.model_validate(r["truth"]) for r in labels if r["type"] == "coc"]
    base.prior_invoices, base.prior_invoiced_qty = {}, {}
    return [r for r in labels if r["type"] == "invoice"], base


def simulate(policy: Policy, invoices: list[dict], base: MatchContext) -> dict:
    ctx = MatchContext(pos=base.pos, receipts=base.receipts, inspections=base.inspections, cocs=base.cocs,
                       prior_invoices={}, prior_invoiced_qty={})
    n = fa = fh = passed = 0
    fa_dollars = 0.0
    for row in invoices:
        inv = Invoice.model_validate(row["truth"])
        r = match_invoice(inv, ctx, policy)
        should_stop = row["expected_status"] != "PASS"
        n += 1
        passed += r.status is Status.PASS
        if should_stop and r.status is Status.PASS:
            fa += 1
            fa_dollars += inv.total
        if not should_stop and r.status is not Status.PASS:
            fh += 1
        ctx.prior_invoices[(inv.supplier_name, inv.invoice_number)] = inv.total
        if r.status is not Status.BLOCK:
            for l in inv.lines:
                key = (inv.po_number, l.line_no)
                ctx.prior_invoiced_qty[key] = ctx.prior_invoiced_qty.get(key, 0) + l.qty
    stops = sum(r["expected_status"] != "PASS" for r in invoices)
    return {"straight_through": passed / n, "false_auto_approve": fa / max(1, stops),
            "false_auto_approve_dollars": fa_dollars, "false_holds": fh, "invoices": n}


def sweep(base_policy: Policy, invoices: list[dict], ctx: MatchContext,
          pcts=(0.0, 0.005, 0.01, 0.02, 0.03, 0.05, 0.08, 0.10, 0.12, 0.15)) -> pd.DataFrame:
    rows = []
    for p in pcts:
        m = simulate(replace(base_policy, price_pct=p, price_line_abs_cap=1e12), invoices, ctx)
        rows.append({"price_tolerance": p, **m})
    return pd.DataFrame(rows)
