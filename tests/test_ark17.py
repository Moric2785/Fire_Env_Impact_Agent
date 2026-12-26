"""Self-checks: the material-inventory template must reproduce the ARK17 case study.

The expected values are the tables of the ARK17 environmental impact case study
(Arkema Crosby, team discussion draft of 12 December 2026). Monte Carlo values
are compared at 1 % because the draft rounded its inputs.
"""
from pathlib import Path

import pytest

from fire_impact import CaseError, load_case, run_case, templates
from fire_impact.plume import buoyancy_flux, final_rise
from fire_impact.templates.material_inventory import evaluate

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "cases" / "arkema_crosby_2017.json"


@pytest.fixture(scope="module")
def result():
    return run_case(CASE)


def test_by_material(result):
    inv = result.inventory
    assert inv.loc["Organic peroxide products", "CO2_t"] == pytest.approx(369.7, abs=0.3)
    assert inv.loc["HDPE containers", "CO2_t"] == pytest.approx(34.8, abs=0.05)
    assert inv.loc["Wood pallets", "CO2_t"] == pytest.approx(3.8, abs=0.05)
    assert inv.loc["Trailer polyurethane insulation", "CO2_t"] == pytest.approx(5.5, abs=0.05)
    assert inv.loc["Trailer tyres and other parts", "CO2_t"] == pytest.approx(13.6, abs=0.05)
    assert inv.loc["Trailer diesel", "CO2_t"] == pytest.approx(2.3, abs=0.05)
    assert inv["combusted_t"].sum() == pytest.approx(184.1, abs=0.05)


@pytest.mark.parametrize("key, value, tol", [
    ("CO2_t", 429.7, 0.2), ("CO_t", 2.35, 0.005), ("PM_t", 7.13, 0.005), ("VOC_t", 5.17, 0.01), ("NOx_t", 0.38, 0.005),
    ("dioxin_low_mgTEQ", 0.9, 1e-9), ("dioxin_mid_mgTEQ", 15.3, 0.05), ("dioxin_high_mgTEQ", 92.1, 0.05),
])
def test_totals(result, key, value, tol):
    assert result.central[key] == pytest.approx(value, abs=tol)


def test_carbon_balance_closes(result):
    assert abs(result.checks["carbon_balance_t"]) < 1e-9


def test_peroxide_co2_factor_by_carbon_balance(result):
    inv = result.inventory
    ef = inv.loc["Organic peroxide products", "CO2_t"] / inv.loc["Organic peroxide products", "combusted_t"]
    assert ef == pytest.approx(2.33, abs=0.005)


def test_three_fires(result):
    ph = result.phases.set_index("phase")
    assert ph.loc["aug31", "combusted_t"] == pytest.approx(28.8, abs=0.05)
    assert ph.loc["sep01", "combusted_t"] == pytest.approx(38.1, abs=0.05)
    assert ph.loc["sep03", "combusted_t"] == pytest.approx(117.1, abs=0.05)
    assert ph.loc["aug31", "CO2_t"] == pytest.approx(67.4, abs=0.05)
    assert ph.loc["sep01", "CO2_t"] == pytest.approx(89.0, abs=0.05)
    assert ph.loc["sep03", "CO2_t"] == pytest.approx(273.3, abs=0.15)
    assert ph.loc["sep01", "PM_t"] == pytest.approx(1.48, abs=0.005)


@pytest.mark.parametrize("key, p5, p50, p95, top", [
    ("CO2_t", 382, 424, 461, "w_C_product (+0.80)"), ("CO_t", 1.90, 2.95, 4.31, "y_CO_product (+0.92)"),
    ("PM_t", 5.19, 7.80, 10.58, "y_soot_product (+0.93)"), ("VOC_t", 2.99, 7.28, 13.63, "f_voc_product (+1.00)"),
    ("NOx_t", 0.28, 0.39, 0.50, "ef_NOx_product"),
])
def test_monte_carlo(result, key, p5, p50, p95, top):
    row = result.montecarlo.set_index("output").loc[key]
    assert row["p5"] == pytest.approx(p5, rel=0.01)
    assert row["p50"] == pytest.approx(p50, rel=0.01)
    assert row["p95"] == pytest.approx(p95, rel=0.01)
    assert row["top_inputs"].startswith(top)


def test_plume_rise_three_fires(result):
    ph = result.phases.set_index("phase")
    expected = {"aug31": (124, 698, (985, 656, 394)), "sep01": (164, 922, (1163, 776, 465)), "sep03": (505, 2833, (2281, 1521, 912))}
    for phase, (mw, flux, rises) in expected.items():
        q = ph.loc[phase, "CO2_t"] * 1e3 * 13.3e6 / 7200.0
        assert q / 1e6 == pytest.approx(mw, rel=0.005)
        assert buoyancy_flux(q, 300.0) == pytest.approx(flux, rel=0.005)
        for wind, rise in zip((2, 3, 5), rises):
            assert final_rise(q, wind, "B", 300.0) == pytest.approx(rise, rel=0.005)


