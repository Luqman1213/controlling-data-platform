"""Monthly close orchestration (CLI).

    python -m ctrlplatform.pipeline close --period 2026-11
    python -m ctrlplatform.pipeline run-all --last-period 2026-11

Steps: ingest -> org structure -> core/marts build -> data quality gate ->
FI/CO reconciliation -> Power BI export -> management report.
Every step is logged to meta_close_log with duration and status.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd

from .config import Settings, load_settings
from .db import connect, query, run_sql_file, write_df
from .interfaces import InterfaceError, load_source
from .org_structure import build_org
from .quality import blocking_failures, run_checks
from .reconciliation import export_excel, reconcile
from .reporting import build_report

POWERBI_TABLES = ["dim_period", "dim_entity", "dim_account", "dim_cost_center",
                  "fact_pl", "fact_aum", "fact_fte", "fx_rate", "recon_breaks", "meta_dq_results"]


class CloseAborted(RuntimeError):
    pass


@contextmanager
def _step(con: sqlite3.Connection, run_id: str, period: str, name: str, log: list):
    t0 = time.perf_counter()
    status, msg = "OK", None
    try:
        yield
    except Exception as exc:
        status, msg = "FAILED", str(exc)[:500]
        raise
    finally:
        con.execute("CREATE TABLE IF NOT EXISTS meta_close_log (run_id TEXT, period TEXT, step TEXT, "
                    "status TEXT, seconds REAL, message TEXT, finished_at TEXT)")
        con.execute("INSERT INTO meta_close_log VALUES (?,?,?,?,?,?,?)",
                    (run_id, period, name, status, round(time.perf_counter() - t0, 3), msg,
                     datetime.now(UTC).isoformat(timespec="seconds")))
        con.commit()
        log.append(f"  {name:<28} {status}")


def _period_end(period: str) -> date:
    return (pd.Timestamp(f"{period}-01") + pd.offsets.MonthEnd(0)).date()


def ingest(con, raw: Path, period: str, year: int) -> None:
    for src in ("accounts", "fx", "budget"):
        load_source(con, raw, src, year=year)
    for src in ("gl", "co", "aum", "fte"):
        load_source(con, raw, src, period=period)


def build_org_tables(con, raw: Path, period: str) -> None:
    master = pd.read_csv(raw / "org_master.csv", dtype=str)
    changes = pd.read_csv(raw / "org_change_requests.csv", dtype=str)
    org = build_org(master, changes, as_of=_period_end(period))
    write_df(con, org.versions, "org_versions")
    write_df(con, org.cost_centers, "dim_cost_center")
    write_df(con, org.applied if len(org.applied) else pd.DataFrame(columns=["request_id"]), "org_change_applied")
    rejected = org.rejected if len(org.rejected) else pd.DataFrame(
        columns=["request_id", "effective_date", "action", "node_id", "reason"])
    write_df(con, rejected, "org_change_rejected")


def export_powerbi(con, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for t in POWERBI_TABLES:
        query(con, f"SELECT * FROM {t}").to_csv(out_dir / f"{t}.csv", index=False)


def close(period: str, settings: Settings | None = None, report: bool = True, verbose: bool = True) -> dict:
    settings = settings or load_settings()
    raw = settings.path("raw_dir")
    con = connect(settings.path("database"))
    run_id = f"{period}-{datetime.now(UTC):%Y%m%dT%H%M%S}"
    pk = int(period.replace("-", ""))
    log: list[str] = []
    result: dict = {"period": period, "run_id": run_id}
    try:
        with _step(con, run_id, period, "1 ingest & contracts", log):
            ingest(con, raw, period, int(period[:4]))
        with _step(con, run_id, period, "2 org structure (SCD2)", log):
            build_org_tables(con, raw, period)
        with _step(con, run_id, period, "3 core & marts (SQL)", log):
            run_sql_file(con, "01_core.sql")
            run_sql_file(con, "02_marts.sql")
        with _step(con, run_id, period, "4 data quality gate", log):
            dq = run_checks(con, pk, settings["data_quality"]["fx_rate_jump_warning"])
            result["dq"] = dq
            blocking = blocking_failures(dq)
            if len(blocking):
                raise CloseAborted("blocking DQ failures: " + ", ".join(blocking["check_id"]))
        rc = settings["reconciliation"]
        with _step(con, run_id, period, "5 FI/CO reconciliation", log):
            recon = reconcile(con, period, rc["tolerance_lc"], rc["timing_window_days"],
                              rc["suspense_cost_center"][:4])
            result["recon"] = recon
        with _step(con, run_id, period, "6 Power BI export", log):
            export_powerbi(con, settings.path("powerbi_export_dir"))
        if report:
            with _step(con, run_id, period, "7 reports", log):
                out = settings.path("reports_dir")
                result["excel"] = export_excel(recon, period, out / f"reconciliation_{period}.xlsx")
                result["report"] = build_report(con, period, out, settings, recon=recon, dq=dq)
        result["status"] = "CLOSED" if recon.is_clean else "CLOSED WITH OPEN ITEMS"
    except (InterfaceError, CloseAborted) as exc:
        result["status"] = f"ABORTED: {exc}"
    finally:
        con.close()
    if verbose:
        print(f"Monthly close {period} [{run_id}]")
        print("\n".join(log))
        print(f"  => {result['status']}")
        if "recon" in result and not result["recon"].summary.empty:
            print(result["recon"].summary[["break_type", "items", "abs_difference_chf"]].to_string(index=False))
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ctrlplatform", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("close", help="run the monthly close for one period")
    c.add_argument("--period", required=True, help="YYYY-MM")
    a = sub.add_parser("run-all", help="load all periods from January up to --last-period")
    a.add_argument("--last-period", required=True)
    args = ap.parse_args(argv)

    if args.cmd == "close":
        res = close(args.period)
    else:
        y, m = map(int, args.last_period.split("-"))
        for i in range(1, m + 1):
            p = f"{y}-{i:02d}"
            res = close(p, report=(p == args.last_period), verbose=(p == args.last_period))
            if res["status"].startswith("ABORTED"):
                print(f"{p}: {res['status']}")
                break
    return 1 if res["status"].startswith("ABORTED") else 0


if __name__ == "__main__":
    sys.exit(main())
