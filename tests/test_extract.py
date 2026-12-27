"""Extraction with a stub model: checks, unit handling, cache, ledger and the fact-sheet update."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fire_impact import extract as ex, load_case, run_case

CASE = Path(__file__).resolve().parents[1] / "cases" / "moss_landing_2025.json"

SPEC = """LG Energy Solution TR1300 rack
Nominal energy 327.712 kWh per rack. Rack weight 5,088 lb (2,308 kg).
Cell capacity 72.5 Ah; rack capacity 290 Ah. Nominal voltage 1,130.36 V.
The plant at Moss Landing used 4,539 racks of 22 modules each according to the
WECC event report. The fire started on 16 January 2025 and burned for about
14 hours in its main phase before smouldering for days.
""" * 3  # long enough to count as a source


class StubClient:
    """Answers like the Messages API: a text block of JSON that follows the schema."""

    def __init__(self, payload, usage=None):
        self.payload = payload
        self.usage = usage or {"input_tokens": 900, "output_tokens": 300}
        self.calls = []
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(text=json.dumps(self.payload))],
                               usage=SimpleNamespace(model_dump=lambda: dict(self.usage)))


PAYLOAD = {
    "source_summary": "A spec sheet and event notes for Moss Landing.",
    "proposals": [
        {"key": "rack_mass_kg", "value": "5,088", "unit": "lb", "quote": "Rack weight 5,088 lb (2,308 kg).",
         "location": "line 2", "note": ""},
        {"key": "n_racks", "value": "4,539", "unit": "racks", "quote": "used 4,539 racks of 22 modules each",
         "location": "line 4", "note": ""},
        {"key": "cell_capacity_ah", "value": "80", "unit": "Ah", "quote": "Cell capacity 80 Ah",
         "location": "line 3", "note": "made up"},
        {"key": "rack_energy_kwh", "value": "327.712", "unit": "MJ", "quote": "Nominal energy 327.712 kWh per rack",
         "location": "line 2", "note": ""},
        {"key": "cathode", "value": "NMC532", "unit": "none", "quote": "no such passage here",
         "location": "nowhere", "note": ""},
    ],
    "other_findings": [{"label": "main phase duration", "value": "14", "unit": "hours",
                        "quote": "burned for about 14 hours in its main phase", "location": "line 5"}],
}


@pytest.fixture
def case():
    return load_case(CASE)


def test_sources_and_schema(case):
    src = ex.source_from_text(SPEC, "spec")
    assert src.kind == "text" and not src.truncated and src.est_tokens > 100
    with pytest.raises(ex.ExtractError):
        ex.source_from_text("too short", "x")
    schema = ex.fact_schema([f["key"] for f in case["facts"]])
    assert "n_racks" in schema["properties"]["proposals"]["items"]["properties"]["key"]["enum"]
    assert schema["additionalProperties"] is False


def test_checks_convert_and_flag(case):
    src = ex.source_from_text(SPEC, "spec")
    client = StubClient(PAYLOAD)
    out = ex.extract(src, case["facts"], client, model="claude-haiku-5-5")
    kw = client.calls[0]
    assert kw["model"] == "claude-haiku-5-5" and kw["output_config"]["format"]["type"] == "json_schema"
    assert "never calculate" in kw["system"][0]["text"]
    by = {p.key: p for p in out.proposals}
    # pounds converted by code, quote verified
    assert by["rack_mass_kg"].ok and abs(by["rack_mass_kg"].value - 5088 * 0.45359237) < 1e-6
    assert "converted from lb" in by["rack_mass_kg"].checks
    assert by["n_racks"].ok and by["n_racks"].value == 4539
    # a quote the source does not contain is rejected
    assert not by["cell_capacity_ah"].ok and "QUOTE NOT FOUND in source" in by["cell_capacity_ah"].checks
    assert not by["cathode"].ok
    # a value in a unit the fact cannot take is kept as a fact of its own, never written into the listed fact
    assert "rack_energy_kwh" not in by
    moved = next(p for p in out.proposals if p.new and "MJ" in p.note)
    assert moved.value == 327.712 and moved.template_unit == "mj" and moved.key != "rack_energy_kwh"
    assert out.cost_usd == pytest.approx((900 * 0.10 + 300 * 0.50) / 1e6)
    # other findings are checked the same way and offered as new facts
    dur = next(p for p in out.proposals if p.label == "main phase duration")
    assert dur.new and dur.ok and dur.value == 14 and dur.template_unit == "h" and dur.key == "main_phase_duration_h"


def test_cache_round_trip(case, tmp_path):
    src = ex.source_from_text(SPEC, "spec")
    client = StubClient(PAYLOAD)
    first = ex.extract(src, case["facts"], client, cache_dir=tmp_path)
    second = ex.extract(src, case["facts"], client, cache_dir=tmp_path)
    assert len(client.calls) == 1 and second.cached and not first.cached
    assert [p.value for p in second.proposals] == [p.value for p in first.proposals]


def test_apply_to_fact_sheet_and_engine(case):
    src = ex.source_from_text(SPEC, "spec")
    out = ex.extract(src, case["facts"], StubClient(PAYLOAD))
    accepted = [p for p in out.proposals if p.ok]
    new = ex.apply_proposals(case, accepted)
    fact = next(f for f in new["facts"] if f["key"] == "rack_mass_kg")
    assert fact["status"] == "needs review" and fact["unit"] == "kg" and "5,088 lb" in fact["source"]
    assert fact["basis"] == "reported"
    # the engine still accepts the case and the numbers move with the fact
    r = run_case(new, n=2000)
    assert r.central["CO2_t"] > 0
    untouched = next(f for f in new["facts"] if f["key"] == "cell_capacity_ah")
    assert untouched["value"] == 72.5 and untouched["status"] == "confirmed"


def test_ledger(tmp_path):
    led = ex.SpendLedger(tmp_path / "spend.json", 1.0)
    assert led.today() == 0 and led.can_spend(0.5)
    led.add(0.7)
    assert led.today() == pytest.approx(0.7) and not led.can_spend(0.5) and led.can_spend(0.3)


def test_parse_and_convert():
    assert ex.parse_number("4,539 racks") == 4539
    assert ex.parse_number("327.712") == 327.712
    assert ex.parse_number("about forty") is None
    assert ex.convert(1.0, "MWh", "kWh") == (1000.0, "converted from MWh")
    assert ex.parse_number("8.7 million") == 8_700_000 and ex.parse_number("11", "million gallons") == 11_000_000
    assert ex.parse_number("nearly two", "weeks") == 2
    assert ex.convert(1, "mile", "km")[0] == pytest.approx(1.609344)
    assert ex.convert(3, "gallons", "t")[0] is None            # a volume is not a mass
    assert ex.convert(9, "refrigerated trailers", "trailers") == (9, "")
    assert ex.canonical(2, "weeks")[:2] == (336, "h")
    assert ex.convert(1.0, "MJ", "kWh")[0] is None
    assert ex.quote_in_source("Rack   WEIGHT 5,088 lb", SPEC)
    assert not ex.quote_in_source("not in there at all", SPEC)
