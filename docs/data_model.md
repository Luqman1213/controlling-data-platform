# Data model

## Layers

| Layer | Tables | Built by | Refresh |
|---|---|---|---|
| Audit | `meta_load_log`, `meta_dq_results`, `meta_close_log` | Python | appended per run |
| Staging | `stg_gl`, `stg_co`, `stg_aum`, `stg_fte`, `stg_budget`, `stg_fx`, `stg_accounts` | `interfaces.py` | per period (periodic sources) or full (master data); idempotent |
| Org | `org_versions` (SCD2, all node types), `dim_cost_center` (flattened SCD2), `org_change_applied`, `org_change_rejected` | `org_structure.py` | full, as of period end |
| Core | `dim_period`, `dim_entity`, `dim_account`, `fx_rate`, `fact_gl`, `fact_co`, `fact_budget`, `fact_pl`, `fact_aum`, `fact_fte` | `sql/01_core.sql` | full rebuild |
| Marts | `v_pl_detail`, `v_pl_entity_month`, `v_kpi_entity_month` | `sql/02_marts.sql` | views |
| Reconciliation | `recon_totals`, `recon_breaks` | `sql/03_reconciliation.sql` | per period |

## Source interfaces

| Source | File | Format | Key mapping |
|---|---|---|---|
| SAP FI line items | `gl_postings_YYYY-MM.csv` | `;`-separated, SAP field names, `YYYYMMDD` dates | `BUKRS`→company code, `BELNR`/`BUZEI`→document/line, `SHKZG` S/H → sign of `DMBTR`, `HKONT`→account, `KOSTL`→cost center |
| SAP CO line items | `co_postings_YYYY-MM.csv` | CSV | `ref_*` = FI document reference (empty for allocations), `source` FI/ALLOC |
| Avaloq AuM | `aum_YYYY-MM.csv` | CSV | booking center → legal entity, AuM end of period and NNM in reference currency |
| HR | `fte_YYYY-MM.csv` | CSV | FTE per cost center |
| Budget | `budget_2026.csv` | CSV | same grain and sign as FI (cost center × account × month), incl. planned IT allocation |
| FX | `fx_rates.csv` | CSV | average and closing rate to CHF per month |
| Chart of accounts | `chart_of_accounts.csv` | CSV | account type and P&L line |
| Org | `org_master.csv`, `org_change_requests.csv` | CSV | see `org_structure.py` |

## Conventions

* **Amounts in FI convention** in staging and core (`amount_lc`, `amount_chf`): debit positive, credit
  negative. **Reporting convention** in `fact_pl.pl_amount_chf`: income positive, expenses negative.
* **FX:** P&L and NNM at the monthly average rate; AuM at the month-end closing rate. Budget is translated
  at actual average rates, so budget variances exclude FX effects on translation. A constant-currency
  view would add a budget-rate column to `fx_rate`.
* **Org as-of logic:** `cc_version_key` = latest version of the cost center that started on or before the
  posting date (period end for budget and FTE). `cc_active_on_posting_date` is the strict check used by DQ07.
* **Periods** are integer keys `YYYYMM` (`period_key`) to keep relationships simple in Power BI; the
  calendar is monthly because controlling reports by month.

## Data-quality checks

| ID | Severity | Check |
|---|---|---|
| DQ01 | ERROR | FI documents balance to zero |
| DQ02 | ERROR | No duplicate FI line keys |
| DQ03 | ERROR | All accounts exist in the chart of accounts |
| DQ04 | ERROR | FX rates exist for every currency used |
| DQ05 | ERROR | All cost centers exist in the org structure |
| DQ06 | ERROR | P&L postings carry a cost center |
| DQ07 | WARNING | No postings on cost centers inactive on the posting date |
| DQ08 | WARNING | Posting company code matches the cost center's legal entity |
| DQ09 | WARNING | FX average rate moves less than 5% month over month |
| DQ10 | WARNING | Monthly NNM below 5% of AuM |
| DQ11 | WARNING | No actuals on unbudgeted cost centers |
| DQ12 | INFO | Rejected org change requests |
