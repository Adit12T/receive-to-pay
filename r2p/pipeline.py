"""One entry point: a document arrives -> extract -> (match) -> record -> queue."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .extract import Extraction
from .match import Policy, match_invoice
from .models import CoC, Invoice, MatchResult, PackingSlip, Reason, Status
from .store import Store


@dataclass
class Outcome:
    extraction: Extraction
    result: MatchResult | None = None
    dock_check: list[str] | None = None


def process(path: str | Path, store: Store, extractor, policy: Policy) -> Outcome:
    ex = extractor.extract(path)
    name = Path(path).name
    if ex.data is None:
        store.log("intake-agent", "EXTRACTION_FAILED", name, ex.error)
        if ex.doc_type == "invoice":  # never drop an invoice: send it to a person
            store.db.execute(
                "INSERT INTO exception_queue (invoice_number, supplier_name, po_number, status, reasons,"
                " held_amount, explanation) VALUES (?,?,?,?,?,?,?)",
                (name, "", "", Status.HOLD.value, Reason.EXTRACTION_FAILED.value, 0.0,
                 f"Could not read the document automatically: {ex.error}"))
            store.db.commit()
        return Outcome(ex)
    if isinstance(ex.data, CoC):
        store.add_coc(ex.data, source_doc=name)
        store.db.commit()
        return Outcome(ex)
    if isinstance(ex.data, PackingSlip):
        return Outcome(ex, dock_check=dock_check(ex.data, store))
    if isinstance(ex.data, Invoice):
        inv: Invoice = ex.data
        res = match_invoice(inv, store.context(), policy)
        store.record_invoice(res, {l.line_no: l.qty for l in inv.lines}, source_doc=name)
        return Outcome(ex, result=res)
    return Outcome(ex)


def dock_check(slip: PackingSlip, store: Store) -> list[str]:
    """Compare a packing slip with the PO at the dock, before the invoice arrives."""
    ctx = store.context()
    po = ctx.pos.get(slip.po_number)
    if po is None:
        return [f"PO {slip.po_number} not found - quarantine the shipment."]
    issues = []
    lines = {l.line_no: l for l in po.lines}
    for s in slip.lines:
        pl = lines.get(s["line_no"])
        if pl is None or pl.part_no != s["part_no"]:
            issues.append(f"Line {s['line_no']}: part {s['part_no']} is not on the PO.")
            continue
        if s.get("revision") and s["revision"] != pl.revision:
            issues.append(f"Line {s['line_no']}: shipped rev {s['revision']}, PO requires rev {pl.revision}.")
        if s["qty"] < pl.qty:
            issues.append(f"Line {s['line_no']}: short shipment, {s['qty']} of {pl.qty} (partial delivery).")
        if s["qty"] > pl.qty:
            issues.append(f"Line {s['line_no']}: over shipment, {s['qty']} vs {pl.qty} ordered.")
    return issues or ["Packing slip matches the PO."]