def test_rates(result):
    assert result.rates["main_phase_heat_release_MW"] == pytest.approx(164, rel=0.005)
    assert result.rates["PM_g_s"] == pytest.approx(206, rel=0.005)
    assert result.rates["Acetone (reported)_g_s"] == pytest.approx(47.4, rel=0.005)


@pytest.mark.parametrize("scenario, pollutant, values", [
    ("B unstable, 2 m/s", "PM", (0.09, 12.8, 15.1, 6.6)),
    ("B unstable, 2 m/s", "Acetone (reported)", (0.02, 2.9, 3.5, 1.5)),
    ("B unstable, 5 m/s", "PM", (35.8, 24.8, 9.0, 2.9)),
    ("C slightly unstable, 3 m/s", "PM", (0.003, 4.0, 14.9, 13.4)),
    ("D neutral, 5 m/s", "PM", (0.0, 0.01, 1.25, 6.4)),
    ("No plume rise, source 10 m, D, 3 m/s", "PM", (1870, 647, 257, None)),
    ("No plume rise, source 10 m, D, 3 m/s", "Acetone (reported)", (430, 149, 59, None)),
])
def test_screening_concentrations(result, scenario, pollutant, values):
    row = result.plume[(result.plume["scenario"] == scenario) & (result.plume["pollutant"] == pollutant)].iloc[0]
    for col, value in zip(("2.4 km", "5 km", "10 km", "20 km"), values):
        if value is not None:
            assert row[col] == pytest.approx(value, rel=0.02, abs=0.006)


def test_dioxin_deposition_bound(result):
    dep = result.deposition.set_index("case")
    assert dep.loc["low", "loading_pg_m2"] == pytest.approx(2.3, abs=0.05)
    assert dep.loc["mid", "loading_pg_m2"] == pytest.approx(38, abs=0.5)
    assert dep.loc["high", "loading_pg_m2"] == pytest.approx(231, abs=1)
    assert dep.loc["mid", "d_conc_ng_kg"] == pytest.approx(0.0004, abs=0.00002)
    assert dep.loc["high", "d_conc_ng_kg"] == pytest.approx(0.0023, abs=0.00005)
    assert dep["km2"].iloc[0] == pytest.approx(399, abs=0.5)


def test_reported_comparison(result):
    cmp = result.comparisons.set_index("output")
    assert cmp.loc["CO_t", "reported_high"] == pytest.approx(4.53, abs=0.005)
    assert cmp.loc["PM_t", "reported_high"] == pytest.approx(3.05, abs=0.005)
    assert cmp.loc["VOC_t", "reported_high"] == pytest.approx(13.05, abs=0.005)
    assert cmp.loc["NOx_t", "reported_high"] == pytest.approx(0.25, abs=0.005)
    assert cmp.loc["CO_t", "estimate_over_reported"] == pytest.approx(0.52, abs=0.005)
    assert cmp.loc["PM_t", "estimate_over_reported"] == pytest.approx(2.34, abs=0.005)
    assert cmp.loc["VOC_t", "estimate_over_reported"] == pytest.approx(0.40, abs=0.005)
    assert cmp.loc["NOx_t", "estimate_over_reported"] == pytest.approx(1.53, abs=0.01)
    assert bool(cmp.loc["VOC_t", "agrees_with_reported"]) is True
    assert bool(cmp.loc["CO_t", "agrees_with_reported"]) is False


def test_expressions_are_limited():
    assert evaluate("a * b / 1000", {"a": 10500, "b": 1.2}) == pytest.approx(12.6)
    with pytest.raises(ValueError):
        evaluate("__import__('os')", {})
    with pytest.raises(ValueError):
        evaluate("a.b", {"a": 1})


def test_template_defaults_and_bad_cases():
    case = load_case(CASE)
    assert case["template"] == "material_inventory" and "ef_library" in case
    bad = dict(load_case(CASE, fill_defaults=False))
    bad["materials"] = [{"name": "x", "mass_t": "unknown_name", "ef": {k: 1 for k in ("CO2", "CO", "PM", "VOC", "NOx")}}]
    with pytest.raises(CaseError):
        load_case(bad)
    new = templates.new_case("material_inventory", "New event", "NEW")
    assert new["materials"] == [] if "materials" in new else True


def test_exports(result):
    tables = result.tables()
    assert "phases" in tables and len(tables["phases"]) == 3
    assert len(result.to_excel()) > 1000
