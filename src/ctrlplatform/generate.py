"""Synthetic source-system extracts for a fictional Swiss private bank group.

Produces files in the formats the interfaces would deliver:

* SAP FI general ledger line items (semicolon-separated, SAP field names,
  YYYYMMDD dates, debit/credit indicator S/H)          -> gl_postings_YYYY-MM.csv
* SAP CO cost-center line items incl. internal allocations -> co_postings_YYYY-MM.csv
* Avaloq-style assets-under-management extract           -> aum_YYYY-MM.csv
* HR headcount (FTE) per cost center                     -> fte_YYYY-MM.csv
* Static / master data: chart of accounts, org master, org change requests,
  FX rates, budget.

All data is fictional and generated deterministically (seeded). For the
closing period a set of realistic reconciliation issues is injected so the
FI/CO reconciliation has something to find.
"""
from __future__ import annotations

import argparse
import calendar
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from .config import load_settings
from .org_structure import active_cost_centers, build_org

YEAR = 2026
GROUP = ("G001", "Rheinfeld Private Bank Group")

# entity code, legal name, currency, size relative to the Swiss parent
ENTITIES = [
    ("CH01", "Rheinfeld Private Bank AG", "CHF", 1.00),
    ("LU01", "Rheinfeld Private Bank (Luxembourg) SA", "EUR", 0.22),
    ("MC01", "Rheinfeld Private Bank (Monaco) SAM", "EUR", 0.15),
    ("GB01", "Rheinfeld Wealth Management (UK) Ltd", "GBP", 0.12),
    ("SG01", "Rheinfeld Private Bank (Singapore) Ltd", "SGD", 0.25),
    ("HK01", "Rheinfeld Private Bank (Hong Kong) Ltd", "HKD", 0.12),
]
BU_NAMES = {"PB": "Private Banking", "AM": "Asset Management", "TRE": "Treasury", "CC": "Corporate Center"}

# (cost center id, entity, BU, name, kind, weight)  kind: REV = revenue generating, SUP = support, IT = IT sender
COST_CENTERS = [
    ("CC1001", "CH01", "PB", "PB Switzerland", "REV", 1.3),
    ("CC1002", "CH01", "PB", "PB Middle East", "REV", 1.0),
    ("CC1003", "CH01", "PB", "PB Latin America", "REV", 0.8),
    ("CC1004", "CH01", "PB", "PB Western Europe", "REV", 1.1),
    ("CC1011", "CH01", "AM", "Equity Funds", "REV", 0.7),
    ("CC1012", "CH01", "AM", "Fixed Income Mandates", "REV", 0.6),
    ("CC1021", "CH01", "TRE", "Treasury & ALM", "REV", 0.5),
    ("CC1031", "CH01", "CC", "IT & Operations", "IT", 1.4),
    ("CC1032", "CH01", "CC", "Human Resources", "SUP", 0.3),
    ("CC1033", "CH01", "CC", "Finance & Controlling", "SUP", 0.5),
    ("CC1034", "CH01", "CC", "Risk & Compliance", "SUP", 0.6),
    ("CC2001", "LU01", "PB", "PB Benelux", "REV", 1.0),
    ("CC2011", "LU01", "AM", "Fund Management Company", "REV", 0.6),
    ("CC2031", "LU01", "CC", "Operations Luxembourg", "SUP", 0.5),
    ("CC2032", "LU01", "CC", "Wealth Planning", "SUP", 0.3),
    ("CC3001", "MC01", "PB", "PB Monaco Desk 1", "REV", 1.0),
    ("CC3002", "MC01", "PB", "PB Monaco Desk 2", "REV", 0.6),
    ("CC3031", "MC01", "CC", "Operations Monaco", "SUP", 0.4),
    ("CC4001", "GB01", "PB", "PB UK Domestic", "REV", 1.0),
    ("CC4031", "GB01", "CC", "Operations London", "SUP", 0.4),
    ("CC5001", "SG01", "PB", "PB South-East Asia", "REV", 1.1),
    ("CC5002", "SG01", "PB", "PB Greater India", "REV", 0.7),
    ("CC5031", "SG01", "CC", "Operations Singapore", "SUP", 0.5),
    ("CC5032", "SG01", "CC", "IT Hub Singapore", "IT", 0.6),
    ("CC6001", "HK01", "PB", "PB Greater China", "REV", 1.0),
    ("CC6031", "HK01", "CC", "Operations Hong Kong", "SUP", 0.4),
]
SUSPENSE = {e[0]: f"CC99{i + 1:02d}" for i, e in enumerate(ENTITIES)}

