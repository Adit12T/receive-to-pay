"""Property-based tests: invariants that must hold for ANY invoice, not only the examples."""
from datetime import date

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from r2p.match import MatchContext, Policy, match_invoice
from r2p.models import (CoC, Category, Inspection, Invoice, InvoiceLine, POLine, PurchaseOrder, Reason, Receipt,
                        Status)

POLICY = Policy.load()
cats = st.sampled_from(list(Category))


@st.composite
def scenario(draw):
    n = draw(st.integers(1, 3))
    lines, inv_lines, receipts, insp, cocs = [], [], [], {}, []
    for i in range(1, n + 1):
        cat = draw(cats)
        qty = draw(st.integers(1, 50))
        price = draw(st.floats(1, 50_000, allow_nan=False)).__round__(2)
        rev = draw(st.sampled_from("ABC"))
        lines.append(POLine(line_no=i, part_no=f"P-{i}", description="x", revision=rev, category=cat, qty=qty,
                            unit_price=price))
        received = draw(st.integers(0, qty))
        if received and cat is not Category.SERVICE:
            rid = f"GR-{i}"
            receipts.append(Receipt(receipt_id=rid, po_number="PO-1", line_no=i, qty_received=received,
                                    lot_no=f"L{i}", received_date=date(2026, 1, 2)))
            acc = draw(st.integers(0, received))
            insp[rid] = Inspection(receipt_id=rid, qty_accepted=acc, qty_rejected=received - acc)
            if draw(st.booleans()):
                cocs.append(CoC(coc_number=f"C{i}", supplier_name="SYN A", po_number="PO-1", part_no=f"P-{i}",
                                revision=draw(st.sampled_from("ABC")), lot_no=f"L{i}", spec="S", qty=received))
        bill_qty = draw(st.integers(0, qty + 5))
        bill_price = round(price * draw(st.floats(0.8, 1.3)), 2)
        inv_lines.append(InvoiceLine(line_no=i, part_no=f"P-{i}", qty=bill_qty, unit_price=bill_price,
                                     amount=round(bill_qty * bill_price, 2)))
    sub = round(sum(l.amount for l in inv_lines), 2)
    po = PurchaseOrder(po_number="PO-1", supplier_id="S", supplier_name="SYN A", order_date=date(2026, 1, 1),
                       lines=lines)
    inv = Invoice(invoice_number="INV-1", supplier_name="SYN A", po_number="PO-1", invoice_date=date(2026, 2, 1),
                  lines=inv_lines, subtotal=sub, total=sub)
    return inv, MatchContext(pos={"PO-1": po}, receipts=receipts, inspections=insp, cocs=cocs)


@settings(max_examples=400, suppress_health_check=[HealthCheck.too_slow], deadline=None)
@given(scenario())
def test_matcher_invariants(s):
    inv, ctx = s
    r = match_invoice(inv, ctx, POLICY)
    # 1. never pay more than the invoice says
    assert r.payable_total <= r.invoice_total + 0.01
    # 2. PASS <=> no reasons; anything else pays nothing until a human decides
    assert (r.status is Status.PASS) == (not r.reasons)
    if r.status is not Status.PASS:
        assert r.payable_total == 0
    # 3. suggested payable qty never exceeds what was billed, and never exceeds what was proven
    po_lines = {l.line_no: l for l in ctx.pos["PO-1"].lines}
    for lr in r.lines:
        il = next(l for l in inv.lines if l.line_no == lr.line_no)
        assert 0 <= lr.payable_qty <= il.qty
        pl = po_lines[lr.line_no]
        mode = POLICY.modes[pl.category.value]
        recs = [x for x in ctx.receipts if x.line_no == lr.line_no]
        if mode == "3-way":
            assert lr.payable_qty <= sum(x.qty_received for x in recs)
        if mode == "4-way":
            assert lr.payable_qty <= sum(ctx.inspections[x.receipt_id].qty_accepted for x in recs)
        if mode == "2-way":
            assert lr.payable_qty <= pl.qty
    # 4. a PASSed critical line always has a CoC with the right revision for its lot
    for lr in r.lines:
        pl = po_lines[lr.line_no]
        if r.status is Status.PASS and pl.category is Category.CRITICAL:
            lots = {x.lot_no for x in ctx.receipts if x.line_no == lr.line_no}
            assert any(c.lot_no in lots and c.revision == pl.revision for c in ctx.cocs)


@settings(max_examples=200, deadline=None)
@given(scenario())
def test_matcher_is_deterministic(s):
    inv, ctx = s
    assert match_invoice(inv, ctx, POLICY) == match_invoice(inv, ctx, POLICY)


@settings(max_examples=200, deadline=None)
@given(scenario(), st.text(min_size=1, max_size=12))
def test_wrong_supplier_always_blocks(s, name):
    inv, ctx = s
    if name.strip().lower() == "syn a":
        return
    bad = inv.model_copy(update={"supplier_name": name + " X"})
    r = match_invoice(bad, ctx, POLICY)
    assert r.status is Status.BLOCK and Reason.SUPPLIER_MISMATCH in r.reasons and r.payable_total == 0
