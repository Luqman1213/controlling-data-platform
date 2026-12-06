"""Monthly management report (HTML) built from the reporting marts."""
from __future__ import annotations

import base64
import io
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
from jinja2 import Environment, FileSystemLoader, select_autoescape  # noqa: E402

from .commentary import draft_commentary  # noqa: E402
from .db import query  # noqa: E402

TEMPLATES = Path(__file__).parent / "templates"
# Reference categorical palette (validated order), text inks and grid.
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
INK, INK_2, GRID = "#191919", "#666666", "#e6e6e6"
PL_ORDER = ["Net interest income", "Commission & fee income", "Trading income",
            "Personnel expenses", "General & administrative expenses", "Depreciation"]


@dataclass
class ReportData:
    period: str
    pk: int
    kpis: dict
    pl_table: pd.DataFrame
    entity_table: pd.DataFrame
    bu_table: pd.DataFrame
    monthly: pd.DataFrame
    variances: pd.DataFrame


def _style_axes(ax):
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.spines["bottom"].set_color(INK_2)
    ax.tick_params(colors=INK_2, labelsize=9, length=0)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def _png(fig) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode()


def load_report_data(con: sqlite3.Connection, period: str) -> ReportData:
    pk = int(period.replace("-", ""))
    y0 = pk // 100 * 100
    n_months = pk - y0

    pl = query(con, "SELECT * FROM v_pl_entity_month WHERE period_key BETWEEN ? AND ?", (y0 + 1, pk))
    pl = pl[pl["pl_line"].notna()]

    def pivot(frame):
        t = frame.pivot_table(index="pl_line", columns="scenario", values="amount_chf", aggfunc="sum").reindex(PL_ORDER)
        return t.fillna(0.0)

    m, ytd = pivot(pl[pl["period_key"] == pk]), pivot(pl)
    rows = []
    for line in PL_ORDER:
        rows.append({"line": line, "kind": "line",
                     "m_act": m.loc[line, "ACT"], "m_bud": m.loc[line, "BUD"],
                     "y_act": ytd.loc[line, "ACT"], "y_bud": ytd.loc[line, "BUD"]})
    t = pd.DataFrame(rows)
    inc = t[t["line"].isin(PL_ORDER[:3])].sum(numeric_only=True)
    exp = t[t["line"].isin(PL_ORDER[3:])].sum(numeric_only=True)
    res = inc + exp
    t = pd.concat([
        t.iloc[:3], pd.DataFrame([{"line": "Operating income", "kind": "subtotal", **inc}]),
        t.iloc[3:], pd.DataFrame([{"line": "Operating expenses", "kind": "subtotal", **exp},
                                  {"line": "Operating result", "kind": "total", **res}])], ignore_index=True)
    for p in ("m", "y"):
        t[f"{p}_var"] = t[f"{p}_act"] - t[f"{p}_bud"]
        t[f"{p}_var_pct"] = t[f"{p}_var"] / t[f"{p}_bud"].abs().replace(0, float("nan"))

    kpi = query(con, "SELECT * FROM v_kpi_entity_month WHERE period_key BETWEEN ? AND ?", (y0 + 1, pk))
    g = kpi.groupby("period_key").sum(numeric_only=True, min_count=1).sort_index()
    g = g[g["income_act"].notna() & (g["income_act"] != 0)]          # periods with actuals loaded
    ytd_g = g.sum()
    avg_aum = g["aum_eop_chf"].mean()
    aum_now, aum_prev = g.loc[pk, "aum_eop_chf"], g["aum_eop_chf"].iloc[-2] if len(g) > 1 else float("nan")
    personnel = -ytd.loc["Personnel expenses", "ACT"]
    kpis = {
        "income_ytd": ytd_g["income_act"], "income_ytd_bud": ytd_g["income_bud"],
        "opex_ytd": ytd_g["opex_act"], "opex_ytd_bud": ytd_g["opex_bud"],
        "result_ytd": ytd_g["income_act"] - ytd_g["opex_act"],
        "result_ytd_bud": ytd_g["income_bud"] - ytd_g["opex_bud"],
        "cir_ytd": ytd_g["opex_act"] / ytd_g["income_act"], "cir_ytd_bud": ytd_g["opex_bud"] / ytd_g["income_bud"],
        "aum": aum_now, "aum_mom": aum_now / aum_prev - 1,
        "nnm_ytd": ytd_g["nnm_chf"], "nnm_growth_ann": ytd_g["nnm_chf"] / g["aum_eop_chf"].iloc[0] * 12 / len(g),
        "margin_bps": ytd_g["income_act"] / avg_aum * 12 / len(g) * 1e4,
        "fte": g.loc[pk, "fte"], "cost_per_fte_k": personnel / g["fte"].mean() * 12 / len(g) / 1e3,
        "months": n_months,
    }

    e = kpi.groupby("entity_code").agg(income=("income_act", "sum"), opex=("opex_act", "sum"),
                                       income_bud=("income_bud", "sum"), opex_bud=("opex_bud", "sum"),
                                       nnm=("nnm_chf", "sum"), avg_aum=("aum_eop_chf", "mean"))
    e["aum"] = kpi[kpi["period_key"] == pk].set_index("entity_code")["aum_eop_chf"]
    e["fte"] = kpi[kpi["period_key"] == pk].set_index("entity_code")["fte"]
    e["result"] = e["income"] - e["opex"]
    e["result_bud"] = e["income_bud"] - e["opex_bud"]
    e["result_var"] = e["result"] - e["result_bud"]
    e["cir"] = e["opex"] / e["income"]
    e["cir_bud"] = e["opex_bud"] / e["income_bud"]
    e["margin_bps"] = e["income"] / e["avg_aum"] * 12 / n_months * 1e4
    names = query(con, "SELECT entity_code, entity_name FROM dim_entity").set_index("entity_code")["entity_name"]
    e = e.join(names).reset_index().sort_values("income", ascending=False)

    bu = query(con, """
        SELECT entity_code, business_unit_name AS bu, scenario, SUM(pl_amount_chf) AS amount
        FROM v_pl_detail WHERE period_key BETWEEN ? AND ? GROUP BY 1, 2, 3""", (y0 + 1, pk))
    bu = bu.pivot_table(index=["entity_code", "bu"], columns="scenario", values="amount", aggfunc="sum").fillna(0)
    bu = bu.reset_index().rename(columns={"ACT": "result", "BUD": "result_bud"})
    bu["result_var"] = bu["result"] - bu["result_bud"]
    bu = bu.sort_values("result", ascending=False)

    var = pl.pivot_table(index=["entity_code", "pl_line", "pl_section"], columns="scenario",
                         values="amount_chf", aggfunc="sum").fillna(0).reset_index()
    var["var"] = var["ACT"] - var["BUD"]
    var["var_pct"] = var["var"] / var["BUD"].abs().replace(0, float("nan"))
    return ReportData(period, pk, kpis, t, e, bu, g.reset_index(), var)


