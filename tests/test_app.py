"""The Streamlit page runs without errors and reacts to a slider."""
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parents[1] / "app.py")


def metric_value(at, label):
    return next(m.value for m in at.metric if m.label == label)


def test_app_runs_and_slider_changes_results():
    at = AppTest.from_file(APP, default_timeout=120).run()
    assert not at.exception
    assert metric_value(at, "CO2") == "2,583 t"
    assert metric_value(at, "Ni+Mn+Co in particulate") == "12.1 t"
    assert metric_value(at, "Lithium in particulate") == "1.45 t"

    at.slider(key="s_f_cathode_airborne").set_value(0.03).run()
    assert not at.exception
    assert metric_value(at, "Ni+Mn+Co in particulate") == "24.1 t"
    assert metric_value(at, "CO2") == "2,583 t"


def test_sources_tab_off_without_secrets(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    at = AppTest.from_file(APP, default_timeout=120).run()
    assert not at.exception
    assert any("Searching and reading are off" in i.value for i in at.info)
    assert not any(t.key == "pw" for t in at.text_input)


def test_sources_tab_password_gate(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-real-key")
    monkeypatch.setenv("APP_PASSWORD", "open sesame")
    at = AppTest.from_file(APP, default_timeout=120).run()
    assert not at.exception
    at.text_input(key="pw").set_value("wrong").run()
    assert any("Wrong password" in e.value for e in at.error)
    at.text_input(key="pw").set_value("open sesame").run()
    assert not at.exception
    assert any(s.label == "Model" for s in at.selectbox)
    assert any(b.label == "Read sources" for b in at.button)


def test_arkema_case_and_new_event(monkeypatch):
    at = AppTest.from_file(APP, default_timeout=120).run()
    # open the ARK17 case from page 0
    names = at.selectbox[0].options
    ark = next(n for n in names if "Arkema" in n)
    at.selectbox[0].set_value(ark).run()
    open_btn = next(b for b in at.button if b.label == "Open this event")
    open_btn.click().run()
    assert not at.exception
    assert metric_value(at, "CO2") == "430 t"
    assert metric_value(at, "Particulate matter") == "7.13 t"
    # a new lithium-ion event has empty facts and no results yet
    at.text_input[0].set_value("Test BESS fire, Somewhere, 2026")
    next(b for b in at.button if b.label == "Create").click()
    at.run()
    assert not at.exception
    assert any("No material listed yet" in e.value for e in at.error) or any("not ready" in i.value for i in at.info)
    assert any("Missing facts" in w.value or "missing facts" in w.value for w in at.warning)


def test_new_material_inventory_event():
    at = AppTest.from_file(APP, default_timeout=120).run()
    at.text_input[0].set_value("Smitty's Supply lubricant plant fire, Roseland, Louisiana, 22 August 2025")
    tmpl = next(s for s in at.selectbox if s.label == "Template")
    tmpl.set_value("material_inventory")
    next(b for b in at.button if b.label == "Create").click()
    at.run()
    assert not at.exception
    assert any("No material listed yet" in e.value for e in at.error) or any("not ready" in i.value for i in at.info)
