"""Receive-to-Pay Agent - Streamlit UI.  Run: streamlit run app.py

SYNTHETIC DATA ONLY. Fictional company, suppliers and parts.
"""
from __future__ import annotations

import html
import json
import tempfile
import warnings
from dataclasses import replace
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from r2p import ui
from r2p.analytics import flow_links, load_inbox, results_frame, simulate, supplier_scorecard, sweep
from r2p.dispute import llm_polish, template_draft
from r2p.evaluate import run as run_eval
from r2p.extract import get_extractor
from r2p.generate import OUT, build
from r2p.match import Policy
from r2p.models import MatchResult
from r2p.pipeline import process
from r2p.store import Store

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent
st.set_page_config(page_title="Receive-to-Pay Agent", page_icon="⇄", layout="wide")
st.markdown(ui.CSS, unsafe_allow_html=True)
ui.register_plotly_theme()
PLOT = {"displayModeBar": False}
REASON_HELP = {
    "PRICE_VARIANCE": "Unit price above PO beyond tolerance", "QTY_EXCEEDS_PO": "Billed more than ordered",
    "QTY_EXCEEDS_RECEIPT": "Billed more than received", "QTY_EXCEEDS_ACCEPTED": "Billed for units that failed inspection",
    "INSPECTION_PENDING": "Received, waiting for inspection", "NO_RECEIPT": "Nothing received yet",
    "COC_MISSING": "No Certificate of Conformance for the lot", "COC_REV_MISMATCH": "CoC certifies the wrong revision",
    "LINE_NOT_ON_PO": "Billed item is not on the PO", "TOTAL_MISMATCH": "Lines do not add up to subtotal",
    "DUPLICATE_INVOICE": "Same invoice already processed", "PO_NOT_FOUND": "PO number does not exist",
    "SUPPLIER_MISMATCH": "Invoice supplier is not the PO supplier", "EXTRACTION_FAILED": "Document could not be read",
}


@st.cache_resource
def bootstrap() -> bool:
    if not (OUT / "labels.jsonl").exists():
        build()
        run_eval("template")
    return True


@st.cache_data
def inbox():
    return load_inbox(OUT)


@st.cache_data
def tradeoff(pct: float, cap: float, over: int):
    inv, ctx = inbox()
    p = replace(Policy.load(), price_pct=pct, price_line_abs_cap=cap, qty_over_units=over)
    return simulate(p, inv, ctx), sweep(Policy.load(), inv, ctx)


bootstrap()
store = Store(OUT / "r2p.db")
policy = Policy.load()
df = results_frame(store)
_, q = store.query("SELECT COUNT(*) FROM exception_queue WHERE state='OPEN'")
open_exc = q[0][0]
eval_path = ROOT / "eval" / "results_template.json"
ev = json.loads(eval_path.read_text()) if eval_path.exists() else {}

with st.sidebar:
    st.markdown("### Settings")
    extractor_name = st.radio("Extractor", ["template", "ollama"],
                              help="template = rules for the synthetic layouts (works anywhere). "
                                   "ollama = local LLM with JSON-schema output (needs Ollama running).")
    actor = st.text_input("Your name (for the audit log)", "ap.reviewer")
    if st.button("Re-run the whole synthetic inbox", width="stretch"):
        with st.spinner("Processing every document in arrival order..."):
            run_eval(extractor_name)
        st.cache_data.clear()
        st.rerun()
    st.caption("Synthetic data · fictional suppliers · not affiliated with any company")

st.markdown(ui.header("Invoice ↔ PO ↔ receipt ↔ inspection ↔ CoC · rules decide, people approve",
                      [("Synthetic data", ""), (f"{open_exc} open exceptions", "warn" if open_exc else "good"),
                       (f"False auto-approve {ev.get('false_auto_approve_rate', 0):.0%} (eval)", "good")]),
            unsafe_allow_html=True)

tabs = st.tabs(["◎  Control tower", "⚖  Policy simulator", "⬚  Process a document", "☰  Exception queue",
                "✓  Eval", "⧗  Audit log", "ⓘ  Policy"])

