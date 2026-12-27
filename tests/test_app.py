"""The Streamlit page runs without errors, moves between pages and reacts to a slider."""
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parents[1] / "app.py")
PAGES = ["0 Start", "1 Sources", "2 Fact sheet", "3 Assumptions and results", "4 Plume and deposition", "5 Export"]


def metric_value(at, label):
    return next(m.value for m in at.metric if m.label == label)


def goto(at, page):
    at.sidebar.radio[0].set_value(page).run()
    assert not at.exception
    return at


def start(**env):
    at = AppTest.from_file(APP, default_timeout=120)
    return at.run()


def test_results_page_and_slider():
    at = start()
    assert not at.exception
    goto(at, PAGES[3])
    assert metric_value(at, "CO2") == "2,583 t"
    assert metric_value(at, "Ni+Mn+Co in particulate") == "12.1 t"
    assert metric_value(at, "Lithium in particulate") == "1.45 t"
    at.slider(key="s_f_cathode_airborne").set_value(0.03).run()
    assert not at.exception
    assert metric_value(at, "Ni+Mn+Co in particulate") == "24.1 t"
    assert metric_value(at, "CO2") == "2,583 t"
    # next and previous buttons move between pages
    next(b for b in at.button if b.label.startswith("Next:")).click().run()
    assert at.session_state.page == PAGES[4] and not at.exception
    next(b for b in at.button if b.label.startswith("Previous:")).click().run()
    assert at.session_state.page == PAGES[3]


def test_every_page_renders_for_both_saved_cases():
    at = start()
    for page in PAGES:
        goto(at, page)
    goto(at, PAGES[0])
    ark = next(n for n in at.selectbox[0].options if "Arkema" in n)
    at.selectbox[0].set_value(ark).run()
    next(b for b in at.button if b.label == "Open this event").click().run()
    assert not at.exception
    for page in PAGES:
        goto(at, page)
    goto(at, PAGES[3])
    assert metric_value(at, "CO2") == "430 t"
    assert metric_value(at, "Particulate matter") == "7.13 t"


def test_access_off_without_secrets(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    at = start()
    assert any("not both set" in i.value for i in at.info)
    assert not any(t.key == "pw" for t in at.text_input)
    goto(at, PAGES[1])
    assert any("off because" in i.value for i in at.info)


def test_password_gate_on_start_page(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-real-key")
    monkeypatch.setenv("APP_PASSWORD", "open sesame")
    at = start()
    at.text_input(key="pw").set_value("wrong").run()
    assert any("Wrong password" in e.value for e in at.error)
    at.text_input(key="pw").set_value("open sesame").run()
    assert not at.exception
    assert metric_value(at, "Spent today") == "$0.000"
    goto(at, PAGES[1])
    assert any(s.label == "Model" for s in at.selectbox)
    assert any(b.label == "Read sources" for b in at.button)
    assert any(c.label == "Select all documents" for c in at.checkbox) is False   # no search run yet


def test_new_events():
    at = start()
    at.text_input[0].set_value("Test BESS fire, Somewhere, 2026")
    next(b for b in at.button if b.label == "Create").click()
    at.run()
    assert not at.exception
    assert any("Needed for the calculation" in w.value for w in at.sidebar.warning)
    goto(at, PAGES[3])
    assert any("not ready to calculate" in i.value for i in at.info)

    goto(at, PAGES[0])
    at.text_input[0].set_value("Smitty's Supply lubricant plant fire, Roseland, Louisiana, 22 August 2025")
    next(s for s in at.selectbox if s.label == "Template").set_value("material_inventory")
    next(b for b in at.button if b.label == "Create").click()
    at.run()
    assert not at.exception
    assert any("No material listed" in w.value for w in at.sidebar.warning)
    goto(at, PAGES[2])
    assert any("add at least one material" in i.value for i in at.info)


def test_documents_to_results_without_typing(monkeypatch):
    """Read results (injected) -> Add all -> add one material by volume -> page 3 shows emissions."""
    import json
    from types import SimpleNamespace
    from fire_impact import extract as ex, templates
    from tests.test_newcase import OIL_DOC, OIL_PAYLOAD

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-real-key")
    monkeypatch.setenv("APP_PASSWORD", "pw")
    case = templates.new_case("material_inventory", "Oil plant fire", "OIL")
    client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: SimpleNamespace(
        content=[SimpleNamespace(text=json.dumps(OIL_PAYLOAD))], usage=SimpleNamespace(model_dump=lambda: {"input_tokens": 1, "output_tokens": 1}))))
    out = ex.extract(ex.source_from_text(OIL_DOC, "docs"), case["facts"], client)

    at = start()
    at.text_input(key="pw").set_value("pw").run()
    at.text_input[0].set_value("Oil plant fire")
    next(s for s in at.selectbox if s.label == "Template").set_value("material_inventory")
    next(b for b in at.button if b.label == "Create").click()
    at.run()
    at.session_state["extractions"] = [out]
    goto(at, PAGES[1])
    add_all = next(b for b in at.button if b.label.startswith("Add all"))
    assert add_all.label == "Add all 8 to the fact sheet"          # 9 found, the invented one fails its check
    add_all.click().run()
    assert not at.exception
    assert any("8 fact(s) written" in s.value for s in at.success)
    keys = {f["key"]: f["value"] for f in at.session_state.case["facts"]}
    assert keys["burn_hours"] == 336 and "bulk_storage_capacity_m3" in keys and "invented_figure" not in keys

    goto(at, PAGES[2])
    next(s for s in at.selectbox if s.label == "Factor set").set_value("Petroleum oil or lubricant, carbon balance")
    next(s for s in at.selectbox if s.label == "Quantity").set_value("product_volume_m3")
    next(n for n in at.number_input if n.label == "Burned fraction").set_value(0.5)
    next(b for b in at.button if b.label == "Add").click()
    at.run()
    assert not at.exception and not at.error
    mats = at.session_state.case["materials"]
    assert mats[0]["mass_t"].startswith("product_volume_m3 * density_") and mats[0]["burned_fraction"] == 0.5
    goto(at, PAGES[3])
    assert metric_value(at, "CO2") != "0.00 t" and "t" in metric_value(at, "Particulate matter")
    burned = 11e6 * 3.785411784e-3 * 0.88 * 0.5
    assert at.session_state.case["parameters"][mats[0]["mass_t"].split(" * ")[1]]["mode"] == 0.88
    assert metric_value(at, "Particulate matter") == f"{burned * 0.042:,.0f} t"
