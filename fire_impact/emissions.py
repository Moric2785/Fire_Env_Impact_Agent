"""M0 inventory and M1 air emissions by element balance.

`model` accepts plain numbers or numpy arrays for the parameters, so the same
code gives the central case and the Monte Carlo draws.
"""
from . import materials as mat
from .case import fact


def site_quantities(case):
    """Facility counts and masses that follow from the facts alone."""
    n_racks = fact(case, "n_racks")
    parallel = fact(case, "rack_capacity_ah") / fact(case, "cell_capacity_ah")
    series = round(fact(case, "rack_voltage_v") / fact(case, "cell_nominal_v"))
    cells_per_rack = int(fact(case, "cells_per_rack", default=parallel * series))
    n_modules = n_racks * fact(case, "modules_per_rack")
    out = {
        "n_racks": n_racks,
        "cells_per_rack": cells_per_rack,
        "n_modules": n_modules,
        "n_cells": n_racks * cells_per_rack,
        "energy_mwh": n_racks * fact(case, "rack_energy_kwh") / 1000.0,
        "rack_mass_t": n_racks * fact(case, "rack_mass_kg") / 1000.0,
    }
    intact = fact(case, "modules_intact", default=-1)
    if intact >= 0:
        out["modules_burned"] = n_modules - intact
        out["burned_share_from_counts"] = 1 - intact / n_modules
    return out


def model(p, site, w, fixed):
    """Element-balance emission model.

    p      parameter values (numbers or arrays), see case.REQUIRED_PARAMETERS
    site   result of site_quantities
    w      element mass fractions of the cathode
    fixed  carbon contents and heats of combustion that are not varied

    Returns (outputs, present, burned, carbon): totals in tonnes unless the
    key says otherwise, then the per-material masses present in the burned
    racks, the masses combusted and the carbon they carried.
    """
    cells_t = site["n_cells"] * p["cell_mass_kg"] / 1000.0
    noncell_t = site["rack_mass_t"] - cells_t
    bc = cells_t * p["burned_share"]            # burned cell mass
    bn = noncell_t * p["burned_share"]          # burned non-cell rack mass

    present = {
        "cathode": bc * p["x_cathode"], "graphite": bc * p["x_graphite"], "solvent": bc * p["x_solvent"],
        "lipf6": bc * p["x_lipf6"], "pvdf": bc * p["x_pvdf"], "separator": bc * p["x_separator"],
        "pouchpoly": bc * p["x_pouchpoly"], "plastic": bn * p["x_plastic_noncell"],
    }
    burned = {
        "solvent": present["solvent"], "separator": present["separator"], "pvdf": present["pvdf"],
        "pouchpoly": present["pouchpoly"], "graphite": present["graphite"] * p["b_graphite"],
        "plastic": present["plastic"] * p["b_plastic"],
    }
    carbon = {
        "solvent": burned["solvent"] * p["c_solvent"], "separator": burned["separator"] * fixed["c_sep"],
        "pvdf": burned["pvdf"] * mat.C_IN_PVDF, "pouchpoly": burned["pouchpoly"] * fixed["c_pouch"],
        "graphite": burned["graphite"] * fixed["c_graph"], "plastic": burned["plastic"] * fixed["c_plastic"],
    }

    # Carbon balance: available carbon leaves as VOC, CO, soot or CO2.
    c_total = sum(carbon.values())
    voc = burned["solvent"] * p["f_voc"]
    c_voc = voc * p["c_solvent"]
    c_burned = c_total - c_voc
    co = c_burned * p["y_CO_perC"]
    soot = c_burned * p["y_soot_perC"]
    c_co2 = c_burned - co * mat.CO_C - soot
    co2 = c_co2 * mat.CO2_PER_C

    # Fluorine balance.
    f_inventory = present["lipf6"] * mat.F_IN_LIPF6 + present["pvdf"] * mat.F_IN_PVDF
    hf_max = f_inventory * mat.HF_PER_F
    hf = hf_max * p["f_HF"]

    # Metal balance: cathode particulate split by element mass.
    cathode_pm = present["cathode"] * p["f_cathode_airborne"]
    tm = sum(w.get(el, 0.0) for el in mat.TRANSITION_METALS)

    combusted = sum(burned.values())
    heat_chem = (burned["solvent"] * p["hc_solvent"] + burned["separator"] * fixed["hc_sep"]
                 + burned["pvdf"] * fixed["hc_pvdf"] + burned["graphite"] * fixed["hc_graph"]
                 + burned["pouchpoly"] * fixed["hc_pouch"] + burned["plastic"] * fixed["hc_plastic"])  # GJ
    e_burned = site["energy_mwh"] * p["burned_share"]
    dlow, dmid, dhigh = fixed.get("dioxin_ug_teq_per_t", (83, 400, 500))

    out = {
        "cells_t": cells_t, "noncell_t": noncell_t, "burned_cells_t": bc, "burned_rack_t": bc + bn,
        "combusted_t": combusted, "C_available_t": c_total, "C_voc_t": c_voc, "C_burned_t": c_burned,
        "C_in_CO2_t": c_co2, "CO2_t": co2, "CO_t": co, "soot_t": soot, "VOC_t": voc,
        "NOx_t": combusted * p["ef_NOx"], "F_inventory_t": f_inventory, "HF_t": hf, "HF_max_t": hf_max,
        "cathode_burned_t": present["cathode"], "cathode_PM_t": cathode_pm,
        "NiMnCo_inventory_t": present["cathode"] * tm, "NiMnCo_t": cathode_pm * tm,
        "Li_inventory_t": present["cathode"] * w.get("Li", 0.0),
        "Li_in_LiPF6_t": present["lipf6"] * mat.LI_IN_LIPF6,
        "PM_t": soot + cathode_pm, "heat_chem_GJ": heat_chem, "E_burned_MWh": e_burned,
        "heat_total_GJ": heat_chem + e_burned * 3.6,
        "dioxin_low_mgTEQ": combusted * dlow / 1000, "dioxin_mid_mgTEQ": combusted * dmid / 1000,
        "dioxin_high_mgTEQ": combusted * dhigh / 1000,
    }
    for el, frac in w.items():
        out[f"{el}_t"] = cathode_pm * frac      # includes O_t, used by the element check
    return out, present, burned, carbon


def balance_checks(out, w):
    """Residuals that must be zero if the model is self-consistent."""
    carbon = out["C_available_t"] - out["C_voc_t"] - out["CO_t"] * mat.CO_C - out["soot_t"] - out["C_in_CO2_t"]
    elements = sum(out[f"{el}_t"] for el in w) - out["cathode_PM_t"]
    return {
        "carbon_balance_t": float(carbon),
        "cathode_element_balance_t": float(elements),
        "cathode_fraction_sum_minus_1": float(sum(w.values()) - 1.0),
    }
