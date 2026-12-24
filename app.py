"""Fire Impact Workbench: a Streamlit front end for the fire_impact engine.

Start it with:   streamlit run app.py
Pages 1 to 4 never call a language model; every number comes from the engine.
Page 5 (Sources) calls Claude to read documents, only when an API key and a
password are set in Streamlit secrets (or the environment):

    ANTHROPIC_API_KEY = "sk-ant-..."
    APP_PASSWORD = "choose a password"
    DAILY_CAP_USD = 2.0          # optional, default 2.0
"""
import copy
import json
import math
import os
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from fire_impact import LABELS, CaseError, load_case, run_case
from fire_impact import extract as ex
from fire_impact.plume import centreline_profile

ROOT = Path(__file__).parent
CASE_DIR = ROOT / "cases"
HEADLINE = ["CO2_t", "PM_t", "HF_t", "NiMnCo_t", "Li_t", "CO_t"]
SLIDER_GROUPS = {
    "Inventory": {
        "burned_share": "Burned share of modules",
        "cell_mass_kg": "Mass of one cell (kg)",
        "x_cathode": "Cathode share of cell mass",
    },
    "Combustion": {
        "b_graphite": "Share of graphite oxidised",
        "y_CO_perC": "CO yield (kg per kg carbon burned)",
        "y_soot_perC": "Soot yield (kg per kg carbon burned)",
    },
    "Release fractions": {
        "f_cathode_airborne": "Cathode leaving site as particulate",
        "f_HF": "Fluorine converted to HF gas",
        "f_voc": "Solvent escaping unburned",
    },
}

st.set_page_config(page_title="Fire Impact Workbench", layout="wide")


# ----------------------------------------------------------------- state
def set_case(case, name):
    st.session_state.case = case
    st.session_state.saved = copy.deepcopy(case)
    st.session_state.case_name = name
    st.session_state.ver = st.session_state.get("ver", 0) + 1


def bump():
    """The case changed outside the table editors: rebuild them from the case."""
    st.session_state.ver += 1


def editor_base(name, build):
    """The table an editor starts from. It stays fixed until the version changes."""
    key = f"{name}_base_{st.session_state.ver}"
    if key not in st.session_state:
        for old in [k for k in st.session_state if k.startswith(f"{name}_base_")]:
            del st.session_state[old]
        st.session_state[key] = build()
    return st.session_state[key]


def try_apply(candidate):
    """Use the edited case if the engine accepts it; otherwise say why not."""
    try:
        load_case(candidate)
    except CaseError as err:
        st.error(f"Not applied: {err}")
        return False
    st.session_state.case = candidate
    return True


@st.cache_data(show_spinner="Calculating...")
def compute(case_json, n):
    return run_case(case_json, n=n)


