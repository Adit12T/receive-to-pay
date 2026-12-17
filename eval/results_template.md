# Eval results (template extractor)

Run: 2026-12-17T04:11:19+00:00 | 306 documents | 209 invoices | synthetic data (see `r2p/generate.py`)

| Metric | Value |
|---|---|
| Field extraction accuracy | coc: 100.0%, invoice: 100.0% |
| Decision accuracy (PASS/HOLD/BLOCK) | 100.0% |
| **False auto-approve rate** | **0.0%** |
| False hold rate | 0.0% |
| Straight-through (no-touch) rate | 53.6% |
| Latency per document p50 / p95 | 1.8 ms / 2.2 ms |

## Per reason code

| Reason | Precision | Recall | Support |
|---|---|---|---|
| COC_MISSING | 1.000 | 1.000 | 11 |
| COC_REV_MISMATCH | 1.000 | 1.000 | 5 |
| DUPLICATE_INVOICE | 1.000 | 1.000 | 9 |
| LINE_NOT_ON_PO | 1.000 | 1.000 | 4 |
| NO_RECEIPT | 1.000 | 1.000 | 7 |
| PO_NOT_FOUND | 1.000 | 1.000 | 5 |
| PRICE_VARIANCE | 1.000 | 1.000 | 14 |
| QTY_EXCEEDS_ACCEPTED | 1.000 | 1.000 | 8 |
| QTY_EXCEEDS_PO | 1.000 | 1.000 | 5 |
| QTY_EXCEEDS_RECEIPT | 1.000 | 1.000 | 15 |
| SUPPLIER_MISMATCH | 1.000 | 1.000 | 5 |
| TOTAL_MISMATCH | 1.000 | 1.000 | 9 |

## Exact match by scenario (status AND reason set)

| Scenario | Correct |
|---|---|
| billed_more_than_received | 15/15 |
| clean | 70/70 |
| clean_partial_billing | 9/9 |
| clean_partial_receipt | 22/22 |
| coc_missing | 11/11 |
| coc_rev_mismatch | 5/5 |
| duplicate_invoice | 9/9 |
| failed_inspection | 8/8 |
| line_not_on_po | 4/4 |
| no_receipt | 7/7 |
| price_over_tolerance | 14/14 |
| price_within_tolerance | 11/11 |
| service_billed_over_po | 5/5 |
| supplier_mismatch | 5/5 |
| total_mismatch | 9/9 |
| unknown_po | 5/5 |

## Failures (first 25)

- none
