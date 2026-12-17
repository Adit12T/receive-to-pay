"""Typed data models shared by the generator, extractor, matcher and UI.

All data in this project is SYNTHETIC. Companies, parts and people are fictional.
"""
from __future__ import annotations

from datetime import date
from enum import Enum

from pydantic import BaseModel, Field


class Category(str, Enum):
    """Part category decides the match mode (see policy.toml)."""

    CRITICAL = "critical"  # flight/pressure-critical hardware -> 4-way (needs inspection + CoC)
    STANDARD = "standard"  # normal stock parts -> 3-way
    SERVICE = "service"  # services, no physical receipt -> 2-way


class Status(str, Enum):
    # Match status, not a password: clears automatically.
    PASS = "PASS"  # nosec B105
    HOLD = "HOLD"  # human review: probably a fixable variance
    BLOCK = "BLOCK"  # human review: possible duplicate / fraud / wrong vendor


class Reason(str, Enum):
    PRICE_VARIANCE = "PRICE_VARIANCE"
    QTY_EXCEEDS_PO = "QTY_EXCEEDS_PO"
    QTY_EXCEEDS_RECEIPT = "QTY_EXCEEDS_RECEIPT"
    QTY_EXCEEDS_ACCEPTED = "QTY_EXCEEDS_ACCEPTED"
    INSPECTION_PENDING = "INSPECTION_PENDING"
    NO_RECEIPT = "NO_RECEIPT"
    COC_MISSING = "COC_MISSING"
    COC_REV_MISMATCH = "COC_REV_MISMATCH"
    LINE_NOT_ON_PO = "LINE_NOT_ON_PO"
    TOTAL_MISMATCH = "TOTAL_MISMATCH"
    DUPLICATE_INVOICE = "DUPLICATE_INVOICE"
    PO_NOT_FOUND = "PO_NOT_FOUND"
    SUPPLIER_MISMATCH = "SUPPLIER_MISMATCH"
    EXTRACTION_FAILED = "EXTRACTION_FAILED"


# Reasons that BLOCK (stop) instead of HOLD.
BLOCKING_REASONS = {
    Reason.DUPLICATE_INVOICE,
    Reason.PO_NOT_FOUND,
    Reason.SUPPLIER_MISMATCH,
}


# ---------- system-of-record objects (what ERP + receiving + QA know) ----------
class POLine(BaseModel):
    line_no: int
    part_no: str
    description: str
    revision: str
    category: Category
    qty: int
    unit_price: float


class PurchaseOrder(BaseModel):
    po_number: str
    supplier_id: str
    supplier_name: str
    order_date: date
    lines: list[POLine]


class Receipt(BaseModel):
    """Recorded at the dock (goods receipt)."""

    receipt_id: str
    po_number: str
    line_no: int
    qty_received: int
    lot_no: str
    received_date: date


class Inspection(BaseModel):
    """Incoming inspection result for a receipt (used in 4-way match)."""

    receipt_id: str
    qty_accepted: int
    qty_rejected: int


# ---------- supplier documents (what arrives in the inbox) ----------
class InvoiceLine(BaseModel):
    line_no: int = Field(description="PO line number the supplier is billing")
    part_no: str
    qty: int
    unit_price: float
    amount: float


class Invoice(BaseModel):
    invoice_number: str
    supplier_name: str
    po_number: str
    invoice_date: date
    lines: list[InvoiceLine]
    subtotal: float
    total: float


class CoC(BaseModel):
    """Certificate of Conformance from the supplier."""

    coc_number: str
    supplier_name: str
    po_number: str
    part_no: str
    revision: str
    lot_no: str
    spec: str
    qty: int


class PackingSlip(BaseModel):
    slip_number: str
    supplier_name: str
    po_number: str
    lines: list[dict]


# ---------- match output ----------
class LineResult(BaseModel):
    line_no: int
    part_no: str
    status: Status
    reasons: list[Reason] = []
    notes: list[str] = []
    payable_qty: int = 0
    payable_amount: float = 0.0


class MatchResult(BaseModel):
    invoice_number: str
    po_number: str
    supplier_name: str
    mode_by_line: dict[int, str] = {}
    status: Status
    reasons: list[Reason]
    lines: list[LineResult]
    invoice_total: float
    payable_total: float
    held_amount: float
    explanation: str