def _chart_trend(d: ReportData) -> str:
    g = d.monthly
    x = [f"{int(p) % 100:02d}" for p in g["period_key"]]
    fig, axes = plt.subplots(1, 2, figsize=(11, 3.4), sharey=False)
    for ax, (act, bud, title) in zip(axes, [("income_act", "income_bud", "Operating income, CHF m"),
                                           ("opex_act", "opex_bud", "Operating expenses, CHF m")], strict=False):
        ax.plot(x, g[act] / 1e6, color=SERIES[0], lw=2, marker="o", ms=4, label="Actual")
        ax.plot(x, g[bud] / 1e6, color=INK_2, lw=1.5, ls="--", label="Budget")
        ax.set_title(title, loc="left", fontsize=11, color=INK)
        ax.annotate(f"{g[act].iloc[-1] / 1e6:,.1f}", (x[-1], g[act].iloc[-1] / 1e6), textcoords="offset points",
                    xytext=(6, 0), fontsize=9, color=INK, va="center")
        _style_axes(ax)
        ax.set_xlabel("Month", fontsize=9, color=INK_2)
    axes[0].legend(frameon=False, fontsize=9, loc="lower left")
    fig.tight_layout()
    return _png(fig)


def _chart_bridge(d: ReportData) -> str:
    """YTD operating result: budget -> actual, by P&L line."""
    t = d.pl_table.set_index("line")
    steps = [(line, t.loc[line, "y_var"]) for line in PL_ORDER]
    start = t.loc["Operating result", "y_bud"]
    fig, ax = plt.subplots(figsize=(11, 3.8))
    labels = ["Budget result"] + [s[0].replace(" expenses", "").replace(" & administrative", " & A")
                                  .replace("Commission & fee income", "Commissions")
                                  .replace("Net interest income", "Net interest") for s in steps] + ["Actual result"]
    level = start
    levels = [start]
    ax.bar(0, start / 1e6, color=INK_2, width=0.6)
    for i, (_, v) in enumerate(steps, start=1):
        color = SERIES[0] if v >= 0 else SERIES[1]
        ax.bar(i, v / 1e6, bottom=level / 1e6, color=color, width=0.6)
        ax.text(i, (level + max(v, 0)) / 1e6, f"{v / 1e6:+,.1f}", ha="center", va="bottom", fontsize=9, color=INK)
        level += v
        levels.append(level)
    ax.bar(len(steps) + 1, level / 1e6, color=INK, width=0.6)
    for i, val in ((0, start), (len(steps) + 1, level)):
        ax.text(i, val / 1e6, f"{val / 1e6:,.1f}", ha="center", va="bottom", fontsize=9, color=INK)
    ax.set_xticks(range(len(labels)), labels, fontsize=9)
    lo, hi = min(levels) / 1e6, max(levels) / 1e6
    pad = max(hi - lo, abs(hi) * 0.05, 1.0)
    ax.set_ylim(min(0, lo - pad) if lo - pad < 0 else lo - pad, hi + pad * 0.6)
    ax.set_title("YTD operating result bridge, CHF m (axis truncated; blue = favourable, orange = unfavourable)",
                 loc="left", fontsize=11, color=INK)
    _style_axes(ax)
    fig.tight_layout()
    return _png(fig)


