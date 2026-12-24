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
