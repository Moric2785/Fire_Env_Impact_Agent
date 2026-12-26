"""M3 particle fallout, uniform-deposition bounds and the three-way check."""
import numpy as np
import pandas as pd

G = 9.81
MU_AIR = 1.8e-5     # Pa s
RHO_AIR = 1.2       # kg/m3


def settling_velocity(diameter_m, density):
    """Terminal settling velocity (m/s) with the Schiller-Naumann drag law."""
    v = density * G * diameter_m ** 2 / (18 * MU_AIR)          # Stokes first guess
    for _ in range(200):
        re = RHO_AIR * v * diameter_m / MU_AIR
        cd = 24 / re * (1 + 0.15 * re ** 0.687) if re > 0 else 1e9
        v = np.sqrt(4 * G * diameter_m * (density - RHO_AIR) / (3 * cd * RHO_AIR))
    return float(v)


def fallout_table(settings):
    """Settling velocity and landing distance x = H u / v for coarse particles."""
    rows = []
    for d_um in settings["diameters_um"]:
        for rho in settings["densities_kg_m3"]:
            v = settling_velocity(d_um * 1e-6, rho)
            row = {"d_um": d_um, "density": rho, "v_settle_m_s": v}
            for h in settings["release_heights_m"]:
                for u in settings["winds_m_s"]:
                    row[f"x_km H{h} u{u}"] = h * u / v / 1000
            rows.append(row)
    return pd.DataFrame(rows)


def deposition_bounds(settings, emitted, ni_share):
    """Mean loading and soil increase if the emitted metals spread evenly.

    emitted   {"p5": t, "central": t, "p95": t} of Ni+Mn+Co leaving the site
    ni_share  nickel as a share of Ni+Mn+Co
    """
    soil = settings["soil_density_kg_m3"] * settings["mixing_depth_m"]     # kg soil per m2
    rows = []
    for area in settings["areas"]:
        km2 = np.pi * area["radius_km"] ** 2 * area["angle_deg"] / 360.0
        for case_name in ("p5", "central", "p95"):
            mass = emitted[case_name]
            load = mass * 1e6 / (km2 * 1e6)                                   # g/m2
            conc = load / soil * 1000                                         # mg/kg
            rows.append({"area": area["label"], "km2": km2, "case": case_name, "emitted_t": mass,
                         "loading_g_m2": load, "d_conc_top5mm_mg_kg": conc, "Ni_share_mg_kg": conc * ni_share})
    return pd.DataFrame(rows)


def uniform_deposition(settings, tracer):
    """Mean loading and soil increase if an emitted mass spreads evenly over an area.

    tracer  {"label", "unit", "to_kg", "cases": {name: amount in unit}}
    """
    soil = settings["soil_density_kg_m3"] * settings["mixing_depth_m"]     # kg soil per m2
    rows = []
    for area in settings["areas"]:
        km2 = np.pi * area["radius_km"] ** 2 * area["angle_deg"] / 360.0
        for name, amount in tracer["cases"].items():
            kg = amount * tracer["to_kg"]
            load = kg * 1000 / (km2 * 1e6)                                    # g/m2
            rows.append({"area": area["label"], "km2": km2, "case": name, f"emitted_{tracer['unit']}": amount,
                         "loading_g_m2": load, "loading_pg_m2": load * 1e12,
                         "d_conc_mg_kg": load / soil * 1000, "d_conc_ng_kg": load / soil * 1e9})
    return pd.DataFrame(rows)


def three_way_check(estimate, measured=None, reported=None):
    """Compare an estimated range with a measured and a reported range.

    Each argument is {"low": .., "high": ..} or None. Two ranges agree when
    they overlap.
    """
    def overlap(a, b):
        if not a or not b:
            return None
        return bool(a["low"] <= b["high"] and b["low"] <= a["high"])

    rows = []
    for name, rng in (("estimate", estimate), ("measured", measured), ("reported", reported)):
        rows.append({"basis": name, "low": rng["low"] if rng else None, "high": rng["high"] if rng else None,
                     "source": (rng or {}).get("source", "")})
    return {
        "table": pd.DataFrame(rows),
        "estimate_vs_measured": overlap(estimate, measured),
        "estimate_vs_reported": overlap(estimate, reported),
    }
