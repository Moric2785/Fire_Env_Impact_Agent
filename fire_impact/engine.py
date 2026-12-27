"""run_case: one call from a case to every result table."""
import io
import zipfile
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import templates
from .case import load_case, with_overrides
from .deposition import deposition_bounds, fallout_table, three_way_check, uniform_deposition
from .montecarlo import draw_parameters, summarise
from .plume import screening_table

HEADLINE = ("CO2_t", "CO_t", "PM_t", "HF_t", "NiMnCo_t", "Li_t", "VOC_t", "NOx_t")
LABELS = {
    "combusted_t": "Combustibles burned (t)", "CO2_t": "CO2 (t)", "CO_t": "CO (t)",
    "PM_t": "Particulate matter (t)", "soot_t": "Soot (t)", "cathode_PM_t": "Cathode particulate (t)",
    "VOC_t": "VOC (t)", "NOx_t": "NOx (t)", "HF_t": "Hydrogen fluoride (t)",
    "NiMnCo_t": "Ni+Mn+Co in particulate (t)", "Ni_t": "Nickel in particulate (t)",
    "Mn_t": "Manganese in particulate (t)", "Co_t": "Cobalt in particulate (t)",
    "Li_t": "Lithium in particulate (t)", "Fe_t": "Iron in particulate (t)",
    "P_t": "Phosphorus in particulate (t)", "Al_t": "Aluminium in particulate (t)",
    "heat_total_GJ": "Total heat released (GJ)", "burned_cells_t": "Burned cell mass (t)",
    "NiMnCo_inventory_t": "Ni+Mn+Co in burned cells (t)", "Li_inventory_t": "Lithium in burned cathode (t)",
    "F_inventory_t": "Fluorine in burned cells (t)", "dioxin_mid_mgTEQ": "Dioxins, middle factor (mg TEQ)",
    "dioxin_low_mgTEQ": "Dioxins, low factor (mg TEQ)", "dioxin_high_mgTEQ": "Dioxins, high factor (mg TEQ)",
    "present_t": "Mass present (t)", "C_burned_t": "Carbon burned (t)",
}


