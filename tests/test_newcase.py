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
    next(f for f in case["facts"] if f["key"] == "inventory_mass_t")["value"] = 4.5
    entry = case["ef_library"]["Organic liquid, carbon balance"]
    case["materials"].append({"name": "Lubricating oil", "group": "all", "mass_t": "inventory_mass_t", "burned_fraction": 1.0,
                              "ef": dict(entry["ef"]), "carbon_fraction": entry["carbon_fraction"], "basis": entry["basis"]})
    assert referenced_facts(case) == ["inventory_mass_t"]
    r = run_case(case, n=2000)
    assert r.central["combusted_t"] == pytest.approx(4.5)
    assert r.central["CO2_t"] == pytest.approx(4.5 * 2.33, rel=0.01)
    assert r.central["dioxin_low_mgTEQ"] == pytest.approx(4.5 * 83 / 1000)
    assert r.phases.empty and r.comparisons.empty
    # a referenced fact without a value blocks, an unreferenced one does not
    next(f for f in case["facts"] if f["key"] == "inventory_mass_t")["value"] = None
    assert templates.missing_facts(case) == ["inventory_mass_t"]
    with pytest.raises(CaseError, match="inventory_mass_t"):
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
