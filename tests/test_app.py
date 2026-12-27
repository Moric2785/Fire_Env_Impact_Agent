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