@dataclass
class Result:
    """Everything one run produces. Tables are pandas DataFrames."""
    case: dict
    template: str
    site: dict
    cathode_fractions: dict
    central: dict
    inventory: pd.DataFrame
    montecarlo: pd.DataFrame
    sensitivity: pd.DataFrame
    rates: dict
    plume: pd.DataFrame
    fallout: pd.DataFrame
    deposition: pd.DataFrame
    three_way: dict
    comparisons: pd.DataFrame
    phases: pd.DataFrame
    normalised: pd.DataFrame
    checks: dict
    headline: tuple = ()
    pollutants: dict = field(default_factory=dict)
    draws: dict = field(default_factory=dict, repr=False)

    def range_of(self, key):
        """(central, p5, p95) of one output."""
        row = self.montecarlo.set_index("output").loc[key]
        return float(row["central"]), float(row["p5"]), float(row["p95"])

    def tables(self):
        """Named tables for export."""
        site = pd.DataFrame([{"quantity": k, "value": v} for k, v in self.site.items()])
        checks = pd.DataFrame([{"check": k, "residual": v} for k, v in self.checks.items()])
        rates = pd.DataFrame([{"quantity": k, "value": v} for k, v in self.rates.items()])
        params = pd.DataFrame([{"parameter": k, **{c: p.get(c) for c in ("low", "mode", "high", "unit", "note")}}
                               for k, p in self.case["parameters"].items()])
        facts = pd.DataFrame(self.case["facts"])
        return {
            "facts": facts, "parameters": params, "site": site, "inventory": self.inventory.reset_index(names="material"),
            "emissions": self.montecarlo, "phases": self.phases, "rates": rates, "plume": self.plume,
            "fallout": self.fallout, "deposition": self.deposition, "three_way": self.comparisons,
            "normalised": self.normalised, "checks": checks,
        }

    def to_excel(self, target=None):
        """Write every table to one workbook. Returns bytes when target is None."""
        buf = io.BytesIO() if target is None else target
        with pd.ExcelWriter(buf, engine="openpyxl") as xl:
            for name, df in self.tables().items():
                df.to_excel(xl, sheet_name=name[:31], index=False)
        return buf.getvalue() if target is None else None

    def to_csv_zip(self):
        """Every table as a CSV inside one zip archive, as bytes."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name, df in self.tables().items():
                z.writestr(f"{self.case.get('id', 'case')}_{name}.csv", df.to_csv(index=False))
        return buf.getvalue()


def _normalised(central, divisors, indicators):
    rows = []
    for key, label, unit in indicators:
        row = {"indicator": label, "total_t": central[key], "unit_of_ratios": unit}
        for name, div in divisors.items():
            row[name] = central[key] / div * (1 if unit == "t" else 1000) if div else float("nan")
        rows.append(row)
    return pd.DataFrame(rows)


def _comparisons(case, table):
    """Estimate (5 to 95 %) against every measured and reported quantity the case holds."""
    measured, reported = case.get("measured", {}), case.get("reported", {})
    rows, first = [], None
    mc = table.set_index("output")
    for key in list(measured) + [k for k in reported if k not in measured]:
        if key not in mc.index:
            continue
        est = {"low": float(mc.loc[key, "p5"]), "high": float(mc.loc[key, "p95"]), "central": float(mc.loc[key, "central"])}
        m, r = measured.get(key), reported.get(key)
        tw = three_way_check({**est, "source": "this calculation, 5 to 95 %"}, m, r)
        rows.append({"output": key, "label": LABELS.get(key, key), "estimate_p5": est["low"], "estimate_central": est["central"],
                     "estimate_p95": est["high"], "measured_low": (m or {}).get("low"), "measured_high": (m or {}).get("high"),
                     "reported_low": (r or {}).get("low"), "reported_high": (r or {}).get("high"),
                     "estimate_over_reported": est["central"] / r["high"] if r and r.get("high") else None,
                     "agrees_with_measured": tw["estimate_vs_measured"], "agrees_with_reported": tw["estimate_vs_reported"],
                     "measured_source": (m or {}).get("source", ""), "reported_source": (r or {}).get("source", "")})
        first = first or tw
    if first is None:
        first = three_way_check({"low": None, "high": None})
    return pd.DataFrame(rows), first


def run_case(case, overrides=None, n=None, seed=None, keep_draws=False):
    """Calculate one fire event.

    case       path to a case JSON file, a JSON string or a dict
    overrides  {parameter: most-likely value} or {parameter: (low, mode, high)}
    n, seed    Monte Carlo draws and seed; default to the case's own settings
    keep_draws keep the raw Monte Carlo arrays on the result (large)
    """
    case = with_overrides(load_case(case), overrides)
    t = templates.get(case["template"])
    ctx = t.prepare(case)
    site = ctx["site"]

    mode = {k: p["mode"] for k, p in case["parameters"].items()}
    central, inv = t.run_model(mode, ctx, case)
    inventory = pd.DataFrame(inv)

    mc = case.get("monte_carlo", {})
    n = int(n or mc.get("n", 50000))
    seed = mc.get("seed", 0) if seed is None else seed
    keys = t.output_keys(ctx)
    if case.get("parameters"):
        draws = draw_parameters(case["parameters"], n, seed)
        outputs = t.run_model(draws, ctx, case)[0]
        table, rho = summarise(central, draws, outputs, keys)
    else:   # no uncertain input yet: the central value is the whole range
        outputs = {}
        table = pd.DataFrame({"output": keys, "central": [float(central[k]) for k in keys]})
        for c in ("p5", "p50", "p95"):
            table[c] = table["central"]
        table["top_inputs"] = "no uncertain inputs defined"
        rho = pd.DataFrame(columns=keys)
    table.insert(1, "label", [LABELS.get(k, k) for k in table["output"]])

    phases = t.phase_table(central, ctx, case) if hasattr(t, "phase_table") else pd.DataFrame()
    event = dict(case["event"])
    if event.get("phase") and not phases.empty:
        row = phases.set_index("phase").loc[event["phase"]]
        event["main_phase_hours"] = float(row["burn_hours"])
        shares = {c: float(row[c]) / float(central[c]) for c in phases.columns if c in central and central[c]}
        shares["heat_total_GJ"] = shares.get("CO2_t", 1.0)
        event["_shares"] = shares
    plume_case = {**case, "event": event}
    plume, q_main, rate_values = screening_table(plume_case, central, t.POLLUTANTS)
    rates = {"main_phase_heat_release_MW": q_main / 1e6, **{f"{k}_g_s": v for k, v in rate_values.items()}}

    deposition = pd.DataFrame()
    if "deposition" in case:
        tracer = t.deposition_tracer(case, table, ctx)
        if tracer.get("share"):
            deposition = deposition_bounds(case["deposition"], tracer["cases"], tracer["share"][1])
        else:
            deposition = uniform_deposition(case["deposition"], tracer)
    fallout = fallout_table(case["fallout"]) if "fallout" in case else pd.DataFrame()
    comparisons, three = _comparisons(case, table)

    return Result(
        case=case, template=t.ID, site=site, cathode_fractions=ctx.get("w", {}),
        central={k: float(v) for k, v in central.items()}, inventory=inventory, montecarlo=table, sensitivity=rho,
        rates=rates, plume=plume, fallout=fallout, deposition=deposition, three_way=three, comparisons=comparisons,
        phases=phases, normalised=_normalised(central, t.normalisers(central), t.INDICATORS),
        checks=t.checks(central, ctx), headline=t.HEADLINE, pollutants=t.POLLUTANTS,
        draws=outputs if keep_draws else {},
    )
