"""A case is one fire event: its facts, assumption ranges and scenario settings.

A case is plain data (a JSON file). The calculation code holds no event numbers.
"""
import copy
import json
from pathlib import Path

REQUIRED_FACTS = (
    "n_racks", "modules_per_rack", "rack_energy_kwh", "rack_mass_kg",
    "cell_capacity_ah", "rack_capacity_ah", "rack_voltage_v", "cell_nominal_v", "cathode",
)

REQUIRED_PARAMETERS = (
    "cell_mass_kg", "burned_share", "x_cathode", "x_graphite", "x_solvent", "x_lipf6",
    "x_pvdf", "x_separator", "x_pouchpoly", "x_plastic_noncell", "b_plastic", "b_graphite",
    "c_solvent", "y_CO_perC", "y_soot_perC", "f_voc", "f_HF", "f_cathode_airborne",
    "ef_NOx", "hc_solvent",
)


class CaseError(ValueError):
    """The case file is missing something the calculation needs."""


def load_case(source):
    """Read a case from a path, a JSON string or a dict, and check it."""
    if isinstance(source, dict):
        case = copy.deepcopy(source)
    elif isinstance(source, str) and source.lstrip().startswith("{"):
        case = json.loads(source)
    elif isinstance(source, (str, Path)):
        path = Path(source)
        if not path.exists():
            raise CaseError(f"Case file not found: {path}")
        case = json.loads(path.read_text(encoding="utf-8"))
    else:
        raise CaseError(f"Cannot read a case from {source!r}")
    validate_case(case)
    return case


def validate_case(case):
    """Raise CaseError with a plain message if the case cannot be calculated."""
    facts = {f["key"]: f for f in case.get("facts", [])}
    missing = [k for k in REQUIRED_FACTS if k not in facts or facts[k].get("value") in (None, "")]
    if missing:
        raise CaseError("Missing facts: " + ", ".join(missing))
    for key in REQUIRED_FACTS:
        value = facts[key]["value"]
        if key == "cathode":
            from .materials import CATHODES
            if value not in CATHODES:
                raise CaseError(f"Unknown cathode '{value}'. Known: {', '.join(CATHODES)}")
        elif isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise CaseError(f"Fact {key} must be a positive number, got {value!r}")
    pars = case.get("parameters", {})
    missing = [k for k in REQUIRED_PARAMETERS if k not in pars]
    if missing:
        raise CaseError("Missing parameters: " + ", ".join(missing))
    for name, p in pars.items():
        lo, mode, hi = p["low"], p["mode"], p["high"]
        if not lo <= mode <= hi:
            raise CaseError(f"Parameter {name}: need low <= mode <= high, got {lo}, {mode}, {hi}")
        if lo < 0:
            raise CaseError(f"Parameter {name}: values cannot be negative")
    for key in ("event", "fixed"):
        if key not in case:
            raise CaseError(f"Missing section: {key}")


def fact(case, key, default=None):
    """Value of one fact by its key."""
    for f in case["facts"]:
        if f["key"] == key:
            return f["value"]
    if default is not None:
        return default
    raise CaseError(f"Missing fact: {key}")


def with_overrides(case, overrides):
    """Copy of the case with parameter values replaced.

    overrides maps a parameter name to a new most-likely value, or to a
    (low, mode, high) triple. A lone value outside the current range widens it.
    """
    case = copy.deepcopy(case)
    for name, val in (overrides or {}).items():
        if name not in case["parameters"]:
            raise CaseError(f"Unknown parameter: {name}")
        p = case["parameters"][name]
        if isinstance(val, (tuple, list)):
            p["low"], p["mode"], p["high"] = (float(v) for v in val)
        else:
            p["mode"] = float(val)
            p["low"] = min(p["low"], p["mode"])
            p["high"] = max(p["high"], p["mode"])
    validate_case(case)
    return case
