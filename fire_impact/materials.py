"""Atomic masses and element contents of battery materials.

Everything here is fixed chemistry. Event data never goes in this file.
"""

ATOMIC_MASS = {
    "H": 1.008, "C": 12.011, "O": 15.999, "F": 18.998, "Li": 6.941, "P": 30.974,
    "Al": 26.982, "Mn": 54.938, "Fe": 55.845, "Co": 58.933, "Ni": 58.693,
}

# Cathode formulas in the discharged state, atoms per formula unit.
# Only NMC532 has been checked against a worked case (MOSS25).
CATHODES = {
    "NMC111": {"Li": 1, "Ni": 1 / 3, "Mn": 1 / 3, "Co": 1 / 3, "O": 2},
    "NMC532": {"Li": 1, "Ni": 0.5, "Mn": 0.3, "Co": 0.2, "O": 2},
    "NMC622": {"Li": 1, "Ni": 0.6, "Mn": 0.2, "Co": 0.2, "O": 2},
    "NMC811": {"Li": 1, "Ni": 0.8, "Mn": 0.1, "Co": 0.1, "O": 2},
    "NCA": {"Li": 1, "Ni": 0.8, "Co": 0.15, "Al": 0.05, "O": 2},
    "LFP": {"Li": 1, "Fe": 1, "P": 1, "O": 4},
}

TRANSITION_METALS = ("Ni", "Mn", "Co")


def molar_mass(formula):
    """Molar mass in g/mol of a formula given as {element: atoms}."""
    return sum(n * ATOMIC_MASS[el] for el, n in formula.items())


def mass_fractions(formula):
    """Mass fraction of each element in a formula. The fractions sum to 1."""
    mm = molar_mass(formula)
    return {el: n * ATOMIC_MASS[el] / mm for el, n in formula.items()}


def cathode_fractions(name):
    """Element mass fractions of a named cathode, for example 'NMC532'."""
    if name not in CATHODES:
        raise KeyError(f"Unknown cathode '{name}'. Known: {', '.join(CATHODES)}")
    return mass_fractions(CATHODES[name])


def reported_metals(name):
    """Elements reported for a cathode: every element except oxygen, lithium last."""
    els = [el for el in CATHODES[name] if el not in ("O", "Li")]
    return els + ["Li"]


_A = ATOMIC_MASS
F_IN_LIPF6 = 6 * _A["F"] / (_A["Li"] + _A["P"] + 6 * _A["F"])
LI_IN_LIPF6 = _A["Li"] / (_A["Li"] + _A["P"] + 6 * _A["F"])
F_IN_PVDF = 2 * _A["F"] / (2 * _A["C"] + 2 * _A["H"] + 2 * _A["F"])
C_IN_PVDF = 2 * _A["C"] / (2 * _A["C"] + 2 * _A["H"] + 2 * _A["F"])
HF_PER_F = 20.006 / 18.998          # kg HF per kg F
CO_C = 12.0 / 28.0                  # kg C per kg CO
CO2_PER_C = 44.0 / 12.0             # kg CO2 per kg C
