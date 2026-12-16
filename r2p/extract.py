"""Document intake: classify a supplier PDF and extract typed fields.

Two extractors share one interface:

* ``TemplateExtractor`` - regex rules for the two synthetic invoice layouts made
  by ``r2p.generate``. Runs anywhere with no model, so the hosted demo works.
  It will NOT generalise to real supplier layouts; that is what the LLM path is for.
* ``OllamaExtractor`` - local LLM (Ollama) with JSON-schema structured output.
  The schema is the Pydantic model's ``model_json_schema()``. The response is
  validated; on failure it retries once, then routes the document to a human.

Either way, the extractor only produces data. ``r2p.match`` makes the decision.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ValidationError
from pypdf import PdfReader

from .models import CoC, Invoice, PackingSlip

MONEY = r"\$?([\d,]+\.\d{2})"


def pdf_text(path: str | Path) -> str:
    return "\n".join(p.extract_text() or "" for p in PdfReader(str(path)).pages)


def classify(text: str) -> str:
    t = text.upper()
    if "CERTIFICATE OF CONFORMANCE" in t:
        return "coc"
    if "PACKING SLIP" in t:
        return "packing_slip"
    if "INVOICE" in t:
        return "invoice"
    return "unknown"


@dataclass
class Extraction:
    doc_type: str
    data: BaseModel | None
    method: str
    seconds: float
    error: str = ""


def _money(s: str) -> float:
    return float(s.replace(",", "").replace("$", ""))


def _supplier(text: str) -> str:
    # line after the synthetic banner holds "<Supplier> <DOC TITLE>"
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for i, l in enumerate(lines):
        if l.startswith("SYNTHETIC DATA") and i + 1 < len(lines):
            nxt = lines[i + 1]
            for title in ("CERTIFICATE OF CONFORMANCE", "PACKING SLIP", "INVOICE"):
                nxt = nxt.replace(title, "")
            return nxt.strip()
    return ""


class TemplateExtractor:
    name = "template"

    def extract(self, path: str | Path) -> Extraction:
        t0 = time.perf_counter()
        text = pdf_text(path)
        kind = classify(text)
        try:
            data = {"invoice": self._invoice, "coc": self._coc, "packing_slip": self._slip}[kind](text)
            return Extraction(kind, data, self.name, time.perf_counter() - t0)
        except (KeyError, AttributeError, ValueError, ValidationError) as e:
            return Extraction(kind, None, self.name, time.perf_counter() - t0, f"{type(e).__name__}: {e}")

    def _invoice(self, text: str) -> Invoice:
        sup = _supplier(text)
        if "Invoice No:" in text:  # layout A
            num = re.search(r"Invoice No:\s*(\S+)", text).group(1)
            dt = datetime.strptime(re.search(r"Invoice Date:\s*(\S+)", text).group(1), "%Y-%m-%d").date()
            po = re.search(r"Customer PO:\s*(\S+)", text).group(1)
            rows = re.findall(rf"^(\d+) \| (\S+) \| (\d+) \| {MONEY} \| {MONEY}$", text, re.M)
            lines = [dict(line_no=int(a), part_no=b, qty=int(c), unit_price=_money(d), amount=_money(e))
                     for a, b, c, d, e in rows]
        else:  # layout B
            num = re.search(r"INVOICE #\s*(\S+)", text).group(1)
            dt = datetime.strptime(re.search(r"DATE\s+(\d{2}/\d{2}/\d{4})", text).group(1), "%m/%d/%Y").date()
            po = re.search(r"PO REF\s+(\S+)", text).group(1)
            rows = re.findall(r"^\d+\s+L(\d+)\s+(\S+)\s+(\d+) EA\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})$", text, re.M)
            lines = [dict(line_no=int(a), part_no=b, qty=int(c), unit_price=_money(d), amount=_money(e))
                     for a, b, c, d, e in rows]
        if not lines:
            raise ValueError("no invoice lines found")
        sub = _money(re.search(rf"Subtotal:\s*{MONEY}", text).group(1))
        tot = _money(re.search(rf"Total Due:\s*{MONEY}", text).group(1))
        return Invoice(invoice_number=num, supplier_name=sup, po_number=po, invoice_date=dt, lines=lines,
                       subtotal=sub, total=tot)

    def _coc(self, text: str) -> CoC:
        def f(label):
            return re.search(rf"{label}:\s*(.+)", text).group(1).strip()
        return CoC(coc_number=f("Certificate No"), supplier_name=_supplier(text), po_number=f("Customer PO"),
                   part_no=f("Part Number"), revision=f("Revision"), lot_no=f("Lot / Heat No"),
                   spec=f("Specification"), qty=int(f("Quantity")))

    def _slip(self, text: str) -> PackingSlip:
        po = re.search(r"Customer PO:\s*(\S+)", text).group(1)
        ln = int(re.search(r"PO Line:\s*(\d+)", text).group(1))
        part, rev = re.search(r"Part Number:\s*(\S+)\s+Rev\s+(\S+)", text).groups()
        qty = int(re.search(r"Qty Shipped:\s*(\d+)", text).group(1))
        lot = re.search(r"Lot / Heat No:\s*(\S+)", text).group(1)
        return PackingSlip(slip_number=f"PS-{po}-{ln}", supplier_name=_supplier(text), po_number=po,
                           lines=[{"line_no": ln, "part_no": part, "revision": rev, "qty": qty, "lot_no": lot}])


class OllamaExtractor:
    """Local LLM extraction with JSON-schema structured output (Ollama >= 0.5.0)."""

    name = "ollama"
    MODELS = {"invoice": Invoice, "coc": CoC, "packing_slip": PackingSlip}

    def __init__(self, model: str | None = None, host: str | None = None):
        import ollama  # optional dependency, imported lazily

        self.model = model or os.getenv("OLLAMA_MODEL", "llama3.1:8b")
        self.client = ollama.Client(host=host or os.getenv("OLLAMA_HOST", "http://localhost:11434"))

    def extract(self, path: str | Path) -> Extraction:
        t0 = time.perf_counter()
        text = pdf_text(path)
        kind = classify(text)
        model_cls = self.MODELS.get(kind)
        if model_cls is None:
            return Extraction(kind, None, self.name, time.perf_counter() - t0, "unknown document type")
        prompt = (f"Extract the fields of this supplier {kind.replace('_', ' ')} as JSON. "
                  "Copy values exactly as printed. Use ISO dates (YYYY-MM-DD). "
                  "For invoice lines, line_no is the PO line number being billed. "
                  "Do not invent values.\n\n---\n" + text)
        last_err = ""
        for attempt in range(2):  # one retry, then hand to a human
            msgs = [{"role": "user", "content": prompt}]
            if last_err:
                msgs.append({"role": "user", "content": f"Your last answer failed validation: {last_err}. "
                                                        "Return corrected JSON only."})
            resp = self.client.chat(model=self.model, messages=msgs, format=model_cls.model_json_schema(),
                                    options={"temperature": 0})
            try:
                data = model_cls.model_validate(json.loads(resp.message.content))
                return Extraction(kind, data, self.name, time.perf_counter() - t0)
            except (json.JSONDecodeError, ValidationError) as e:
                last_err = str(e)[:500]
        return Extraction(kind, None, self.name, time.perf_counter() - t0, f"validation failed twice: {last_err}")


def get_extractor(name: str | None = None):
    name = (name or os.getenv("R2P_EXTRACTOR", "template")).lower()
    return OllamaExtractor() if name == "ollama" else TemplateExtractor()
