"""Template: lithium-ion battery energy storage fire, by element balance (MOSS25)."""
import pandas as pd

from .. import materials as mat
from ..case import fact
from ..emissions import balance_checks, model, site_quantities

ID = "bess_lithium_ion"
NAME = "Lithium-ion battery storage fire"
REQUIRED_FACTS = ("n_racks", "modules_per_rack", "rack_energy_kwh", "rack_mass_kg", "cell_capacity_ah",
                  "rack_capacity_ah", "rack_voltage_v", "cell_nominal_v", "cathode", "modules_intact")
FACT_LABELS = {"n_racks": "Racks installed", "modules_per_rack": "Modules per rack", "rack_energy_kwh": "Rack energy",
               "rack_mass_kg": "Rack mass", "cell_capacity_ah": "Cell capacity", "rack_capacity_ah": "Rack capacity",
               "rack_voltage_v": "Rack nominal voltage", "cell_nominal_v": "Cell nominal voltage", "cathode": "Cathode chemistry",
               "modules_intact": "Modules left intact"}
FACT_UNITS = {"n_racks": "racks", "modules_per_rack": "modules", "rack_energy_kwh": "kWh", "rack_mass_kg": "kg",
              "cell_capacity_ah": "Ah", "rack_capacity_ah": "Ah", "rack_voltage_v": "V", "cell_nominal_v": "V",
              "cathode": "type", "modules_intact": "modules"}
REQUIRED_PARAMETERS = (
    "cell_mass_kg", "burned_share", "x_cathode", "x_graphite", "x_solvent", "x_lipf6", "x_pvdf", "x_separator",
    "x_pouchpoly", "x_plastic_noncell", "b_plastic", "b_graphite", "c_solvent", "y_CO_perC", "y_soot_perC",
    "f_voc", "f_HF", "f_cathode_airborne", "ef_NOx", "hc_solvent")
HEADLINE = ("CO2_t", "CO_t", "PM_t", "HF_t", "NiMnCo_t", "Li_t", "VOC_t", "NOx_t")
POLLUTANTS = {"PM": "PM_t", "HF": "HF_t", "Ni+Mn+Co": "NiMnCo_t", "Li": "Li_t"}
SITE_DISPLAY = [("n_modules", "Modules", "{:,}"), ("n_cells", "Cells", "{:,}"), ("energy_mwh", "Nameplate energy", "{:,.0f} MWh"),
                ("rack_mass_t", "Rack mass", "{:,.0f} t"), ("burned_share_from_counts", "Burned share from counts", "{:.1%}")]
SUGGESTED_FACTS = ()
SEARCH_HINT = ("number of racks and modules, rack energy and mass, cell chemistry, modules removed intact, "
               "burning duration, air monitoring and soil sampling results")
SLIDER_GROUPS = {
    "Inventory": {"burned_share": "Burned share of modules", "cell_mass_kg": "Mass of one cell (kg)", "x_cathode": "Cathode share of cell mass"},
    "Combustion": {"b_graphite": "Share of graphite oxidised", "y_CO_perC": "CO yield (kg per kg carbon burned)",
                   "y_soot_perC": "Soot yield (kg per kg carbon burned)"},
    "Release fractions": {"f_cathode_airborne": "Cathode material released as particulate", "f_HF": "Fluorine released as HF",
                          "f_voc": "Solvent escaping unburned (VOC)"},
}
INDICATORS = (("CO2_t", "CO2", "t"), ("CO_t", "CO", "kg"), ("PM_t", "PM", "kg"), ("HF_t", "HF", "kg"),
              ("NiMnCo_t", "Ni+Mn+Co", "kg"), ("Li_t", "Li", "kg"))


def referenced_facts(case):
    return list(REQUIRED_FACTS)


def validate(case, facts):
    value = facts["cathode"]["value"]
    if value not in mat.CATHODES:
        raise ValueError(f"Unknown cathode '{value}'. Known: {', '.join(mat.CATHODES)}")
    for key in REQUIRED_FACTS:
        if key == "cathode":
            continue
        v = facts[key]["value"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 or (v <= 0 and key != "modules_intact"):
            raise ValueError(f"Fact {key} must be a positive number, got {v!r}")


def prepare(case):
    """Per-case constants: cathode element fractions and the metals reported."""
    cathode = fact(case, "cathode")
    return {"w": mat.cathode_fractions(cathode), "metals": mat.reported_metals(cathode), "site": site_quantities(case)}


def run_model(p, ctx, case):
    out, present, burned, carbon = model(p, ctx["site"], ctx["w"], case["fixed"])
    return out, {"present_in_burned_racks_t": present, "combusted_t": burned, "carbon_burned_t": carbon}


def output_keys(ctx):
    return (["combusted_t", "CO2_t", "CO_t", "PM_t", "soot_t", "cathode_PM_t", "VOC_t", "NOx_t", "HF_t", "NiMnCo_t"]
            + [f"{el}_t" for el in ctx["metals"]]
            + ["heat_total_GJ", "burned_cells_t", "NiMnCo_inventory_t", "Li_inventory_t", "F_inventory_t", "dioxin_mid_mgTEQ"])


def checks(out, ctx):
    return balance_checks(out, ctx["w"])


def normalisers(central):
    return {"per t combusted": central["combusted_t"], "per t of burned rack mass": central["burned_rack_t"],
            "per MWh burned": central["E_burned_MWh"]}


def deposition_tracer(case, table, ctx):
    """What spreads over the ground: Ni+Mn+Co in particulate, 5 to 95 % from the Monte Carlo."""
    row = table.set_index("output").loc["NiMnCo_t"]
    tm = sum(ctx["w"].get(el, 0.0) for el in mat.TRANSITION_METALS)
    return {"label": "Ni+Mn+Co", "unit": "t", "to_kg": 1000.0,
            "cases": {"p5": float(row["p5"]), "central": float(row["central"]), "p95": float(row["p95"])},
            "share": ("Ni", ctx["w"].get("Ni", 0.0) / tm if tm else 0.0)}
