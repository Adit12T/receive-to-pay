from datetime import date

import pytest

from r2p.match import MatchContext, Policy, match_invoice, price_within_tolerance
from r2p.models import (CoC, Category, Inspection, Invoice, InvoiceLine, POLine, PurchaseOrder, Reason,
                        Receipt, Status)

POLICY = Policy.load()


def po(category=Category.STANDARD, qty=10, price=100.0, rev="A"):
    return PurchaseOrder(po_number="PO-1", supplier_id="S1", supplier_name="SYN Test Co.", order_date=date(2026, 1, 1),
                         lines=[POLine(line_no=1, part_no="P-1", description="x", revision=rev, category=category,
                                       qty=qty, unit_price=price)])


def inv(qty=10, price=100.0, number="INV-1", supplier="SYN Test Co.", po_no="PO-1", subtotal=None):
    amt = round(qty * price, 2)
    return Invoice(invoice_number=number, supplier_name=supplier, po_number=po_no, invoice_date=date(2026, 2, 1),
                   lines=[InvoiceLine(line_no=1, part_no="P-1", qty=qty, unit_price=price, amount=amt)],
                   subtotal=amt if subtotal is None else subtotal, total=amt if subtotal is None else subtotal)


def ctx(p, received=None, accepted=None, coc_rev=None, **kw):
    receipts, insp, cocs = [], {}, []
    if received is not None:
        receipts = [Receipt(receipt_id="GR-1", po_number="PO-1", line_no=1, qty_received=received, lot_no="LOT-1",
                            received_date=date(2026, 1, 20))]
        if accepted is not None:
            insp = {"GR-1": Inspection(receipt_id="GR-1", qty_accepted=accepted, qty_rejected=received - accepted)}
    if coc_rev is not None:
        cocs = [CoC(coc_number="COC-1", supplier_name="SYN Test Co.", po_number="PO-1", part_no="P-1",
                    revision=coc_rev, lot_no="LOT-1", spec="S", qty=received or 0)]
    return MatchContext(pos={"PO-1": p}, receipts=receipts, inspections=insp, cocs=cocs, **kw)


# ---- price tolerance: "lesser of 2 % or $200 per line" ----
@pytest.mark.parametrize("inv_price,qty,ok", [
    (100.00, 10, True),      # exact
    (95.00, 10, True),       # under PO price always passes
    (102.00, 10, True),      # +2 %, $20 on the line
    (102.01, 10, False),     # just over 2 %
    (101.50, 200, False),    # +1.5 % but $300 on the line -> over the $ cap
])
def test_price_tolerance(inv_price, qty, ok):
    assert price_within_tolerance(inv_price, 100.0, qty, POLICY) is ok


def test_three_way_clean_pass():
    r = match_invoice(inv(), ctx(po(), received=10), POLICY)
    assert r.status is Status.PASS and r.payable_total == 1000.0 and r.held_amount == 0


def test_three_way_partial_receipt_partial_bill_passes():
    r = match_invoice(inv(qty=6), ctx(po(), received=6), POLICY)
    assert r.status is Status.PASS


def test_three_way_billed_more_than_received_holds_and_pays_nothing_yet():
    r = match_invoice(inv(qty=10), ctx(po(), received=7), POLICY)
    assert r.status is Status.HOLD and r.reasons == [Reason.QTY_EXCEEDS_RECEIPT]
    assert r.payable_total == 0 and r.lines[0].payable_qty == 7  # suggested partial pay after review


def test_no_receipt_holds():
    r = match_invoice(inv(), ctx(po()), POLICY)
    assert Reason.NO_RECEIPT in r.reasons


def test_two_way_service_needs_no_receipt():
    r = match_invoice(inv(), ctx(po(Category.SERVICE)), POLICY)
    assert r.status is Status.PASS and r.mode_by_line == {1: "2-way"}


def test_two_way_over_po_qty():
    r = match_invoice(inv(qty=12), ctx(po(Category.SERVICE)), POLICY)
    assert r.reasons == [Reason.QTY_EXCEEDS_PO]


def test_four_way_rejected_units_are_not_paid():
    r = match_invoice(inv(qty=10), ctx(po(Category.CRITICAL), received=10, accepted=8, coc_rev="A"), POLICY)
    assert r.reasons == [Reason.QTY_EXCEEDS_ACCEPTED] and r.lines[0].payable_qty == 8


def test_four_way_clean_with_coc():
    r = match_invoice(inv(), ctx(po(Category.CRITICAL), received=10, accepted=10, coc_rev="A"), POLICY)
    assert r.status is Status.PASS


def test_coc_missing_and_wrong_revision():
    assert match_invoice(inv(), ctx(po(Category.CRITICAL), received=10, accepted=10), POLICY).reasons == \
        [Reason.COC_MISSING]
    assert match_invoice(inv(), ctx(po(Category.CRITICAL), received=10, accepted=10, coc_rev="B"), POLICY).reasons \
        == [Reason.COC_REV_MISMATCH]


def test_cumulative_quantity_across_invoices():
    c = ctx(po(qty=20), received=10, prior_invoiced_qty={("PO-1", 1): 6})
    r = match_invoice(inv(qty=6, number="INV-2"), c, POLICY)
    assert r.reasons == [Reason.QTY_EXCEEDS_RECEIPT] and r.lines[0].payable_qty == 4


def test_duplicate_blocks():
    c = ctx(po(), received=10, prior_invoices={("SYN Test Co.", "INV-1"): 1000.0})
    r = match_invoice(inv(), c, POLICY)
    assert r.status is Status.BLOCK and Reason.DUPLICATE_INVOICE in r.reasons and r.payable_total == 0


def test_unknown_po_and_wrong_supplier_block():
    assert match_invoice(inv(po_no="PO-9"), ctx(po(), received=10), POLICY).status is Status.BLOCK
    r = match_invoice(inv(supplier="SYN Other Co."), ctx(po(), received=10), POLICY)
    assert r.status is Status.BLOCK and r.reasons == [Reason.SUPPLIER_MISMATCH]


def test_subtotal_mismatch_holds():
    r = match_invoice(inv(subtotal=1100.0), ctx(po(), received=10), POLICY)
    assert r.reasons == [Reason.TOTAL_MISMATCH] and r.payable_total == 0


def test_inspection_pending_is_not_a_rejection():
    r = match_invoice(inv(qty=10), ctx(po(Category.CRITICAL), received=10, coc_rev="A"), POLICY)
    assert r.reasons == [Reason.INSPECTION_PENDING] and r.lines[0].payable_qty == 0
    assert "waiting for incoming inspection" in r.explanation and "rejected" not in r.explanation
