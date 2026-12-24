"""Self-checks: the engine must reproduce the MOSS25 case study tables.

Run with:  python -m pytest
The expected tables in tests/expected/ are the ones delivered with the
MOSS25 case study (December 2026).
"""
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from fire_impact import CaseError, load_case, run_case
from fire_impact import materials as mat
from fire_impact.plume import buoyancy_flux, distance_to_final_rise, final_rise

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "cases" / "moss_landing_2025.json"
EXPECTED = Path(__file__).parent / "expected"


@pytest.fixture(scope="module")
def result():
    return run_case(CASE)


def test_site_counts(result):
    assert result.site["cells_per_rack"] == 1232
    assert result.site["n_modules"] == 99858
    assert result.site["n_cells"] == 5592048
    assert result.site["modules_burned"] == 57358
    assert result.site["burned_share_from_counts"] == pytest.approx(0.5744, abs=5e-5)
    assert result.site["energy_mwh"] == pytest.approx(1487.484768)


def test_nmc532_fractions():
    w = mat.cathode_fractions("NMC532")
    assert mat.molar_mass(mat.CATHODES["NMC532"]) == pytest.approx(96.5535, abs=1e-3)
    assert w["Ni"] == pytest.approx(0.30394, abs=1e-5)
    assert w["Mn"] == pytest.approx(0.170697, abs=1e-5)
    assert w["Co"] == pytest.approx(0.122073, abs=1e-5)
    assert w["Li"] == pytest.approx(0.0718876, abs=1e-6)
    assert sum(w.values()) == pytest.approx(1.0)


@pytest.mark.parametrize("key, value", [
    ("CO2_t", 2582.8615594166677), ("CO_t", 60.22494683997226), ("PM_t", 42.80631904258959),
    ("soot_t", 22.584355064989598), ("cathode_PM_t", 20.221963977599994), ("VOC_t", 21.1849146432),
    ("HF_t", 29.050928731263504), ("NiMnCo_t", 12.066660903928236), ("Ni_t", 6.146269849033315),
    ("Mn_t", 3.4518300952364913), ("Co_t", 2.468560959658429), ("Li_t", 1.4537085861053358),
    ("combusted_t", 1117.9776696051836), ("burned_rack_t", 6012.912975048524),
    ("heat_total_GJ", 30736.20486006315), ("NiMnCo_inventory_t", 804.4440602618823),
])
def test_central_case(result, key, value):
    assert result.central[key] == pytest.approx(value, rel=1e-9)


def test_balances_close(result):
    for name, residual in result.checks.items():
        assert abs(residual) < 1e-9, name


def test_montecarlo_table(result):
    exp = pd.read_csv(EXPECTED / "moss25_m1_montecarlo.csv").set_index("output")
    got = result.montecarlo.set_index("output")
    assert list(got.index) == list(exp.index)
    for col in ("central", "p5", "p50", "p95"):
        np.testing.assert_allclose(got[col].values, exp[col].values, rtol=1e-9)
    assert list(got["top_inputs"]) == list(exp["top_inputs"])


def test_inventory_table(result):
    exp = pd.read_csv(EXPECTED / "moss25_m0_burned_inventory.csv", index_col=0)
    got = result.inventory.round(1).reindex(exp.index)
    pd.testing.assert_frame_equal(got, exp, check_names=False)


def test_plume_rise_values(result):
    q = result.rates["main_phase_heat_release_MW"] * 1e6
    assert q / 1e6 == pytest.approx(488, abs=0.5)
    assert buoyancy_flux(q) == pytest.approx(2932, abs=1)
    assert 30 + final_rise(q, 2.0, "E") == pytest.approx(363, abs=0.5)
    assert 30 + final_rise(q, 3.0, "D") == pytest.approx(1583, abs=0.5)
    assert distance_to_final_rise(q, 2.0, "E") > 0


def test_screening_concentrations(result):
    exp = pd.read_csv(EXPECTED / "moss25_m3_screening_concentrations.csv")
    got = result.plume
    assert list(got["scenario"]) == list(exp["scenario"])
    assert list(got["pollutant"]) == list(exp["pollutant"])
    cols = [c for c in exp.columns if c.endswith(" km")]
    np.testing.assert_allclose(got[cols].values, exp[cols].values, rtol=1e-9, atol=0)
    assert list(got["H_m"]) == list(exp["H_m"])


def test_fallout_and_deposition(result):
    exp = pd.read_csv(EXPECTED / "moss25_m3_particle_fallout.csv")
    np.testing.assert_allclose(result.fallout.values.astype(float), exp.values.astype(float), rtol=1e-9)
    exp = pd.read_csv(EXPECTED / "moss25_m3_deposition_bounds.csv")
    num = ["km2", "emitted_t", "loading_g_m2", "d_conc_top5mm_mg_kg", "Ni_share_mg_kg"]
    np.testing.assert_allclose(result.deposition[num].values, exp[num].values, rtol=1e-9)
    assert list(result.deposition["area"]) == list(exp["area"])


def test_three_way_check(result):
    assert result.three_way["estimate_vs_measured"] is True
    assert result.three_way["estimate_vs_reported"] is None


def test_override_scales_metals():
    base = run_case(CASE, n=2000)
    more = run_case(CASE, overrides={"f_cathode_airborne": 0.03}, n=2000)
    assert more.central["NiMnCo_t"] == pytest.approx(2 * base.central["NiMnCo_t"])
    assert more.central["CO2_t"] == pytest.approx(base.central["CO2_t"])
    wide = run_case(CASE, overrides={"burned_share": 0.75}, n=2000)
    assert wide.case["parameters"]["burned_share"]["high"] == 0.75


def test_other_cathodes_balance():
    case = load_case(CASE)
    for name in mat.CATHODES:
        for f in case["facts"]:
            if f["key"] == "cathode":
                f["value"] = name
        r = run_case(case, n=500)
        assert abs(r.checks["cathode_element_balance_t"]) < 1e-9, name
        assert abs(r.checks["cathode_fraction_sum_minus_1"]) < 1e-12, name


def test_bad_case_is_rejected():
    case = load_case(CASE)
    case["parameters"]["f_HF"]["mode"] = 0.9
    with pytest.raises(CaseError):
        load_case(case)
    case = load_case(CASE)
    case["facts"] = [f for f in case["facts"] if f["key"] != "n_racks"]
    with pytest.raises(CaseError):
        load_case(case)
    case = load_case(CASE)
    next(f for f in case["facts"] if f["key"] == "cathode")["value"] = "NMC999"
    with pytest.raises(CaseError):
        load_case(case)
    case = load_case(CASE)
    next(f for f in case["facts"] if f["key"] == "n_racks")["value"] = "many"
    with pytest.raises(CaseError):
        load_case(case)


def test_exports(result):
    assert result.to_excel()[:2] == b"PK"
    assert result.to_csv_zip()[:2] == b"PK"