# Org change requests during the year (two are invalid on purpose).
CHANGE_REQUESTS = [
    ("OCR-2026-001", "2026-04-01", "CREATE", "CC1005", "BU_CH01_PB", "COST_CENTER", "PB Central & Eastern Europe",
     "CH01", "controlling.ch"),
    ("OCR-2026-002", "2026-07-01", "MOVE", "CC2032", "BU_LU01_PB", None, None, None, "controlling.lu"),
    ("OCR-2026-003", "2026-08-01", "CLOSE", "BU_HK01_CC", None, None, None, None, "controlling.hk"),
    ("OCR-2026-004", "2026-10-01", "CLOSE", "CC3002", None, None, None, None, "controlling.mc"),
    ("OCR-2026-005", "2026-10-01", "RENAME", "CC1034", None, None, "Risk, Legal & Compliance", None, "controlling.ch"),
    ("OCR-2026-006", "2026-11-01", "CREATE", "CC4002", "BU_GB01_PB", "COST_CENTER", "Family Office Desk",
     "GB01", "controlling.uk"),
    ("OCR-2026-007", "2026-11-15", "MOVE", "CC4002", "BU_SG01_PB", None, None, None, "controlling.uk"),
]

ACCOUNTS = [
    # account, name, type, P&L line, revenue/cost driver
    ("400100", "Net interest income", "INCOME", "Net interest income", "nii"),
    ("410100", "Custody fees", "INCOME", "Commission & fee income", "custody"),
    ("410200", "Asset management fees", "INCOME", "Commission & fee income", "am_fees"),
    ("410300", "Brokerage commissions", "INCOME", "Commission & fee income", "brokerage"),
    ("420100", "FX & trading result", "INCOME", "Trading income", "trading"),
    ("600100", "Salaries", "EXPENSE", "Personnel expenses", "salaries"),
    ("600200", "Bonus accruals", "EXPENSE", "Personnel expenses", "bonus"),
    ("600300", "Social security & pensions", "EXPENSE", "Personnel expenses", "social"),
    ("610100", "IT & software", "EXPENSE", "General & administrative expenses", "it"),
    ("610200", "Premises", "EXPENSE", "General & administrative expenses", "premises"),
    ("610300", "Professional fees", "EXPENSE", "General & administrative expenses", "prof_fees"),
    ("610400", "Travel & marketing", "EXPENSE", "General & administrative expenses", "travel"),
    ("620100", "Depreciation", "EXPENSE", "Depreciation", "depreciation"),
    ("690100", "IT cost allocation (secondary)", "SECONDARY", "General & administrative expenses", None),
    ("100000", "Nostro clearing", "BALANCE_SHEET", None, None),
]
# Annual amounts for the Swiss parent, CHF millions.
ANNUAL_CH = {"nii": 160, "custody": 90, "am_fees": 120, "brokerage": 60, "trading": 70,
             "salaries": 150, "bonus": 45, "social": 30, "it": 55, "premises": 22,
             "prof_fees": 13, "travel": 9, "depreciation": 16}
