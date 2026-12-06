-- =====================================================================
-- Core layer: conformed dimensions and facts (star schema).
-- Rebuilt in full on every run from staging + org structure tables.
-- Inputs : stg_gl, stg_co, stg_budget, stg_fx, stg_accounts, stg_aum,
--          stg_fte, org_versions, dim_cost_center (SCD2, built in Python)
-- =====================================================================

DROP TABLE IF EXISTS dim_period;
CREATE TABLE dim_period AS
WITH RECURSIVE months(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM months WHERE n < 12),
years AS (SELECT DISTINCT CAST(substr(period, 1, 4) AS INTEGER) AS y FROM stg_budget)
SELECT
    y * 100 + n                                              AS period_key,
    printf('%04d-%02d', y, n)                                AS period,
    y                                                        AS year,
    n                                                        AS month,
    (n - 1) / 3 + 1                                          AS quarter,
    CASE n WHEN 1 THEN 'Jan' WHEN 2 THEN 'Feb' WHEN 3 THEN 'Mar' WHEN 4 THEN 'Apr'
           WHEN 5 THEN 'May' WHEN 6 THEN 'Jun' WHEN 7 THEN 'Jul' WHEN 8 THEN 'Aug'
           WHEN 9 THEN 'Sep' WHEN 10 THEN 'Oct' WHEN 11 THEN 'Nov' ELSE 'Dec' END AS month_name,
    printf('%04d-%02d-01', y, n)                             AS period_start,
    date(printf('%04d-%02d-01', y, n), '+1 month', '-1 day') AS period_end
FROM years CROSS JOIN months;

DROP TABLE IF EXISTS dim_entity;
CREATE TABLE dim_entity AS
SELECT entity_code, name AS entity_name, currency
FROM org_versions
WHERE node_type = 'LEGAL_ENTITY' AND valid_to = '9999-12-31';

DROP TABLE IF EXISTS dim_account;
CREATE TABLE dim_account AS
SELECT
    account,
    account_name,
    account_type,
    NULLIF(pl_line, '') AS pl_line,
    CASE NULLIF(pl_line, '')
        WHEN 'Net interest income' THEN 1
        WHEN 'Commission & fee income' THEN 2
        WHEN 'Trading income' THEN 3
        WHEN 'Personnel expenses' THEN 4
        WHEN 'General & administrative expenses' THEN 5
        WHEN 'Depreciation' THEN 6
    END AS pl_line_sort,
    CASE account_type WHEN 'INCOME' THEN 'Operating income'
                      WHEN 'BALANCE_SHEET' THEN NULL
                      ELSE 'Operating expenses' END AS pl_section
FROM stg_accounts;

DROP TABLE IF EXISTS fx_rate;
CREATE TABLE fx_rate AS
SELECT CAST(replace(period, '-', '') AS INTEGER) AS period_key, currency,
       avg_rate_to_chf, closing_rate_to_chf
FROM stg_fx;

-- As-of mapping of a posting to its cost-center version (SCD2):
--   cc_version_key            = most recent version that started on/before the posting date,
--                               so reporting still finds the right BU for late postings;
--   cc_active_on_posting_date = strict validity check, used by data quality.

-- ---------------------------------------------------------------------
-- FI general ledger (legal view)
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS fact_gl;
CREATE TABLE fact_gl AS
SELECT
    g.company_code                                   AS entity_code,
    g.doc_no, g.line_no,
    CAST(replace(g.period, '-', '') AS INTEGER)      AS period_key,
    g.posting_date,
    g.account,
    g.cost_center                                    AS cost_center_id,
    (SELECT d.cc_version_key FROM dim_cost_center d
      WHERE d.cost_center_id = g.cost_center AND d.valid_from <= g.posting_date
      ORDER BY d.valid_from DESC LIMIT 1)            AS cc_version_key,
    EXISTS (SELECT 1 FROM dim_cost_center d
      WHERE d.cost_center_id = g.cost_center
        AND g.posting_date BETWEEN d.valid_from AND d.valid_to) AS cc_active_on_posting_date,
    g.currency,
    g.amount_lc,
    ROUND(g.amount_lc * fx.avg_rate_to_chf, 2)       AS amount_chf,
    g.doc_type, g.text, g._batch_id
FROM stg_gl g
LEFT JOIN fx_rate fx
       ON fx.period_key = CAST(replace(g.period, '-', '') AS INTEGER) AND fx.currency = g.currency;

