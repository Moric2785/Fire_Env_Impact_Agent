"""Event templates: what kind of fire a case describes and how it is calculated.

A template is a Python module (the emission model) plus a JSON file of
defaults (assumption ranges, fixed constants, scenario settings) that a case
file may override. A case names its template in its "template" field.
"""
import copy
import json
from pathlib import Path

from . import lithium_ion, material_inventory

TEMPLATES = {t.ID: t for t in (lithium_ion, material_inventory)}
DEFAULT_TEMPLATE = lithium_ion.ID
_DIR = Path(__file__).parent


def get(template_id):
    try:
        return TEMPLATES[template_id]
    except KeyError:
        raise ValueError(f"Unknown template '{template_id}'. Known: {', '.join(TEMPLATES)}") from None


def defaults(template_id):
    """The template's default sections, as a dict (empty if it has no JSON file)."""
    path = _DIR / f"{template_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def with_defaults(case):
    """The case with its template's defaults filled in underneath its own values.

    Dict sections merge key by key; the facts list merges by fact key (the
    case's own fact wins); every other list is taken whole from the case.
    """
    tid = case.get("template", DEFAULT_TEMPLATE)
    base = defaults(tid)
    facts_case = {f["key"]: f for f in case.get("facts", [])}
    facts = [facts_case.get(f["key"], f) for f in base.get("facts", [])]
    facts += [f for f in case.get("facts", []) if f["key"] not in {g["key"] for g in facts}]
    merged = _merge({k: v for k, v in base.items() if k != "facts"}, {k: v for k, v in case.items() if k != "facts"})
    merged["facts"] = facts
    merged["template"] = tid
    return merged


def new_case(template_id, name, event_id):
    """An empty case for a new event: template defaults and blank required facts."""
    t = get(template_id)
    case = with_defaults({"template": template_id, "id": event_id, "name": name, "facts": []})
    case.setdefault("parameters", {})
    if template_id == material_inventory.ID:
        case.setdefault("materials", [])
        case.setdefault("phases", [])
    have = {f["key"] for f in case["facts"]}
    for key in t.REQUIRED_FACTS + t.SUGGESTED_FACTS:
        if key not in have:
            case["facts"].append({"key": key, "label": t.FACT_LABELS.get(key, key), "value": None,
                                  "unit": t.FACT_UNITS.get(key, ""), "basis": "reported", "source": "", "status": "needs review"})
    order = {k: i for i, k in enumerate(t.REQUIRED_FACTS + t.SUGGESTED_FACTS)}
    case["facts"].sort(key=lambda f: order.get(f["key"], 999))
    return case


def missing_facts(case):
    """Facts without a value that the calculation needs (the template decides which those are)."""
    t = get(case.get("template", DEFAULT_TEMPLATE))
    values = {f["key"]: f.get("value") for f in case.get("facts", [])}
    return [k for k in t.referenced_facts(case) if values.get(k) in (None, "")]