INCOME_KEYS = ["nii", "custody", "am_fees", "brokerage", "trading"]
FX_START = {"CHF": 1.0, "EUR": 0.935, "GBP": 1.075, "SGD": 0.655, "HKD": 0.108}
AUM_START_BN = {"CH01": 110, "LU01": 25, "MC01": 15, "GB01": 12, "SG01": 28, "HK01": 14}
SEGMENTS = {"UHNWI": 0.45, "HNWI": 0.40, "Institutional": 0.15}


def _periods(last: str) -> list[str]:
    y, m = map(int, last.split("-"))
    return [f"{y}-{i:02d}" for i in range(1, m + 1)]


def _month_bounds(period: str) -> tuple[date, date]:
    y, m = map(int, period.split("-"))
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def _business_days(period: str) -> list[date]:
    start, end = _month_bounds(period)
    return [start + timedelta(d) for d in range((end - start).days + 1) if (start + timedelta(d)).weekday() < 5]


def master_frames() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Org master (state at 2020-01-01), change requests, chart of accounts."""
    vf = "2020-01-01"
    rows = [{"node_id": GROUP[0], "parent_id": None, "node_type": "GROUP", "name": GROUP[1],
             "entity_code": None, "currency": "CHF", "valid_from": vf}]
    for code, name, ccy, _ in ENTITIES:
        rows.append({"node_id": f"LE_{code}", "parent_id": GROUP[0], "node_type": "LEGAL_ENTITY",
                     "name": name, "entity_code": code, "currency": ccy, "valid_from": vf})
        bus = sorted({c[2] for c in COST_CENTERS if c[1] == code})
        for bu in bus:
            rows.append({"node_id": f"BU_{code}_{bu}", "parent_id": f"LE_{code}", "node_type": "BUSINESS_UNIT",
                         "name": f"{BU_NAMES[bu]} {code[:2]}", "entity_code": code, "currency": ccy, "valid_from": vf})
        rows.append({"node_id": SUSPENSE[code], "parent_id": f"BU_{code}_CC", "node_type": "COST_CENTER",
                     "name": f"CO Suspense {code}", "entity_code": code, "currency": ccy, "valid_from": vf})
    for cc, code, bu, name, _, _ in COST_CENTERS:
        ccy = next(e[2] for e in ENTITIES if e[0] == code)
        rows.append({"node_id": cc, "parent_id": f"BU_{code}_{bu}", "node_type": "COST_CENTER",
                     "name": name, "entity_code": code, "currency": ccy, "valid_from": vf})
    master = pd.DataFrame(rows)
    changes = pd.DataFrame(CHANGE_REQUESTS, columns=["request_id", "effective_date", "action", "node_id", "parent_id",
                                                     "node_type", "name", "entity_code", "requested_by"])
    coa = pd.DataFrame([a[:4] for a in ACCOUNTS], columns=["account", "account_name", "account_type", "pl_line"])
    return master, changes, coa


def _fx(periods: list[str], rng: np.random.Generator) -> pd.DataFrame:
    rows = []
    level = dict(FX_START)
    for p in periods:
        for ccy in FX_START:
            if ccy == "CHF":
                avg = close = 1.0
            else:
                close = level[ccy] * (1 + rng.normal(0, 0.012))
                avg = (level[ccy] + close) / 2
                level[ccy] = close
            rows.append({"period": p, "currency": ccy, "avg_rate_to_chf": round(avg, 6),
                         "closing_rate_to_chf": round(close, 6)})
    return pd.DataFrame(rows)


def _cc_meta() -> dict[str, dict]:
    meta = {c[0]: {"entity": c[1], "bu": c[2], "kind": c[4], "w": c[5]} for c in COST_CENTERS}
    meta["CC1005"] = {"entity": "CH01", "bu": "PB", "kind": "REV", "w": 0.6}
    meta["CC4002"] = {"entity": "GB01", "bu": "PB", "kind": "REV", "w": 0.5}
    return meta


def _income_weight(key: str, meta: dict) -> float:
    if meta["kind"] != "REV":
        return 0.0
    bu = meta["bu"]
    table = {
        "nii": {"PB": 1.0, "AM": 0.0, "TRE": 3.0},
        "custody": {"PB": 1.0, "AM": 0.3, "TRE": 0.0},
        "am_fees": {"PB": 0.4, "AM": 3.0, "TRE": 0.0},
        "brokerage": {"PB": 1.0, "AM": 0.2, "TRE": 0.0},
        "trading": {"PB": 0.8, "AM": 0.0, "TRE": 2.5},
    }
    return table[key].get(bu, 0.0) * meta["w"]


def _expense_weight(key: str, meta: dict) -> float:
    w = meta["w"]
    if key == "it":
        return w * (6.0 if meta["kind"] == "IT" else 0.3)
    if key == "bonus":
        return w * (1.5 if meta["kind"] == "REV" else 0.6)
    return w


def _story_factor(key: str, entity: str, period: str, actual: bool) -> float:
    """Business events that make actuals deviate from budget (the 'story' to report)."""
    if not actual:
        return 1.0
    m = int(period[-2:])
    f = 1.0
    if key == "trading" and m in (8, 9, 10, 11):
        f *= 1.35                       # market volatility -> strong client FX & trading
    if key in ("salaries", "social") and entity == "SG01" and m >= 7:
        f *= 1.22                       # relationship-manager hiring wave in Singapore
    if key == "it" and entity == "CH01" and m >= 10:
        f *= 1.45                       # core banking upgrade project
    if key == "nii" and m >= 6:
        f *= 0.93                       # SNB rate cut compresses margins
    if key == "am_fees" and entity == "LU01":
        f *= 1.08
    return f


def _plan(periods: list[str], org, rng, actual: bool) -> pd.DataFrame:
    """Monthly amount (local currency, positive) per cost center x account."""
    meta = _cc_meta()
    fx0 = FX_START
    rows = []
    for p in periods:
        start, end = _month_bounds(p)
        # Budget is planned on the structure known at planning time (January).
        active = active_cost_centers(org, end if actual else date(YEAR, 1, 1))
        for code, _, ccy, size in ENTITIES:
            ccs = [c for c in active[active["entity_code"] == code]["cost_center_id"] if c in meta]
            for key in ANNUAL_CH:
                weights = {c: (_income_weight(key, meta[c]) if key in INCOME_KEYS else _expense_weight(key, meta[c]))
                           for c in ccs}
                total_w = sum(weights.values())
                if total_w == 0:
                    continue
                monthly_chf = ANNUAL_CH[key] * 1e6 * size / 12 * _story_factor(key, code, p, actual)
                for c, w in weights.items():
                    if w == 0:
                        continue
                    noise = rng.normal(1, 0.06 if actual else 0.02)
                    amt_lc = monthly_chf * w / total_w * max(noise, 0.5) / fx0[ccy]
                    rows.append({"period": p, "company_code": code, "cost_center": c, "key": key,
                                 "currency": ccy, "amount": round(amt_lc, 2)})
    df = pd.DataFrame(rows)
    acc = {a[4]: a for a in ACCOUNTS if a[4]}
    df["account"] = df["key"].map(lambda k: acc[k][0])
    df["is_income"] = df["key"].isin(INCOME_KEYS)
    return df


def _sap_gl(plan: pd.DataFrame, period: str, rng, inject: bool) -> tuple[pd.DataFrame, list[dict]]:
    """Turn monthly amounts into balanced FI documents in SAP export layout."""
    bdays = _business_days(period)
    seq = {code: 0 for code, *_ in ENTITIES}
    lines, pl_lines = [], []
    for r in plan[plan["period"] == period].to_dict("records"):
        n_docs = int(rng.integers(1, 4))
        parts = rng.dirichlet(np.ones(n_docs)) * r["amount"]
        for part in parts:
            seq[r["company_code"]] += 1
            belnr = f"{int(seq[r['company_code']]):010d}"
            budat = bdays[int(rng.integers(0, len(bdays) - 1))]   # last business day reserved
            amt = round(float(part), 2)
            pl_sign = "H" if r["is_income"] else "S"     # income = credit (Haben), expense = debit (Soll)
            off_sign = "S" if pl_sign == "H" else "H"
            base = {"BUKRS": r["company_code"], "BELNR": belnr, "GJAHR": YEAR, "MONAT": int(period[-2:]),
                    "BUDAT": budat.strftime("%Y%m%d"), "WAERS": r["currency"], "BLART": "SA"}
            pl = {**base, "BUZEI": 1, "HKONT": r["account"], "KOSTL": r["cost_center"], "SHKZG": pl_sign,
                  "DMBTR": amt, "SGTXT": f"{r['key']} {period}"}
            off = {**base, "BUZEI": 2, "HKONT": "100000", "KOSTL": "", "SHKZG": off_sign,
                   "DMBTR": amt, "SGTXT": "clearing"}
            lines += [pl, off]
            pl_lines.append(pl)
    if inject:
        # Timing: postings on the last business day; CO only receives them next month.
        last_day = bdays[-1]
        for idx in rng.choice(len(pl_lines), size=3, replace=False):
            pl = pl_lines[int(idx)]
            for line in lines:
                if line["BUKRS"] == pl["BUKRS"] and line["BELNR"] == pl["BELNR"]:
                    line["BUDAT"] = last_day.strftime("%Y%m%d")
            pl["_timing"] = True
        # Postings on a cost center that was closed on 30 Sep (CC3002, Monaco desk 2).
        for amt in (48_250.00, 12_900.50):
            seq["MC01"] += 1
            belnr = f"{int(seq['MC01']):010d}"
            base = {"BUKRS": "MC01", "BELNR": belnr, "GJAHR": YEAR, "MONAT": int(period[-2:]),
                    "BUDAT": bdays[5].strftime("%Y%m%d"), "WAERS": "EUR", "BLART": "SA"}
            pl = {**base, "BUZEI": 1, "HKONT": "610300", "KOSTL": "CC3002", "SHKZG": "S",
                  "DMBTR": amt, "SGTXT": "legal advice invoice"}
            lines += [pl, {**base, "BUZEI": 2, "HKONT": "100000", "KOSTL": "", "SHKZG": "H",
                           "DMBTR": amt, "SGTXT": "clearing"}]
            pl_lines.append(pl)
    cols = ["BUKRS", "BELNR", "BUZEI", "GJAHR", "MONAT", "BUDAT", "HKONT", "KOSTL", "SHKZG", "DMBTR", "WAERS",
            "BLART", "SGTXT"]
    return pd.DataFrame(lines)[cols], pl_lines


def _co(pl_lines: list[dict], plan: pd.DataFrame, period: str, rng, inject: bool) -> pd.DataFrame:
    rows = []
    seq = 0
    for pl in pl_lines:
        if pl.get("_timing"):
            continue
        seq += 1
        sign = 1 if pl["SHKZG"] == "S" else -1
        cc = pl["KOSTL"]
        if inject and cc == "CC3002":
            cc = SUSPENSE["MC01"]                     # CO rejects closed cost center -> suspense
        rows.append({"co_doc_no": f"CO{period.replace('-', '')}{seq:07d}", "ref_company_code": pl["BUKRS"],
                     "ref_doc_no": pl["BELNR"], "ref_line_no": pl["BUZEI"], "period": period,
                     "posting_date": f"{pl['BUDAT'][:4]}-{pl['BUDAT'][4:6]}-{pl['BUDAT'][6:]}",
                     "cost_element": pl["HKONT"], "cost_center": cc, "amount_lc": round(sign * pl["DMBTR"], 2),
                     "currency": pl["WAERS"], "source": "FI"})
    co = pd.DataFrame(rows)

    # Internal IT allocation (secondary cost element 690100), CO only.
    meta = _cc_meta()
    alloc_rows = []
    _, end = _month_bounds(period)
    it_ccs = [c for c, m in meta.items() if m["kind"] == "IT"]
    for sender in it_ccs:
        ent = meta[sender]["entity"]
        it_cost = co[(co["cost_center"] == sender) & (co["cost_element"] == "610100")]["amount_lc"].sum()
        receivers = [c for c, m in meta.items() if m["entity"] == ent and m["kind"] == "REV"
                     and c in set(plan[plan["period"] == period]["cost_center"])]
        if not receivers or it_cost == 0:
            continue
        share = round(it_cost * 0.8, 2)
        seq += 1
        doc = f"CO{period.replace('-', '')}{seq:07d}"
        ccy = co[co["cost_center"] == sender]["currency"].iloc[0]
        base = {"co_doc_no": doc, "ref_company_code": None, "ref_doc_no": None, "ref_line_no": None,
                "period": period, "posting_date": end.isoformat(), "cost_element": "690100",
                "currency": ccy, "source": "ALLOC"}
        alloc_rows.append({**base, "cost_center": sender, "amount_lc": -share})
        ws = np.array([meta[c]["w"] for c in receivers])
        amounts = np.round(share * ws / ws.sum(), 2)
        amounts[-1] = round(share - amounts[:-1].sum(), 2)
        for c, a in zip(receivers, amounts, strict=False):
            alloc_rows.append({**base, "cost_center": c, "amount_lc": float(a)})
    if inject:
        # One receiver line of the Singapore allocation is lost in the interface.
        sg = [i for i, r in enumerate(alloc_rows) if r["cost_center"] == "CC5002" and r["source"] == "ALLOC"]
        for i in reversed(sg):
            alloc_rows.pop(i)
    co = pd.concat([co, pd.DataFrame(alloc_rows)], ignore_index=True)

    if inject:
        fi_rows = co[(co["source"] == "FI") & (co["cost_center"] != SUSPENSE["MC01"])]
        picks = rng.choice(fi_rows.index, size=8, replace=False)
        missing, amount_diff, dup = picks[:6], picks[6], picks[7]
        co.loc[amount_diff, "amount_lc"] = round(co.loc[amount_diff, "amount_lc"] + 1_234.56, 2)
        dup_row = co.loc[[dup]].copy()
        dup_row["co_doc_no"] = f"CO{period.replace('-', '')}9999999"
        co = pd.concat([co.drop(index=missing), dup_row], ignore_index=True)
    return co


def _aum(periods, fx, rng) -> pd.DataFrame:
    rows = []
    level = {(e, s): AUM_START_BN[e] * 1e9 * w for e in AUM_START_BN for s, w in SEGMENTS.items()}
    ccy = {e[0]: e[2] for e in ENTITIES}
    for p in periods:
        for (ent, seg), aum in level.items():
            nnm_rate = rng.normal(0.0045 if ent == "SG01" else 0.0025, 0.002)
            perf = rng.normal(0.004, 0.012)
            nnm = aum * nnm_rate
            new = aum * (1 + perf) + nnm
            level[(ent, seg)] = new
            rate = fx[(fx["period"] == p) & (fx["currency"] == ccy[ent])]["closing_rate_to_chf"].iloc[0]
            rows.append({"period": p, "booking_center": ent, "client_segment": seg, "ref_ccy": ccy[ent],
                         "aum_eop": int(round(new / rate)), "nnm": int(round(nnm / rate))})
    return pd.DataFrame(rows)


def _fte(periods, org) -> pd.DataFrame:
    meta = _cc_meta()
    base_hc = {"CH01": 950, "LU01": 210, "MC01": 140, "GB01": 110, "SG01": 260, "HK01": 120}
    rows = []
    for p in periods:
        _, end = _month_bounds(p)
        active = active_cost_centers(org, end)
        for code in base_hc:
            ccs = [c for c in active[active["entity_code"] == code]["cost_center_id"] if c in meta]
            tot = sum(meta[c]["w"] for c in ccs)
            growth = 1.18 if (code == "SG01" and int(p[-2:]) >= 7) else 1.0
            for c in ccs:
                rows.append({"period": p, "cost_center": c,
                             "fte": round(base_hc[code] * growth * meta[c]["w"] / tot, 1)})
    return pd.DataFrame(rows)


def _budget_allocation(budget: pd.DataFrame) -> pd.DataFrame:
    """Plan the IT allocation (80% of IT cost) the same way CO runs it on actuals."""
    meta = _cc_meta()
    rows = []
    for (period, sender), grp in budget[budget["key"] == "it"].groupby(["period", "cost_center"]):
        if meta.get(sender, {}).get("kind") != "IT":
            continue
        ent, share = meta[sender]["entity"], round(grp["amount"].sum() * 0.8, 2)
        receivers = sorted(set(budget[(budget["period"] == period) & (budget["company_code"] == ent)]["cost_center"])
                           & {c for c, m in meta.items() if m["kind"] == "REV"})
        base = {"period": period, "company_code": ent, "key": "alloc", "currency": grp["currency"].iloc[0],
                "account": "690100", "is_income": False}
        rows.append({**base, "cost_center": sender, "amount": -share})
        ws = np.array([meta[c]["w"] for c in receivers])
        amounts = np.round(share * ws / ws.sum(), 2)
        amounts[-1] = round(share - amounts[:-1].sum(), 2)
        rows += [{**base, "cost_center": c, "amount": float(a)} for c, a in zip(receivers, amounts, strict=False)]
    return pd.DataFrame(rows)


def generate(out_dir: Path, last_period: str = "2026-11", seed: int = 42) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    periods = _periods(last_period)
    master, changes, coa = master_frames()
    org = build_org(master, changes)

    master.to_csv(out_dir / "org_master.csv", index=False)
    changes.to_csv(out_dir / "org_change_requests.csv", index=False)
    coa.to_csv(out_dir / "chart_of_accounts.csv", index=False)
    fx = _fx(periods, rng)
    fx.to_csv(out_dir / "fx_rates.csv", index=False)

    budget = _plan(_periods(f"{YEAR}-12"), org, rng, actual=False)
    budget = pd.concat([budget, _budget_allocation(budget)], ignore_index=True)
    budget.assign(version=f"B{YEAR}", amount_lc=np.where(budget["is_income"], -budget["amount"], budget["amount"]))[
        ["version", "period", "company_code", "cost_center", "account", "currency", "amount_lc"]
    ].to_csv(out_dir / f"budget_{YEAR}.csv", index=False)

    actual = _plan(periods, org, rng, actual=True)
    for p in periods:
        inject = p == last_period
        gl, pl_lines = _sap_gl(actual, p, rng, inject)
        gl.to_csv(out_dir / f"gl_postings_{p}.csv", sep=";", index=False)
        _co(pl_lines, actual, p, rng, inject).to_csv(out_dir / f"co_postings_{p}.csv", index=False)
    aum, fte = _aum(periods, fx, rng), _fte(periods, org)
    for p in periods:
        aum[aum["period"] == p].to_csv(out_dir / f"aum_{p}.csv", index=False)
        fte[fte["period"] == p].to_csv(out_dir / f"fte_{p}.csv", index=False)


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate synthetic source-system extracts")
    ap.add_argument("--last-period", default="2026-11")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    out = args.out or load_settings().path("raw_dir")
    generate(out, args.last_period, args.seed)
    print(f"Synthetic extracts written to {out}")


if __name__ == "__main__":
    main()
