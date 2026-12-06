from datetime import date

import pandas as pd

from ctrlplatform.org_structure import HIGH_DATE, build_org

MASTER = pd.DataFrame([
    ("G", None, "GROUP", "Group", None, "CHF"),
    ("LE_A", "G", "LEGAL_ENTITY", "Entity A", "A", "CHF"),
    ("LE_B", "G", "LEGAL_ENTITY", "Entity B", "B", "EUR"),
    ("BU_A1", "LE_A", "BUSINESS_UNIT", "PB A", "A", "CHF"),
    ("BU_A2", "LE_A", "BUSINESS_UNIT", "CC A", "A", "CHF"),
    ("BU_B1", "LE_B", "BUSINESS_UNIT", "PB B", "B", "EUR"),
    ("CC1", "BU_A1", "COST_CENTER", "Desk 1", "A", "CHF"),
    ("CC2", "BU_A2", "COST_CENTER", "Ops", "A", "CHF"),
], columns=["node_id", "parent_id", "node_type", "name", "entity_code", "currency"]).assign(valid_from="2020-01-01")

COLS = ["request_id", "effective_date", "action", "node_id", "parent_id", "node_type", "name", "entity_code"]


def changes(*rows):
    return pd.DataFrame(rows, columns=COLS)


def test_move_creates_scd2_versions():
    org = build_org(MASTER, changes(("R1", "2026-07-01", "MOVE", "CC2", "BU_A1", None, None, None)))
    v = org.cost_centers[org.cost_centers.cost_center_id == "CC2"].sort_values("valid_from")
    assert list(v.business_unit_id) == ["BU_A2", "BU_A1"]
    assert v.iloc[0].valid_to == date(2026, 6, 30)
    assert v.iloc[1].valid_to == HIGH_DATE and v.iloc[1].is_current


def test_close_and_rename():
    org = build_org(MASTER, changes(
        ("R1", "2026-10-01", "CLOSE", "CC1", None, None, None, None),
        ("R2", "2026-05-01", "RENAME", "CC2", None, None, "Operations", None)))
    cc1 = org.cost_centers[org.cost_centers.cost_center_id == "CC1"]
    assert len(cc1) == 1 and cc1.iloc[0].valid_to == date(2026, 9, 30) and not cc1.iloc[0].is_current
    names = org.cost_centers[org.cost_centers.cost_center_id == "CC2"].cost_center_name.tolist()
    assert names == ["Ops", "Operations"]


def test_invalid_requests_are_rejected_not_applied():
    org = build_org(MASTER, changes(
        ("R1", "2026-03-01", "MOVE", "CC1", "BU_B1", None, None, None),           # cross-entity
        ("R2", "2026-03-01", "CLOSE", "BU_A1", None, None, None, None),            # has children
        ("R3", "2026-03-01", "CREATE", "CC1", "BU_A1", "COST_CENTER", "x", "A"),   # duplicate id
        ("R4", "2026-03-01", "CREATE", "CC9", "LE_A", "COST_CENTER", "x", "A"),    # wrong level
        ("R5", "2026-03-01", "MOVE", "BU_A1", "BU_A2", None, None, None)))         # BU under BU
    assert set(org.rejected.request_id) == {"R1", "R2", "R3", "R4", "R5"}
    assert org.applied.empty
    assert len(org.cost_centers) == 2   # hierarchy untouched


def test_as_of_ignores_future_changes():
    org = build_org(MASTER, changes(("R1", "2026-12-01", "CLOSE", "CC1", None, None, None, None)), as_of="2026-11-30")
    assert org.cost_centers[org.cost_centers.cost_center_id == "CC1"].iloc[0].is_current


def test_parent_change_cuts_new_cost_center_version():
    """Renaming a BU must create a new version of its cost centers (flattened path changed)."""
    org = build_org(MASTER, changes(("R1", "2026-04-01", "RENAME", "BU_A1", None, None, "Private Banking A", None)))
    v = org.cost_centers[org.cost_centers.cost_center_id == "CC1"]
    assert list(v.business_unit_name) == ["PB A", "Private Banking A"]
