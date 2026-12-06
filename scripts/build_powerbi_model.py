"""Generate the Power BI semantic model (TMDL / PBIP format) from the exported star schema.

Output: powerbi/ControllingReport.SemanticModel/
  definition.pbism
  definition/{database,model,expressions,relationships}.tmdl
  definition/tables/<table>.tmdl   (columns, Power Query partition, DAX measures)

The model is plain text, so it is diff-able and reviewable in Git like any other code.
Run after `ctrlplatform run-all` has exported powerbi/data/*.csv.
"""
from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "powerbi" / "data"
OUT = ROOT / "powerbi" / "ControllingReport.SemanticModel"
DEF = OUT / "definition"

TABLES = {
    "dim_period": "Calendar (months)",
    "dim_entity": "Legal entities",
    "dim_account": "Chart of accounts with P&L line mapping",
    "dim_cost_center": "Cost centers, SCD2 (one row per org version)",
    "fact_pl": "Management P&L, actual and budget, CHF",
    "fact_aum": "Assets under management and net new money",
    "fact_fte": "Headcount per cost center",
    "recon_breaks": "Open FI/CO reconciliation items",
    "meta_dq_results": "Data-quality check results",
}
DATE_COLS = {"period_start", "period_end", "valid_from", "valid_to", "posting_date"}
TEXT_COLS = {"account", "doc_no", "co_docs", "cost_center_id", "fi_cost_center", "co_cost_center"}
SORT_BY = {"pl_line": "pl_line_sort", "month_name": "month"}
HIDDEN_KEYS = {"cc_version_key", "period_key", "_batch_id"}

RELATIONSHIPS = [
    ("fact_pl", "period_key", "dim_period", "period_key"),
    ("fact_pl", "entity_code", "dim_entity", "entity_code"),
    ("fact_pl", "account", "dim_account", "account"),
    ("fact_pl", "cc_version_key", "dim_cost_center", "cc_version_key"),
    ("fact_aum", "period_key", "dim_period", "period_key"),
    ("fact_aum", "entity_code", "dim_entity", "entity_code"),
    ("fact_fte", "period_key", "dim_period", "period_key"),
    ("fact_fte", "cc_version_key", "dim_cost_center", "cc_version_key"),
    ("recon_breaks", "period_key", "dim_period", "period_key"),
    ("recon_breaks", "entity_code", "dim_entity", "entity_code"),
    ("meta_dq_results", "period_key", "dim_period", "period_key"),
]

