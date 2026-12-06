"""Source interfaces: data contracts, mapping to the canonical model, staging load.

Every source file is checked against a contract before it touches the
warehouse (required columns, types, mandatory fields, allowed values). A file
that breaks its contract is rejected as a whole and logged, so a partial or
corrupt delivery can never silently flow into the monthly close.

Loads are idempotent: re-loading a period replaces that period's rows.
"""
from __future__ import annotations

import hashlib
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd


class InterfaceError(ValueError):
    """Raised when a delivery breaks its data contract."""


@dataclass
class Contract:
    name: str
    file_pattern: str                    # {period} placeholder for periodic sources
    target_table: str
    required: dict[str, str]             # source column -> type: str | int | float | date8 | date
    not_null: list[str] = field(default_factory=list)
    allowed: dict[str, set] = field(default_factory=dict)
    sep: str = ","
    periodic: bool = True
    to_canonical: Callable[[pd.DataFrame], pd.DataFrame] = lambda df: df


def _sap_gl_to_canonical(df: pd.DataFrame) -> pd.DataFrame:
    """SAP FI layout (BUKRS, BELNR, SHKZG, ...) -> canonical signed ledger lines."""
    sign = df["SHKZG"].map({"S": 1, "H": -1})
    return pd.DataFrame({
        "company_code": df["BUKRS"],
        "doc_no": df["BELNR"],
        "line_no": df["BUZEI"].astype(int),
        "fiscal_year": df["GJAHR"].astype(int),
        "period": df["GJAHR"].astype(str) + "-" + df["MONAT"].astype(int).map("{:02d}".format),
        "posting_date": pd.to_datetime(df["BUDAT"], format="%Y%m%d").dt.strftime("%Y-%m-%d"),
        "account": df["HKONT"],
        "cost_center": df["KOSTL"].where(df["KOSTL"].str.len() > 0),
        "amount_lc": (sign * df["DMBTR"]).round(2),
        "currency": df["WAERS"],
        "doc_type": df["BLART"],
        "text": df["SGTXT"],
    })


def _aum_to_canonical(df: pd.DataFrame) -> pd.DataFrame:
    return df.rename(columns={"booking_center": "entity_code", "ref_ccy": "currency",
                              "aum_eop": "aum_eop_lc", "nnm": "nnm_lc"})


