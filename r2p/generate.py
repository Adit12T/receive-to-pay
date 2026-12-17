"""Synthetic data generator.

Creates a fictional supplier base, purchase orders, goods receipts, incoming
inspections, and the supplier documents that arrive in an AP inbox
(invoices, packing slips, Certificates of Conformance) as PDF files.

Every invoice is labelled with the decision a correct AP process SHOULD reach
(expected status + expected reason codes). Labels come from the injected
scenario, not from the matcher, so the eval measures the matcher honestly.

Usage:  python -m r2p.generate --sets 200 --seed 7
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
from datetime import date, timedelta
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from .models import (CoC, Category, Inspection, Invoice, InvoiceLine, POLine, PurchaseOrder, Reason,
                     Receipt)
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "generated"
BANNER = "SYNTHETIC DATA - fictional company, suppliers and parts"

SUPPLIERS = [
    ("SUP-01", "SYN Castings Co."),
    ("SUP-02", "SYN Magnetic Bearings Ltd."),
    ("SUP-03", "SYN Heat Exchanger Works"),
    ("SUP-04", "SYN Pipe & Spool Inc."),
    ("SUP-05", "SYN Fastener Supply"),
    ("SUP-06", "SYN Harness Assembly LLC"),
    ("SUP-07", "SYN Calibration Services"),
    ("SUP-08", "SYN Precision Machining"),
]

# part_no, description, revision, category, base price, supplier_id
CATALOG = [
    ("IMP-1001", "Compressor impeller, AM titanium", "C", Category.CRITICAL, 18_500.00, "SUP-01"),
    ("VOL-1002", "Compressor volute casting", "B", Category.CRITICAL, 9_200.00, "SUP-01"),
    ("AMB-2001", "Active magnetic bearing controller", "D", Category.CRITICAL, 14_750.00, "SUP-02"),
    ("AMB-2002", "Bearing position sensor set", "A", Category.CRITICAL, 2_340.00, "SUP-02"),
    ("HXC-3001", "Printed-circuit heat exchanger core", "B", Category.CRITICAL, 42_000.00, "SUP-03"),
    ("HXC-3002", "Gas cooler header assembly", "A", Category.STANDARD, 6_800.00, "SUP-03"),
    ("SPL-4001", "316L pipe spool, 4 in", "A", Category.STANDARD, 1_150.00, "SUP-04"),
    ("SPL-4002", "Flange gasket kit", "C", Category.STANDARD, 85.00, "SUP-04"),
    ("FST-5001", "A286 fastener kit", "B", Category.STANDARD, 140.00, "SUP-05"),
    ("FST-5002", "Torque-stripe bolt set", "A", Category.STANDARD, 62.50, "SUP-05"),
    ("HRN-6001", "Controls cabinet harness", "E", Category.STANDARD, 2_900.00, "SUP-06"),
    ("CAL-7001", "Pressure transducer calibration", "-", Category.SERVICE, 450.00, "SUP-07"),
    ("CAL-7002", "Torque tool calibration", "-", Category.SERVICE, 220.00, "SUP-07"),
    ("MCH-8001", "5-axis machining, rotor shaft", "-", Category.SERVICE, 3_600.00, "SUP-08"),
]

# scenario name -> weight. ~55 % clean, the rest one injected problem each.
SCENARIOS = {
    "clean": 40, "clean_partial_receipt": 8, "price_within_tolerance": 7,
    "price_over_tolerance": 6, "billed_more_than_received": 6, "no_receipt": 4,
    "failed_inspection": 5, "coc_missing": 4, "coc_rev_mismatch": 4, "total_mismatch": 4,
    "line_not_on_po": 3, "unknown_po": 3, "supplier_mismatch": 3, "duplicate_invoice": 3,
    "service_billed_over_po": 3, "inspection_pending": 3,
}


def _q(n: float) -> float:
    return round(n + 1e-9, 2)


def build(n_sets: int = 200, seed: int = 7, out: Path = OUT) -> dict:
    # Seeded RNG for reproducible synthetic data (not used for security).
    rng = random.Random(seed)  # nosec B311
    if out.exists():
        shutil.rmtree(out)
    (out / "docs").mkdir(parents=True)
    store = Store(out / "r2p.db", reset=True)
    labels: list[dict] = []
    names = dict(SUPPLIERS)
    by_supplier: dict[str, list] = {}
    for item in CATALOG:
        by_supplier.setdefault(item[5], []).append(item)

    start = date(2026, 6, 1)
    inv_seq, po_seq, rc_seq, coc_seq = 50_000, 4_500_000, 1, 1
    scen_names, weights = zip(*SCENARIOS.items())
    order = 0  # processing order for the AP inbox

    for _ in range(n_sets):
        scen = rng.choices(scen_names, weights)[0]
        # pick a supplier whose catalogue supports the scenario
        need = {"failed_inspection": Category.CRITICAL, "inspection_pending": Category.CRITICAL, "coc_missing": Category.CRITICAL,
                "coc_rev_mismatch": Category.CRITICAL, "no_receipt": Category.STANDARD,
                "billed_more_than_received": Category.STANDARD,
                "service_billed_over_po": Category.SERVICE,
                "clean_partial_receipt": Category.STANDARD}.get(scen)
        sup_ids = [s for s, items in by_supplier.items() if need is None or any(i[3] == need for i in items)]
        sid = rng.choice(sup_ids)
        items = by_supplier[sid]
        if need:
            target = rng.choice([i for i in items if i[3] == need])
            others = [i for i in items if i is not target]
            chosen = [target] + rng.sample(others, k=min(len(others), rng.randint(0, 1)))
        else:
            chosen = rng.sample(items, k=rng.randint(1, min(3, len(items))))

        po_seq += 1
        po_no = f"PO-{po_seq}"
        odate = start + timedelta(days=rng.randint(0, 150))
        lines = []
        for ln, it in enumerate(chosen, start=1):
            qty = rng.randint(2, 6) if it[4] > 5000 else rng.randint(8, 60)
            price = _q(it[4] * rng.uniform(0.95, 1.05))
            lines.append(POLine(line_no=ln, part_no=it[0], description=it[1], revision=it[2],
                                category=it[3], qty=qty, unit_price=price))
        po = PurchaseOrder(po_number=po_no, supplier_id=sid, supplier_name=names[sid], order_date=odate,
                           lines=lines)
        store.add_po(po)

        target_line = lines[0]
        bill_qty: dict[int, int] = {}
        coc_docs = []
        for l in lines:
            received = l.qty
            if l.category is Category.SERVICE:
                over = scen == "service_billed_over_po" and l is target_line
                bill_qty[l.line_no] = l.qty + (rng.randint(1, 3) if over else 0)
                continue
            if scen == "no_receipt" and l is target_line:
                bill_qty[l.line_no] = l.qty
                continue
            if scen in ("clean_partial_receipt", "billed_more_than_received") and l is target_line:
                received = max(1, l.qty - rng.randint(3, 5))
            rc_id = f"GR-{rc_seq:06d}"
            rc_seq += 1
            lot = f"LOT-{rng.randint(10000, 99999)}"
            store.add_receipt(Receipt(receipt_id=rc_id, po_number=po_no, line_no=l.line_no,
                                      qty_received=received, lot_no=lot,
                                      received_date=odate + timedelta(days=rng.randint(10, 40))))
            accepted = received
            if scen == "failed_inspection" and l is target_line:
                accepted = received - rng.randint(1, min(2, received - 1)) if received > 1 else 0
            if l.category is Category.CRITICAL:
                if not (scen == "inspection_pending" and l is target_line):
                    store.add_inspection(Inspection(receipt_id=rc_id, qty_accepted=accepted,
                                                    qty_rejected=received - accepted))
                if not (scen == "coc_missing" and l is target_line):
                    rev = l.revision
                    if scen == "coc_rev_mismatch" and l is target_line:
                        rev = chr(ord(l.revision) - 1) if l.revision > "A" else "B"
                    coc = CoC(coc_number=f"COC-{coc_seq:05d}", supplier_name=po.supplier_name, po_number=po_no,
                              part_no=l.part_no, revision=rev, lot_no=lot,
                              spec=rng.choice(["AMS 4928", "ASME B31.3", "AS9100 D", "ASTM A312"]),
                              qty=received)
                    coc_seq += 1
                    coc_docs.append(coc)
            bill = received
            if scen == "billed_more_than_received" and l is target_line:
                bill = min(received + 2, l.qty)  # more than received, never more than ordered
            if scen == "failed_inspection" and l is target_line:
                bill = received  # supplier bills everything shipped, incl. rejected parts
            bill_qty[l.line_no] = bill
            # packing slip for every physical receipt
            _packing_slip_pdf(out, po, l, received, lot, rng)

        if scen == "duplicate_invoice":  # first, legitimate invoice bills half the qty
            bill_qty = {k: max(1, v // 2) for k, v in bill_qty.items()}

        for c in coc_docs:
            path = _coc_pdf(out, c, rng)
            order += 1
            labels.append({"order": order, "doc": path.name, "type": "coc", "truth": c.model_dump(mode="json"),
                           "scenario": scen})

        # ---- invoice ---------------------------------------------------------
        inv_lines = []
        for l in lines:
            price = l.unit_price
            if scen == "price_within_tolerance" and l is target_line:
                # +1 % but capped so the line variance stays under $200
                price = _q(l.unit_price + min(l.unit_price * 0.01, 150 / bill_qty[l.line_no]))
            if scen == "price_over_tolerance" and l is target_line:
                price = _q(l.unit_price * rng.uniform(1.06, 1.12))
            q = bill_qty[l.line_no]
            inv_lines.append(InvoiceLine(line_no=l.line_no, part_no=l.part_no, qty=q, unit_price=price,
                                         amount=_q(q * price)))
        if scen == "line_not_on_po":
            extra = rng.choice([c for c in CATALOG if c[0] not in {l.part_no for l in lines}])
            inv_lines.append(InvoiceLine(line_no=len(lines) + 1, part_no=extra[0], qty=2, unit_price=extra[4],
                                         amount=_q(2 * extra[4])))
        subtotal = _q(sum(l.amount for l in inv_lines))
        if scen == "total_mismatch":
            subtotal = _q(subtotal + rng.choice([100, 250, 1000, 10]))
        inv_seq += rng.randint(1, 9)
        supplier_on_invoice = po.supplier_name
        po_on_invoice = po_no
        if scen == "supplier_mismatch":
            supplier_on_invoice = rng.choice([n for s, n in SUPPLIERS if s != sid])
        if scen == "unknown_po":
            po_on_invoice = f"PO-{po_seq + 900_000}"
        inv = Invoice(invoice_number=f"INV-{inv_seq}", supplier_name=supplier_on_invoice, po_number=po_on_invoice,
                      invoice_date=odate + timedelta(days=rng.randint(30, 50)), lines=inv_lines,
                      subtotal=subtotal, total=subtotal)

        expected = {
            "clean": [], "clean_partial_receipt": [], "price_within_tolerance": [],
            "price_over_tolerance": [Reason.PRICE_VARIANCE], "billed_more_than_received": [Reason.QTY_EXCEEDS_RECEIPT],
            "no_receipt": [Reason.NO_RECEIPT], "failed_inspection": [Reason.QTY_EXCEEDS_ACCEPTED],
            "coc_missing": [Reason.COC_MISSING], "coc_rev_mismatch": [Reason.COC_REV_MISMATCH],
            "total_mismatch": [Reason.TOTAL_MISMATCH], "line_not_on_po": [Reason.LINE_NOT_ON_PO],
            "unknown_po": [Reason.PO_NOT_FOUND], "supplier_mismatch": [Reason.SUPPLIER_MISMATCH],
            "duplicate_invoice": [], "service_billed_over_po": [Reason.QTY_EXCEEDS_PO],
            "inspection_pending": [Reason.INSPECTION_PENDING],
        }[scen]
        exp_status = "BLOCK" if scen in ("unknown_po", "supplier_mismatch") else ("HOLD" if expected else "PASS")
        path = _invoice_pdf(out, inv, rng)
        order += 1
        labels.append({"order": order, "doc": path.name, "type": "invoice", "truth": inv.model_dump(mode="json"),
                       "scenario": "clean_partial_billing" if scen == "duplicate_invoice" else scen,
                       "expected_status": exp_status, "expected_reasons": [r.value for r in expected]})
        if scen == "duplicate_invoice":  # the same invoice arrives a second time
            dup = inv.model_copy()
            path2 = _invoice_pdf(out, dup, rng, suffix="_resent")
            order += 1
            labels.append({"order": order, "doc": path2.name, "type": "invoice", "truth": dup.model_dump(mode="json"),
                           "scenario": "duplicate_invoice", "expected_status": "BLOCK",
                           "expected_reasons": [Reason.DUPLICATE_INVOICE.value]})

    labels.sort(key=lambda r: r["order"])
    with open(out / "labels.jsonl", "w") as f:
        for row in labels:
            f.write(json.dumps(row) + "\n")
    store.close()
    meta = {"seed": seed, "sets": n_sets, "documents": len(labels),
            "invoices": sum(1 for r in labels if r["type"] == "invoice"),
            "cocs": sum(1 for r in labels if r["type"] == "coc")}
    (out / "meta.json").write_text(json.dumps(meta, indent=2))
    return meta


# ------------------------------------------------------------------ PDF rendering
def _header(c: canvas.Canvas, title: str, supplier: str):
    c.setFont("Helvetica-Oblique", 7)
    c.drawString(40, 770, BANNER)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, 740, supplier)
    c.setFont("Helvetica-Bold", 13)
    c.drawRightString(570, 740, title)


def _invoice_pdf(out: Path, inv: Invoice, rng: random.Random, suffix: str = "") -> Path:
    path = out / "docs" / f"{inv.invoice_number}{suffix}.pdf"
    c = canvas.Canvas(str(path), pagesize=letter)
    layout = rng.choice(["A", "B"])  # two supplier layouts
    _header(c, "INVOICE", inv.supplier_name)
    c.setFont("Helvetica", 10)
    if layout == "A":
        c.drawString(40, 710, f"Invoice No: {inv.invoice_number}")
        c.drawString(40, 696, f"Invoice Date: {inv.invoice_date.isoformat()}")
        c.drawString(40, 682, f"Customer PO: {inv.po_number}")
        c.drawString(40, 668, "Bill To: Fictional Thermal Co., Accounts Payable")
        y = 640
        c.drawString(40, y, "Line | Part Number | Qty | Unit Price | Amount")
        for l in inv.lines:
            y -= 16
            c.drawString(40, y, f"{l.line_no} | {l.part_no} | {l.qty} | ${l.unit_price:,.2f} | ${l.amount:,.2f}")
    else:
        c.drawString(330, 710, f"INVOICE #  {inv.invoice_number}")
        c.drawString(330, 696, f"DATE  {inv.invoice_date.strftime('%m/%d/%Y')}")
        c.drawString(330, 682, f"PO REF  {inv.po_number}")
        y = 640
        c.drawString(40, y, "ITEM  PO-LINE  PART  QUANTITY  PRICE EACH  EXTENDED")
        for i, l in enumerate(inv.lines, start=1):
            y -= 16
            c.drawString(40, y, f"{i}  L{l.line_no}  {l.part_no}  {l.qty} EA  {l.unit_price:,.2f}  {l.amount:,.2f}")
    y -= 30
    c.drawString(380, y, f"Subtotal: ${inv.subtotal:,.2f}")
    c.drawString(380, y - 14, "Tax: $0.00")
    c.setFont("Helvetica-Bold", 10)
    c.drawString(380, y - 28, f"Total Due: ${inv.total:,.2f}")
    c.save()
    return path


def _coc_pdf(out: Path, coc: CoC, rng: random.Random) -> Path:
    path = out / "docs" / f"{coc.coc_number}.pdf"
    c = canvas.Canvas(str(path), pagesize=letter)
    _header(c, "CERTIFICATE OF CONFORMANCE", coc.supplier_name)
    c.setFont("Helvetica", 10)
    rows = [("Certificate No", coc.coc_number), ("Customer PO", coc.po_number), ("Part Number", coc.part_no),
            ("Revision", coc.revision), ("Lot / Heat No", coc.lot_no), ("Specification", coc.spec),
            ("Quantity", str(coc.qty))]
    y = 700
    for k, v in rows:
        c.drawString(40, y, f"{k}: {v}")
        y -= 16
    c.drawString(40, y - 20, "We certify the items above conform to the purchase order and specification.")
    c.drawString(40, y - 50, "Quality Manager signature: ____________  (synthetic)")
    c.save()
    return path


def _packing_slip_pdf(out: Path, po: PurchaseOrder, line: POLine, shipped: int, lot: str,
                      rng: random.Random) -> Path:
    path = out / "docs" / f"PS-{po.po_number}-{line.line_no}.pdf"
    c = canvas.Canvas(str(path), pagesize=letter)
    _header(c, "PACKING SLIP", po.supplier_name)
    c.setFont("Helvetica", 10)
    c.drawString(40, 710, f"Customer PO: {po.po_number}")
    c.drawString(40, 694, f"PO Line: {line.line_no}")
    c.drawString(40, 678, f"Part Number: {line.part_no}  Rev {line.revision}")
    c.drawString(40, 662, f"Qty Shipped: {shipped}")
    c.drawString(40, 646, f"Lot / Heat No: {lot}")
    c.save()
    return path


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sets", type=int, default=200)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    print(json.dumps(build(a.sets, a.seed), indent=2))
