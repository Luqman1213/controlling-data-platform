"""End-to-end: generate synthetic extracts, run the close, check the controls."""
import pandas as pd
import pytest

from ctrlplatform.config import load_settings
from ctrlplatform.db import connect, query, split_statements
from ctrlplatform.generate import generate
from ctrlplatform.pipeline import close


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    root = tmp_path_factory.mktemp("platform")
    generate(root / "raw", last_period="2026-11", seed=7)
    settings = load_settings(root=root, overrides={"paths": {
        "raw_dir": str(root / "raw"), "database": str(root / "wh.sqlite"),
        "reports_dir": str(root / "reports"), "powerbi_export_dir": str(root / "pbi")}})
    results = {p: close(p, settings, report=(p == "2026-11"), verbose=False) for p in ("2026-10", "2026-11")}
    return settings, results


def test_clean_month_reconciles(env):
    _, results = env
    assert results["2026-10"]["status"] == "CLOSED"
    assert results["2026-10"]["recon"].is_clean


def test_every_injected_break_type_is_found(env):
    _, results = env
    found = results["2026-11"]["recon"].breaks.groupby("break_type").size().to_dict()
    assert found == {"MISSING_IN_CO": 6, "TIMING": 3, "DUPLICATE_IN_CO": 1, "AMOUNT_DIFFERENCE": 1,
                     "POSTED_TO_SUSPENSE": 2, "ALLOCATION_NOT_BALANCED": 1}


def test_line_breaks_explain_total_differences(env):
    """Level-2 line items must fully explain the level-1 entity x account differences."""
    settings, results = env
    r = results["2026-11"]["recon"]
    lines = r.breaks[r.breaks.break_type != "ALLOCATION_NOT_BALANCED"]
    explained = lines.groupby(["entity_code", "account"])["difference_lc"].sum().round(2)
    totals = r.totals.set_index(["entity_code", "account"])["difference_lc"]
    totals = totals[totals.abs() > 0.005]
    pd.testing.assert_series_equal(explained[explained.abs() > 0.005].sort_index(), totals.sort_index(),
                                   check_names=False)


def test_dq_flags_inactive_cost_center_and_rejected_org_changes(env):
    _, results = env
    dq = results["2026-11"]["dq"].set_index("check_id")
    assert dq.loc["DQ07", "failed_rows"] == 2
    assert dq.loc["DQ12", "failed_rows"] == 2
    assert (dq[dq.severity == "ERROR"].status == "PASS").all()


def test_pl_ties_to_ledger(env):
    """Management P&L (excl. allocations) must equal FI P&L accounts in CHF."""
    settings, _ = env
    con = connect(settings.path("database"))
    fi = query(con, """SELECT SUM(g.amount_chf) FROM fact_gl g JOIN dim_account a USING (account)
                       WHERE a.account_type IN ('INCOME','EXPENSE')""").iloc[0, 0]
    pl = query(con, "SELECT SUM(amount_chf) FROM fact_pl WHERE scenario='ACT' AND account <> '690100'").iloc[0, 0]
    alloc = query(con, "SELECT SUM(amount_lc) FROM fact_co WHERE source='ALLOC' AND period_key=202610").iloc[0, 0]
    assert fi == pytest.approx(pl, abs=0.01)
    assert alloc == pytest.approx(0, abs=0.01)      # allocations are result-neutral


def test_outputs_written(env):
    settings, results = env
    assert results["2026-11"]["report"].exists()
    assert results["2026-11"]["excel"].exists()
    for t in ("fact_pl", "dim_cost_center", "dim_period"):
        assert (settings.path("powerbi_export_dir") / f"{t}.csv").exists()
    html = results["2026-11"]["report"].read_text()
    assert "Management Report – 2026-11" in html and "OPEN ITEMS" in html


def test_blocking_dq_aborts_close(env, tmp_path):
    settings, _ = env
    raw = settings.path("raw_dir")
    gl = (raw / "gl_postings_2026-11.csv").read_text().splitlines()
    gl[1] = gl[1].replace(";600100;", ";999999;").replace(";400100;", ";999999;").replace(";410100;", ";999999;")
    bad_raw = tmp_path / "raw"
    bad_raw.mkdir()
    for f in raw.iterdir():
        (bad_raw / f.name).write_bytes(f.read_bytes())
    (bad_raw / "gl_postings_2026-11.csv").write_text("\n".join(gl) + "\n")
    s = load_settings(root=tmp_path, overrides={"paths": {
        "raw_dir": str(bad_raw), "database": str(tmp_path / "wh.sqlite"),
        "reports_dir": str(tmp_path / "r"), "powerbi_export_dir": str(tmp_path / "p")}})
    res = close("2026-11", s, report=False, verbose=False)
    assert res["status"].startswith("ABORTED") and "DQ03" in res["status"]


def test_sql_splitter_handles_comments():
    script = "-- a; comment\nSELECT 1;\n/* b; */ SELECT ';';\n-- trailing\n"
    assert len(split_statements(script)) == 2


def test_powerbi_star_schema_keys_are_unique(env):
    """One-to-many relationships in Power BI need unique keys on the dimension side."""
    settings, _ = env
    pbi = settings.path("powerbi_export_dir")
    for table, key in [("dim_period", "period_key"), ("dim_entity", "entity_code"),
                       ("dim_account", "account"), ("dim_cost_center", "cc_version_key")]:
        df = pd.read_csv(pbi / f"{table}.csv")
        assert df[key].is_unique, f"{table}.{key} not unique"
    fact = pd.read_csv(pbi / "fact_pl.csv")
    cc = pd.read_csv(pbi / "dim_cost_center.csv")
    assert fact["cc_version_key"].notna().all()
    assert set(fact["cc_version_key"]) <= set(cc["cc_version_key"])
