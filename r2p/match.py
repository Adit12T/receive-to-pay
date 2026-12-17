"""Deterministic 2-, 3- and 4-way matching.

Design rule: the LLM only EXTRACTS fields and EXPLAINS results.
This module DECIDES. It is pure Python with no I/O and no model calls,
so every decision is reproducible and unit-tested.

Definitions used (common AP practice):
  * Price is checked invoice vs PO.
  * Quantity is checked invoice vs RECEIPT (3-way) or vs ACCEPTED qty after
    incoming inspection (4-way). 2-way checks invoice qty vs PO qty.
  * Quantity is cumulative: qty already invoiced on earlier invoices counts.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .models import (
    BLOCKING_REASONS,
    CoC,
    Inspection,
    Invoice,
    LineResult,
    MatchResult,
    PurchaseOrder,
    Reason,
    Receipt,
    Status,
)


@dataclass(frozen=True)
class Policy:
    modes: dict[str, str]
    price_pct: float
    price_line_abs_cap: float
    qty_over_units: int
    total_rounding: float
    coc_required_for: tuple[str, ...]

    @classmethod
    def load(cls, path: str | Path = Path(__file__).resolve().parent.parent / "policy.toml") -> "Policy":
        raw = tomllib.loads(Path(path).read_text())
        return cls(
            modes=dict(raw["modes"]),
            price_pct=float(raw["price_tolerance"]["pct"]),
            price_line_abs_cap=float(raw["price_tolerance"]["line_abs_cap"]),
            qty_over_units=int(raw["quantity_tolerance"]["over_units"]),
            total_rounding=float(raw["totals"]["rounding"]),
            coc_required_for=tuple(raw["coc"]["required_for"]),
        )


@dataclass
class MatchContext:
    """Everything the system of record knows. Built from the database."""

    pos: dict[str, PurchaseOrder]
    receipts: list[Receipt] = field(default_factory=list)
    inspections: dict[str, Inspection] = field(default_factory=dict)  # by receipt_id
    cocs: list[CoC] = field(default_factory=list)
    # earlier invoices that were already processed: (supplier, invoice_number) -> total
    prior_invoices: dict[tuple[str, str], float] = field(default_factory=dict)
    # qty already invoiced per (po_number, line_no)
    prior_invoiced_qty: dict[tuple[str, int], int] = field(default_factory=dict)


def _norm(s: str) -> str:
    return " ".join(s.lower().replace(",", " ").replace(".", " ").split())


def price_within_tolerance(inv_price: float, po_price: float, qty: int, policy: Policy) -> bool:
    """Pass only if BOTH the % limit and the $ line cap hold ("lesser of" rule).
    Billing BELOW PO price always passes."""
    diff = inv_price - po_price
    if diff <= 1e-9:
        return True
    return diff / po_price <= policy.price_pct + 1e-12 and diff * qty <= policy.price_line_abs_cap + 1e-9


def match_invoice(inv: Invoice, ctx: MatchContext, policy: Policy) -> MatchResult:
    header_reasons: list[Reason] = []
    notes: list[str] = []

    # ---- header checks --------------------------------------------------
    po = ctx.pos.get(inv.po_number)
    if (_norm(inv.supplier_name), inv.invoice_number.strip().upper()) in {
        (_norm(s), n.upper()) for (s, n) in ctx.prior_invoices
    }:
        header_reasons.append(Reason.DUPLICATE_INVOICE)
        notes.append(f"Invoice {inv.invoice_number} from {inv.supplier_name} was already processed.")
    if po is None:
        header_reasons.append(Reason.PO_NOT_FOUND)
        notes.append(f"PO {inv.po_number} does not exist in the system of record.")
        return _finish(inv, header_reasons, [], {}, notes)
    if _norm(po.supplier_name) != _norm(inv.supplier_name):
        header_reasons.append(Reason.SUPPLIER_MISMATCH)
        notes.append(f"Invoice supplier '{inv.supplier_name}' is not the PO supplier '{po.supplier_name}'.")

    line_sum = round(sum(l.qty * l.unit_price for l in inv.lines), 2)
    if abs(line_sum - inv.subtotal) > policy.total_rounding:
        header_reasons.append(Reason.TOTAL_MISMATCH)
        notes.append(f"Line items add up to ${line_sum:,.2f} but subtotal says ${inv.subtotal:,.2f}.")

    # ---- line checks ------------------------------------------------------
    po_lines = {l.line_no: l for l in po.lines}
    results: list[LineResult] = []
    modes: dict[int, str] = {}
    for il in inv.lines:
        pl = po_lines.get(il.line_no)
        if pl is None or pl.part_no != il.part_no:
            results.append(LineResult(line_no=il.line_no, part_no=il.part_no, status=Status.HOLD,
                                      reasons=[Reason.LINE_NOT_ON_PO],
                                      notes=[f"Part {il.part_no} is not line {il.line_no} of PO {po.po_number}."]))
            continue
        mode = policy.modes[pl.category.value]
        modes[il.line_no] = mode
        reasons: list[Reason] = []
        lnotes: list[str] = []
        prior = ctx.prior_invoiced_qty.get((po.po_number, il.line_no), 0)
        cum = prior + il.qty

        # price: invoice vs PO
        if not price_within_tolerance(il.unit_price, pl.unit_price, il.qty, policy):
            reasons.append(Reason.PRICE_VARIANCE)
            lnotes.append(f"Unit price ${il.unit_price:,.2f} vs PO ${pl.unit_price:,.2f} "
                          f"(+{(il.unit_price / pl.unit_price - 1) * 100:.1f}%, "
                          f"${(il.unit_price - pl.unit_price) * il.qty:,.2f} on the line).")

        # quantity: never more than ordered
        if cum > pl.qty + policy.qty_over_units:
            reasons.append(Reason.QTY_EXCEEDS_PO)
            lnotes.append(f"Billed {cum} cumulative vs {pl.qty} ordered.")

        limit = pl.qty
        if mode in ("3-way", "4-way"):
            recs = [r for r in ctx.receipts if r.po_number == po.po_number and r.line_no == il.line_no]
            received = sum(r.qty_received for r in recs)
            if received == 0:
                reasons.append(Reason.NO_RECEIPT)
                lnotes.append("No goods receipt recorded for this line yet.")
                limit = 0
            else:
                limit = received
                if cum > received + policy.qty_over_units:
                    reasons.append(Reason.QTY_EXCEEDS_RECEIPT)
                    lnotes.append(f"Billed {cum} cumulative vs {received} received.")
                if mode == "4-way":
                    inspected = [r for r in recs if r.receipt_id in ctx.inspections]
                    accepted = sum(ctx.inspections[r.receipt_id].qty_accepted for r in inspected)
                    pending = sum(r.qty_received for r in recs if r.receipt_id not in ctx.inspections)
                    limit = accepted
                    if pending and cum > accepted + policy.qty_over_units:
                        # received but not inspected yet: that is NOT a rejection
                        reasons.append(Reason.INSPECTION_PENDING)
                        lnotes.append(f"{pending} received unit(s) are waiting for incoming inspection.")
                    elif cum > accepted + policy.qty_over_units and Reason.QTY_EXCEEDS_RECEIPT not in reasons:
                        reasons.append(Reason.QTY_EXCEEDS_ACCEPTED)
                        lnotes.append(f"Billed {cum} cumulative vs {accepted} accepted at incoming inspection "
                                      f"({received - accepted} rejected).")
            # certificate of conformance for regulated categories
            if pl.category.value in policy.coc_required_for and recs:
                lots = {r.lot_no for r in recs}
                cocs = [c for c in ctx.cocs if c.po_number == po.po_number and c.part_no == pl.part_no
                        and c.lot_no in lots]
                if not cocs:
                    reasons.append(Reason.COC_MISSING)
                    lnotes.append(f"No CoC on file for lot(s) {', '.join(sorted(lots))}.")
                elif any(c.revision != pl.revision for c in cocs):
                    bad = sorted({c.revision for c in cocs if c.revision != pl.revision})
                    reasons.append(Reason.COC_REV_MISMATCH)
                    lnotes.append(f"CoC certifies rev {', '.join(bad)} but PO requires rev {pl.revision}.")

        payable_qty = max(0, min(il.qty, limit - prior))
        unit = min(il.unit_price, pl.unit_price) if Reason.PRICE_VARIANCE in reasons else il.unit_price
        status = Status.PASS if not reasons else Status.HOLD
        results.append(LineResult(line_no=il.line_no, part_no=il.part_no, status=status, reasons=reasons,
                                  notes=lnotes, payable_qty=payable_qty,
                                  payable_amount=round(payable_qty * unit, 2)))

    return _finish(inv, header_reasons, results, modes, notes)


def _finish(inv: Invoice, header: list[Reason], lines: list[LineResult], modes: dict[int, str],
            notes: list[str]) -> MatchResult:
    all_reasons = list(dict.fromkeys(header + [r for l in lines for r in l.reasons]))
    if any(r in BLOCKING_REASONS for r in all_reasons):
        status = Status.BLOCK
    elif all_reasons:
        status = Status.HOLD
    else:
        status = Status.PASS
    payable = 0.0 if status is Status.BLOCK else round(sum(l.payable_amount for l in lines), 2)
    # Header problems (e.g. wrong subtotal) mean nothing pays until a human approves.
    payable_now = payable if status is Status.PASS else 0.0
    explanation = " ".join(notes + [f"Line {l.line_no}: {n}" for l in lines for n in l.notes]) or \
        "All lines match PO, receipt and inspection within policy."
    return MatchResult(
        invoice_number=inv.invoice_number, po_number=inv.po_number, supplier_name=inv.supplier_name,
        mode_by_line=modes, status=status, reasons=all_reasons, lines=lines, invoice_total=inv.total,
        payable_total=payable_now, held_amount=round(inv.total - payable_now, 2), explanation=explanation,
    )
