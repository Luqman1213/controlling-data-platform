"""Maintenance of the group organisational structure.

The org structure is a 4-level hierarchy:

    GROUP -> LEGAL_ENTITY -> BUSINESS_UNIT -> COST_CENTER

Changes arrive as *change requests* (CREATE, MOVE, RENAME, CLOSE) with an
effective date. Each request is validated before it is applied; rejected
requests are logged instead of silently corrupting the hierarchy. The result
is a slowly changing dimension (SCD type 2), so every posting can be mapped to
the organisational unit that was valid on its posting date, and a flattened
cost-center dimension ready for Power BI.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, timedelta

import pandas as pd

HIGH_DATE = date(9999, 12, 31)
LEVELS = ["GROUP", "LEGAL_ENTITY", "BUSINESS_UNIT", "COST_CENTER"]
PARENT_TYPE = {LEVELS[i + 1]: LEVELS[i] for i in range(len(LEVELS) - 1)}


@dataclass
class Node:
    node_id: str
    parent_id: str | None
    node_type: str
    name: str
    entity_code: str | None
    currency: str | None
    valid_from: date
    valid_to: date = HIGH_DATE


@dataclass
class OrgResult:
    versions: pd.DataFrame          # SCD2 history of every node
    cost_centers: pd.DataFrame      # flattened, Power-BI-ready cost center dimension
    applied: pd.DataFrame           # change requests applied
    rejected: pd.DataFrame          # change requests rejected with reason


@dataclass
class _State:
    current: dict[str, Node] = field(default_factory=dict)   # active nodes
    history: list[Node] = field(default_factory=list)        # closed versions

    def close_version(self, node_id: str, last_day: date) -> Node:
        node = self.current.pop(node_id)
        self.history.append(replace(node, valid_to=last_day))
        return node


class OrgValidationError(ValueError):
    pass


def _d(value) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def _blank(value) -> str | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    s = str(value).strip()
    return s or None


def _validate_parent(state: _State, node_type: str, parent_id: str | None,
                     entity_code: str | None) -> Node | None:
    if node_type == "GROUP":
        if parent_id:
            raise OrgValidationError("GROUP node must not have a parent")
        return None
    parent = state.current.get(parent_id or "")
    if parent is None:
        raise OrgValidationError(f"parent '{parent_id}' does not exist or is closed")
    if parent.node_type != PARENT_TYPE[node_type]:
        raise OrgValidationError(
            f"{node_type} must hang under {PARENT_TYPE[node_type]}, not {parent.node_type}")
    if node_type in ("BUSINESS_UNIT", "COST_CENTER") and parent.entity_code != entity_code:
        raise OrgValidationError(
            f"legal entity mismatch: node {entity_code} vs parent {parent.entity_code}")
    return parent


def _creates_cycle(state: _State, node_id: str, new_parent_id: str) -> bool:
    cursor = new_parent_id
    while cursor:
        if cursor == node_id:
            return True
        cursor = state.current[cursor].parent_id if cursor in state.current else None
    return False


def _apply(state: _State, req: dict) -> None:
    action = req["action"]
    eff = _d(req["effective_date"])
    node_id = req["node_id"]

    if action == "CREATE":
        if node_id in state.current or any(n.node_id == node_id for n in state.history):
            raise OrgValidationError(f"node '{node_id}' already exists (ids are never reused)")
        node_type = req["node_type"]
        if node_type not in LEVELS:
            raise OrgValidationError(f"unknown node_type '{node_type}'")
        parent = _validate_parent(state, node_type, req["parent_id"], req["entity_code"])
        state.current[node_id] = Node(
            node_id, req["parent_id"], node_type, req["name"], req["entity_code"],
            req.get("currency") or (parent.currency if parent else None), eff)
        return

    node = state.current.get(node_id)
    if node is None:
        raise OrgValidationError(f"node '{node_id}' does not exist or is already closed")
    if eff <= node.valid_from:
        raise OrgValidationError("effective date must be after the current version start")

    if action == "MOVE":
        new_parent = req["parent_id"]
        _validate_parent(state, node.node_type, new_parent, node.entity_code)
        if _creates_cycle(state, node_id, new_parent):
            raise OrgValidationError("move would create a cycle")
        if new_parent == node.parent_id:
            raise OrgValidationError("node already sits under this parent")
        old = state.close_version(node_id, eff - timedelta(days=1))
        state.current[node_id] = replace(old, parent_id=new_parent, valid_from=eff, valid_to=HIGH_DATE)
    elif action == "RENAME":
        if not req["name"]:
            raise OrgValidationError("RENAME requires a new name")
        old = state.close_version(node_id, eff - timedelta(days=1))
        state.current[node_id] = replace(old, name=req["name"], valid_from=eff, valid_to=HIGH_DATE)
    elif action == "CLOSE":
        children = [n.node_id for n in state.current.values() if n.parent_id == node_id]
        if children:
            raise OrgValidationError(f"cannot close node with active children: {children}")
        state.close_version(node_id, eff - timedelta(days=1))
    else:
        raise OrgValidationError(f"unknown action '{action}'")


def build_org(master: pd.DataFrame, changes: pd.DataFrame,
              as_of: date | str | None = None) -> OrgResult:
    """Apply validated change requests (effective <= as_of) on top of the master."""
    state = _State()
    # Load master top-down so parents always exist before children.
    master = master.assign(_lvl=master["node_type"].map(LEVELS.index)).sort_values(["_lvl", "node_id"])
    for row in master.to_dict("records"):
        _apply(state, {
            "action": "CREATE", "effective_date": row["valid_from"], "node_id": row["node_id"],
            "parent_id": _blank(row["parent_id"]), "node_type": row["node_type"], "name": row["name"],
            "entity_code": _blank(row["entity_code"]), "currency": _blank(row["currency"])})

    as_of_d = _d(as_of) if as_of else HIGH_DATE
    applied, rejected = [], []
    reqs = changes.sort_values(["effective_date", "request_id"]).to_dict("records") if len(changes) else []
    for req in reqs:
        req = {k: _blank(v) if k not in ("effective_date",) else v for k, v in req.items()}
        if _d(req["effective_date"]) > as_of_d:
            continue
        try:
            _apply(state, req)
            applied.append(req)
        except OrgValidationError as exc:
            rejected.append({**req, "reason": str(exc)})

    versions = pd.DataFrame([n.__dict__ for n in state.history + list(state.current.values())])
    versions = versions.sort_values(["node_id", "valid_from"]).reset_index(drop=True)
    return OrgResult(
        versions=versions,
        cost_centers=flatten_cost_centers(versions),
        applied=pd.DataFrame(applied),
        rejected=pd.DataFrame(rejected),
    )


def _as_of(versions: pd.DataFrame, day: date) -> dict[str, dict]:
    mask = (versions["valid_from"] <= day) & (versions["valid_to"] >= day)
    return {r["node_id"]: r for r in versions[mask].to_dict("records")}


def flatten_cost_centers(versions: pd.DataFrame) -> pd.DataFrame:
    """One row per cost-center version with its full path (entity, BU, group).

    A new version is cut whenever the cost center itself *or any ancestor*
    changes, so the flattened table is correct for as-of joins.
    """
    boundaries = sorted(set(versions["valid_from"]) |
                        {d + timedelta(days=1) for d in versions["valid_to"] if d != HIGH_DATE})
    rows = []
    for i, start in enumerate(boundaries):
        end = boundaries[i + 1] - timedelta(days=1) if i + 1 < len(boundaries) else HIGH_DATE
        snap = _as_of(versions, start)
        for node in snap.values():
            if node["node_type"] != "COST_CENTER":
                continue
            bu = snap[node["parent_id"]]
            le = snap[bu["parent_id"]]
            grp = snap[le["parent_id"]]
            rows.append({
                "cost_center_id": node["node_id"], "cost_center_name": node["name"],
                "business_unit_id": bu["node_id"], "business_unit_name": bu["name"],
                "entity_code": le["entity_code"], "entity_name": le["name"],
                "currency": le["currency"], "group_name": grp["name"],
                "valid_from": start, "valid_to": end,
            })
    flat = pd.DataFrame(rows)
    if flat.empty:
        return flat
    # Merge consecutive identical segments.
    attrs = [c for c in flat.columns if c not in ("valid_from", "valid_to")]
    flat = flat.sort_values(["cost_center_id", "valid_from"])
    merged = []
    for _, grp in flat.groupby("cost_center_id", sort=True):
        cur = None
        for r in grp.to_dict("records"):
            if cur and all(cur[a] == r[a] for a in attrs) and cur["valid_to"] + timedelta(days=1) == r["valid_from"]:
                cur["valid_to"] = r["valid_to"]
            else:
                if cur:
                    merged.append(cur)
                cur = dict(r)
        merged.append(cur)
    out = pd.DataFrame(merged)
    out["is_current"] = out["valid_to"] == HIGH_DATE
    out.insert(0, "cc_version_key", range(1, len(out) + 1))
    return out


def active_cost_centers(org: OrgResult, day: date) -> pd.DataFrame:
    cc = org.cost_centers
    return cc[(cc["valid_from"] <= day) & (cc["valid_to"] >= day)]
