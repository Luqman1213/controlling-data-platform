# Monthly close runbook

| Working day | Step | Command / owner |
|---|---|---|
| WD-1 | Submit org change requests effective next month (`org_change_requests.csv`) | entity controllers |
| WD+1 | Source extracts delivered to `data/raw` (FI, CO, AuM, FTE) | SAP / Avaloq / HR interfaces |
| WD+1 | Run the close | `python -m ctrlplatform.pipeline close --period YYYY-MM` |
| WD+1 | If **ABORTED**: read the message (contract violation or blocking DQ check), fix the delivery, rerun. Reruns are idempotent. | data team |
| WD+2 | Work the open items in `reports/reconciliation_YYYY-MM.xlsx` (sheet *Open items*, column *action*) with entity controllers; rerun after corrections | group controlling |
| WD+2 | Review DQ warnings (inactive cost centers, unbudgeted units, FX jumps) | group controlling |
| WD+3 | Review and finalise the commentary in the management report; if the AI draft is enabled, verify every statement against the figures | head of controlling |
| WD+3 | Refresh the Power BI dataset from `powerbi/data` | BI |

## Sign-off criteria

* All ERROR-level DQ checks pass (enforced by the pipeline).
* `recon_totals` shows no unexplained break; remaining items are `TIMING` only, with an expected
  clearing date.
* Management P&L ties to the FI ledger (tested in `test_pl_ties_to_ledger`).

## Audit trail

* `meta_load_log`: every delivery with batch ID, row count, SHA-256, status, rejection reason.
* `meta_dq_results`: every check per run with sample offending rows (JSON).
* `meta_close_log`: every pipeline step with status and duration.
* `org_change_applied` / `org_change_rejected`: every org change request and its outcome.
