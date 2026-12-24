"""Monte Carlo uncertainty: triangular inputs, percentiles and rank sensitivity."""
import numpy as np
import pandas as pd
from scipy.stats import rankdata


def draw_parameters(parameters, n, seed):
    """One array of n triangular draws per parameter, in the order given."""
    rng = np.random.default_rng(seed)
    draws = {}
    for name, p in parameters.items():
        lo, mode, hi = p["low"], p["mode"], p["high"]
        if hi > lo:
            draws[name] = rng.triangular(lo, mode, hi, size=n)
        else:                                   # a fixed value: no spread
            draws[name] = np.full(n, float(mode))
    return draws


def rank_correlations(draws, outputs, keys):
    """Spearman rank correlation of every input with every listed output."""
    names = list(draws)
    varying = [k for k in names if np.ptp(draws[k]) > 0]
    xr = np.column_stack([rankdata(draws[k]) for k in varying])
    yr = np.column_stack([rankdata(outputs[k]) for k in keys])
    xr = (xr - xr.mean(0)) / xr.std(0)
    ystd = yr.std(0)
    ystd[ystd == 0] = np.inf
    yr = (yr - yr.mean(0)) / ystd
    rho = xr.T @ yr / len(xr)
    return pd.DataFrame(rho, index=varying, columns=keys)


def summarise(central, draws, outputs, keys, top=3):
    """Table of central value, 5/50/95 % and the most influential inputs."""
    rho = rank_correlations(draws, outputs, keys)
    rows = []
    for k in keys:
        q = np.percentile(outputs[k], [5, 50, 95])
        best = rho[k].reindex(rho[k].abs().sort_values(ascending=False).index)[:top]
        rows.append({
            "output": k, "central": float(central[k]), "p5": q[0], "p50": q[1], "p95": q[2],
            "top_inputs": "; ".join(f"{name} ({val:+.2f})" for name, val in best.items()),
        })
    return pd.DataFrame(rows), rho