# ===================================================================== control tower
with tabs[0]:
    if df.empty:
        st.info("No invoices processed yet. Use the sidebar button.")
    else:
        passed = df[df.status == "PASS"]
        c = st.columns(5)
        cards = [
            ui.kpi("No-touch rate", f"{len(passed) / len(df):.0%}", f"{len(passed)} of {len(df)}", "up"),
            ui.kpi("Auto-cleared", f"${passed.total.sum() / 1e6:.1f}M", "within policy", "up"),
            ui.kpi("Overbilling held", f"${df.overpayment_prevented.sum() / 1e6:.2f}M", "beyond proof", "up"),
            ui.kpi("Awaiting people", f"${df[df.status != 'PASS'].total.sum() / 1e6:.1f}M",
                   f"{open_exc} open", "down" if open_exc else "up"),
            ui.kpi("Blocked", f"{(df.status == 'BLOCK').sum()}", "dup · wrong PO", "flat"),
        ]
        for col, h in zip(c, cards):
            col.markdown(h, unsafe_allow_html=True)
        st.write("")
        st.caption("Overbilling held = invoice dollars above what the PO, the receipt, inspection and the CoC "
                   "prove we owe (the full amount for blocked invoices). It is held, not lost.")
        st.write("")
        labels, src, dst, val = flow_links(df)
        tone = {"Auto-cleared": ui.GREEN, "Hold for review": ui.AMBER, "Blocked": ui.ROSE}
        node_colors = [ui.INDIGO if i == 0 else tone.get(l, "#475569") for i, l in enumerate(labels)]
        rgba = {ui.GREEN: "rgba(52,211,153,.28)", ui.AMBER: "rgba(245,158,11,.22)", ui.ROSE: "rgba(244,63,94,.25)"}
        link_colors = [rgba.get(tone.get(labels[d] if s_ == 0 else labels[s_], ""), "rgba(148,163,184,.18)")
                       for s_, d in zip(src, dst)]
        labels = [REASON_HELP.get(l.upper().replace(" ", "_"), l) for l in labels]
        fig = go.Figure(go.Sankey(
            arrangement="snap", valueformat="$,.0f",
            node=dict(label=labels, color=node_colors, pad=14, thickness=16, line=dict(width=0)),
            link=dict(source=src, target=dst, value=val, color=link_colors)))
        fig.update_layout(title="Where invoice dollars go", height=460, font=dict(size=12))
        st.plotly_chart(fig, width="stretch", config=PLOT)

        left, right = st.columns([1, 1.25])
        with left:
            mix = df[df.reasons != ""].reasons.str.split(",").explode().value_counts().sort_values()
            fig = go.Figure(go.Bar(x=mix.values, y=mix.index, orientation="h", marker_color=ui.AMBER,
                                   hovertext=[REASON_HELP.get(r, r) for r in mix.index], hoverinfo="text+x"))
            fig.update_layout(title="Why invoices stop", height=440, margin=dict(l=16, r=20, t=60, b=40))
            st.plotly_chart(fig, width="stretch", config=PLOT)
        with right:
            st.markdown(ui.section("Supplier scorecard",
                                   "AP friction is a supplier-quality signal for procurement, not only an AP metric."),
                        unsafe_allow_html=True)
            sc = supplier_scorecard(df)
            st.dataframe(sc, hide_index=True, width="stretch", height=380, column_config={
                "supplier_name": "Supplier", "invoices": "Invoices",
                "straight_through": st.column_config.ProgressColumn("No-touch", min_value=0, max_value=1,
                                                                    format="percent"),
                "exceptions": "Exceptions",
                "dollars_held": st.column_config.NumberColumn("$ held", format="dollar"),
                "overpayment_prevented": st.column_config.NumberColumn("Overbilling stopped", format="dollar"),
                "top_reason": "Top reason"})
            st.download_button("Download scorecard (CSV)", sc.to_csv(index=False), "supplier_scorecard.csv",
                                "text/csv")

