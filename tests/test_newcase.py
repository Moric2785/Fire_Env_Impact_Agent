"""A new listed-materials event built the way the page does it: one fact, one material, then it calculates."""
import json
from types import SimpleNamespace

import pytest

from fire_impact import CaseError, load_case, run_case, templates
from fire_impact import extract as ex
from fire_impact.templates.material_inventory import referenced_facts


def test_minimal_material_event_calculates():
    case = templates.new_case("material_inventory", "Test oil fire", "TEST")
    assert templates.missing_facts(case) == []          # nothing referenced yet, so nothing blocks
    with pytest.raises(CaseError, match="No material listed"):
        load_case(case)
    next(f for f in case["facts"] if f["key"] == "product_mass_t")["value"] = 4.5
    entry = case["ef_library"]["Organic liquid, carbon balance"]
    case["materials"].append({"name": "Lubricating oil", "group": "all", "mass_t": "product_mass_t", "burned_fraction": 1.0,
                              "ef": dict(entry["ef"]), "carbon_fraction": entry["carbon_fraction"], "basis": entry["basis"]})
    assert referenced_facts(case) == ["product_mass_t"]
    r = run_case(case, n=2000)
    assert r.central["combusted_t"] == pytest.approx(4.5)
    assert r.central["CO2_t"] == pytest.approx(4.5 * 2.33, rel=0.01)
    assert r.central["dioxin_low_mgTEQ"] == pytest.approx(4.5 * 83 / 1000)
    assert r.phases.empty and r.comparisons.empty
    # a referenced fact without a value blocks, an unreferenced one does not
    next(f for f in case["facts"] if f["key"] == "product_mass_t")["value"] = None
    assert templates.missing_facts(case) == ["product_mass_t"]
    with pytest.raises(CaseError, match="product_mass_t"):
        load_case(case)


class FetchStub:
    def __init__(self, kind):
        self.kind = kind
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kw):
        assert kw["tools"][0]["type"].startswith("web_fetch") and "https://example.org/report" in kw["messages"][0]["content"]
        if self.kind == "text":
            doc = SimpleNamespace(source=SimpleNamespace(type="text", data="Report. " + "The tanks held 4.5 million gallons of oil. " * 20), title="EPA report")
            res = SimpleNamespace(type="web_fetch_result", url="https://example.org/report", content=doc)
        else:
            res = SimpleNamespace(type="web_fetch_tool_result_error", error_code="url_not_accessible")
        return SimpleNamespace(content=[SimpleNamespace(type="web_fetch_tool_result", content=res), SimpleNamespace(type="text", text="done")])


def test_fetch_through_model():
    src = ex.source_from_url_via_model("https://example.org/report", FetchStub("text"))
    assert src.kind == "url" and src.text.startswith("EPA report") and "4.5 million gallons" in src.text
    with pytest.raises(ex.ExtractError, match="url_not_accessible"):
        ex.source_from_url_via_model("https://example.org/report", FetchStub("error"))


# What public documents on the Smitty's Supply fire actually say (sentences as published), fed through a stub model.
OIL_DOC = ("The fire and ensuing explosions moved through the nearly 40-acre complex that housed approximately 11 million gallons of "
           "petroleum products. Before the fire, the site had bulk storage tanks with 8.7 million gallons of capacity. "
           "The fire burned for nearly two weeks. Officials ordered an evacuation within a one-mile radius of the plant. "
           "To date, over 2.15 million gallons of material mixed with water have been recovered. ") * 2