def fmt(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "-"
    a = abs(v)
    return f"{v:,.0f}" if a >= 100 else f"{v:,.1f}" if a >= 10 else f"{v:,.2f}" if a >= 0.1 else f"{v:.3g}"


def parse_value(text):
    text = str(text).strip()
    try:
        number = float(text.replace(",", ""))
        return int(number) if number.is_integer() and "." not in text else number
    except ValueError:
        return text


# ----------------------------------------------------------------- sidebar
case_files = sorted(CASE_DIR.glob("*.json"))
if "case" not in st.session_state:
    set_case(load_case(case_files[0]), case_files[0].name)

with st.sidebar:
    st.header("Case")
    names = [p.name for p in case_files]
    picked = st.selectbox("Saved cases", names, index=names.index(st.session_state.case_name) if st.session_state.case_name in names else 0)
    if st.button("Load this case"):
        set_case(load_case(CASE_DIR / picked), picked)
        st.rerun()
    upload = st.file_uploader("Or open a case file", type="json")
    if upload is not None and st.session_state.get("upload_id") != upload.file_id:
        st.session_state.upload_id = upload.file_id
        try:
            set_case(load_case(upload.getvalue().decode("utf-8")), upload.name)
            st.rerun()
        except (CaseError, ValueError) as err:
            st.error(f"Could not open {upload.name}: {err}")
    if st.button("Reset to the loaded case"):
        set_case(copy.deepcopy(st.session_state.saved), st.session_state.case_name)
        st.rerun()
    st.divider()
    default_n = int(st.session_state.case.get("monte_carlo", {}).get("n", 50000))
    options = sorted({5000, 20000, 50000, default_n})
    n_draws = st.select_slider("Monte Carlo draws", options=options, value=default_n,
                               help="Fewer draws recalculate faster; the ranges get slightly noisier.")
    st.caption("Pages 1 to 4 make no model calls; every number is computed by the engine. "
               "Page 5 calls Claude to read documents.")

case = st.session_state.case
result = compute(json.dumps(case, sort_keys=False), n_draws)
saved = compute(json.dumps(st.session_state.saved, sort_keys=False), n_draws)

st.title("Fire Impact Workbench")
st.subheader(case.get("name", st.session_state.case_name))
tab_facts, tab_results, tab_plume, tab_export, tab_sources = st.tabs(
    ["1 Fact sheet", "2 Assumptions and results", "3 Plume and deposition", "4 Export", "5 Sources"])

# ----------------------------------------------------------------- 1 fact sheet
with tab_facts:
    facts = case["facts"]
    n_review = sum(1 for f in facts if f.get("status") != "confirmed")
    st.write(f"{len(facts)} facts, {len(facts) - n_review} confirmed, {n_review} to review. "
             "Edit a value, its basis or its status directly in the table.")

    def facts_table():
        df = pd.DataFrame(case["facts"])
        df["value"] = df["value"].astype(str)
        return df[["key", "label", "value", "unit", "basis", "source", "status"]]

    edited = st.data_editor(
        editor_base("facts", facts_table), key=f"facts_editor_{st.session_state.ver}", hide_index=True, num_rows="fixed",
        disabled=["key"],
        column_config={
            "key": st.column_config.TextColumn("Key", help="Name the engine uses"),
            "label": "Fact", "value": "Value", "unit": "Unit", "source": "Source",
            "basis": st.column_config.SelectboxColumn("Basis", options=["reported", "measured", "estimated"], required=True),
            "status": st.column_config.SelectboxColumn("Status", options=["confirmed", "needs review"], required=True),
        })
    new_facts = [{**row, "value": parse_value(row["value"])} for row in edited.to_dict("records")]
    if new_facts != case["facts"]:
        candidate = copy.deepcopy(case)
        candidate["facts"] = new_facts
        if try_apply(candidate):
            st.rerun()

    st.markdown("**What follows from the facts**")
    site = result.site
    cols = st.columns(5)
    cols[0].metric("Modules", f"{site['n_modules']:,}")
    cols[1].metric("Cells", f"{site['n_cells']:,}")
    cols[2].metric("Nameplate energy", f"{site['energy_mwh']:,.0f} MWh")
    cols[3].metric("Rack mass", f"{site['rack_mass_t']:,.0f} t")
    if "burned_share_from_counts" in site:
        cols[4].metric("Burned share from counts", f"{100 * site['burned_share_from_counts']:.1f} %",
                       help=f"{site['modules_burned']:,} of {site['n_modules']:,} modules. "
                            "The calculation uses the burned-share assumption on the next page.")

    with st.expander("Assumption ranges (low, most likely, high) for all inputs"):
        st.write("Each uncertain input is a triangular distribution. The sliders on the next page move the most likely value.")

        def par_table():
            return pd.DataFrame([{"parameter": k, "low": p["low"], "mode": p["mode"], "high": p["high"],
                                  "unit": p.get("unit", ""), "note": p.get("note", "")} for k, p in case["parameters"].items()])

        ep = st.data_editor(
            editor_base("pars", par_table), key=f"pars_editor_{st.session_state.ver}", hide_index=True, num_rows="fixed",
            disabled=["parameter", "unit"],
            column_config={"parameter": "Input", "low": st.column_config.NumberColumn("Low", format="%.4g"),
                           "mode": st.column_config.NumberColumn("Most likely", format="%.4g"),
                           "high": st.column_config.NumberColumn("High", format="%.4g"), "unit": "Unit", "note": "Basis"})
        candidate = copy.deepcopy(case)
        changed = False
        for row in ep.to_dict("records"):
            p = candidate["parameters"][row["parameter"]]
            for col in ("low", "mode", "high"):
                if row[col] is not None and float(row[col]) != float(p[col]):
                    p[col] = float(row[col])
                    changed = True
            if (row["note"] or "") != p.get("note", ""):
                p["note"] = row["note"] or ""
                changed = True
        if changed and try_apply(candidate):
            st.rerun()

# ----------------------------------------------------------------- 2 assumptions and results
def on_slider(name):
    st.session_state.case["parameters"][name]["mode"] = float(st.session_state[f"s_{name}"])
    bump()


with tab_results:
    left, right = st.columns([1, 2], gap="large")
    with left:
        st.markdown("**Assumptions**")
        st.caption("Move a slider and every result updates. The slider sets the most likely value; "
                   "its ends are the low and high of the range.")
        for group, items in SLIDER_GROUPS.items():
            st.markdown(f"*{group}*")
            for name, label in items.items():
                p = case["parameters"][name]
                span = p["high"] - p["low"]
                if span <= 0:
                    st.write(f"{label}: fixed at {p['mode']:g}")
                    continue
                step = 10 ** math.floor(math.log10(span / 100))
                decimals = max(0, -int(math.floor(math.log10(step))))
                st.session_state[f"s_{name}"] = float(p["mode"])
                st.slider(label, min_value=float(p["low"]), max_value=float(p["high"]), step=step,
                          format=f"%.{decimals}f", key=f"s_{name}", help=p.get("note"),
                          on_change=on_slider, args=(name,))
    with right:
        st.markdown("**Emissions to air**")
        cols = st.columns(3)
        for i, key in enumerate(HEADLINE):
            central, p5, p95 = result.range_of(key)
            base = saved.central[key]
            delta = None if abs(central - base) < 1e-9 * max(1.0, abs(base)) else f"{central - base:+,.1f} t vs loaded case"
            with cols[i % 3]:
                st.metric(LABELS[key].replace(" (t)", ""), f"{fmt(central)} t", delta=delta, delta_color="off", border=True)
                st.caption(f"5 to 95 %: {fmt(p5)} to {fmt(p95)} t")
        st.caption("Large number: every input at its most likely value. Range: 5 % to 95 % of the Monte Carlo draws. "
                   "Metals are element mass, not a compound.")

        st.markdown("**Three-way check: Ni+Mn+Co leaving the site**")
        tw = result.three_way["table"].dropna(subset=["low", "high"])
        verdict = result.three_way["estimate_vs_measured"]
        if verdict is True:
            st.success("The estimated range and the measured range overlap.")
        elif verdict is False:
            st.warning("The estimated range and the measured range do not overlap. Revisit the release fraction or the facts.")
        else:
            st.info("This case has no measured value to compare with.")
        chart = alt.Chart(tw).mark_bar(height=22, cornerRadius=4).encode(
            x=alt.X("low:Q", title="Tonnes", scale=alt.Scale(zero=True)), x2="high:Q",
            y=alt.Y("basis:N", title=None, sort=["estimate", "measured", "reported"], axis=alt.Axis(labelFontSize=13)),
            color=alt.Color("basis:N", legend=None, scale=alt.Scale(domain=["estimate", "measured", "reported"],
                                                                     range=["#0B5D57", "#B45309", "#55615E"])),
            tooltip=["basis", alt.Tooltip("low:Q", format=".2f"), alt.Tooltip("high:Q", format=".2f"), "source"],
        ).properties(height=alt.Step(38))
        st.altair_chart(chart)
        measured = case.get("measured", {}).get("NiMnCo_t")
        if measured:
            st.caption(f"Measured: {measured.get('label', '')}, {measured['low']:g} to {measured['high']:g} t. {measured.get('source', '')}")

        st.markdown("**What drives the result**")
        outputs = list(result.sensitivity.columns)
        pick = st.selectbox("Output", outputs, index=outputs.index("NiMnCo_t"), format_func=lambda k: LABELS.get(k, k))
        rho = result.sensitivity[pick].sort_values(key=abs, ascending=False).head(8).reset_index()
        rho.columns = ["input", "rank_correlation"]
        rho["input"] = rho["input"].map(lambda k: case["parameters"][k].get("note", k).split(";")[0])
        bars = alt.Chart(rho).mark_bar(color="#0B5D57").encode(
            x=alt.X("rank_correlation:Q", title="Rank correlation with the output", scale=alt.Scale(domain=[-1, 1])),
            y=alt.Y("input:N", sort=None, title=None, axis=alt.Axis(labelLimit=320)),
            tooltip=["input", alt.Tooltip("rank_correlation:Q", format="+.2f")]).properties(height=alt.Step(26))
        st.altair_chart(bars)

    st.markdown("**All outputs**")
    table = result.montecarlo.drop(columns=["output"]).rename(
        columns={"label": "Output", "central": "Central", "p5": "5 %", "p50": "50 %", "p95": "95 %", "top_inputs": "Most influential inputs"})
    st.dataframe(table, hide_index=True, column_config={c: st.column_config.NumberColumn(format="%.2f") for c in ("Central", "5 %", "50 %", "95 %")})
    worst = max(abs(v) for v in result.checks.values())
    if worst < 1e-6:
        st.caption(f"Self-check passed: the carbon balance and the cathode element balance close (largest residual {worst:.1e} t).")
    else:
        st.error(f"Self-check failed: a balance does not close (residual {worst:.3g} t).")

# ----------------------------------------------------------------- 3 plume and deposition
with tab_plume:
    r = result.rates
    cols = st.columns(5)
    cols[0].metric("Main-phase heat release", f"{r['main_phase_heat_release_MW']:,.0f} MW")
    for i, name in enumerate(["PM", "HF", "Ni+Mn+Co", "Li"], start=1):
        cols[i].metric(f"{name} rate", f"{r[name + '_g_s']:,.0f} g/s")
    st.caption("Screening level: a buoyant point source with Briggs plume rise and a Gaussian plume. "
               "It gives orders of magnitude by distance, not concentrations at an address.")

    st.markdown("**Weather scenarios**")

    def scenario_table():
        return pd.DataFrame(case.get("weather_scenarios", []))[["id", "label", "heat_release_mw", "stability", "wind_m_s", "plume_rise"]]

    es = st.data_editor(
        editor_base("scen", scenario_table), key=f"scen_editor_{st.session_state.ver}", hide_index=True, num_rows="fixed",
        disabled=["id"],
        column_config={
            "id": "ID", "label": "Scenario",
            "heat_release_mw": st.column_config.NumberColumn("Heat release (MW)", help="Leave empty to use the main-phase rate", min_value=0.0),
            "stability": st.column_config.SelectboxColumn("Stability class", options=list("ABCDEF"), required=True),
            "wind_m_s": st.column_config.NumberColumn("Wind (m/s)", min_value=0.5, max_value=20.0, required=True),
            "plume_rise": st.column_config.CheckboxColumn("Plume rise"),
        })
    new_sc = []
    for row in es.to_dict("records"):
        hr = row["heat_release_mw"]
        new_sc.append({"id": row["id"], "label": row["label"],
                       "heat_release_mw": None if hr is None or pd.isna(hr) or hr == 0 else float(hr),
                       "stability": row["stability"], "wind_m_s": float(row["wind_m_s"]), "plume_rise": bool(row["plume_rise"])})
    old_sc = [{**s, "heat_release_mw": None if not s.get("heat_release_mw") else float(s["heat_release_mw"]),
               "wind_m_s": float(s["wind_m_s"]), "plume_rise": bool(s.get("plume_rise", True))} for s in case.get("weather_scenarios", [])]
    if new_sc != old_sc:
        candidate = copy.deepcopy(case)
        candidate["weather_scenarios"] = new_sc
        if try_apply(candidate):
            st.rerun()

    c1, c2 = st.columns(2)
    ids = [s["id"] for s in case["weather_scenarios"]]
    sid = c1.selectbox("Scenario to plot", ids, index=min(2, len(ids) - 1),
                       format_func=lambda i: next(s["label"] for s in case["weather_scenarios"] if s["id"] == i))
    pol = c2.selectbox("Pollutant", ["PM", "HF", "Ni+Mn+Co", "Li"])
    pollutants = {"PM": "PM_t", "HF": "HF_t", "Ni+Mn+Co": "NiMnCo_t", "Li": "Li_t"}
    profile, height = centreline_profile(case, result.central, pollutants, sid, pol)
    peak = profile.loc[profile["ug_m3"].idxmax()]
    st.write(f"Effective plume height {height:,.0f} m. Highest ground-level centreline value within 40 km: "
             f"{fmt(float(peak['ug_m3']))} ug/m3 at {peak['distance_km']:.1f} km.")
    shown = profile[profile["ug_m3"] > max(float(peak["ug_m3"]) * 1e-6, 1e-12)]
    if len(shown) > 1:
        line = alt.Chart(shown).mark_line(color="#0B5D57").encode(
            x=alt.X("distance_km:Q", title="Distance downwind (km)"),
            y=alt.Y("ug_m3:Q", title=f"{pol} at ground level (ug/m3)", scale=alt.Scale(type="log")),
            tooltip=[alt.Tooltip("distance_km:Q", format=".1f"), alt.Tooltip("ug_m3:Q", format=".3g")]).properties(height=280)
        st.altair_chart(line)
    else:
        st.info("The plume stays aloft: ground-level values are effectively zero out to 40 km.")

    st.markdown(f"**Ground-level centreline {pol} by scenario (ug/m3)**")
    grid = result.plume[result.plume["pollutant"] == pol].drop(columns=["pollutant"])
    dist_cols = [c for c in grid.columns if c.endswith(" km")]
    st.dataframe(grid.rename(columns={"scenario": "Scenario", "H_m": "Plume height (m)"}), hide_index=True,
                 column_config={c: st.column_config.NumberColumn(format="%.3g") for c in dist_cols})

    with st.expander("Coarse-particle fallout: settling velocity and landing distance"):
        st.dataframe(result.fallout, hide_index=True,
                     column_config={c: st.column_config.NumberColumn(format="%.3g") for c in result.fallout.columns if c not in ("d_um", "density")})
    with st.expander("Soil loading if the emitted Ni+Mn+Co spread evenly over an area"):
        st.dataframe(result.deposition, hide_index=True,
                     column_config={c: st.column_config.NumberColumn(format="%.3g") for c in result.deposition.columns if c not in ("area", "case")})

# ----------------------------------------------------------------- 4 export
with tab_export:
    st.write("Download the current inputs and every result table. The case file can be opened again from the sidebar.")
    cid = case.get("id", "case")
    c1, c2, c3 = st.columns(3)
    c1.download_button("Result tables (Excel)", result.to_excel(), file_name=f"{cid}_results.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    c2.download_button("Result tables (CSV, zipped)", result.to_csv_zip(), file_name=f"{cid}_tables.zip", mime="application/zip")
    c3.download_button("Case file (JSON)", json.dumps(case, indent=2, ensure_ascii=False), file_name=f"{cid}_case.json", mime="application/json")
    st.markdown("**Normalised results**")
    st.dataframe(result.normalised, hide_index=True,
                 column_config={c: st.column_config.NumberColumn(format="%.3g") for c in result.normalised.columns if c not in ("indicator", "unit_of_ratios")})
    st.caption("Ratios are in the unit shown per tonne combusted, per tonne of burned rack mass and per MWh burned.")

# ----------------------------------------------------------------- 5 sources
def secret(name, default=None):
    """A setting from Streamlit secrets, else the environment, else the default."""
    try:
        if name in st.secrets:
            return st.secrets[name]
    except Exception:  # no secrets file at all
        pass
    return os.environ.get(name, default)


CACHE_DIR = ROOT / ".cache"

with tab_sources:
    st.write("Paste links or upload PDFs. Claude reads each document once and proposes values for the fact sheet, "
             "each with a verbatim quote and its location. Code checks that the quote occurs in the document and that "
             "the value is in the quote. You accept or reject every row; accepted rows land on page 1 as 'needs review'.")
    api_key = secret("ANTHROPIC_API_KEY")
    password = secret("APP_PASSWORD")
    cap = float(secret("DAILY_CAP_USD", 2.0))
    enabled = bool(api_key) and bool(password)
    if not enabled:
        st.info("Extraction is off because ANTHROPIC_API_KEY and APP_PASSWORD are not both set in Streamlit secrets. "
                "Pages 1 to 4 work without them.")
    elif not st.session_state.get("authed"):
        import hmac
        pw = st.text_input("Password for extraction", type="password")
        if pw and hmac.compare_digest(pw, str(password)):
            st.session_state.authed = True
            st.rerun()
        elif pw:
            st.error("Wrong password.")
        enabled = False

    if enabled:
        ledger = ex.SpendLedger(CACHE_DIR / "spend.json", cap)
        c1, c2 = st.columns([1, 2])
        model = c1.selectbox("Model", ex.MODELS, help="Haiku costs about a twentieth of Sonnet. Use Sonnet for dense or messy documents.")
        c2.metric("Spent today", f"${ledger.today():.3f}", help=f"Daily cap ${cap:.2f}, set by DAILY_CAP_USD in secrets.")
        urls = st.text_area("Links, one per line", placeholder="https://...")
        pdfs = st.file_uploader("PDF files", type="pdf", accept_multiple_files=True)
        pasted = st.text_area("Or paste text", placeholder="Any text, e.g. a spec sheet copied from a page")
        if st.button("Read sources", type="primary"):
            sources, errors = [], []
            for url in [u.strip() for u in urls.splitlines() if u.strip()]:
                try:
                    sources.append(ex.source_from_url(url))
                except ex.ExtractError as err:
                    errors.append(str(err))
            for f in pdfs or []:
                try:
                    sources.append(ex.source_from_pdf(f.getvalue(), f.name))
                except (ex.ExtractError, Exception) as err:
                    errors.append(f"{f.name}: {err}")
            if pasted.strip():
                try:
                    sources.append(ex.source_from_text(pasted))
                except ex.ExtractError as err:
                    errors.append(str(err))
            for e in errors:
                st.error(e)
            if sources:
                est = sum(ex.estimate_cost(s, model) for s in sources)
                if not ledger.can_spend(est):
                    st.error(f"Not run: this would cost about ${est:.3f} and today's spend is ${ledger.today():.3f} of the ${cap:.2f} cap.")
                else:
                    try:
                        client = ex.make_client(api_key)
                    except ex.ExtractError as err:
                        st.error(str(err))
                        client = None
                    if client is not None:
                        for s in sources:
                            with st.spinner(f"Reading {s.name} ({s.est_tokens:,} tokens, about ${ex.estimate_cost(s, model):.3f})..."):
                                try:
                                    out = ex.extract(s, case["facts"], client, model=model, cache_dir=CACHE_DIR / "extract")
                                except ex.ExtractError as err:
                                    st.error(str(err))
                                    continue
                            if not out.cached:
                                ledger.add(out.cost_usd)
                            st.session_state.setdefault("extractions", []).append(out)
                        st.rerun()

        extractions = st.session_state.get("extractions", [])
        if extractions and st.button("Clear read sources"):
            st.session_state.extractions = []
            st.rerun()
        for i, out in enumerate(extractions):
            n_ok = sum(p.ok for p in out.proposals)
            with st.expander(f"{out.source_name}: {len(out.proposals)} proposals, {n_ok} pass the checks"
                             + (f", ${out.cost_usd:.4f}" if not out.cached else ", from cache")
                             + (", document cut short" if out.truncated else ""), expanded=True):
                st.write(out.summary)
                if out.proposals:
                    rows = pd.DataFrame([{"accept": p.ok, "fact": p.label, "value": p.value, "unit": p.template_unit,
                                          "as written": f"{p.value_text} {p.unit}".strip(), "checks": "; ".join(p.checks),
                                          "quote": p.quote, "where": p.location, "note": p.note} for p in out.proposals])
                    picked = st.data_editor(rows, key=f"props_{i}_{st.session_state.ver}", hide_index=True, num_rows="fixed",
                                            disabled=[c for c in rows.columns if c != "accept"],
                                            column_config={"accept": st.column_config.CheckboxColumn("Accept"),
                                                           "value": st.column_config.TextColumn("Value for the sheet")})
                    if st.button("Add accepted rows to the fact sheet", key=f"apply_{i}"):
                        chosen = [p for p, ok in zip(out.proposals, picked["accept"].tolist()) if ok]
                        if chosen and try_apply(ex.apply_proposals(case, chosen)):
                            bump()
                            st.success(f"{len(chosen)} fact(s) updated on page 1 with status 'needs review'.")
                            st.rerun()
                else:
                    st.write("No listed fact was found in this document.")
                if out.other_findings:
                    st.markdown("**Other quantitative facts in this document**")
                    st.dataframe(pd.DataFrame(out.other_findings), hide_index=True)
                st.caption(f"Model {out.model}; tokens in {out.usage.get('input_tokens', 0):,}, out {out.usage.get('output_tokens', 0):,}.")
