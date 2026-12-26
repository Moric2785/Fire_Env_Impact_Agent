"""M3 screening dispersion: Briggs plume rise and a Gaussian plume.

Screening level only. It answers "what order of magnitude at what distance",
not "what was the concentration at this address".
"""
import numpy as np
import pandas as pd

G = 9.81            # m/s2
RHO_AIR = 1.2       # kg/m3
CP_AIR = 1005.0     # J/kg/K
CONVECTIVE_FRACTION = 0.65
STABILITY_CLASSES = "ABCDEF"
_DTHETA_DZ = {"E": 0.020, "F": 0.035}       # K/m


def buoyancy_flux(q_w, t_ambient=280.0):
    """Briggs buoyancy flux F in m4/s3 for a heat release rate in W."""
    return G * CONVECTIVE_FRACTION * q_w / (np.pi * RHO_AIR * CP_AIR * t_ambient)


def stability_parameter(stability, t_ambient=280.0):
    return G / t_ambient * _DTHETA_DZ[stability]


def final_rise(q_w, wind, stability, t_ambient=280.0):
    """Final plume rise in m above the source."""
    f = buoyancy_flux(q_w, t_ambient)
    if stability in "ABCD":
        return 38.71 * f ** 0.6 / wind if f >= 55 else 21.425 * f ** 0.75 / wind
    s = stability_parameter(stability, t_ambient)
    return min(2.6 * (f / (wind * s)) ** (1 / 3), 4 * f ** 0.25 * s ** (-0.375))


def distance_to_final_rise(q_w, wind, stability, t_ambient=280.0):
    """Downwind distance in m at which the plume stops rising."""
    f = buoyancy_flux(q_w, t_ambient)
    if stability in "ABCD":
        return 49 * f ** 0.625
    return 2.0715 * wind / np.sqrt(stability_parameter(stability, t_ambient))


def sigmas(x, stability):
    """Briggs open-country dispersion coefficients (m) at distance x (m)."""
    x = np.asarray(x, dtype=float)
    f = (1 + 0.0001 * x) ** -0.5
    sy = {"A": 0.22, "B": 0.16, "C": 0.11, "D": 0.08, "E": 0.06, "F": 0.04}[stability] * x * f
    sz = {
        "A": lambda: 0.20 * x,
        "B": lambda: 0.12 * x,
        "C": lambda: 0.08 * x * (1 + 0.0002 * x) ** -0.5,
        "D": lambda: 0.06 * x * (1 + 0.0015 * x) ** -0.5,
        "E": lambda: 0.03 * x / (1 + 0.0003 * x),
        "F": lambda: 0.016 * x / (1 + 0.0003 * x),
    }[stability]()
    return sy, sz


def ground_concentration(rate_g_s, wind, height, x, stability, y=0.0):
    """Ground-level concentration in ug/m3 with full ground reflection."""
    sy, sz = sigmas(x, stability)
    return (rate_g_s / (np.pi * wind * sy * sz) * np.exp(-np.asarray(y) ** 2 / (2 * sy ** 2))
            * np.exp(-height ** 2 / (2 * sz ** 2)) * 1e6)


def emission_rates(central, event, pollutants):
    """Main-phase heat release rate (W) and emission rates (g/s).

    The phase's share of each total is event["main_phase_fraction"], unless
    event["_shares"] gives a share per output key (set when a case names a
    fire phase). event["extra_sources"] adds reported masses released in the
    same phase, e.g. {"Acetone (reported)": {"mass_kg": 341}}.
    """
    seconds = event["main_phase_hours"] * 3600
    frac = event.get("main_phase_fraction", 1.0)
    shares = event.get("_shares", {})
    q_w = shares.get("heat_total_GJ", frac) * central["heat_total_GJ"] * 1e9 / seconds
    rates = {label: shares.get(key, frac) * central[key] * 1e6 / seconds for label, key in pollutants.items()}
    for label, src in event.get("extra_sources", {}).items():
        rates[label] = src["mass_kg"] * 1000 / seconds
    return q_w, rates


def scenario_height(sc, q_main_w, event):
    """Effective plume height (m) and emission scale factor of one scenario."""
    q = sc["heat_release_mw"] * 1e6 if sc.get("heat_release_mw") else q_main_w
    scale = q / q_main_w
    rise = final_rise(q, sc["wind_m_s"], sc["stability"], event["ambient_temp_k"]) if sc.get("plume_rise", True) else 0.0
    return sc.get("source_height_m", event["source_height_m"]) + rise, scale


def screening_table(case, central, pollutants):
    """Ground centreline concentration by scenario, pollutant and distance."""
    event = case["event"]
    q_main, rates = emission_rates(central, event, pollutants)
    xs_km = case.get("receptor_distances_km", [1, 2, 3, 5, 10, 20])
    rows = []
    for sc in case.get("weather_scenarios", []):
        height, scale = scenario_height(sc, q_main, event)
        for label, rate in rates.items():
            row = {"scenario": sc["label"], "H_m": round(height), "pollutant": label}
            for xk in xs_km:
                row[f"{xk:g} km"] = float(ground_concentration(rate * scale, sc["wind_m_s"], height, xk * 1000.0, sc["stability"]))
            rows.append(row)
    return pd.DataFrame(rows), q_main, rates


def centreline_profile(case, central, pollutants, scenario_id, pollutant, x_max_km=40.0, n=400):
    """Centreline concentration against distance for one scenario and pollutant."""
    event = case["event"]
    q_main, rates = emission_rates(central, event, pollutants)
    sc = next(s for s in case["weather_scenarios"] if s["id"] == scenario_id)
    height, scale = scenario_height(sc, q_main, event)
    x = np.linspace(200.0, x_max_km * 1000.0, n)
    c = ground_concentration(rates[pollutant] * scale, sc["wind_m_s"], height, x, sc["stability"])
    return pd.DataFrame({"distance_km": x / 1000.0, "ug_m3": c}), height