OIL_PAYLOAD = {
    "source_summary": "News and agency text on the Smitty's Supply fire.",
    "proposals": [
        {"key": "product_volume_m3", "value": "11 million", "unit": "gallons", "location": "para 1", "note": "",
         "quote": "housed approximately 11 million gallons of petroleum products"},
        {"key": "product_mass_t", "value": "11 million", "unit": "gallons", "location": "para 1", "note": "",
         "quote": "housed approximately 11 million gallons of petroleum products"},
        {"key": "burn_hours", "value": "nearly two", "unit": "weeks", "location": "para 1", "note": "",
         "quote": "The fire burned for nearly two weeks."},
        {"key": "evacuation_radius_km", "value": "one", "unit": "mile", "location": "para 1", "note": "",
         "quote": "an evacuation within a one-mile radius of the plant"},
        {"key": "product_description", "value": "petroleum products", "unit": "none", "location": "para 1", "note": "",
         "quote": "approximately 11 million gallons of petroleum products"},
    ],
    "other_findings": [
        {"label": "Bulk storage capacity", "kind": "number", "value": "8.7 million", "unit": "gallons", "location": "para 1",
         "quote": "bulk storage tanks with 8.7 million gallons of capacity"},
        {"label": "Site area", "kind": "number", "value": "40", "unit": "acre", "location": "para 1", "quote": "the nearly 40-acre complex"},
        {"label": "Oily waste recovered", "kind": "number", "value": "2.15 million", "unit": "gallons", "location": "para 1",
         "quote": "over 2.15 million gallons of material mixed with water have been recovered"},
        {"label": "Invented figure", "kind": "number", "value": "999", "unit": "tanks", "location": "nowhere", "quote": "999 tanks exploded"},
    ],
}


def test_oil_fire_from_documents_to_emissions():
    """Read -> add all -> one material by volume -> the engine calculates. No fact typed by hand."""
    import json as _json
    case = templates.new_case("material_inventory", "Oil plant fire", "OIL")
    client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: SimpleNamespace(
        content=[SimpleNamespace(text=_json.dumps(OIL_PAYLOAD))], usage=SimpleNamespace(model_dump=lambda: {"input_tokens": 1, "output_tokens": 1}))))
    out = ex.extract(ex.source_from_text(OIL_DOC, "docs"), case["facts"], client)
    by = {p.key: p for p in out.proposals}
    assert by["product_volume_m3"].ok and by["product_volume_m3"].value == pytest.approx(11e6 * 3.785411784e-3)
    assert by["burn_hours"].ok and by["burn_hours"].value == 336
    assert by["evacuation_radius_km"].ok and by["evacuation_radius_km"].value == pytest.approx(1.609344)
    assert by["product_description"].value == "petroleum products"
    assert "product_mass_t" not in by                               # gallons never land in a mass fact
    assert by["bulk_storage_capacity_m3"].new and by["bulk_storage_capacity_m3"].value == pytest.approx(8.7e6 * 3.785411784e-3)
    assert by["site_area_ha"].value == pytest.approx(40 * 0.40468564224)
    assert by["oily_waste_recovered_m3"].ok
    assert not by["invented_figure"].ok                             # quote not in the document

    kept, skipped = ex.merge_proposals([p for p in out.proposals if p.ok])
    case = ex.apply_proposals(case, kept)
    keys = [f["key"] for f in case["facts"]]
    assert "bulk_storage_capacity_m3" in keys and "invented_figure" not in keys
    assert all(f["status"] == "needs review" for f in case["facts"] if f["value"] is not None)

    entry = case["ef_library"]["Petroleum oil or lubricant, carbon balance"]
    lo, mode, hi = entry["density_t_m3"]
    case["parameters"]["density_oil"] = {"low": lo, "mode": mode, "high": hi, "unit": "t/m3"}
    case["materials"].append({"name": "Petroleum oil", "group": "all", "mass_t": "product_volume_m3 * density_oil",
                              "burned_fraction": 0.5, "ef": dict(entry["ef"]), "carbon_fraction": entry["carbon_fraction"]})
    r = run_case(case, n=4000)
    burned = 11e6 * 3.785411784e-3 * 0.88 * 0.5
    assert r.central["combusted_t"] == pytest.approx(burned)
    assert r.central["PM_t"] == pytest.approx(burned * 0.042)
    row = r.montecarlo.set_index("output").loc["CO2_t"]
    assert row["p5"] < row["central"] < row["p95"]                  # density range gives a spread
    assert abs(r.checks["carbon_balance_t"]) < 1e-6
