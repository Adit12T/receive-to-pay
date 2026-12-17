"""Supplier dispute email DRAFTS. Nothing is ever sent by this code.

The facts in the draft come from the deterministic match result. The optional
LLM step only rewrites the tone; a human must review and send it.
"""
from __future__ import annotations

import os

from .models import MatchResult, Reason, Status

ASK = {
    Reason.PRICE_VARIANCE: "Please re-issue the invoice at the PO unit price, or send the approved price change.",
    Reason.QTY_EXCEEDS_RECEIPT: "We can only pay for quantities we have received. Please send a credit memo or "
                                "a corrected invoice, or confirm the remaining items are in transit.",
    Reason.QTY_EXCEEDS_ACCEPTED: "Some units were rejected at incoming inspection. We will pay for accepted "
                                 "units; please arrange RMA and credit for the rejected units.",
    Reason.INSPECTION_PENDING: "No action needed from you yet: the parts are waiting for our incoming "
                               "inspection. We will release payment for accepted units after inspection.",
    Reason.QTY_EXCEEDS_PO: "The invoice exceeds the PO quantity. Please correct it.",
    Reason.NO_RECEIPT: "We have no receipt for these items yet. Please send tracking or the packing slip.",
    Reason.COC_MISSING: "Please send the Certificate of Conformance for the lot(s) listed.",
    Reason.COC_REV_MISMATCH: "The CoC certifies a different revision than the PO. Please confirm the build "
                             "revision and send a corrected CoC.",
    Reason.LINE_NOT_ON_PO: "One line is not on our PO. Please remove it or send the PO reference.",
    Reason.TOTAL_MISMATCH: "The invoice subtotal does not equal the sum of the lines. Please re-issue.",
    Reason.DUPLICATE_INVOICE: "This invoice number was already received. Please confirm it is a duplicate.",
    Reason.PO_NOT_FOUND: "We cannot find the PO number on this invoice. Please confirm the PO reference.",
    Reason.SUPPLIER_MISMATCH: "The supplier on this invoice is not the supplier on the PO. Please confirm.",
}


def template_draft(res: MatchResult) -> str:
    asks = [ASK[r] for r in res.reasons if r in ASK]
    bullets = "\n".join(f"- {line}" for line in res.explanation.split(". ") if line.strip())
    state = "blocked" if res.status is Status.BLOCK else "on hold"
    return (f"Subject: Invoice {res.invoice_number} / PO {res.po_number} - {state}\n\n"
            f"Hello {res.supplier_name} team,\n\n"
            f"Invoice {res.invoice_number} (${res.invoice_total:,.2f}) is {state}. What we found:\n{bullets}\n\n"
            f"What we need:\n" + "\n".join(f"- {a}" for a in asks) +
            "\n\nThank you,\nAccounts Payable\n\n[DRAFT - review before sending. Generated from match results.]")


def llm_polish(draft: str) -> str:
    """Optional: rewrite for tone with a local model. Facts must not change."""
    import ollama

    client = ollama.Client(host=os.getenv("OLLAMA_HOST", "http://localhost:11434"))
    resp = client.chat(model=os.getenv("OLLAMA_MODEL", "llama3.1:8b"), options={"temperature": 0.2},
                       messages=[{"role": "user", "content":
                                  "Rewrite this supplier email to be polite and concise. Keep every number, "
                                  "part number, PO and invoice number exactly the same. Do not add facts.\n\n"
                                  + draft}])
    polished = resp.message.content
    missing = facts_missing(draft, polished)
    if missing:  # the model dropped or changed a fact -> keep the safe template
        return draft + f"\n\n[LLM rewrite rejected: it changed or dropped {', '.join(missing[:5])}]"
    return polished


def facts_missing(original: str, rewritten: str) -> list[str]:
    """Every ID and number in the template must appear unchanged in the rewrite."""
    import re

    tokens = set(re.findall(r"(?:PO|INV|LOT|COC)-\d+|\$[\d,]+\.\d{2}|\b[A-Z]{3}-\d{4}\b", original))
    return sorted(t for t in tokens if t not in rewritten)
