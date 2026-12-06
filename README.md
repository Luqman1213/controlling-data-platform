# Controlling Data Platform – Private Bank Group

[![CI](https://github.com/Luqman1213/controlling-data-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/Luqman1213/controlling-data-platform/actions/workflows/ci.yml)

An end-to-end **controlling data landscape** for a fictional multi-entity Swiss private bank group
(*Rheinfeld Private Bank*: Basel parent plus Luxembourg, Monaco, UK, Singapore and Hong Kong).
It takes raw SAP FI/CO, Avaloq-style AuM and HR extracts and runs the **monthly close**: interface
validation, **org-structure maintenance (SCD2)**, a **star-schema data model for Power BI**,
**FI ↔ CO reconciliation**, data-quality gates, and a **management report** with budget variance
commentary (optionally drafted by an LLM).

All data is synthetic and generated reproducibly, so you can run the whole thing on a laptop in seconds.

![Management report](docs/img/report_top.png)

---

## Run it yourself (≈ 1 minute)

```bash
git clone https://github.com/Luqman1213/controlling-data-platform.git
cd controlling-data-platform
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# Optional: regenerate the source extracts (already committed in data/raw)
PYTHONPATH=src python -m ctrlplatform.generate

# Load Jan–Nov 2026 month by month and run the November close
PYTHONPATH=src python -m ctrlplatform.pipeline run-all --last-period 2026-11

pytest -q          # 23 unit and end-to-end tests
```

On Windows PowerShell use `$env:PYTHONPATH="src"` instead of the `PYTHONPATH=src` prefix
(or `pip install -e .` and call `ctrlplatform run-all --last-period 2026-11`).

Output of the November close:

```
Monthly close 2026-11
  1 ingest & contracts         OK
  2 org structure (SCD2)       OK
  3 core & marts (SQL)         OK
  4 data quality gate          OK
  5 FI/CO reconciliation       OK
  6 Power BI export            OK
  7 reports                    OK
  => CLOSED WITH OPEN ITEMS
             break_type  items  abs_difference_chf
                 TIMING      3          1284414.19
          MISSING_IN_CO      6          1207147.84
ALLOCATION_NOT_BALANCED      1           337012.70
        DUPLICATE_IN_CO      1            34037.21
      AMOUNT_DIFFERENCE      1             1130.83
     POSTED_TO_SUSPENSE      2                0.00
```

| Output | Where |
|---|---|
| Management report (HTML, self-contained) | [`reports/management_report_2026-11.html`](reports/management_report_2026-11.html) – [full-page preview](docs/img/report_full.png) |
| Reconciliation workbook for the controlling team | [`reports/reconciliation_2026-11.xlsx`](reports/reconciliation_2026-11.xlsx) |
| Power BI semantic model (TMDL) | [`powerbi/ControllingReport.SemanticModel`](powerbi/ControllingReport.SemanticModel/definition) |
| Star-schema exports for Power BI | [`powerbi/data/`](powerbi/data) |
| All DAX measures in one file | [`powerbi/measures.dax`](powerbi/measures.dax) |
| SQLite warehouse (all layers + audit tables) | `data/warehouse.sqlite` (created locally) |

---

## How this maps to the role

| Responsibility / requirement | Where it is in this project |
|---|---|
| Development of the controlling data landscape: databases, interfaces, automation of data flows | Layered SQLite warehouse (staging → core → marts), file interfaces with data contracts, one-command orchestration with step log (`meta_close_log`) and CI |
| Robust data models as foundation for Power BI | Star schema (`fact_pl`, `fact_aum`, `fact_fte` + conformed dimensions), SCD2 cost-center dimension, TMDL semantic model with relationships and 27 DAX measures, key-uniqueness tests |
| Monthly closing of the group and reconciliation of financial accounting with controlling data | `sql/03_reconciliation.sql`: three-level FI/CO reconciliation (totals, line matching, allocation balance), break classification with actions, Excel workbook |
| Management reports and analyses | HTML management report: KPIs, P&L month/YTD vs budget, result bridge, entities, business units, AuM/NNM, gross margin, cost/income, commentary |
| Maintenance of the organisational structures of the whole group | `org_structure.py`: CREATE/MOVE/RENAME/CLOSE change requests, validation rules, rejected-request log, SCD2 history, flattened hierarchy |
| SQL, Python, Power BI end-to-end (connection, transformation, modelling, visualisation) | SQL for all transformations and the reconciliation; Python for interfaces, orchestration and reporting; Power Query partitions, model, measures in TMDL |
| Data pipelines including interfaces | SAP FI export (semicolon-separated, `BUKRS/BELNR/SHKZG/DMBTR`…), CO line items, Avaloq AuM, HR FTE, budget, FX → validated, mapped, idempotently loaded with batch IDs and SHA-256 checksums |
| Openness to AI systems | `commentary.py`: optional LLM-drafted variance commentary from aggregated figures only, labelled as a draft, with deterministic fallback |
| Experience in the financial sector, SAP, Avaloq | Bank-specific KPIs (AuM, NNM, gross margin in bps, C/I ratio), SAP FI/CO concepts (primary vs secondary cost elements, allocations, suspense cost centers), multi-currency translation (average vs closing rates) |

---

## Architecture

```mermaid
flowchart LR
    subgraph Sources["Source systems (synthetic extracts)"]
        FI["SAP FI<br/>GL line items"]
        CO["SAP CO<br/>cost-center items + allocations"]
        AV["Avaloq<br/>AuM / NNM"]
        HR["HR<br/>FTE"]
        MD["Master data<br/>CoA, org, FX, budget"]
    end
    subgraph Platform["Controlling data platform"]
        IF["Interfaces<br/>data contracts, batch log"]
        STG[("Staging")]
        ORG["Org structure<br/>change requests → SCD2"]
        CORE[("Core star schema<br/>dims + facts")]
        DQ{"Data-quality gate<br/>12 checks"}
        REC["FI ↔ CO<br/>reconciliation"]
        MART[("Marts / KPIs")]
    end
    subgraph Consumers
        PBI["Power BI<br/>semantic model"]
        RPT["Management report<br/>HTML"]
        XLS["Recon workbook<br/>Excel"]
        AI["LLM commentary<br/>(optional)"]
    end
    FI & CO & AV & HR & MD --> IF --> STG --> CORE
    MD --> ORG --> CORE
    CORE --> DQ --> REC --> MART
    MART --> PBI & RPT
    REC --> XLS
    MART -. aggregated figures only .-> AI -.-> RPT
```

### Close sequence

| Step | What happens | Fails the close when |
|---|---|---|
| 1 Ingest | Each file is checked against its contract (columns, types, mandatory fields, allowed values, period), mapped to the canonical model and loaded idempotently. Every load is logged with batch ID, row count and SHA-256 in `meta_load_log`. | A delivery breaks its contract (the file is rejected as a whole) |
| 2 Org structure | Change requests effective up to period end are validated and applied; the result is the SCD2 table `org_versions` and the flattened `dim_cost_center`. | – (invalid requests are rejected and reported) |
| 3 Core & marts | `01_core.sql` builds dimensions and facts with as-of joins to the org version valid on the posting date and CHF translation; `02_marts.sql` builds reporting views. | SQL error |
| 4 DQ gate | 12 checks, e.g. unbalanced FI documents, unknown accounts or cost centers, missing FX rates, postings on closed cost centers, FX jumps, unbudgeted units. | Any **ERROR** check fails |
| 5 Reconciliation | FI vs CO by entity × account, line-level matching on the FI document reference, allocation balance. | – (open items are reported, close is flagged) |
| 6–7 Outputs | Power BI CSV export, Excel workbook, HTML management report. | – |

## Data model

```mermaid
erDiagram
    dim_period ||--o{ fact_pl : period_key
    dim_entity ||--o{ fact_pl : entity_code
    dim_account ||--o{ fact_pl : account
    dim_cost_center ||--o{ fact_pl : cc_version_key
    dim_period ||--o{ fact_aum : period_key
    dim_entity ||--o{ fact_aum : entity_code
    dim_period ||--o{ fact_fte : period_key
    dim_cost_center ||--o{ fact_fte : cc_version_key
    dim_period ||--o{ recon_breaks : period_key
    fact_pl {
        text scenario "ACT or BUD"
        int period_key FK
        text entity_code FK
        text account FK
        int cc_version_key FK
        real amount_lc
        real amount_chf
        real pl_amount_chf "income +, expenses -"
    }
    dim_cost_center {
        int cc_version_key PK
        text cost_center_id
        text business_unit_name
        text entity_code
        date valid_from
        date valid_to
        bool is_current
    }
    fact_aum {
        int period_key FK
        text entity_code FK
        text client_segment
        real aum_eop_chf
        real nnm_chf
    }
```

Design decisions (more in [`docs/data_model.md`](docs/data_model.md)):

* **Management P&L = FI primary postings + CO secondary allocations.** FI is complete and legally
  binding; the CO IT allocation (cost element 690100) moves cost from IT to the front units and nets to
  zero per entity. A test asserts that the management P&L ties to the ledger.
* **SCD2 cost centers with as-of joins.** A posting is attributed to the org version valid on its
  posting date, so moving *Wealth Planning* from Corporate Center to Private Banking in July does not
  restate the first half-year. Postings on closed cost centers still map for reporting but are flagged
  by DQ07.
* **Currency translation:** flows (P&L, NNM) at the monthly average rate, stocks (AuM) at the
  closing rate. Local-currency amounts are never summed across entities (`summarizeBy: none` in the model).
* **Sign convention:** `pl_amount_chf` is income positive and expenses negative, so
  `SUM(pl_amount_chf)` is the operating result and every variance sign means the effect on the result.

## FI ↔ CO reconciliation

The November extract contains realistic interface and master-data issues. The reconciliation finds
and classifies all of them, and the line-level items fully explain the entity × account differences
(asserted in the tests):

| Break type | Cause in practice | Suggested action |
|---|---|---|
| `MISSING_IN_CO` | FI line not transferred to CO | check interface log, re-trigger transfer |
| `TIMING` | posted on the last day(s) of the period, arrives in CO next month | monitor |
| `DUPLICATE_IN_CO` | interface re-sent a document | reverse the duplicate CO document |
| `AMOUNT_DIFFERENCE` | manual CO adjustment or rounding | investigate and align |
| `POSTED_TO_SUSPENSE` | FI posted to a cost center closed on 30 Sep; CO redirected it to suspense | reclassify to the successor cost center |
| `ALLOCATION_NOT_BALANCED` | receiver line of the Singapore IT allocation lost | rerun the allocation cycle |

## Org-structure maintenance

Seven change requests are processed during 2026; two are rejected by validation, as they should be:

| Request | Effective | Action | Result |
|---|---|---|---|
| OCR-2026-001 | 2026-04-01 | CREATE CC1005 *PB Central & Eastern Europe* | applied |
| OCR-2026-002 | 2026-07-01 | MOVE CC2032 *Wealth Planning* LU Corporate Center → LU Private Banking | applied (new SCD2 version) |
| OCR-2026-003 | 2026-08-01 | CLOSE business unit HK Corporate Center | **rejected** – has active cost centers |
| OCR-2026-004 | 2026-10-01 | CLOSE CC3002 *PB Monaco Desk 2* | applied |
| OCR-2026-005 | 2026-10-01 | RENAME CC1034 → *Risk, Legal & Compliance* | applied |
| OCR-2026-006 | 2026-11-01 | CREATE CC4002 *Family Office Desk* (UK) | applied |
| OCR-2026-007 | 2026-11-15 | MOVE CC4002 to a Singapore business unit | **rejected** – legal entity mismatch |

Validation rules: correct hierarchy level (group → legal entity → business unit → cost center),
parent must exist and be active, no cross-entity moves, no cycles, no closing nodes with active
children, IDs are never reused, effective dates only move forward.

## Power BI

`powerbi/ControllingReport.SemanticModel/` is the semantic model in **TMDL** (the text format behind
Power BI Projects / `.pbip`), generated by `scripts/build_powerbi_model.py` from the exported star
schema: 9 tables with Power Query partitions on the CSV exports, 11 relationships, sort-by columns,
hidden technical keys and 27 measures (actual/budget/variance, YTD, operating income/expenses/result,
C/I ratio, AuM end of period, average AuM, NNM, NNM growth, gross margin in bps, FTE, personnel cost
per FTE, open reconciliation items, DQ failures). Keeping the model as text makes it reviewable in
pull requests like the rest of the code.

To use it: in Power BI Desktop (Options → Preview features → *Power BI Project (.pbip) save option*
and *TMDL*), create a project, replace its `*.SemanticModel/definition` folder with this one, and set
the `DataFolder` parameter to your local `powerbi/data/` path. Alternatively load the CSVs in
`powerbi/data/` directly and paste the measures from [`powerbi/measures.dax`](powerbi/measures.dax).

> Note: the model and DAX were written and generated on Linux without Power BI Desktop, so they have
> not been opened in Power BI yet. The numbers they should reproduce are the ones in the HTML report,
> which is computed from the same marts.

## AI-assisted commentary

`commentary.py` drafts the variance commentary. By default it is deterministic and rule-based
(material variances by threshold in CHF and %). With `[ai] enabled = true` in
`config/settings.toml` and an `ANTHROPIC_API_KEY`, an LLM drafts the bullets instead, under bank-grade
guardrails:

* only the aggregated KPI and variance table is sent – no postings, clients or personal data;
* the prompt forbids invented causes ("driver to be confirmed by entity controller");
* the output is labelled as a draft for controlling review;
* any error falls back to the rule-based text, so the close never depends on an external service.

## Repository layout

```
config/settings.toml          tolerances, thresholds, paths, AI switch
data/raw/                     synthetic source extracts (SAP FI/CO, Avaloq, HR, master data)
src/ctrlplatform/
  generate.py                 synthetic data generator (deterministic, seed 42)
  interfaces.py               data contracts, canonical mapping, idempotent staging loads
  org_structure.py            org change requests → validated SCD2 hierarchy
  sql/01_core.sql             dimensions and facts (as-of joins, FX translation)
  sql/02_marts.sql            reporting views and KPIs
  sql/03_reconciliation.sql   FI ↔ CO reconciliation (3 levels)
  quality.py                  12 data-quality checks with severities
  reconciliation.py           break classification, Excel workbook
  reporting.py / templates/   management report (HTML, charts)
  commentary.py               rule-based or LLM variance commentary
  pipeline.py                 monthly close orchestration (CLI)
scripts/build_powerbi_model.py  generates the TMDL semantic model
powerbi/                      semantic model, DAX, CSV exports
reports/                      sample outputs of the November 2026 close
tests/                        23 unit and end-to-end tests (pytest), run in GitHub Actions
docs/                         data model and close runbook
```

## Scope and next steps

The project runs on SQLite for zero-setup portability; the SQL is standard and would port to
MS SQL Server, Snowflake or DuckDB with minor changes (`printf`, `julianday`). Natural extensions
in a production setting: scheduling (e.g. Airflow, or a SQL Server Agent job), direct SAP/Avaloq
connectors instead of files, a published Power BI dataset with row-level security per legal entity,
and an approval workflow for org change requests.

---

## Kurzbeschreibung (Deutsch)

Dieses Projekt bildet die Datenlandschaft eines Controlling-Teams einer (fiktiven) Schweizer
Privatbankgruppe ab: Schnittstellen für SAP FI/CO-, Avaloq- und HR-Extrakte mit Datenverträgen,
ein Sternschema als Grundlage für Power BI, die Pflege der Organisationsstruktur als SCD2-Historie
mit validierten Änderungsanträgen, die Abstimmung von Finanzbuchhaltung und Controlling (FI/CO) im
Monatsabschluss sowie einen Management-Report mit Budgetabweichungen, KPIs (AuM, Net New Money,
Bruttomarge, Cost/Income Ratio) und optional KI-gestützter Kommentierung. Alles ist automatisiert,
getestet und mit einem Befehl reproduzierbar.

*All companies, figures and people in this repository are fictional.*
