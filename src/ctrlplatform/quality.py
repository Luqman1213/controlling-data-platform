"""Data quality checks run before every monthly close.

Each check is a SQL query that returns the *offending* rows. ERROR checks
block the close; WARNING checks are reported for follow-up; INFO is context.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

import pandas as pd

from .db import query


@dataclass(frozen=True)
class Check:
    check_id: str
    severity: str        # ERROR | WARNING | INFO
    description: str
    sql: str


CHECKS = [
    Check("DQ01", "ERROR", "FI documents must balance to zero (per entity, document)",
          """SELECT entity_code, doc_no, ROUND(SUM(amount_lc), 2) AS imbalance
             FROM fact_gl WHERE period_key = :pk GROUP BY 1, 2 HAVING ABS(SUM(amount_lc)) > 0.005"""),
    Check("DQ02", "ERROR", "Duplicate FI line keys (entity, document, line)",
          """SELECT entity_code, doc_no, line_no, COUNT(*) AS n FROM fact_gl
             WHERE period_key = :pk GROUP BY 1, 2, 3 HAVING COUNT(*) > 1"""),
    Check("DQ03", "ERROR", "Accounts not in chart of accounts (FI, CO, budget)",
          """SELECT 'FI' AS src, account FROM fact_gl WHERE period_key = :pk
               AND account NOT IN (SELECT account FROM dim_account)
             UNION SELECT 'CO', account FROM fact_co WHERE period_key = :pk
               AND account NOT IN (SELECT account FROM dim_account)
             UNION SELECT 'BUD', account FROM fact_budget
               WHERE account NOT IN (SELECT account FROM dim_account)"""),
    Check("DQ04", "ERROR", "Missing FX rate for a currency used in the period",
          """SELECT DISTINCT 'FI' AS src, currency FROM fact_gl WHERE period_key = :pk AND amount_chf IS NULL
             UNION SELECT DISTINCT 'CO', currency FROM fact_co WHERE period_key = :pk AND amount_chf IS NULL
             UNION SELECT DISTINCT 'AUM', currency FROM fact_aum WHERE period_key = :pk AND aum_eop_chf IS NULL"""),
    Check("DQ05", "ERROR", "Cost centers unknown to the org structure",
          """SELECT 'FI' AS src, cost_center_id, COUNT(*) AS n FROM fact_gl
             WHERE period_key = :pk AND cost_center_id IS NOT NULL AND cc_version_key IS NULL GROUP BY 1, 2
             UNION ALL SELECT 'CO', cost_center_id, COUNT(*) FROM fact_co
             WHERE period_key = :pk AND cc_version_key IS NULL GROUP BY 1, 2"""),
    Check("DQ06", "ERROR", "P&L lines without cost center (CO assignment is mandatory)",
          """SELECT g.entity_code, g.doc_no, g.line_no, g.account FROM fact_gl g
             JOIN dim_account a ON a.account = g.account
             WHERE g.period_key = :pk AND a.account_type IN ('INCOME', 'EXPENSE') AND g.cost_center_id IS NULL"""),
    Check("DQ07", "WARNING", "FI postings on cost centers that were inactive on the posting date",
          """SELECT entity_code, doc_no, line_no, posting_date, cost_center_id, amount_lc FROM fact_gl
             WHERE period_key = :pk AND cost_center_id IS NOT NULL AND cc_version_key IS NOT NULL
               AND cc_active_on_posting_date = 0"""),
    Check("DQ08", "WARNING", "Company code of the posting differs from the cost center's legal entity",
          """SELECT g.entity_code, g.doc_no, g.line_no, g.cost_center_id, d.entity_code AS cc_entity
             FROM fact_gl g JOIN dim_cost_center d ON d.cc_version_key = g.cc_version_key
             WHERE g.period_key = :pk AND d.entity_code <> g.entity_code"""),
    Check("DQ09", "WARNING", "FX average rate moved more than the threshold vs prior month",
          """SELECT c.currency, p.avg_rate_to_chf AS prior, c.avg_rate_to_chf AS current,
                    ROUND(c.avg_rate_to_chf / p.avg_rate_to_chf - 1, 4) AS change
             FROM fx_rate c JOIN fx_rate p ON p.currency = c.currency AND p.period_key = :pk - 1
             WHERE c.period_key = :pk AND ABS(c.avg_rate_to_chf / p.avg_rate_to_chf - 1) > :fx_jump"""),
    Check("DQ10", "WARNING", "Net new money above 5% of AuM in a month (verify large inflows/outflows)",
          """SELECT entity_code, client_segment, nnm_chf, aum_eop_chf FROM fact_aum
             WHERE period_key = :pk AND ABS(nnm_chf) > 0.05 * aum_eop_chf"""),
    Check("DQ11", "WARNING", "Cost centers with actuals but no budget (unbudgeted units)",
          """SELECT DISTINCT a.entity_code, a.cost_center_id FROM fact_pl a
             WHERE a.scenario = 'ACT' AND a.period_key = :pk
               AND NOT EXISTS (SELECT 1 FROM fact_pl b WHERE b.scenario = 'BUD'
                               AND b.cost_center_id = a.cost_center_id)
               AND a.cost_center_id NOT LIKE 'CC99%'"""),
    Check("DQ12", "INFO", "Org change requests rejected by validation",
          """SELECT request_id, effective_date, action, node_id, reason FROM org_change_rejected"""),
]


def run_checks(con: sqlite3.Connection, period_key: int, fx_jump: float = 0.05) -> pd.DataFrame:
    run_at = datetime.now(UTC).isoformat(timespec="seconds")
    results = []
    for chk in CHECKS:
        params = {k: v for k, v in {"pk": period_key, "fx_jump": fx_jump}.items() if f":{k}" in chk.sql}
        try:
            rows = query(con, chk.sql, params)
        except Exception as exc:  # a broken check must not pass silently
            rows = pd.DataFrame({"error": [str(exc)]})
        results.append({
            "run_at": run_at, "period_key": period_key, "check_id": chk.check_id,
            "severity": chk.severity, "description": chk.description,
            "failed_rows": len(rows), "status": "PASS" if rows.empty else "FAIL",
            "sample": rows.head(5).to_json(orient="records") if len(rows) else None,
        })
    df = pd.DataFrame(results)
    con.execute("CREATE TABLE IF NOT EXISTS meta_dq_results (run_at TEXT, period_key INTEGER, check_id TEXT, "
                "severity TEXT, description TEXT, failed_rows INTEGER, status TEXT, sample TEXT)")
    con.execute("DELETE FROM meta_dq_results WHERE period_key = ?", (period_key,))
    df.to_sql("meta_dq_results", con, if_exists="append", index=False)
    con.commit()
    return df


def blocking_failures(results: pd.DataFrame) -> pd.DataFrame:
    return results[(results["severity"] == "ERROR") & (results["status"] == "FAIL")]
