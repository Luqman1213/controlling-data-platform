-- =====================================================================
-- FI / CO reconciliation for one closing period.
-- Parameters (named): :period_key, :period_end, :tolerance, :timing_days,
--                     :suspense_prefix
--
-- Level 1  entity x account totals (does controlling tie to the ledger?)
-- Level 2  line-level matching on the FI document reference (why not?)
-- Level 3  internal allocations must net to zero per entity
-- =====================================================================

DELETE FROM recon_totals      WHERE period_key = :period_key;
DELETE FROM recon_breaks      WHERE period_key = :period_key;

-- ---------------- Level 1: totals ----------------
INSERT INTO recon_totals
WITH fi AS (
    SELECT g.entity_code, g.account, g.currency, SUM(g.amount_lc) AS fi_amount_lc
    FROM fact_gl g JOIN dim_account a ON a.account = g.account
    WHERE g.period_key = :period_key AND a.account_type IN ('INCOME', 'EXPENSE')
    GROUP BY 1, 2, 3
),
co AS (
    SELECT c.entity_code, c.account, c.currency, SUM(c.amount_lc) AS co_amount_lc
    FROM fact_co c
    WHERE c.period_key = :period_key AND c.source = 'FI'
    GROUP BY 1, 2, 3
),
keys AS (SELECT entity_code, account, currency FROM fi UNION SELECT entity_code, account, currency FROM co)
SELECT :period_key AS period_key, k.entity_code, k.account, k.currency,
       COALESCE(fi.fi_amount_lc, 0) AS fi_amount_lc,
       COALESCE(co.co_amount_lc, 0) AS co_amount_lc,
       ROUND(COALESCE(fi.fi_amount_lc, 0) - COALESCE(co.co_amount_lc, 0), 2) AS difference_lc,
       CASE WHEN ABS(COALESCE(fi.fi_amount_lc, 0) - COALESCE(co.co_amount_lc, 0)) <= :tolerance
            THEN 'MATCHED' ELSE 'BREAK' END AS status
FROM keys k
LEFT JOIN fi ON fi.entity_code = k.entity_code AND fi.account = k.account AND fi.currency = k.currency
LEFT JOIN co ON co.entity_code = k.entity_code AND co.account = k.account AND co.currency = k.currency;

-- ---------------- Level 2: line matching ----------------
INSERT INTO recon_breaks
WITH fi AS (
    SELECT g.entity_code, g.doc_no, g.line_no, g.posting_date, g.account, g.cost_center_id,
           g.currency, g.amount_lc
    FROM fact_gl g JOIN dim_account a ON a.account = g.account
    WHERE g.period_key = :period_key AND a.account_type IN ('INCOME', 'EXPENSE')
),
co AS (   -- aggregate per FI reference to catch duplicates
    SELECT ref_company_code AS entity_code, ref_doc_no AS doc_no, ref_line_no AS line_no,
           COUNT(*) AS n_lines, SUM(amount_lc) AS amount_lc,
           MIN(cost_center_id) AS cost_center_id, MIN(account) AS account,
           GROUP_CONCAT(co_doc_no) AS co_docs
    FROM fact_co
    WHERE period_key = :period_key AND source = 'FI'
    GROUP BY 1, 2, 3
),
matched AS (
    SELECT COALESCE(fi.entity_code, co.entity_code) AS entity_code,
           COALESCE(fi.doc_no, co.doc_no)           AS doc_no,
           COALESCE(fi.line_no, co.line_no)         AS line_no,
           fi.posting_date, COALESCE(fi.account, co.account) AS account,
           fi.cost_center_id AS fi_cost_center, co.cost_center_id AS co_cost_center,
           fi.currency, fi.amount_lc AS fi_amount_lc, co.amount_lc AS co_amount_lc,
           co.n_lines, co.co_docs,
           fi.doc_no IS NULL AS fi_missing, co.doc_no IS NULL AS co_missing
    FROM fi FULL OUTER JOIN co
      ON co.entity_code = fi.entity_code AND co.doc_no = fi.doc_no AND co.line_no = fi.line_no
)
SELECT :period_key, entity_code, doc_no, line_no, posting_date, account,
       fi_cost_center, co_cost_center, currency, fi_amount_lc, co_amount_lc,
       ROUND(COALESCE(fi_amount_lc, 0) - COALESCE(co_amount_lc, 0), 2) AS difference_lc,
       CASE
           WHEN co_missing AND julianday(:period_end) - julianday(posting_date) < :timing_days THEN 'TIMING'
           WHEN co_missing                                   THEN 'MISSING_IN_CO'
           WHEN fi_missing                                   THEN 'MISSING_IN_FI'
           WHEN n_lines > 1                                  THEN 'DUPLICATE_IN_CO'
           WHEN ABS(fi_amount_lc - co_amount_lc) > :tolerance THEN 'AMOUNT_DIFFERENCE'
           WHEN co_cost_center LIKE :suspense_prefix || '%'  THEN 'POSTED_TO_SUSPENSE'
           WHEN fi_cost_center <> co_cost_center             THEN 'COST_CENTER_MISMATCH'
       END AS break_type,
       co_docs
FROM matched
WHERE co_missing OR fi_missing OR n_lines > 1
   OR ABS(COALESCE(fi_amount_lc, 0) - COALESCE(co_amount_lc, 0)) > :tolerance
   OR COALESCE(fi_cost_center, '') <> COALESCE(co_cost_center, '');

-- ---------------- Level 3: allocations net to zero ----------------
INSERT INTO recon_breaks
SELECT :period_key, entity_code, co_doc_no, NULL, MAX(posting_date), account,
       NULL, GROUP_CONCAT(cost_center_id), MAX(currency), 0, ROUND(SUM(amount_lc), 2),
       ROUND(-SUM(amount_lc), 2), 'ALLOCATION_NOT_BALANCED', co_doc_no
FROM fact_co
WHERE period_key = :period_key AND source = 'ALLOC'
GROUP BY entity_code, co_doc_no, account
HAVING ABS(SUM(amount_lc)) > :tolerance;
