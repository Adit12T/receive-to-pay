from pathlib import Path

from r2p.dispute import facts_missing, template_draft
from r2p.evaluate import run
from r2p.extract import TemplateExtractor
from r2p.generate import build
from r2p.match import Policy
from r2p.pipeline import process
from r2p.store import Store


def test_end_to_end_eval_on_small_set(tmp_path: Path):
    build(n_sets=40, seed=11, out=tmp_path)
    m = run("template", data_dir=tmp_path, write=False)
    assert m["false_auto_approve_rate"] == 0.0
    assert m["decision_accuracy"] == 1.0


def test_unreadable_invoice_goes_to_human_never_passes(tmp_path: Path):
    build(n_sets=5, seed=3, out=tmp_path)
    bad = tmp_path / "docs" / "broken.pdf"
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(bad))
    c.drawString(40, 700, "INVOICE  (smudged scan, no readable fields)")
    c.save()
    store = Store(tmp_path / "r2p.db")
    out = process(bad, store, TemplateExtractor(), Policy.load())
    assert out.result is None and out.extraction.error
    _, rows = store.query("SELECT reasons, state FROM exception_queue")
    assert ("EXTRACTION_FAILED", "OPEN") in rows


def test_decision_needs_a_note_for_audit(tmp_path: Path):
    store = Store(tmp_path / "x.db")
    store.db.execute("INSERT INTO exception_queue (invoice_number, status) VALUES ('INV-1','HOLD')")
    try:
        store.decide(1, "APPROVED", "ap.clerk", "  ")
        raise AssertionError("expected ValueError")
    except ValueError:
        pass
    store.decide(1, "APPROVED", "ap.clerk", "price change approved by buyer, ECO-12")
    _, log = store.query("SELECT actor, action FROM audit_log")
    assert ("ap.clerk", "EXCEPTION_APPROVED") in log


def test_dispute_fact_guard_catches_changed_numbers(tmp_path: Path):
    build(n_sets=30, seed=5, out=tmp_path)
    run("template", data_dir=tmp_path, write=False)
    store = Store(tmp_path / "r2p.db")
    ctx = store.context()
    from r2p.models import MatchResult
    import json

    _, rows = store.query("SELECT result FROM invoices WHERE status != 'PASS' LIMIT 1")
    res = MatchResult.model_validate(json.loads(rows[0][0]))
    draft = template_draft(res)
    assert "DRAFT" in draft and res.invoice_number in draft
    assert facts_missing(draft, draft) == []
    assert res.invoice_number in facts_missing(draft, draft.replace(res.invoice_number, "INV-0"))
    assert ctx.pos  # context loads


def test_dispute_subject_matches_status(tmp_path: Path):
    from r2p.models import Status
    build(n_sets=40, seed=9, out=tmp_path)
    run("template", data_dir=tmp_path, write=False)
    store = Store(tmp_path / "r2p.db")
    import json
    from r2p.models import MatchResult
    _, rows = store.query("SELECT result FROM invoices WHERE status != 'PASS'")
    for (raw,) in rows:
        res = MatchResult.model_validate(json.loads(raw))
        subject = template_draft(res).splitlines()[0]
        assert subject.endswith("blocked" if res.status is Status.BLOCK else "on hold")