# ===================================================================== policy simulator
with tabs[1]:
    st.markdown(ui.section("Policy what-if",
                           "Re-runs the same deterministic matcher over the labelled synthetic inbox. Looser "
                           "tolerances raise no-touch rate but let invoices through that the controller's standard "
                           "says need a person."), unsafe_allow_html=True)
    a, b, c = st.columns(3)
    pct = a.slider("Price tolerance (% of PO price)", 0.0, 15.0, policy.price_pct * 100, 0.5, format="%.1f%%") / 100
    cap = b.slider("Max $ variance per line", 0, 5000, int(policy.price_line_abs_cap), 50, format="$%d")
    over = c.slider("Units allowed above received", 0, 5, policy.qty_over_units)
    sim, sw = tradeoff(pct, float(cap), over)
    base, _ = tradeoff(policy.price_pct, policy.price_line_abs_cap, policy.qty_over_units)
    k = st.columns(4)
    d_st = (sim["straight_through"] - base["straight_through"]) * 100
    k[0].markdown(ui.kpi("No-touch rate", f"{sim['straight_through']:.0%}", f"{d_st:+.0f} pts vs policy",
                         "up" if d_st >= 0 else "down"), unsafe_allow_html=True)
    k[1].markdown(ui.kpi("False auto-approve", f"{sim['false_auto_approve']:.0%}", "should have stopped",
                         "down" if sim["false_auto_approve"] else "up"), unsafe_allow_html=True)
    k[2].markdown(ui.kpi("$ through that should stop", f"${sim['false_auto_approve_dollars'] / 1e3:,.0f}K",
                         "control risk", "down" if sim["false_auto_approve_dollars"] else "up"),
                  unsafe_allow_html=True)
    k[3].markdown(ui.kpi("False holds", f"{sim['false_holds']}", "clean invoices stopped (rework)",
                         "down" if sim["false_holds"] else "up"), unsafe_allow_html=True)
    st.write("")
    fig = go.Figure()
    fig.add_scatter(x=sw.price_tolerance, y=sw.straight_through, name="No-touch rate", mode="lines+markers",
                    line=dict(color=ui.GREEN, width=3))
    fig.add_scatter(x=sw.price_tolerance, y=sw.false_auto_approve, name="False auto-approve", mode="lines+markers",
                    line=dict(color=ui.ROSE, width=3))
    fig.add_vline(x=policy.price_pct, line=dict(color=ui.INDIGO, dash="dash"), annotation_text="current policy",
                  annotation_font_color=ui.INDIGO)
    fig.add_vline(x=pct, line=dict(color=ui.AMBER, dash="dot"), annotation_text="your setting",
                  annotation_position="bottom right", annotation_font_color=ui.AMBER)
    fig.update_layout(title="The trade-off: price tolerance sweep (no $ cap)", height=420,
                      xaxis=dict(tickformat=".0%", title="Price tolerance"), yaxis=dict(tickformat=".0%"))
    st.plotly_chart(fig, width="stretch", config=PLOT)
    st.caption("Tolerances are a controller's decision. This view shows the cost of each choice; it does not "
               "change `policy.toml`.")

# ===================================================================== single document
with tabs[2]:
    st.markdown(ui.section("Drop in a supplier document", "Invoice, packing slip or Certificate of Conformance"),
                unsafe_allow_html=True)
    docs = sorted(p.name for p in (OUT / "docs").glob("*.pdf"))
    l, r = st.columns(2)
    choice = l.selectbox("Pick a synthetic sample", ["(none)"] + docs)
    up = r.file_uploader("...or upload a PDF (max 5 MB)", type=["pdf"])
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
        st.caption(f"Type: {out.extraction.doc_type} · method: {out.extraction.method} · "
                   f"{out.extraction.seconds * 1000:.0f} ms")
        if out.extraction.data is None:
            st.markdown(ui.callout(f"Could not extract fields, so the document went to a person. "
                                   f"({out.extraction.error})", "warn"), unsafe_allow_html=True)
        if out.dock_check:
            st.markdown(ui.section("Dock check (packing slip vs PO)"), unsafe_allow_html=True)
            for m in out.dock_check:
                st.markdown(ui.callout(m, "good" if m.startswith("Packing slip matches") else "warn"),
                            unsafe_allow_html=True)
        if out.result:
            res = out.result
            st.markdown(f'<div class="hero" style="padding:18px 22px"><h2>{ui.status_pill(res.status.value)} '
                        f'&nbsp;Pay now ${res.payable_total:,.2f} of ${res.invoice_total:,.2f}</h2>'
                        f'<p>{html.escape(res.explanation)}</p></div>', unsafe_allow_html=True)
            if "DUPLICATE_INVOICE" in [x.value for x in res.reasons]:
                st.caption("This sample was already in the inbox, so processing it again shows duplicate detection.")
            st.dataframe(pd.DataFrame([{"line": x.line_no, "part": x.part_no, "mode": res.mode_by_line.get(x.line_no),
                                        "status": x.status.value, "reasons": ", ".join(y.value for y in x.reasons),
                                        "payable qty after review": x.payable_qty} for x in res.lines]),
                         hide_index=True, width="stretch")
        if out.extraction.data is not None:
            with st.expander("Extracted fields (JSON)"):
                st.json(json.loads(out.extraction.data.model_dump_json()))

