"""Fire event environmental impact engine.

    from fire_impact import run_case
    result = run_case("cases/moss_landing_2025.json")
    result.montecarlo      # emissions with 5 to 95 % ranges
    result.plume           # screening concentrations downwind
"""
from .case import CaseError, load_case, validate_case, with_overrides
from .engine import LABELS, Result, run_case

__all__ = ["run_case", "load_case", "validate_case", "with_overrides", "Result", "CaseError", "LABELS"]
__version__ = "0.1.0"
