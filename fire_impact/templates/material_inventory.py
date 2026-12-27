"""Template: a fire of listed materials with emission factors (ARK17, Arkema Crosby).

E_i = sum over materials j of  M_j x b_j x EF_ij

Each material in the case gives its mass as a small expression over the case's
facts and parameters (so the Monte Carlo can vary it), its burned fraction and
its emission factors. A factor is a number, an expression, or "carbon_balance"
for CO2: the carbon not leaving as CO, soot or unburned VOC leaves as CO2.
Fires that happened in phases (ARK17 had three) are split by rules the case
names, and one phase can drive the dispersion screening.
"""
import ast
import operator

import numpy as np
import pandas as pd

from ..case import fact

ID = "material_inventory"
NAME = "Fire of listed materials (emission factors)"
REQUIRED_FACTS = ()
SUGGESTED_FACTS = ("product_mass_t", "inventory_mass_t", "n_trailers", "n_containers", "burn_hours", "evacuation_radius_km")
FACT_LABELS = {"product_mass_t": "Product mass burned", "inventory_mass_t": "Product inventory on site", "n_trailers": "Vehicles or trailers burned",
               "n_containers": "Product containers", "burn_hours": "Burning time of the main fire", "evacuation_radius_km": "Evacuation radius"}
FACT_UNITS = {"product_mass_t": "t", "inventory_mass_t": "t", "n_trailers": "vehicles", "n_containers": "containers",
              "burn_hours": "h", "evacuation_radius_km": "km"}
SLIDER_GROUPS = None     # every parameter, in the case's order
SEARCH_HINT = ("quantity and types of materials that burned, number of tanks, trailers or containers, burning duration, "
               "reported emissions, air monitoring and water sampling, waste recovered")
REQUIRED_PARAMETERS = ()
HEADLINE = ("CO2_t", "CO_t", "PM_t", "VOC_t", "NOx_t")
POLLUTANTS = {"PM": "PM_t", "CO": "CO_t", "VOC": "VOC_t", "NOx": "NOx_t"}
SITE_DISPLAY = [("n_materials", "Materials listed", "{:,}"), ("present_t", "Mass present", "{:,.1f} t"),
                ("n_phases", "Fire phases", "{:,}")]
INDICATORS = (("CO2_t", "CO2", "t"), ("CO_t", "CO", "kg"), ("PM_t", "PM", "kg"), ("VOC_t", "VOC", "kg"), ("NOx_t", "NOx", "kg"))
POLLUTANT_KEYS = ("CO2", "CO", "PM", "VOC", "NOx")
C_IN_CO = 12.011 / 28.010
CO2_PER_C = 44.009 / 12.011

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.USub: operator.neg}


def evaluate(expr, names):
    """A number, or a small arithmetic expression over the given names."""
    if isinstance(expr, (int, float)) and not isinstance(expr, bool):
        return expr
    tree = ast.parse(str(expr), mode="eval")

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.Name):
            if node.id not in names:
                raise ValueError(f"Unknown name '{node.id}' in expression '{expr}'")
            return names[node.id]
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        raise ValueError(f"Not allowed in expression '{expr}': {ast.dump(node)}")
    return ev(tree)


def expression_names(expr):
    """Names used in a mass or factor expression."""
    if isinstance(expr, (int, float)) or expr in (None, "carbon_balance"):
        return set()
    try:
        return {n.id for n in ast.walk(ast.parse(str(expr), mode="eval")) if isinstance(n, ast.Name)}
    except SyntaxError:
        return set()


def referenced_facts(case):
    """Fact keys the materials actually use. Only these must have a value for the engine to run."""
    pars = set(case.get("parameters", {}))
    used = set()
    for m in case.get("materials", []):
        used |= expression_names(m.get("mass_t"))
        used |= expression_names(m.get("carbon_fraction"))
        for v in (m.get("ef") or {}).values():
            used |= expression_names(v)
    return [k for k in used if k not in pars]