# (name, expression, format, display folder)
MEASURES = {
    "fact_pl": [
        ("Actual", 'CALCULATE ( SUM ( fact_pl[pl_amount_chf] ), fact_pl[scenario] = "ACT" )', "#,0", "P&L"),
        ("Budget", 'CALCULATE ( SUM ( fact_pl[pl_amount_chf] ), fact_pl[scenario] = "BUD" )', "#,0", "P&L"),
        ("Variance", "[Actual] - [Budget]", "+#,0;-#,0;0", "P&L"),
        ("Variance %", "DIVIDE ( [Variance], ABS ( [Budget] ) )", "+0.0%;-0.0%;0.0%", "P&L"),
        ("Actual YTD", "CALCULATE ( [Actual], DATESYTD_PERIOD )", "#,0", "P&L YTD"),
        ("Budget YTD", "CALCULATE ( [Budget], DATESYTD_PERIOD )", "#,0", "P&L YTD"),
        ("Variance YTD", "[Actual YTD] - [Budget YTD]", "+#,0;-#,0;0", "P&L YTD"),
        ("Variance YTD %", "DIVIDE ( [Variance YTD], ABS ( [Budget YTD] ) )", "+0.0%;-0.0%;0.0%", "P&L YTD"),
        ("Operating Income", 'CALCULATE ( [Actual], dim_account[pl_section] = "Operating income" )', "#,0", "KPI"),
        ("Operating Expenses", '- CALCULATE ( [Actual], dim_account[pl_section] = "Operating expenses" )', "#,0",
         "KPI"),
        ("Operating Result", "[Operating Income] - [Operating Expenses]", "#,0", "KPI"),
        ("Operating Income Budget", 'CALCULATE ( [Budget], dim_account[pl_section] = "Operating income" )', "#,0",
         "KPI"),
        ("Operating Expenses Budget", '- CALCULATE ( [Budget], dim_account[pl_section] = "Operating expenses" )',
         "#,0", "KPI"),
        ("Cost Income Ratio", "DIVIDE ( [Operating Expenses], [Operating Income] )", "0.0%", "KPI"),
        ("Cost Income Ratio Budget", "DIVIDE ( [Operating Expenses Budget], [Operating Income Budget] )", "0.0%",
         "KPI"),
        ("Months With Actuals", 'CALCULATE ( DISTINCTCOUNT ( fact_pl[period_key] ), fact_pl[scenario] = "ACT" )',
         "0", "KPI"),
        ("Gross Margin bps", "DIVIDE ( [Operating Income], [Avg AuM] ) * DIVIDE ( 12, [Months With Actuals] ) "
         "* 10000", "0.0", "KPI"),
    ],
    "fact_aum": [
        ("AuM EoP", "VAR _p = MAX ( fact_aum[period_key] ) RETURN CALCULATE ( SUM ( fact_aum[aum_eop_chf] ), "
         "fact_aum[period_key] = _p )", "#,0", "AuM"),
        ("Avg AuM", "AVERAGEX ( VALUES ( fact_aum[period_key] ), CALCULATE ( SUM ( fact_aum[aum_eop_chf] ) ) )",
         "#,0", "AuM"),
        ("Net New Money", "SUM ( fact_aum[nnm_chf] )", "#,0", "AuM"),
        ("NNM Growth Annualised", "DIVIDE ( [Net New Money], [Avg AuM] ) * DIVIDE ( 12, "
         "DISTINCTCOUNT ( fact_aum[period_key] ) )", "0.0%", "AuM"),
    ],
    "fact_fte": [
        ("FTE EoP", "VAR _p = MAX ( fact_fte[period_key] ) RETURN CALCULATE ( SUM ( fact_fte[fte] ), "
         "fact_fte[period_key] = _p )", "#,0", "Headcount"),
        ("Personnel Cost per FTE", 'DIVIDE ( - CALCULATE ( [Actual], dim_account[pl_line] = "Personnel expenses" ), '
         "AVERAGEX ( VALUES ( fact_fte[period_key] ), CALCULATE ( SUM ( fact_fte[fte] ) ) ) ) "
         "* DIVIDE ( 12, DISTINCTCOUNT ( fact_fte[period_key] ) )", "#,0", "Headcount"),
    ],
    "recon_breaks": [
        ("Open Recon Items", "COUNTROWS ( recon_breaks )", "#,0", "Close"),
        ("Open Recon Amount LC", "SUMX ( recon_breaks, ABS ( recon_breaks[difference_lc] ) )", "#,0", "Close"),
    ],
    "meta_dq_results": [
        ("DQ Checks Failed", 'CALCULATE ( COUNTROWS ( meta_dq_results ), meta_dq_results[status] = "FAIL" )',
         "#,0", "Close"),
        ("DQ Blocking Failures", 'CALCULATE ( COUNTROWS ( meta_dq_results ), meta_dq_results[status] = "FAIL", '
         'meta_dq_results[severity] = "ERROR" )', "#,0", "Close"),
    ],
}
# YTD within the selected year up to the latest selected month (works on a month-key calendar).
YTD_FILTER = ("FILTER ( ALL ( dim_period ), dim_period[year] = MAX ( dim_period[year] ) "
              "&& dim_period[period_key] <= MAX ( dim_period[period_key] ) )")


def _types(series: pd.Series, col: str) -> tuple[str, str]:
    if col in DATE_COLS:
        return "dateTime", "type date"
    if col in TEXT_COLS:
        return "string", "type text"
    if pd.api.types.is_integer_dtype(series):
        return "int64", "Int64.Type"
    if pd.api.types.is_float_dtype(series):
        return "double", "type number"
    return "string", "type text"


