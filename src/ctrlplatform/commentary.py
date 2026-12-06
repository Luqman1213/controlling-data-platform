"""Management commentary on budget variances.

Default: deterministic, rule-based sentences (reproducible, auditable).
Optional: an LLM drafts the commentary from the *same aggregated variance
table* - no posting-level, client or personal data leaves the platform. The
LLM output is labelled as a draft for the controller to review, and any
failure falls back to the rule-based text.
"""
from __future__ import annotations

import json
import os
import urllib.request

ENTITY_SHORT = {"CH01": "Switzerland", "LU01": "Luxembourg", "MC01": "Monaco", "GB01": "UK",
                "SG01": "Singapore", "HK01": "Hong Kong"}


def material_variances(d, settings):
    cfg = settings["reporting"]
    v = d.variances.copy()
    v = v[(v["var"].abs() >= cfg["variance_threshold_chf"]) & (v["var_pct"].abs() >= cfg["variance_threshold_pct"])]
    return v.reindex(v["var"].abs().sort_values(ascending=False).index).head(cfg["top_n_comments"])


def rule_based(d, settings) -> list[str]:
    k = d.kpis
    out = [
        f"YTD operating result CHF {k['result_ytd'] / 1e6:,.1f}m vs budget CHF {k['result_ytd_bud'] / 1e6:,.1f}m "
        f"({(k['result_ytd'] - k['result_ytd_bud']) / 1e6:+,.1f}m); cost/income ratio {k['cir_ytd']:.1%} "
        f"(budget {k['cir_ytd_bud']:.1%}).",
        f"AuM CHF {k['aum'] / 1e9:,.1f}bn ({k['aum_mom']:+.1%} vs prior month); YTD net new money "
        f"CHF {k['nnm_ytd'] / 1e9:,.2f}bn, {k['nnm_growth_ann']:.1%} annualised growth; "
        f"gross margin {k['margin_bps']:.1f} bps.",
    ]
    t = d.pl_table[d.pl_table["kind"] == "line"]
    for r in t.reindex(t["y_var"].abs().sort_values(ascending=False).index).head(3).to_dict("records"):
        if abs(r["y_var"]) < settings["reporting"]["variance_threshold_chf"]:
            continue
        out.append(f"Group {r['line']}: CHF {r['y_var'] / 1e6:+,.1f}m ({r['y_var_pct']:+.1%}) vs budget YTD; "
                   f"{r['m_var_pct']:+.1%} in {d.period}.")
    for r in material_variances(d, settings).to_dict("records"):
        fav = "favourable" if r["var"] > 0 else "unfavourable"
        is_cost = r["pl_section"] == "Operating expenses"
        direction = ("above" if r["var"] < 0 else "below") if is_cost else ("above" if r["var"] > 0 else "below")
        out.append(f"{ENTITY_SHORT.get(r['entity_code'], r['entity_code'])} – {r['pl_line']} "
                   f"{abs(r['var_pct']):.0%} {direction} budget YTD (CHF {r['var'] / 1e6:+,.1f}m, {fav}).")
    return out


def _llm(d, settings) -> list[str]:
    cfg = settings["ai"]
    key = os.environ.get(cfg["api_key_env"])
    if not cfg.get("enabled") or not key:
        raise RuntimeError("LLM commentary disabled or no API key")
    table = material_variances(d, settings)[["entity_code", "pl_line", "ACT", "BUD", "var", "var_pct"]]
    payload = {
        "kpis": {k: round(float(v), 4) for k, v in d.kpis.items()},
        "material_variances_chf": table.round(0).to_dict("records"),
        "period": d.period,
    }
    prompt = ("You are a financial controller at a Swiss private bank. Draft 4-6 concise bullet points of "
              "management commentary (English) on the figures below. Use only these numbers, do not invent "
              "causes; where the cause is unknown, write 'driver to be confirmed by entity controller'. "
              "Return a JSON list of strings only.\n\n" + json.dumps(payload))
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps({"model": cfg["model"], "max_tokens": 800,
                         "messages": [{"role": "user", "content": prompt}]}).encode(),
        headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        text = json.loads(resp.read())["content"][0]["text"]
    bullets = json.loads(text[text.index("["): text.rindex("]") + 1])
    if not bullets or not all(isinstance(b, str) for b in bullets):
        raise ValueError("unexpected LLM output")
    return bullets


def draft_commentary(d, settings) -> tuple[list[str], str]:
    try:
        return _llm(d, settings), f"AI draft ({settings['ai']['model']}) – to be reviewed by controlling"
    except Exception:
        return rule_based(d, settings), "Rule-based commentary (deterministic)"
