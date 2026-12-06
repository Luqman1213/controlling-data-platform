"""FI / CO reconciliation for the monthly close (SQL in sql/03_reconciliation.sql)."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .db import query, run_sql_file

BREAK_GUIDANCE = {
    "MISSING_IN_CO": "FI line not transferred to CO - check interface log / re-trigger transfer",
    "MISSING_IN_FI": "CO line without FI document - investigate manual CO posting",
    "TIMING": "Posted on last day(s) of period - expected in CO next period; monitor",
    "DUPLICATE_IN_CO": "Same FI line transferred twice - reverse duplicate CO document",
    "AMOUNT_DIFFERENCE": "Amounts differ - check manual CO adjustment / rounding",
    "POSTED_TO_SUSPENSE": "Cost center invalid on posting date - reclassify to successor cost center",
    "COST_CENTER_MISMATCH": "Different cost center in FI and CO - align master data",
    "ALLOCATION_NOT_BALANCED": "Allocation sender/receivers do not net to zero - rerun allocation cycle",
}

_DDL = """
CREATE TABLE IF NOT EXISTS recon_totals (
    period_key INTEGER, entity_code TEXT, account TEXT, currency TEXT,
    fi_amount_lc REAL, co_amount_lc REAL, difference_lc REAL, status TEXT);
CREATE TABLE IF NOT EXISTS recon_breaks (
    period_key INTEGER, entity_code TEXT, doc_no TEXT, line_no INTEGER, posting_date TEXT,
    account TEXT, fi_cost_center TEXT, co_cost_center TEXT, currency TEXT,
    fi_amount_lc REAL, co_amount_lc REAL, difference_lc REAL, break_type TEXT, co_docs TEXT);
"""


@dataclass
class ReconResult:
    totals: pd.DataFrame
    breaks: pd.DataFrame
    summary: pd.DataFrame

    @property
    def is_clean(self) -> bool:
        return self.breaks.empty and (self.totals["status"] == "MATCHED").all()


def reconcile(con: sqlite3.Connection, period: str, tolerance: float, timing_days: int,
              suspense_prefix: str = "CC99") -> ReconResult:
    con.executescript(_DDL)
    pk = int(period.replace("-", ""))
    period_end = query(con, "SELECT period_end FROM dim_period WHERE period_key = ?", (pk,)).iloc[0, 0]
    run_sql_file(con, "03_reconciliation.sql", {
        "period_key": pk, "period_end": period_end, "tolerance": tolerance,
        "timing_days": timing_days, "suspense_prefix": suspense_prefix})
    totals = query(con, "SELECT * FROM recon_totals WHERE period_key = ? ORDER BY entity_code, account", (pk,))
    breaks = query(con, "SELECT * FROM recon_breaks WHERE period_key = ? ORDER BY break_type, entity_code, doc_no",
                   (pk,))
    breaks["action"] = breaks["break_type"].map(BREAK_GUIDANCE)
    fx = query(con, "SELECT currency, avg_rate_to_chf FROM fx_rate WHERE period_key = ?", (pk,))
    b = breaks.merge(fx, on="currency", how="left")
    b["abs_difference_chf"] = (b["difference_lc"].abs() * b["avg_rate_to_chf"]).round(2)
    summary = (b.groupby("break_type", as_index=False)
                .agg(items=("break_type", "size"), abs_difference_chf=("abs_difference_chf", "sum"))
                .sort_values("abs_difference_chf", ascending=False))
    summary["action"] = summary["break_type"].map(BREAK_GUIDANCE)
    return ReconResult(totals=totals, breaks=breaks, summary=summary)


def export_excel(result: ReconResult, period: str, path: Path) -> Path:
    """Reconciliation workbook for the controlling team (summary, totals, open items)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    head_fill = PatternFill("solid", fgColor="1F3A5F")
    break_fill = PatternFill("solid", fgColor="FDE2E1")
    with pd.ExcelWriter(path, engine="openpyxl") as xw:
        cover = pd.DataFrame({
            "Item": ["Period", "Entity x account combinations", "Combinations with break",
                     "Open line items", "Status"],
            "Value": [period, len(result.totals), int((result.totals["status"] == "BREAK").sum()),
                      len(result.breaks), "CLEAN" if result.is_clean else "OPEN ITEMS - sign-off pending"],
        })
        cover.to_excel(xw, sheet_name="Summary", index=False)
        result.summary.to_excel(xw, sheet_name="Summary", index=False, startrow=8)
        result.totals.to_excel(xw, sheet_name="Entity x Account", index=False)
        result.breaks.to_excel(xw, sheet_name="Open items", index=False)
        for ws in xw.book.worksheets:
            for cell in ws[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = head_fill
            for col in ws.columns:
                width = max(len(str(c.value)) if c.value is not None else 0 for c in col)
                ws.column_dimensions[get_column_letter(col[0].column)].width = min(max(width + 2, 10), 70)
            ws.freeze_panes = "A2"
        ws = xw.book["Summary"]
        for cell in ws[9]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = head_fill
        ws = xw.book["Entity x Account"]
        status_col = [c.column for c in ws[1] if c.value == "status"][0]
        for row in ws.iter_rows(min_row=2):
            if row[status_col - 1].value == "BREAK":
                for cell in row:
                    cell.fill = break_fill
        for ws in xw.book.worksheets:
            for row in ws.iter_rows(min_row=2):
                for cell in row:
                    if isinstance(cell.value, float):
                        cell.number_format = "#,##0.00"
    return path