def validate(case, facts):
    if not case.get("materials"):
        raise ValueError("No material listed yet. Add at least one material with a mass on the fact sheet")
    names = {f["key"]: f.get("value") for f in case.get("facts", [])}
    names.update({k: p.get("mode") for k, p in case.get("parameters", {}).items()})
    empty = [k for k in referenced_facts(case) if names.get(k) in (None, "")]
    if empty:
        raise ValueError("These facts are used by the materials but have no value: " + ", ".join(sorted(empty)))
    unknown = [k for k in referenced_facts(case) if k not in names]
    if unknown:
        raise ValueError("Unknown name(s) in the materials: " + ", ".join(sorted(unknown)))
    for m in case["materials"]:
        for key in ("name", "mass_t", "ef"):
            if key not in m:
                raise ValueError(f"Material {m.get('name', '?')}: missing '{key}'")
        test = {k: (1.0 if v in (None, "") else v) for k, v in names.items()}
        evaluate(m["mass_t"], test)
        for pol in POLLUTANT_KEYS:
            if pol not in m["ef"]:
                raise ValueError(f"Material {m['name']}: no emission factor for {pol}")
            if m["ef"][pol] != "carbon_balance":
                evaluate(m["ef"][pol], test)
        if m["ef"].get("CO2") == "carbon_balance" and "carbon_fraction" not in m:
            raise ValueError(f"Material {m['name']}: carbon_balance needs 'carbon_fraction'")
    for key in ("event", "fixed"):
        if key not in case:
            raise ValueError(f"Missing section: {key}")


def prepare(case):
    """Fact values and the material list in a form the model can use."""
    facts = {f["key"]: f["value"] for f in case["facts"]}
    phases = case.get("phases", [])
    site = {"n_materials": len(case["materials"]), "n_phases": len(phases)}
    return {"facts": facts, "materials": case["materials"], "phases": phases, "site": site}


def _names(p, ctx):
    names = dict(ctx["facts"])
    names.update(p)
    return names


def run_model(p, ctx, case):
    names = _names(p, ctx)
    fixed = case["fixed"]
    voc_c = fixed.get("voc_carbon_fraction", 0.84)
    present, burned, carbon, emis = {}, {}, {}, {k: {} for k in POLLUTANT_KEYS}
    for m in ctx["materials"]:
        mass = evaluate(m["mass_t"], names)
        b = m.get("burned_fraction", 1.0)
        mb = mass * b
        ef = {pol: (None if m["ef"][pol] == "carbon_balance" else evaluate(m["ef"][pol], names)) for pol in POLLUTANT_KEYS}
        if ef["CO2"] is None:
            w_c = evaluate(m["carbon_fraction"], names)
            ef["CO2"] = (w_c - ef["CO"] * C_IN_CO - ef["PM"] - ef["VOC"] * voc_c) * CO2_PER_C
            carbon[m["name"]] = mb * w_c
        else:
            carbon[m["name"]] = mb * ef["CO2"] / CO2_PER_C + mb * (ef["CO"] * C_IN_CO + ef["PM"] + ef["VOC"] * voc_c)
        present[m["name"]], burned[m["name"]] = mass, mb
        for pol in POLLUTANT_KEYS:
            emis[pol][m["name"]] = mb * ef[pol]

    combusted = sum(burned.values())
    out = {"present_t": sum(present.values()), "combusted_t": combusted, "C_burned_t": sum(carbon.values())}
    for pol in POLLUTANT_KEYS:
        out[f"{pol}_t"] = sum(emis[pol].values())
    out["soot_t"] = out["PM_t"]
    out["C_in_CO2_t"] = out["CO2_t"] / CO2_PER_C
    out["heat_total_GJ"] = out["CO2_t"] * fixed.get("heat_per_t_CO2_GJ", 13.3)
    dx = fixed.get("dioxin", {})
    n_veh = ctx["facts"].get(dx.get("vehicles_fact", ""), 0) or 0
    low_per_t = dx.get("low_ug_per_t")
    out["dioxin_low_mgTEQ"] = (combusted * low_per_t / 1000 if low_per_t is not None
                               else n_veh * dx.get("low_ug_per_vehicle", 100) / 1000 + 0.0 * combusted)
    out["dioxin_mid_mgTEQ"] = combusted * dx.get("mid_ug_per_t", 83) / 1000
    out["dioxin_high_mgTEQ"] = combusted * dx.get("high_ug_per_t", 500) / 1000
    for pol in POLLUTANT_KEYS:            # per-material totals for the inventory table
        for name, v in emis[pol].items():
            out[f"{pol}_t__{name}"] = v
    for name in present:
        out[f"mass_t__{name}"] = present[name]
        out[f"burned_t__{name}"] = burned[name]
    ctx["_group"] = {m["name"]: m.get("group", "all") for m in ctx["materials"]}
    return out, {"present_t": present, "combusted_t": burned, "carbon_burned_t": carbon,
                 **{f"{pol}_t": emis[pol] for pol in POLLUTANT_KEYS}}