-- ---------------------------------------------------------------------
-- CO cost-center line items (management view, incl. allocations)
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS fact_co;
CREATE TABLE fact_co AS
SELECT
    c.co_doc_no,
    NULLIF(c.ref_company_code, '')                   AS ref_company_code,
    NULLIF(c.ref_doc_no, '')                         AS ref_doc_no,
    CAST(c.ref_line_no AS INTEGER)                   AS ref_line_no,
    CAST(replace(c.period, '-', '') AS INTEGER)      AS period_key,
    c.posting_date,
    c.cost_element                                   AS account,
    c.cost_center                                    AS cost_center_id,
    d.cc_version_key,
    d.entity_code,
    c.currency,
    c.amount_lc,
    ROUND(c.amount_lc * fx.avg_rate_to_chf, 2)       AS amount_chf,
    c.source,
    c._batch_id
FROM stg_co c
LEFT JOIN dim_cost_center d
       ON d.cc_version_key = (SELECT x.cc_version_key FROM dim_cost_center x
                               WHERE x.cost_center_id = c.cost_center AND x.valid_from <= c.posting_date
                               ORDER BY x.valid_from DESC LIMIT 1)
LEFT JOIN fx_rate fx
       ON fx.period_key = CAST(replace(c.period, '-', '') AS INTEGER) AND fx.currency = c.currency;

-- ---------------------------------------------------------------------
-- Budget (mapped to the latest org version at period end)
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS fact_budget;
CREATE TABLE fact_budget AS
SELECT
    b.version,
    p.period_key,
    b.company_code                                   AS entity_code,
    b.account,
    b.cost_center                                    AS cost_center_id,
    (SELECT d.cc_version_key FROM dim_cost_center d
      WHERE d.cost_center_id = b.cost_center AND d.valid_from <= p.period_end
      ORDER BY d.valid_from DESC LIMIT 1)            AS cc_version_key,
    b.currency,
    b.amount_lc,
    -- Budget is translated at the actual average rate of the month (constant-currency comparison
    -- would use the budget rate; documented in docs/data_model.md).
    ROUND(b.amount_lc * fx.avg_rate_to_chf, 2)       AS amount_chf
FROM stg_budget b
JOIN dim_period p ON p.period = b.period
LEFT JOIN fx_rate fx ON fx.period_key = p.period_key AND fx.currency = b.currency;

-- ---------------------------------------------------------------------
-- Management P&L fact: actuals (FI primary costs + CO allocations) and budget.
-- pl_amount_chf is sign-adjusted: income positive, expenses negative,
-- so SUM(pl_amount_chf) = operating result.
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS fact_pl;
CREATE TABLE fact_pl AS
SELECT 'ACT' AS scenario, g.period_key, g.entity_code, g.cost_center_id, g.cc_version_key, g.account,
       g.amount_lc, g.amount_chf, -g.amount_chf AS pl_amount_chf
FROM fact_gl g JOIN dim_account a ON a.account = g.account
WHERE a.account_type IN ('INCOME', 'EXPENSE')
UNION ALL
SELECT 'ACT', c.period_key, c.entity_code, c.cost_center_id, c.cc_version_key, c.account,
       c.amount_lc, c.amount_chf, -c.amount_chf
FROM fact_co c
WHERE c.source = 'ALLOC'
UNION ALL
SELECT 'BUD', b.period_key, b.entity_code, b.cost_center_id, b.cc_version_key, b.account,
       b.amount_lc, b.amount_chf, -b.amount_chf
FROM fact_budget b;

DROP TABLE IF EXISTS fact_aum;
CREATE TABLE fact_aum AS
SELECT
    CAST(replace(a.period, '-', '') AS INTEGER)      AS period_key,
    a.entity_code, a.client_segment, a.currency,
    a.aum_eop_lc, a.nnm_lc,
    ROUND(a.aum_eop_lc * fx.closing_rate_to_chf, 0)  AS aum_eop_chf,   -- stock: closing rate
    ROUND(a.nnm_lc * fx.avg_rate_to_chf, 0)          AS nnm_chf        -- flow: average rate
FROM stg_aum a
LEFT JOIN fx_rate fx
       ON fx.period_key = CAST(replace(a.period, '-', '') AS INTEGER) AND fx.currency = a.currency;

DROP TABLE IF EXISTS fact_fte;
CREATE TABLE fact_fte AS
SELECT
    p.period_key, f.cost_center AS cost_center_id,
    (SELECT d.cc_version_key FROM dim_cost_center d
      WHERE d.cost_center_id = f.cost_center AND d.valid_from <= p.period_end
      ORDER BY d.valid_from DESC LIMIT 1)            AS cc_version_key,
    f.fte
FROM stg_fte f JOIN dim_period p ON p.period = f.period;

CREATE INDEX IF NOT EXISTS ix_fact_pl ON fact_pl (period_key, entity_code, scenario);
CREATE INDEX IF NOT EXISTS ix_fact_gl ON fact_gl (entity_code, doc_no, line_no);
CREATE INDEX IF NOT EXISTS ix_fact_co ON fact_co (ref_company_code, ref_doc_no, ref_line_no);
