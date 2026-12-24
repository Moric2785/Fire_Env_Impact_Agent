"""run_case: one call from a case to every result table."""
import io
import zipfile
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import materials as mat
from .case import fact, load_case, with_overrides
from .deposition import deposition_bounds, fallout_table, three_way_check
from .emissions import balance_checks, model, site_quantities
from .montecarlo import draw_parameters, summarise
from .plume import emission_rates, screening_table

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
    "F_inventory_t": "Fluorine in burned cells (t)", "dioxin_mid_mgTEQ": "Dioxins at 400 ug TEQ/t (mg TEQ)",
}


@dataclass
class Result:
    """Everything one run produces. Tables are pandas DataFrames."""
    case: dict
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
    normalised: pd.DataFrame
    checks: dict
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
            "emissions": self.montecarlo, "rates": rates, "plume": self.plume, "fallout": self.fallout,
            "deposition": self.deposition, "three_way": self.three_way["table"], "normalised": self.normalised,
            "checks": checks,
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


def _normalised(central):
    divisors = {"per t combusted": central["combusted_t"], "per t of burned rack mass": central["burned_rack_t"],
                "per MWh burned": central["E_burned_MWh"]}
    rows = []
    for key, label, unit in (("CO2_t", "CO2", "t"), ("CO_t", "CO", "kg"), ("PM_t", "PM", "kg"), ("HF_t", "HF", "kg"),
                             ("NiMnCo_t", "Ni+Mn+Co", "kg"), ("Li_t", "Li", "kg")):
        row = {"indicator": label, "total_t": central[key], "unit_of_ratios": unit}
        for name, div in divisors.items():
            row[name] = central[key] / div * (1 if unit == "t" else 1000)
        rows.append(row)
    return pd.DataFrame(rows)


def run_case(case, overrides=None, n=None, seed=None, keep_draws=False):
    """Calculate one fire event.

    case       path to a case JSON file, a JSON string or a dict
    overrides  {parameter: most-likely value} or {parameter: (low, mode, high)}
    n, seed    Monte Carlo draws and seed; default to the case's own settings
    keep_draws keep the raw Monte Carlo arrays on the result (large)
    """
    case = with_overrides(load_case(case), overrides)
    cathode = fact(case, "cathode")
    w = mat.cathode_fractions(cathode)
    metals = mat.reported_metals(cathode)
    site = site_quantities(case)
    fixed = case["fixed"]

    mode = {k: p["mode"] for k, p in case["parameters"].items()}
    central, present, burned, carbon = model(mode, site, w, fixed)
    inventory = pd.DataFrame({"present_in_burned_racks_t": present, "combusted_t": burned, "carbon_burned_t": carbon})

    mc = case.get("monte_carlo", {})
    n = int(n or mc.get("n", 50000))
    seed = mc.get("seed", 0) if seed is None else seed
    draws = draw_parameters(case["parameters"], n, seed)
    outputs = model(draws, site, w, fixed)[0]
    keys = (["combusted_t", "CO2_t", "CO_t", "PM_t", "soot_t", "cathode_PM_t", "VOC_t", "NOx_t", "HF_t", "NiMnCo_t"]
            + [f"{el}_t" for el in metals]
            + ["heat_total_GJ", "burned_cells_t", "NiMnCo_inventory_t", "Li_inventory_t", "F_inventory_t", "dioxin_mid_mgTEQ"])
    table, rho = summarise(central, draws, outputs, keys)
    table.insert(1, "label", [LABELS.get(k, k) for k in table["output"]])

    pollutants = {"PM": "PM_t", "HF": "HF_t", "Ni+Mn+Co": "NiMnCo_t", "Li": "Li_t"}
    plume, q_main, rate_values = screening_table(case, central, pollutants)
    rates = {"main_phase_heat_release_MW": q_main / 1e6, **{f"{k}_g_s": v for k, v in rate_values.items()}}

    tm_row = table.set_index("output").loc["NiMnCo_t"]
    emitted = {"p5": float(tm_row["p5"]), "central": float(tm_row["central"]), "p95": float(tm_row["p95"])}
    tm = sum(w.get(el, 0.0) for el in mat.TRANSITION_METALS)
    deposition = (deposition_bounds(case["deposition"], emitted, w.get("Ni", 0.0) / tm)
                  if "deposition" in case and tm > 0 else pd.DataFrame())
    fallout = fallout_table(case["fallout"]) if "fallout" in case else pd.DataFrame()
    measured = case.get("measured", {}).get("NiMnCo_t")
    reported = case.get("reported", {}).get("NiMnCo_t")
    three = three_way_check({"low": emitted["p5"], "high": emitted["p95"], "source": "this calculation, 5 to 95 %"},
                            measured, reported)

    return Result(
        case=case, site=site, cathode_fractions=w, central={k: float(v) for k, v in central.items()},
        inventory=inventory, montecarlo=table, sensitivity=rho, rates=rates, plume=plume, fallout=fallout,
        deposition=deposition, three_way=three, normalised=_normalised(central),
        checks=balance_checks(central, w), draws=outputs if keep_draws else {},
    )
