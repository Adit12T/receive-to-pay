"""SQLite system of record + AP work tables (exception queue, audit log).

SQLite keeps the demo zero-setup. The tables are plain SQL, so moving to
PostgreSQL means changing the connection, not the design.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .match import MatchContext
from .models import CoC, Inspection, MatchResult, PurchaseOrder, Receipt, Status

SCHEMA = """
CREATE TABLE IF NOT EXISTS purchase_orders (po_number TEXT PRIMARY KEY, supplier_name TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS receipts (receipt_id TEXT PRIMARY KEY, po_number TEXT, line_no INT, body TEXT);
CREATE TABLE IF NOT EXISTS inspections (receipt_id TEXT PRIMARY KEY, body TEXT);
CREATE TABLE IF NOT EXISTS cocs (coc_number TEXT PRIMARY KEY, po_number TEXT, body TEXT, source_doc TEXT);
CREATE TABLE IF NOT EXISTS invoices (
    invoice_number TEXT, supplier_name TEXT, po_number TEXT, total REAL, status TEXT,
    reasons TEXT, result TEXT, source_doc TEXT, processed_at TEXT);
CREATE TABLE IF NOT EXISTS exception_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_number TEXT, supplier_name TEXT, po_number TEXT,
    status TEXT, reasons TEXT, held_amount REAL, explanation TEXT,
    state TEXT DEFAULT 'OPEN', decided_by TEXT, decision_note TEXT, decided_at TEXT, dispute_draft TEXT);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, actor TEXT, action TEXT, ref TEXT, detail TEXT);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str | Path, reset: bool = False):
        path = Path(path)
        if reset and path.exists():
            path.unlink()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.commit()
        self.db.close()

    # ---------------- system of record
    def add_po(self, po: PurchaseOrder):
        self.db.execute("INSERT INTO purchase_orders VALUES (?,?,?)",
                        (po.po_number, po.supplier_name, po.model_dump_json()))

    def add_receipt(self, r: Receipt):
        self.db.execute("INSERT INTO receipts VALUES (?,?,?,?)", (r.receipt_id, r.po_number, r.line_no,
                                                                   r.model_dump_json()))

    def add_inspection(self, i: Inspection):
        self.db.execute("INSERT INTO inspections VALUES (?,?)", (i.receipt_id, i.model_dump_json()))

    def add_coc(self, c: CoC, source_doc: str = "", actor: str = "intake-agent"):
        self.db.execute("INSERT OR REPLACE INTO cocs VALUES (?,?,?,?)",
                        (c.coc_number, c.po_number, c.model_dump_json(), source_doc))
        self.log(actor, "COC_INGESTED", c.coc_number, f"{c.part_no} rev {c.revision} lot {c.lot_no}")

    def reset_ap_tables(self):
        self.db.executescript("DELETE FROM cocs; DELETE FROM invoices; "
                              "DELETE FROM exception_queue; DELETE FROM audit_log;")
        self.db.commit()

    def context(self) -> MatchContext:
        pos = {r[0]: PurchaseOrder.model_validate_json(r[1])
               for r in self.db.execute("SELECT po_number, body FROM purchase_orders")}
        receipts = [Receipt.model_validate_json(r[0]) for r in self.db.execute("SELECT body FROM receipts")]
        insp = {r[0]: Inspection.model_validate_json(r[1])
                for r in self.db.execute("SELECT receipt_id, body FROM inspections")}
        cocs = [CoC.model_validate_json(r[0]) for r in self.db.execute("SELECT body FROM cocs")]
        prior, prior_qty = {}, {}
        for supplier, number, total, status, result in self.db.execute(
                "SELECT supplier_name, invoice_number, total, status, result FROM invoices"):
            prior[(supplier, number)] = total
            if status != Status.BLOCK.value:
                res = MatchResult.model_validate_json(result)
                for l in res.lines:
                    key = (res.po_number, l.line_no)
                    billed = json.loads(result)["_billed"].get(str(l.line_no), 0)
                    prior_qty[key] = prior_qty.get(key, 0) + billed
        return MatchContext(pos=pos, receipts=receipts, inspections=insp, cocs=cocs,
                            prior_invoices=prior, prior_invoiced_qty=prior_qty)

    # ---------------- AP work
    def record_invoice(self, res: MatchResult, billed: dict[int, int], source_doc: str = "",
                       actor: str = "match-engine"):
        body = json.loads(res.model_dump_json())
        body["_billed"] = {str(k): v for k, v in billed.items()}
        self.db.execute("INSERT INTO invoices VALUES (?,?,?,?,?,?,?,?,?)",
                        (res.invoice_number, res.supplier_name, res.po_number, res.invoice_total,
                         res.status.value, ",".join(r.value for r in res.reasons), json.dumps(body),
                         source_doc, _now()))
        self.log(actor, f"MATCH_{res.status.value}", res.invoice_number,
                 ",".join(r.value for r in res.reasons) or "clean")
        if res.status is not Status.PASS:
            self.db.execute(
                "INSERT INTO exception_queue (invoice_number, supplier_name, po_number, status, reasons,"
                " held_amount, explanation) VALUES (?,?,?,?,?,?,?)",
                (res.invoice_number, res.supplier_name, res.po_number, res.status.value,
                 ",".join(r.value for r in res.reasons), res.held_amount, res.explanation))
        self.db.commit()

    def decide(self, queue_id: int, decision: str, actor: str, note: str):
        if decision not in ("APPROVED", "REJECTED", "DISPUTED"):
            raise ValueError("decision must be APPROVED, REJECTED or DISPUTED")
        if not note.strip():
            raise ValueError("a decision note is required for the audit trail")
        self.db.execute("UPDATE exception_queue SET state=?, decided_by=?, decision_note=?, decided_at=? "
                        "WHERE id=? AND state='OPEN'", (decision, actor, note, _now(), queue_id))
        ref = self.db.execute("SELECT invoice_number FROM exception_queue WHERE id=?", (queue_id,)).fetchone()
        self.log(actor, f"EXCEPTION_{decision}", ref[0] if ref else str(queue_id), note)
        self.db.commit()

    def save_dispute_draft(self, queue_id: int, draft: str, actor: str):
        self.db.execute("UPDATE exception_queue SET dispute_draft=? WHERE id=?", (draft, queue_id))
        self.log(actor, "DISPUTE_DRAFTED", str(queue_id), "draft saved, NOT sent")
        self.db.commit()

    def log(self, actor: str, action: str, ref: str, detail: str):
        self.db.execute("INSERT INTO audit_log (ts, actor, action, ref, detail) VALUES (?,?,?,?,?)",
                        (_now(), actor, action, ref, detail))

    def query(self, sql: str, params: tuple = ()):
        cur = self.db.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return cols, cur.fetchall()
