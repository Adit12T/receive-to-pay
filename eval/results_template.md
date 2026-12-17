# Eval results (template extractor)

Run: 2026-12-17T04:33:06+00:00 | 301 documents | 207 invoices | synthetic data (see `r2p/generate.py`)

| Metric | Value |
|---|---|
| Field extraction accuracy | coc: 100.0%, invoice: 100.0% |
| Decision accuracy (PASS/HOLD/BLOCK) | 100.0% |
| **False auto-approve rate** | **0.0%** |
| False hold rate | 0.0% |
| Straight-through (no-touch) rate | 56.0% |
| Latency per document p50 / p95 | 1.7 ms / 1.8 ms |

## Per reason code

| Reason | Precision | Recall | Support |
|---|---|---|---|
| COC_MISSING | 1.000 | 1.000 | 4 |
| COC_REV_MISMATCH | 1.000 | 1.000 | 7 |
| DUPLICATE_INVOICE | 1.000 | 1.000 | 7 |
| INSPECTION_PENDING | 1.000 | 1.000 | 5 |
| LINE_NOT_ON_PO | 1.000 | 1.000 | 6 |
| NO_RECEIPT | 1.000 | 1.000 | 7 |
| PO_NOT_FOUND | 1.000 | 1.000 | 7 |
| PRICE_VARIANCE | 1.000 | 1.000 | 17 |
| QTY_EXCEEDS_ACCEPTED | 1.000 | 1.000 | 5 |
| QTY_EXCEEDS_PO | 1.000 | 1.000 | 7 |
| QTY_EXCEEDS_RECEIPT | 1.000 | 1.000 | 10 |
| SUPPLIER_MISMATCH | 1.000 | 1.000 | 4 |
| TOTAL_MISMATCH | 1.000 | 1.000 | 5 |

## Exact match by scenario (status AND reason set)

| Scenario | Correct |
|---|---|
| billed_more_than_received | 10/10 |
| clean | 80/80 |
| clean_partial_billing | 7/7 |
| clean_partial_receipt | 15/15 |
| coc_missing | 4/4 |
| coc_rev_mismatch | 7/7 |
| duplicate_invoice | 7/7 |
| failed_inspection | 5/5 |
| inspection_pending | 5/5 |
| line_not_on_po | 6/6 |
| no_receipt | 7/7 |
| price_over_tolerance | 17/17 |
| price_within_tolerance | 14/14 |
| service_billed_over_po | 7/7 |
| supplier_mismatch | 4/4 |
| total_mismatch | 5/5 |
| unknown_po | 7/7 |

## Failures (first 25)

- none