def _tag(*key: str) -> str:
    """Deterministic lineage tags, so regenerating the model produces no Git noise."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "ctrlplatform/" + "/".join(key)))


def table_tmdl(name: str, df: pd.DataFrame) -> str:
    lines = [f"/// {TABLES[name]}", f"table {name}", f"\tlineageTag: {_tag(name)}", ""]
    for m_name, expr, fmt, folder in MEASURES.get(name, []):
        lines += [f"\tmeasure '{m_name}' = {expr.replace('DATESYTD_PERIOD', YTD_FILTER)}",
                  f"\t\tformatString: {fmt}", f"\t\tdisplayFolder: {folder}",
                  f"\t\tlineageTag: {_tag(name, m_name)}", ""]
    types = []
    for col in df.columns:
        dt, m_type = _types(df[col], col)
        types.append(f'{{"{col}", {m_type}}}')
        # Local-currency amounts must never be added across currencies.
        summarize = "sum" if dt == "double" and not col.endswith("_lc") and "rate" not in col else "none"
        lines += [f"\tcolumn {col}", f"\t\tdataType: {dt}"]
        if col in HIDDEN_KEYS or col.endswith("_id") and name.startswith("fact"):
            lines.append("\t\tisHidden")
        if dt == "dateTime":
            lines.append("\t\tformatString: yyyy-mm-dd")
        if col in SORT_BY:
            lines.append(f"\t\tsortByColumn: {SORT_BY[col]}")
        lines += [f"\t\tlineageTag: {_tag(name, col)}", f"\t\tsummarizeBy: {summarize}", f"\t\tsourceColumn: {col}", ""]
    m = ("let\n"
         f'\t\t\t\t    Source = Csv.Document(File.Contents(DataFolder & "{name}.csv"), '
         "[Delimiter = \",\", Encoding = 65001, QuoteStyle = QuoteStyle.Csv]),\n"
         "\t\t\t\t    Promoted = Table.PromoteHeaders(Source, [PromoteAllScalars = true]),\n"
         f"\t\t\t\t    Typed = Table.TransformColumnTypes(Promoted, {{{', '.join(types)}}}, \"en-US\")\n"
         "\t\t\t\tin\n\t\t\t\t    Typed")
    lines += [f"\tpartition {name} = m", "\t\tmode: import", "\t\tsource =", f"\t\t\t\t{m}", ""]
    return "\n".join(lines)


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    (DEF / "tables").mkdir(parents=True)
    (OUT / "definition.pbism").write_text(json.dumps({"version": "4.0", "settings": {}}, indent=2))
    (DEF / "database.tmdl").write_text("database\n\tcompatibilityLevel: 1600\n")
    (DEF / "model.tmdl").write_text(
        "model Model\n\tculture: en-US\n\tdefaultPowerBIDataSourceVersion: powerBI_V3\n"
        "\tdiscourageImplicitMeasures\n\tsourceQueryCulture: en-US\n\n"
        + "".join(f"ref table {t}\n" for t in TABLES))
    (DEF / "expressions.tmdl").write_text(
        "/// Folder containing the CSV exports (powerbi/data). Change to your local clone path.\n"
        'expression DataFolder = "C:\\controlling-data-platform\\powerbi\\data\\" '
        'meta [IsParameterQuery = true, Type = "Text", IsParameterQueryRequired = true]\n'
        f"\tlineageTag: {_tag('DataFolder')}\n")
    rel = []
    for f_tbl, f_col, d_tbl, d_col in RELATIONSHIPS:
        rel += [f"relationship {_tag(f_tbl, f_col, d_tbl)}", f"\tfromColumn: {f_tbl}.{f_col}",
                f"\ttoColumn: {d_tbl}.{d_col}", ""]
    (DEF / "relationships.tmdl").write_text("\n".join(rel))
    for t in TABLES:
        df = pd.read_csv(DATA / f"{t}.csv", nrows=2000)
        (DEF / "tables" / f"{t}.tmdl").write_text(table_tmdl(t, df))
    # Flat list of all DAX measures for reviewers.
    with open(ROOT / "powerbi" / "measures.dax", "w") as fh:
        fh.write("// All DAX measures of the semantic model (generated by scripts/build_powerbi_model.py)\n\n")
        for t, ms in MEASURES.items():
            for m_name, expr, fmt, folder in ms:
                fh.write(f"// [{folder}] format: {fmt}\n{t}[{m_name}] =\n    "
                         f"{expr.replace('DATESYTD_PERIOD', YTD_FILTER)}\n\n")
    print(f"Semantic model written to {OUT}")


if __name__ == "__main__":
    main()