# ===================================================================== exception queue
with tabs[3]:
    cols, rows = store.query("SELECT id, invoice_number, supplier_name, po_number, status, reasons, held_amount, "
                             "state, decided_by, decision_note FROM exception_queue ORDER BY held_amount DESC")
    qdf = pd.DataFrame(rows, columns=cols)
    f1, f2, f3 = st.columns([1, 1, 2])
    state = f1.segmented_control("Show", ["OPEN", "ALL"], default="OPEN")
    stat = f2.segmented_control("Status", ["HOLD", "BLOCK"], selection_mode="multi", default=["HOLD", "BLOCK"])
    sup = f3.multiselect("Supplier", sorted(qdf.supplier_name.dropna().unique()), placeholder="All suppliers")
    view = qdf if state == "ALL" else qdf[qdf.state == "OPEN"]
    view = view[view.status.isin(stat or ["HOLD", "BLOCK"])]
    if sup:
        view = view[view.supplier_name.isin(sup)]
    st.caption(f"{len(view)} exceptions · ${view.held_amount.sum():,.0f} held · sorted by dollars, largest first")
    st.dataframe(view.fillna({"decided_by": "—", "decision_note": "—"}), hide_index=True, width="stretch",
                 height=300, column_config={
        "held_amount": st.column_config.NumberColumn("$ held", format="dollar"),
        "decided_by": "Decided by", "decision_note": "Note"})
    if not view.empty:
        qid = st.selectbox("Work an exception", view.id.tolist(),
                           format_func=lambda i: (f"#{i} {qdf.set_index('id').loc[i, 'invoice_number']} · "
                                                  f"{qdf.set_index('id').loc[i, 'supplier_name']}"))
        _, rr = store.query("SELECT explanation, dispute_draft, invoice_number, status, reasons FROM exception_queue "
                            "WHERE id=?", (int(qid),))
        expl, draft_saved, inv_no, status, reasons = rr[0]
        st.markdown(f"{ui.status_pill(status)} &nbsp; " + " ".join(
            f'<span class="chip">{html.escape(REASON_HELP.get(x, x))}</span>' for x in reasons.split(",") if x),
            unsafe_allow_html=True)
        st.markdown(ui.callout(expl), unsafe_allow_html=True)
        note = st.text_input("Decision note (required for the audit trail)")
        b = st.columns(3)
        for col, dec in zip(b, ["APPROVED", "REJECTED", "DISPUTED"]):
            if col.button(dec.title(), key=dec, width="stretch"):
                try:
                    store.decide(int(qid), dec, actor, note)
                    st.toast(f"{dec} by {actor}. Logged.")
                    st.rerun()
                except ValueError as e:
                    st.error(str(e))
        _, res_rows = store.query("SELECT result FROM invoices WHERE invoice_number=? ORDER BY rowid DESC LIMIT 1",
                                  (inv_no,))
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
        if draft_saved:
            st.text_area("Dispute draft: review, edit, then send from your own mail client", draft_saved, height=300)

# ===================================================================== eval
with tabs[4]:
    if ev:
        k = st.columns(4)
        k[0].markdown(ui.kpi("Decision accuracy", f"{ev['decision_accuracy']:.0%}", f"{ev['invoices']} invoices",
                             "up"), unsafe_allow_html=True)
        k[1].markdown(ui.kpi("False auto-approve", f"{ev['false_auto_approve_rate']:.0%}", "the controller metric",
                             "up"), unsafe_allow_html=True)
        k[2].markdown(ui.kpi("False holds", f"{ev['false_hold_rate']:.0%}", "AP rework", "up"),
                      unsafe_allow_html=True)
        k[3].markdown(ui.kpi("Latency p50", f"{ev['latency_ms_p50']} ms", "per document", "flat"),
                      unsafe_allow_html=True)
        st.markdown(ui.callout("Template extractor: written for the generator's two layouts, so 100 % extraction is "
                               "an upper bound. Run `python -m r2p.evaluate --extractor ollama` to measure the LLM "
                               "on the same inbox.", "warn"), unsafe_allow_html=True)
    for f in sorted((ROOT / "eval").glob("results_*.md")):
        with st.expander(f.stem.replace("results_", "Full report: "), expanded=False):
            st.markdown(f.read_text())

# ===================================================================== audit
with tabs[5]:
    cols, rows = store.query("SELECT ts, actor, action, ref, detail FROM audit_log ORDER BY id DESC LIMIT 1000")
    audit = pd.DataFrame(rows, columns=cols)
    st.dataframe(audit, hide_index=True, width="stretch", height=520)
    st.download_button("Download audit log (CSV)", audit.to_csv(index=False), "audit_log.csv", "text/csv")

with tabs[6]:
    l, r = st.columns([1, 1])
    l.code((ROOT / "policy.toml").read_text(), language="toml")
    r.markdown(ui.section("Reason codes"), unsafe_allow_html=True)
    r.dataframe(pd.DataFrame(REASON_HELP.items(), columns=["code", "meaning"]), hide_index=True, width="stretch")