def _chart_aum(con, d: ReportData) -> str:
    y0 = d.pk // 100 * 100
    a = query(con, "SELECT period_key, entity_code, SUM(aum_eop_chf) AS aum FROM fact_aum "
                   "WHERE period_key BETWEEN ? AND ? GROUP BY 1, 2", (y0 + 1, d.pk))
    p = a.pivot(index="period_key", columns="entity_code", values="aum") / 1e9
    order = p.iloc[-1].sort_values(ascending=False).index
    p = p[order]
    x = [f"{int(i) % 100:02d}" for i in p.index]
    fig, ax = plt.subplots(figsize=(11, 3.4))
    bottom = pd.Series(0.0, index=p.index)
    for i, ent in enumerate(order):
        ax.bar(x, p[ent], bottom=bottom, color=SERIES[i], width=0.65, label=ent, edgecolor="white", linewidth=1.5)
        bottom += p[ent]
    ax.text(len(x) - 1, bottom.iloc[-1], f"{bottom.iloc[-1]:,.1f}", ha="center", va="bottom", fontsize=9, color=INK)
    ax.set_title("Assets under management by booking center, CHF bn (end of month)", loc="left",
                 fontsize=11, color=INK)
    ax.legend(frameon=False, fontsize=9, ncol=len(order), loc="upper left", bbox_to_anchor=(0, -0.12))
    _style_axes(ax)
    fig.subplots_adjust(bottom=0.2)
    return _png(fig)


def build_report(con: sqlite3.Connection, period: str, out_dir: Path, settings, recon=None,
                 dq: pd.DataFrame | None = None) -> Path:
    d = load_report_data(con, period)
    comments, source = draft_commentary(d, settings)
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape())
    env.filters["m"] = lambda v: "–" if pd.isna(v) else f"{v / 1e6:,.1f}"
    env.filters["bn"] = lambda v: "–" if pd.isna(v) else f"{v / 1e9:,.1f}"
    env.filters["pct"] = lambda v: "–" if pd.isna(v) else f"{v * 100:,.1f}%"
    env.filters["spct"] = lambda v: "–" if pd.isna(v) else f"{v * 100:+,.1f}%"
    env.filters["sm"] = lambda v: "–" if pd.isna(v) else f"{v / 1e6:+,.1f}"
    html = env.get_template("management_report.html.j2").render(
        d=d, k=d.kpis, group=settings["group"]["name"],
        charts={"trend": _chart_trend(d), "bridge": _chart_bridge(d), "aum": _chart_aum(con, d)},
        comments=comments, commentary_source=source,
        recon=recon, dq=dq.to_dict("records") if dq is not None else [],
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"management_report_{period}.html"
    path.write_text(html, encoding="utf-8")
    return path
