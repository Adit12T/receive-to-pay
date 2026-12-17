"""LLM paths tested with a FAKE model client: retry, fallback to a person, and the dispute fact guard."""
import json
from pathlib import Path
from types import SimpleNamespace

from r2p import dispute
from r2p.extract import OllamaExtractor, TemplateExtractor
from r2p.generate import build
from r2p.match import Policy
from r2p.pipeline import process
from r2p.store import Store


class FakeClient:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), 0

    def chat(self, **kw):
        self.calls += 1
        if "format" in kw:  # extraction: JSON schema and deterministic sampling
            assert kw["options"]["temperature"] == 0 and kw["format"]["type"] == "object"
        return SimpleNamespace(message=SimpleNamespace(content=self.replies.pop(0)))


def fake_extractor(replies):
    ex = OllamaExtractor.__new__(OllamaExtractor)
    ex.model, ex.client = "fake", FakeClient(replies)
    return ex


def first_invoice(d: Path) -> tuple[Path, dict]:
    row = next(json.loads(l) for l in (d / "labels.jsonl").read_text().splitlines() if '"invoice"' in l)
    return d / "docs" / row["doc"], row["truth"]


def test_llm_valid_answer_is_used(tmp_path):
    build(n_sets=3, seed=2, out=tmp_path)
    pdf, truth = first_invoice(tmp_path)
    ex = fake_extractor([json.dumps(truth)])
    out = ex.extract(pdf)
    assert out.data is not None and out.data.invoice_number == truth["invoice_number"] and ex.client.calls == 1


def test_llm_invalid_twice_goes_to_a_person(tmp_path):
    build(n_sets=3, seed=2, out=tmp_path)
    pdf, _ = first_invoice(tmp_path)
    ex = fake_extractor(['{"not": "an invoice"}', "garbage"])
    store = Store(tmp_path / "r2p.db")
    out = process(pdf, store, ex, Policy.load())
    assert out.result is None and ex.client.calls == 2 and "validation failed twice" in out.extraction.error
    _, rows = store.query("SELECT reasons FROM exception_queue")
    assert ("EXTRACTION_FAILED",) in rows


def test_llm_retry_recovers(tmp_path):
    build(n_sets=3, seed=2, out=tmp_path)
    pdf, truth = first_invoice(tmp_path)
    ex = fake_extractor(["{}", json.dumps(truth)])
    assert ex.extract(pdf).data is not None and ex.client.calls == 2


def test_packing_slip_dock_check(tmp_path):
    build(n_sets=8, seed=4, out=tmp_path)
    store = Store(tmp_path / "r2p.db")
    slips = sorted((tmp_path / "docs").glob("PS-*.pdf"))
    assert slips
    msgs = [m for s in slips for m in process(s, store, TemplateExtractor(), Policy.load()).dock_check]
    assert any("matches the PO" in m for m in msgs)
    assert any("short shipment" in m for m in msgs) or all("matches" in m for m in msgs)


def test_llm_polish_rejects_changed_facts(monkeypatch):
    draft = "Subject: Invoice INV-123 / PO PO-456 - on hold\nTotal $1,000.00 for part IMP-1001"
    fake = FakeClient(["Polite note about invoice INV-999 for $1,000.00 PO-456 IMP-1001"])
    monkeypatch.setattr("ollama.Client", lambda host=None: fake)
    out = dispute.llm_polish(draft)
    assert out.startswith(draft) and "rejected" in out and "INV-123" in out
    fake2 = FakeClient(["Hello. INV-123, PO-456, IMP-1001, $1,000.00. Thanks."])
    monkeypatch.setattr("ollama.Client", lambda host=None: fake2)
    assert dispute.llm_polish(draft).startswith("Hello.")