CONTRACTS: dict[str, Contract] = {
    "gl": Contract(
        name="SAP FI general ledger", file_pattern="gl_postings_{period}.csv", target_table="stg_gl", sep=";",
        required={"BUKRS": "str", "BELNR": "str", "BUZEI": "int", "GJAHR": "int", "MONAT": "int",
                  "BUDAT": "date8", "HKONT": "str", "KOSTL": "str", "SHKZG": "str", "DMBTR": "float",
                  "WAERS": "str", "BLART": "str", "SGTXT": "str"},
        not_null=["BUKRS", "BELNR", "BUZEI", "BUDAT", "HKONT", "SHKZG", "DMBTR", "WAERS"],
        allowed={"SHKZG": {"S", "H"}},
        to_canonical=_sap_gl_to_canonical),
    "co": Contract(
        name="SAP CO cost-center line items", file_pattern="co_postings_{period}.csv", target_table="stg_co",
        required={"co_doc_no": "str", "ref_company_code": "str", "ref_doc_no": "str", "ref_line_no": "float",
                  "period": "str", "posting_date": "date", "cost_element": "str", "cost_center": "str",
                  "amount_lc": "float", "currency": "str", "source": "str"},
        not_null=["co_doc_no", "period", "cost_element", "cost_center", "amount_lc", "currency", "source"],
        allowed={"source": {"FI", "ALLOC"}}),
    "aum": Contract(
        name="Avaloq AuM extract", file_pattern="aum_{period}.csv", target_table="stg_aum",
        required={"period": "str", "booking_center": "str", "client_segment": "str", "ref_ccy": "str",
                  "aum_eop": "float", "nnm": "float"},
        not_null=["period", "booking_center", "client_segment", "ref_ccy", "aum_eop", "nnm"],
        to_canonical=_aum_to_canonical),
    "fte": Contract(
        name="HR headcount", file_pattern="fte_{period}.csv", target_table="stg_fte",
        required={"period": "str", "cost_center": "str", "fte": "float"},
        not_null=["period", "cost_center", "fte"]),
    "budget": Contract(
        name="Budget", file_pattern="budget_{year}.csv", target_table="stg_budget", periodic=False,
        required={"version": "str", "period": "str", "company_code": "str", "cost_center": "str",
                  "account": "str", "currency": "str", "amount_lc": "float"},
        not_null=["version", "period", "company_code", "cost_center", "account", "amount_lc"]),
    "fx": Contract(
        name="FX rates", file_pattern="fx_rates.csv", target_table="stg_fx", periodic=False,
        required={"period": "str", "currency": "str", "avg_rate_to_chf": "float", "closing_rate_to_chf": "float"},
        not_null=["period", "currency", "avg_rate_to_chf", "closing_rate_to_chf"]),
    "accounts": Contract(
        name="Chart of accounts", file_pattern="chart_of_accounts.csv", target_table="stg_accounts",
        periodic=False,
        required={"account": "str", "account_name": "str", "account_type": "str", "pl_line": "str"},
        not_null=["account", "account_name", "account_type"],
        allowed={"account_type": {"INCOME", "EXPENSE", "SECONDARY", "BALANCE_SHEET"}}),
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_and_validate(contract: Contract, path: Path) -> pd.DataFrame:
    if not path.exists():
        raise InterfaceError(f"{contract.name}: file {path.name} not delivered")
    str_cols = [c for c, t in contract.required.items() if t in ("str", "date8", "date")]
    df = pd.read_csv(path, sep=contract.sep, dtype={c: "string" for c in str_cols}, keep_default_na=False,
                     na_values={c: [""] for c in contract.required if c not in str_cols})
    missing = [c for c in contract.required if c not in df.columns]
    if missing:
        raise InterfaceError(f"{contract.name}: missing columns {missing} in {path.name}")
    if df.empty:
        raise InterfaceError(f"{contract.name}: {path.name} is empty")
    errors = []
    for col, typ in contract.required.items():
        s = df[col]
        if typ in ("int", "float"):
            bad = pd.to_numeric(s, errors="coerce").isna() & s.notna()
            if bad.any():
                errors.append(f"{col}: {int(bad.sum())} non-numeric values")
            if typ == "int" and (pd.to_numeric(s, errors="coerce").dropna() % 1 != 0).any():
                errors.append(f"{col}: non-integer values")
        elif typ in ("date8", "date"):
            fmt = "%Y%m%d" if typ == "date8" else "%Y-%m-%d"
            nonblank = s[s.fillna("").str.len() > 0]
            bad = pd.to_datetime(nonblank, format=fmt, errors="coerce").isna()
            if bad.any():
                errors.append(f"{col}: {int(bad.sum())} invalid dates (expected {fmt})")
    for col in contract.not_null:
        nulls = df[col].isna() | (df[col].astype("string").fillna("").str.len() == 0)
        if nulls.any():
            errors.append(f"{col}: {int(nulls.sum())} empty mandatory values")
    for col, allowed in contract.allowed.items():
        bad = ~df[col].isin(allowed)
        if bad.any():
            errors.append(f"{col}: unexpected values {sorted(set(df.loc[bad, col].astype(str)))[:5]}")
    if errors:
        raise InterfaceError(f"{contract.name} ({path.name}) rejected: " + "; ".join(errors))
    for col, typ in contract.required.items():
        if typ in ("str", "date8", "date"):
            df[col] = df[col].fillna("")
    return contract.to_canonical(df)


def ensure_meta(con: sqlite3.Connection) -> None:
    con.executescript("""
        CREATE TABLE IF NOT EXISTS meta_load_log (
            batch_id TEXT, source TEXT, file_name TEXT, period TEXT, row_count INTEGER,
            sha256 TEXT, status TEXT, message TEXT, loaded_at TEXT);
    """)


def load_source(con: sqlite3.Connection, raw_dir: Path, source: str, period: str | None = None,
                year: int | None = None) -> int:
    """Validate a delivery and (re)load it into its staging table. Returns rows loaded."""
    ensure_meta(con)
    c = CONTRACTS[source]
    path = raw_dir / c.file_pattern.format(period=period, year=year)
    batch_id = uuid.uuid4().hex[:12]
    now = datetime.now(UTC).isoformat(timespec="seconds")
    try:
        df = read_and_validate(c, path)
        if c.periodic and "period" in df.columns and (df["period"] != period).any():
            raise InterfaceError(f"{c.name}: file {path.name} contains rows for other periods")
    except InterfaceError as exc:
        con.execute("INSERT INTO meta_load_log VALUES (?,?,?,?,?,?,?,?,?)",
                    (batch_id, source, path.name, period, 0, None, "REJECTED", str(exc), now))
        con.commit()
        raise
    df = df.assign(_batch_id=batch_id)
    table_exists = con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (c.target_table,)).fetchone()
    if table_exists:
        if c.periodic:
            con.execute(f"DELETE FROM {c.target_table} WHERE period = ?", (period,))
        else:
            con.execute(f"DELETE FROM {c.target_table}")
    df.to_sql(c.target_table, con, if_exists="append", index=False)
    con.execute("INSERT INTO meta_load_log VALUES (?,?,?,?,?,?,?,?,?)",
                (batch_id, source, path.name, period, len(df), _sha256(path), "LOADED", None, now))
    con.commit()
    return len(df)