def output_keys(ctx):
    return ["combusted_t", "CO2_t", "CO_t", "PM_t", "VOC_t", "NOx_t", "heat_total_GJ",
            "dioxin_low_mgTEQ", "dioxin_mid_mgTEQ", "dioxin_high_mgTEQ"]


def checks(out, ctx):
    """Carbon that went in equals carbon in CO2, CO, soot and escaped VOC."""
    voc_c = 0.84
    c_out = out["C_in_CO2_t"] + out["CO_t"] * C_IN_CO + out["PM_t"] + out["VOC_t"] * voc_c
    return {"carbon_balance_t": float(out["C_burned_t"] - c_out)}


def normalisers(central):
    return {"per t combusted": central["combusted_t"]}


def phase_table(central, ctx, case):
    """Burned mass and emissions of each fire phase, by the case's split rules.

    A rule is "n_trailers" (a per-phase field, shared in proportion) or
    "reported:CO_t" (in proportion to a reported quantity of each phase).
    """
    phases = ctx["phases"]
    if not phases:
        return pd.DataFrame()
    rules = case.get("split", {})
    groups = ctx["_group"]

    def shares(rule):
        if rule.startswith("reported:"):
            key = rule.split(":", 1)[1]
            vals = np.array([ph.get("reported", {}).get(key, 0.0) for ph in phases], dtype=float)
        else:
            vals = np.array([ph.get(rule, 0.0) for ph in phases], dtype=float)
        return vals / vals.sum() if vals.sum() > 0 else np.full(len(phases), 1.0 / len(phases))

    rows = [{"phase": ph["id"], "label": ph.get("label", ph["id"]), "burn_hours": ph.get("burn_hours")} for ph in phases]
    cols = ["combusted_t"] + [f"{pol}_t" for pol in POLLUTANT_KEYS]
    for i in range(len(phases)):
        for c in cols:
            rows[i][c] = 0.0
    for name, group in groups.items():
        sh = shares(rules.get(group, rules.get("default", "n_trailers")))
        for i in range(len(phases)):
            rows[i]["combusted_t"] += central[f"burned_t__{name}"] * sh[i]
            for pol in POLLUTANT_KEYS:
                rows[i][f"{pol}_t"] += central[f"{pol}_t__{name}"] * sh[i]
    for i, ph in enumerate(phases):
        for key, v in ph.get("reported", {}).items():
            rows[i][f"reported_{key}"] = v
    return pd.DataFrame(rows)


def deposition_tracer(case, table, ctx):
    """Dioxins at the low, middle and high factor, spread evenly (an upper bound on the mean)."""
    c = table.set_index("output")["central"]
    return {"label": "Dioxins", "unit": "mg TEQ", "to_kg": 1e-6,
            "cases": {"low": float(c["dioxin_low_mgTEQ"]), "mid": float(c["dioxin_mid_mgTEQ"]), "high": float(c["dioxin_high_mgTEQ"])},
            "share": None}
