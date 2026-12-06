"""SQLite helpers: connection and execution of parameterised SQL scripts."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd

SQL_DIR = Path(__file__).parent / "sql"


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con


def split_statements(script: str) -> list[str]:
    """Split a SQL script into complete statements (comment- and literal-safe)."""
    statements, buf = [], ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            stmt = buf.strip()
            if stmt and not all(s.strip().startswith("--") or not s.strip() for s in stmt.splitlines()):
                statements.append(stmt)
            buf = ""
    if buf.strip() and not all(s.strip().startswith("--") or not s.strip() for s in buf.splitlines()):
        raise ValueError(f"incomplete SQL statement at end of script: {buf[:80]}...")
    return statements


def run_sql_file(con: sqlite3.Connection, name: str, params: dict | None = None) -> None:
    script = (SQL_DIR / name).read_text(encoding="utf-8")
    with con:
        for stmt in split_statements(script):
            used = {k: v for k, v in (params or {}).items() if f":{k}" in stmt}
            con.execute(stmt, used)


def query(con: sqlite3.Connection, sql: str, params: dict | tuple = ()) -> pd.DataFrame:
    return pd.read_sql_query(sql, con, params=params)


def write_df(con: sqlite3.Connection, df: pd.DataFrame, table: str) -> None:
    """Replace a table with a DataFrame (dates are stored as ISO strings)."""
    out = df.copy()
    for col in out.columns:
        if out[col].map(lambda v: hasattr(v, "isoformat")).any():
            out[col] = out[col].map(lambda v: v.isoformat() if hasattr(v, "isoformat") else v)
    out.to_sql(table, con, if_exists="replace", index=False)
