import sqlite3

import pandas as pd
import pytest

from ctrlplatform.interfaces import CONTRACTS, InterfaceError, load_source, read_and_validate

GL_HEADER = "BUKRS;BELNR;BUZEI;GJAHR;MONAT;BUDAT;HKONT;KOSTL;SHKZG;DMBTR;WAERS;BLART;SGTXT\n"
GL_OK = GL_HEADER + ("CH01;0000000001;1;2026;11;20261104;600100;CC1001;S;100.50;CHF;SA;salary\n"
                     "CH01;0000000001;2;2026;11;20261104;100000;;H;100.50;CHF;SA;clearing\n")


def test_sap_gl_mapped_to_signed_canonical(tmp_path):
    f = tmp_path / "gl_postings_2026-11.csv"
    f.write_text(GL_OK)
    df = read_and_validate(CONTRACTS["gl"], f)
    assert df["amount_lc"].tolist() == [100.5, -100.5]          # S = debit +, H = credit -
    assert df["posting_date"].iloc[0] == "2026-11-04"
    assert df["period"].iloc[0] == "2026-11"
    assert pd.isna(df["cost_center"].iloc[1])


@pytest.mark.parametrize("bad, msg", [
    (GL_OK.replace(";S;", ";X;"), "unexpected values"),
    (GL_OK.replace("20261104", "2026-11-04", 1), "invalid dates"),
    (GL_OK.replace("100.50", "abc", 1), "non-numeric"),
    (GL_OK.replace("CH01;0000000001;1", ";0000000001;1"), "empty mandatory"),
    (GL_HEADER.replace(";SGTXT", ""), "missing columns"),
])
def test_contract_violations_rejected(tmp_path, bad, msg):
    f = tmp_path / "gl_postings_2026-11.csv"
    f.write_text(bad)
    with pytest.raises(InterfaceError, match=msg):
        read_and_validate(CONTRACTS["gl"], f)


def test_reload_is_idempotent_and_logged(tmp_path):
    (tmp_path / "gl_postings_2026-11.csv").write_text(GL_OK)
    con = sqlite3.connect(":memory:")
    load_source(con, tmp_path, "gl", period="2026-11")
    load_source(con, tmp_path, "gl", period="2026-11")
    assert con.execute("SELECT COUNT(*) FROM stg_gl").fetchone()[0] == 2
    assert con.execute("SELECT COUNT(*) FROM meta_load_log WHERE status='LOADED'").fetchone()[0] == 2


def test_rejected_delivery_is_logged(tmp_path):
    (tmp_path / "gl_postings_2026-11.csv").write_text(GL_OK.replace(";S;", ";X;"))
    con = sqlite3.connect(":memory:")
    with pytest.raises(InterfaceError):
        load_source(con, tmp_path, "gl", period="2026-11")
    assert con.execute("SELECT status FROM meta_load_log").fetchone()[0] == "REJECTED"


def test_rows_for_wrong_period_rejected(tmp_path):
    (tmp_path / "gl_postings_2026-10.csv").write_text(GL_OK)   # file content is November
    with pytest.raises(InterfaceError, match="other periods"):
        load_source(sqlite3.connect(":memory:"), tmp_path, "gl", period="2026-10")
