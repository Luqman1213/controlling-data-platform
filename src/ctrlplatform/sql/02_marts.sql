-- =====================================================================
-- Reporting marts (views) used by the management report and exported
-- for Power BI.
-- =====================================================================

DROP VIEW IF EXISTS v_pl_detail;
CREATE VIEW v_pl_detail AS
SELECT f.scenario, f.period_key, f.entity_code, e.entity_name,
       d.business_unit_name, f.cost_center_id, d.cost_center_name,
       f.account, a.account_name, a.pl_section, a.pl_line, a.pl_line_sort,
       f.pl_amount_chf
FROM fact_pl f
JOIN dim_account a ON a.account = f.account
LEFT JOIN dim_entity e ON e.entity_code = f.entity_code
LEFT JOIN dim_cost_center d ON d.cc_version_key = f.cc_version_key;

DROP VIEW IF EXISTS v_pl_entity_month;
CREATE VIEW v_pl_entity_month AS
SELECT scenario, period_key, entity_code, pl_section, pl_line, pl_line_sort,
       SUM(pl_amount_chf) AS amount_chf
FROM v_pl_detail
GROUP BY scenario, period_key, entity_code, pl_section, pl_line, pl_line_sort;

DROP VIEW IF EXISTS v_kpi_entity_month;
CREATE VIEW v_kpi_entity_month AS
WITH pl AS (
    SELECT period_key, entity_code,
        SUM(CASE WHEN scenario = 'ACT' AND pl_section = 'Operating income'   THEN amount_chf ELSE 0 END) AS income_act,
        -SUM(CASE WHEN scenario = 'ACT' AND pl_section = 'Operating expenses' THEN amount_chf ELSE 0 END) AS opex_act,
        SUM(CASE WHEN scenario = 'BUD' AND pl_section = 'Operating income'   THEN amount_chf ELSE 0 END) AS income_bud,
        -SUM(CASE WHEN scenario = 'BUD' AND pl_section = 'Operating expenses' THEN amount_chf ELSE 0 END) AS opex_bud
    FROM v_pl_entity_month
    GROUP BY period_key, entity_code
),
aum AS (
    SELECT period_key, entity_code, SUM(aum_eop_chf) AS aum_eop_chf, SUM(nnm_chf) AS nnm_chf
    FROM fact_aum GROUP BY period_key, entity_code
),
fte AS (
    SELECT f.period_key, d.entity_code, SUM(f.fte) AS fte
    FROM fact_fte f JOIN dim_cost_center d ON d.cc_version_key = f.cc_version_key
    GROUP BY f.period_key, d.entity_code
)
SELECT pl.period_key, pl.entity_code,
       pl.income_act, pl.opex_act, pl.income_act - pl.opex_act AS result_act,
       pl.income_bud, pl.opex_bud, pl.income_bud - pl.opex_bud AS result_bud,
       pl.opex_act / NULLIF(pl.income_act, 0) AS cost_income_ratio_act,
       pl.opex_bud / NULLIF(pl.income_bud, 0) AS cost_income_ratio_bud,
       aum.aum_eop_chf, aum.nnm_chf, fte.fte
FROM pl
LEFT JOIN aum ON aum.period_key = pl.period_key AND aum.entity_code = pl.entity_code
LEFT JOIN fte ON fte.period_key = pl.period_key AND fte.entity_code = pl.entity_code;
