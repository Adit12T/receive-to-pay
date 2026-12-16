"""Receive-to-Pay Agent - Streamlit UI.  Run: streamlit run app.py

SYNTHETIC DATA ONLY. Fictional company, suppliers and parts.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

from r2p.dispute import llm_polish, template_draft
from r2p.evaluate import run as run_eval
from r2p.extract import get_extractor
from r2p.generate import OUT, build
from r2p.match import Policy
from r2p.models import MatchResult
from r2p.pipeline import process
from r2p.store import Store

ROOT = Path(__file__).resolve().parent
st.set_page_config(page_title="Receive-to-Pay Agent", page_icon="🧾", layout="wide")
st.warning("SYNTHETIC DATA - fictional company, suppliers and parts. Not affiliated with any company.", icon="⚠️")


@st.cache_resource
def bootstrap() -> bool:
    if not (OUT / "labels.jsonl").exists():
        build()
        run_eval("template")
    return True


bootstrap()
store = Store(OUT / "r2p.db")
policy = Policy.load()

with st.sidebar:
    st.header("Settings")
    extractor_name = st.radio("Extractor", ["template", "ollama"],
                              help="template = rules for the synthetic layouts (works anywhere). "
                                   "ollama = local LLM with JSON-schema output (needs Ollama running).")
    actor = st.text_input("Your name (for the audit log)", "ap.reviewer")
    if st.button("Re-run the whole synthetic inbox"):
        with st.spinner("Processing every document in arrival order..."):
            run_eval(extractor_name)
        st.success("Inbox re-processed.")
        st.rerun()

st.title("🧾 Receive-to-Pay Agent")
st.caption("LLM extracts. Deterministic rules decide. People approve exceptions. Every action is logged.")

tab_ops, tab_doc, tab_queue, tab_eval, tab_audit, tab_policy = st.tabs(
    ["AP control tower", "Process a document", "Exception queue", "Eval results", "Audit log", "Policy"])

# ------------------------------------------------------------------ overview
with tab_ops:
    cols, rows = store.query("SELECT invoice_number, supplier_name, po_number, total, status, reasons FROM invoices")
    inv = pd.DataFrame(rows, columns=cols)
    _, q = store.query("SELECT COUNT(*) FROM exception_queue WHERE state='OPEN'")
    if inv.empty:
        st.info("No invoices processed yet. Use the sidebar button.")
    else:
        passed = inv[inv.status == "PASS"]
        c = st.columns(5)
        c[0].metric("Invoices processed", len(inv))
        c[1].metric("Straight-through (no touch)", f"{len(passed) / len(inv):.0%}")
        c[2].metric("$ auto-cleared", f"${passed.total.sum():,.0f}")
        c[3].metric("$ on hold / blocked", f"${inv[inv.status != 'PASS'].total.sum():,.0f}")
        c[4].metric("Open exceptions", q[0][0])
        left, right = st.columns(2)
        reasons = inv[inv.reasons != ""].reasons.str.split(",").explode().value_counts().reset_index()
        reasons.columns = ["reason", "invoices"]
        left.plotly_chart(px.bar(reasons, x="invoices", y="reason", orientation="h",
                                 title="Why invoices stop (exception mix)"), width="stretch")
        by_sup = inv[inv.status != "PASS"].groupby("supplier_name").total.sum().sort_values().reset_index()
        right.plotly_chart(px.bar(by_sup, x="total", y="supplier_name", orientation="h",
                                  title="$ held by supplier"), width="stretch")
        st.caption("Use this to see which suppliers cause the most AP rework: a supplier-quality signal "
                   "for procurement, not only an AP metric.")

# ------------------------------------------------------------------ single document
with tab_doc:
    st.subheader("Drop in a supplier document")
    docs = sorted(p.name for p in (OUT / "docs").glob("*.pdf"))
    choice = st.selectbox("...or pick a synthetic sample", ["(none)"] + docs)
    up = st.file_uploader("Upload a PDF (invoice, packing slip or CoC)", type=["pdf"])
    path = None
    if up is not None:
        tmp = Path(tempfile.mkdtemp()) / Path(up.name).name  # keep only the base name
        tmp.write_bytes(up.getvalue())
        path = tmp
    elif choice != "(none)":
        path = OUT / "docs" / choice
    if path and st.button("Process document", type="primary"):
        try:
            out = process(path, store, get_extractor(extractor_name), policy)
        except Exception as e:  # e.g. Ollama not running
            st.error(f"Extractor error: {e}")
            st.stop()
        st.write(f"**Type:** {out.extraction.doc_type} · **method:** {out.extraction.method} · "
                 f"**{out.extraction.seconds * 1000:.0f} ms**")
        if out.extraction.data is None:
            st.error(f"Could not extract fields. Sent to a human. ({out.extraction.error})")
        else:
            with st.expander("Extracted fields", expanded=out.result is None):
                st.json(json.loads(out.extraction.data.model_dump_json()))
        if out.dock_check:
            st.subheader("Dock check (packing slip vs PO)")
            for m in out.dock_check:
                st.write("• " + m)
        if out.result:
            r = out.result
            colors = {"PASS": "green", "HOLD": "orange", "BLOCK": "red"}  # nosec B105
            color = colors[r.status.value]
            st.markdown(f"### Decision: :{color}[{r.status.value}]  "
                        f"(pay now ${r.payable_total:,.2f} of ${r.invoice_total:,.2f})")
            st.dataframe(pd.DataFrame([{"line": l.line_no, "part": l.part_no, "mode": r.mode_by_line.get(l.line_no),
                                        "status": l.status.value, "reasons": ", ".join(x.value for x in l.reasons),
                                        "payable qty after review": l.payable_qty}
                                       for l in r.lines]), hide_index=True)
            st.info(r.explanation)

# ------------------------------------------------------------------ exception queue
with tab_queue:
    cols, rows = store.query("SELECT id, invoice_number, supplier_name, po_number, status, reasons, held_amount, "
                             "state, decided_by, decision_note FROM exception_queue ORDER BY id DESC")
    qdf = pd.DataFrame(rows, columns=cols)
    state = st.segmented_control("Show", ["OPEN", "ALL"], default="OPEN")
    view = qdf if state == "ALL" else qdf[qdf.state == "OPEN"]
    st.dataframe(view, hide_index=True, width="stretch")
    if not view.empty:
        qid = st.selectbox("Work an exception", view.id.tolist(),
                           format_func=lambda i: f"#{i} {qdf.set_index('id').loc[i, 'invoice_number']}")
        _, rr = store.query("SELECT explanation, dispute_draft, invoice_number FROM exception_queue WHERE id=?",
                            (int(qid),))
        st.info(rr[0][0])
        note = st.text_input("Decision note (required)")
        b = st.columns(3)
        for col, dec in zip(b, ["APPROVED", "REJECTED", "DISPUTED"]):
            if col.button(dec.title(), key=dec):
                try:
                    store.decide(int(qid), dec, actor, note)
                    st.success(f"{dec} by {actor}. Logged.")
                    st.rerun()
                except ValueError as e:
                    st.error(str(e))
        _, res_rows = store.query("SELECT result FROM invoices WHERE invoice_number=? ORDER BY rowid DESC LIMIT 1",
                                  (rr[0][2],))
        if res_rows:
            res = MatchResult.model_validate(json.loads(res_rows[0][0]))
            polish = st.checkbox("Polish tone with local LLM (facts are checked; needs Ollama)")
            if st.button("Draft supplier email (never sent automatically)"):
                draft = template_draft(res)
                if polish:
                    try:
                        draft = llm_polish(draft)
                    except Exception as e:
                        st.warning(f"LLM unavailable, using template: {e}")
                store.save_dispute_draft(int(qid), draft, actor)
                st.rerun()
        if rr[0][1]:
            st.text_area("Dispute draft - review, edit, then send from your own mail client", rr[0][1], height=320)

# ------------------------------------------------------------------ eval
with tab_eval:
    for f in sorted((ROOT / "eval").glob("results_*.md")):
        st.markdown(f.read_text())
    st.caption("Re-generate with `python -m r2p.evaluate --extractor ollama` once Ollama is running.")

# ------------------------------------------------------------------ audit
with tab_audit:
    cols, rows = store.query("SELECT ts, actor, action, ref, detail FROM audit_log ORDER BY id DESC LIMIT 500")
    st.dataframe(pd.DataFrame(rows, columns=cols), hide_index=True, width="stretch")

with tab_policy:
    st.code((ROOT / "policy.toml").read_text(), language="toml")
    st.caption("Tolerances are a controller's policy decision. Change the file, re-run the inbox, compare evals.")
