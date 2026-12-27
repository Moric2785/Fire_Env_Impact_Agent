"""Fire Impact Workbench: a Streamlit front end for the fire_impact engine.

Start it with:   streamlit run app.py

Flow: 0 Start (pick a saved event or describe a new one) -> 1 Sources (Claude
searches the web, or you give links and PDFs; Claude reads them and proposes
facts with quotes) -> 2 Fact sheet (you check and confirm) -> 3 to 5 results,
dispersion and export. Pages 2 to 5 never call a model; every number comes
from the engine. Page 1 calls Claude only when these are set in Streamlit
secrets (or the environment):

    ANTHROPIC_API_KEY = "sk-ant-..."
    APP_PASSWORD = "choose a password"
    DAILY_CAP_USD = 2.0          # optional, default 2.0
"""
import copy
import hmac
import json
import math
import os
import re
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

import fire_impact
from fire_impact import LABELS, CaseError, load_case, run_case, templates
from fire_impact import extract as ex
from fire_impact import search as sx
from fire_impact.plume import centreline_profile

ROOT = Path(__file__).parent
CASE_DIR = ROOT / "cases"
CACHE_DIR = ROOT / ".cache"
GREEN, AMBER, GREY = "#0B5D57", "#B45309", "#55615E"

st.set_page_config(page_title="Fire Impact Workbench", layout="wide")


# ----------------------------------------------------------------- helpers
def secret(name, default=None):
    """A setting from Streamlit secrets, else the environment, else the default."""
    try:
        if name in st.secrets:
            return st.secrets[name]
    except Exception:  # no secrets file at all
        pass
    return os.environ.get(name, default)


def set_case(case, name):
    st.session_state.case = case
    st.session_state.saved = copy.deepcopy(case)
    st.session_state.case_name = name
    st.session_state.ver = st.session_state.get("ver", 0) + 1
    st.session_state.extractions = []
    st.session_state.search = None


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
def compute(case_json, n, engine_version):
    """engine_version is part of the cache key, so results from an older engine are never reused after an update."""
    return run_case(case_json, n=n)


def fmt(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "-"
    a = abs(v)
    return f"{v:,.0f}" if a >= 100 else f"{v:,.1f}" if a >= 10 else f"{v:,.2f}" if a >= 0.1 else f"{v:.3g}"


def parse_value(text):
    if text is None or (isinstance(text, float) and math.isnan(text)):
        return None
    text = str(text).strip()
    if text in ("", "None", "nan"):
        return None
    try:
        number = float(text.replace(",", ""))
        return int(number) if number.is_integer() and "." not in text else number
    except ValueError:
        return text


def case_label(path):
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("name", path.name)
    except (OSError, ValueError):
        return path.name


def missing_facts(case):
    """Facts the calculation needs that have no value yet (other empty facts do not block it)."""
    try:
        return templates.missing_facts(case)
    except ValueError:
        return []


# ----------------------------------------------------------------- state and sidebar
case_files = sorted(CASE_DIR.glob("*.json"))
if "case" not in st.session_state:
    first = next((p for p in case_files if "moss" in p.name), case_files[0])
    set_case(load_case(first), first.name)

case = st.session_state.case
tmpl = templates.get(case["template"])
missing = missing_facts(case)
result = saved = None
engine_error = None
if not missing:
    try:
        default_n = int(case.get("monte_carlo", {}).get("n", 50000))
    except (TypeError, ValueError):
        default_n = 50000

PAGES = ["0 Start", "1 Sources", "2 Fact sheet", "3 Assumptions and results", "4 Plume and deposition", "5 Export"]
if "page" not in st.session_state:
    st.session_state.page = PAGES[0]
page = st.session_state.page


def go_to(target):
    st.session_state.page = target


def nav_buttons():
    """Previous and Next at the bottom of every page."""
    st.divider()
    i = PAGES.index(page)
    c1, c2, c3 = st.columns([1, 4, 1])
    if i > 0:
        c1.button("Previous: " + PAGES[i - 1], on_click=go_to, args=(PAGES[i - 1],), key=f"prev_{i}")
    if i < len(PAGES) - 1:
        c3.button("Next: " + PAGES[i + 1], on_click=go_to, args=(PAGES[i + 1],), type="primary", key=f"next_{i}")


def flash():
    """Show a success message left by the previous run (a rerun would otherwise wipe it)."""
    msg = st.session_state.pop("flash", None)
    if msg:
        st.success(msg)


api_key = secret("ANTHROPIC_API_KEY")
password = secret("APP_PASSWORD")
cap = float(secret("DAILY_CAP_USD", 2.0))
configured = bool(api_key) and bool(password)
authed = configured and bool(st.session_state.get("authed"))
ledger = ex.SpendLedger(CACHE_DIR / "spend.json", cap)

with st.sidebar:
    st.radio("Pages", PAGES, key="page", label_visibility="collapsed")
    st.divider()
    st.header(case.get("name", st.session_state.case_name))
    st.caption(f"Template: {tmpl.NAME}")
    n_conf = sum(1 for f in case["facts"] if f.get("status") == "confirmed")
    n_empty = sum(1 for f in case["facts"] if f.get("value") in (None, ""))
    st.write(f"Facts: {len(case['facts'])} listed, {n_conf} confirmed, {n_empty} empty.")
    if missing:
        st.warning("Needed for the calculation but empty: " + ", ".join(missing) + ". Fill them on page 2 or let page 1 find them.")
    elif case["template"] == "material_inventory" and not case.get("materials"):
        st.warning("No material listed yet. On page 2, add at least one material with its mass.")
    st.divider()
    if not missing:
        options = sorted({5000, 20000, 50000, default_n})
        n_draws = st.select_slider("Monte Carlo draws", options=options, value=default_n,
                                   help="Fewer draws recalculate faster; the ranges get slightly noisier.")
    if authed:
        st.metric("Spent today on Claude", f"${ledger.today():.3f}", help=f"Daily cap ${cap:.2f}")
    elif configured:
        st.caption("Searching and reading documents: enter the password on page 0.")
    else:
        st.caption("Searching and reading documents are off (no API key and password in secrets).")

if not missing:
    try:
        result = compute(json.dumps(case, sort_keys=False), n_draws, fire_impact.__version__)
    except CaseError as err:
        engine_error = str(err)
    if result is not None:
        try:      # the event as it was opened, for the "vs opened case" deltas; a new event has no such baseline
            saved = compute(json.dumps(st.session_state.saved, sort_keys=False), n_draws, fire_impact.__version__)
        except CaseError:
            saved = result

st.title("Fire Impact Workbench")
st.caption(page)
flash()


def on_slider(name):
    st.session_state.case["parameters"][name]["mode"] = float(st.session_state[f"s_{name}"])
    bump()


def need_result():
    """Pages 3 to 5 need a calculable case."""
    if result is not None:
        return True
    if engine_error:
        st.error(f"The engine cannot run this case yet: {engine_error}")
    elif missing:
        st.info("This event is not ready to calculate. Missing facts: " + ", ".join(missing)
                + ". Let page 1 find them from documents, or type them on page 2.")
    else:
        st.info("This event is not ready to calculate yet. Check page 2.")
    return False


# ----------------------------------------------------------------- 0 start
if page == PAGES[0]:
    st.write("Pick a saved event, or describe a new one. A new event starts from a template: its assumption ranges and "
             "scenario settings are filled in, its facts are empty until documents are read (page 1) or you type them (page 2).")
    with st.container(border=True):
        st.markdown("**Access to Claude (searching and reading documents)**")
        if not configured:
            st.info("Off: ANTHROPIC_API_KEY and APP_PASSWORD are not both set in Streamlit secrets. Pages 2 to 5 work without them.")
        elif authed:
            a1, a2 = st.columns(2)
            a1.metric("Spent today", f"${ledger.today():.3f}")
            a2.metric("Daily cap", f"${cap:.2f}")
        else:
            pw = st.text_input("Password", type="password", key="pw")
            if pw and hmac.compare_digest(pw, str(password)):
                st.session_state.authed = True
                st.rerun()
            elif pw:
                st.error("Wrong password.")
    left, right = st.columns(2, gap="large")
    with left:
        st.markdown("**Saved events**")
        labels = {p.name: case_label(p) for p in case_files}
        picked = st.selectbox("Event", [p.name for p in case_files], format_func=lambda n: labels[n],
                              index=[p.name for p in case_files].index(st.session_state.case_name)
                              if st.session_state.case_name in labels else 0)
        if st.button("Open this event", type="primary"):
            set_case(load_case(CASE_DIR / picked), picked)
            st.rerun()
        upload = st.file_uploader("Or open a case file (JSON) saved from page 5", type="json")
        if upload is not None and st.session_state.get("upload_id") != upload.file_id:
            st.session_state.upload_id = upload.file_id
            try:
                set_case(load_case(upload.getvalue().decode("utf-8")), upload.name)
                st.rerun()
            except (CaseError, ValueError) as err:
                st.error(f"Could not open {upload.name}: {err}")
        if st.button("Reset the current event to how it was opened"):
            set_case(copy.deepcopy(st.session_state.saved), st.session_state.case_name)
            st.rerun()
    with right:
        st.markdown("**New event**")
        with st.form("new_event"):
            name = st.text_input("Event name, date and place", placeholder="Gateway Energy Storage fire, Otay Mesa, California, 15 May 2024")
            tid = st.selectbox("Template", list(templates.TEMPLATES), format_func=lambda t: templates.TEMPLATES[t].NAME,
                               help="Lithium-ion storage: element balance from the cell chemistry. Listed materials: "
                                    "emission factors per material (chemical plant, warehouse, vehicle fires).")
            if st.form_submit_button("Create"):
                if not name.strip():
                    st.error("Give the event a name.")
                else:
                    event_id = re.sub(r"[^A-Za-z0-9]+", "_", name.strip())[:40].strip("_").upper() or "EVENT"
                    set_case(templates.new_case(tid, name.strip(), event_id), f"{event_id}.json")
                    st.rerun()
        st.caption("Next: page 1 to search the web and read documents, or page 2 to type the facts.")
    nav_buttons()

# ----------------------------------------------------------------- 1 sources
elif page == PAGES[1]:
    st.write("Three ways in: let Claude **search the web** for documents about this event; **paste links**; **upload PDFs** "
             "or text. Claude then reads each document once and proposes values for the fact sheet, each with a verbatim "
             "quote and location. Code checks that the quote occurs in the document and that the value is in the quote. "
             "You accept or reject every row; accepted rows go to page 2 as 'needs review'.")
    enabled = authed
    if not configured:
        st.info("Searching and reading are off because ANTHROPIC_API_KEY and APP_PASSWORD are not both set in Streamlit secrets.")
    elif not authed:
        st.warning("Enter the password on page 0 first.")
        st.button("Go to page 0", on_click=go_to, args=(PAGES[0],))

    if enabled:
        c1, c2 = st.columns([1, 2])
        model = c1.selectbox("Model", ex.MODELS, help="Haiku costs about a twentieth of Sonnet. Use Sonnet for dense or messy documents.")
        c2.metric("Spent today", f"${ledger.today():.3f}", help=f"Daily cap ${cap:.2f}, set by DAILY_CAP_USD in secrets.")
        client = None
        try:
            client = ex.make_client(api_key)
        except ex.ExtractError as err:
            st.error(str(err))

        # --- web search
        st.markdown("**A. Search the web**")
        s1, s2 = st.columns([3, 1])
        query = s1.text_input("Event to search for", value=case.get("name", ""))
        max_searches = s2.number_input("Searches at most", 2, 15, 8)
        hint = st.text_input("What the study needs (edit or clear)", value=getattr(tmpl, "SEARCH_HINT", ""),
                             help="Sent to the model with the event name to steer the searches.")
        est = sx.estimate_search_cost(model, max_searches)
        if st.button(f"Search (about ${est:.2f} at most)", disabled=client is None):
            if not ledger.can_spend(est):
                st.error(f"Not run: today's spend ${ledger.today():.3f} plus about ${est:.2f} would pass the ${cap:.2f} cap.")
            else:
                with st.spinner("Searching..."):
                    try:
                        outcome = sx.find_sources(query, client, model=model, max_searches=int(max_searches), extra_hint=hint)
                    except RuntimeError as err:
                        st.error(str(err))
                        outcome = None
                if outcome is not None:
                    ledger.add(outcome.cost_usd)
                    st.session_state.search = outcome
                    st.rerun()
        outcome = st.session_state.get("search")
        if outcome is not None:
            st.caption(f"{outcome.n_searches} searches, ${outcome.cost_usd:.3f}. Queries: " + "; ".join(q for q in outcome.queries_run if q))
            if outcome.summary:
                st.write(outcome.summary)
            all_cand = st.checkbox("Select all documents", key="cand_all")
            cand = pd.DataFrame([{"read": True if all_cand else (c.picked_by_model and c.priority <= 2), "priority": c.priority,
                                  "type": c.type, "title": c.title, "publisher": c.publisher, "date": c.date or c.page_age,
                                  "why": c.why, "url": c.url} for c in outcome.candidates])
            picked_df = st.data_editor(cand, key=f"cand_{st.session_state.ver}_{int(all_cand)}", hide_index=True, num_rows="fixed",
                                       disabled=[c for c in cand.columns if c != "read"],
                                       column_config={"read": st.column_config.CheckboxColumn("Read"),
                                                      "url": st.column_config.LinkColumn("Link")})
            chosen_urls = picked_df.loc[picked_df["read"], "url"].tolist()
            st.caption(f"{len(chosen_urls)} document(s) ticked. Reading them is step B below; they are added to the links box.")
        else:
            chosen_urls = []

        # --- links, PDFs, text
        st.markdown("**B. Read documents**")
        urls = st.text_area("Links, one per line", value="\n".join(chosen_urls), placeholder="https://...")
        pdfs = st.file_uploader("PDF files", type="pdf", accept_multiple_files=True)
        pasted = st.text_area("Or paste text", placeholder="Any text, e.g. a spec sheet copied from a page")
        if not case["facts"]:
            st.warning("The fact sheet has no entries yet, so there is nothing to look for. Add facts on page 2 first.")
        if st.button("Read sources", type="primary", disabled=client is None or not case["facts"]):
            sources, errors = [], []
            for url in [u.strip() for u in urls.splitlines() if u.strip()]:
                try:
                    sources.append(ex.source_from_url(url))
                except ex.ExtractError as err:
                    if client is None or not ledger.can_spend(ex.fetch_cost_estimate(model)):
                        errors.append(str(err))
                        continue
                    with st.spinner(f"Direct fetch refused; fetching {url} through Claude..."):
                        try:
                            src = ex.source_from_url_via_model(url, client, model=model)
                            ledger.add(ex.fetch_cost_estimate(model) / 4)
                            sources.append(src)
                        except ex.ExtractError as err2:
                            errors.append(f"{err}\nThen: {err2}")
            for f in pdfs or []:
                try:
                    sources.append(ex.source_from_pdf(f.getvalue(), f.name))
                except Exception as err:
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
        if extractions:
            st.markdown("**C. What the documents say**")
            everything = [p for out in extractions for p in out.proposals]
            passing = [p for p in everything if p.ok]
            st.write(f"{len(extractions)} document(s) read: {len(everything)} facts found, {len(passing)} pass the checks "
                     "(quote found in the document, value in the quote). Facts the template does not list are added as new rows.")
            g1, g2, g3 = st.columns([2, 2, 1])
            with_failed = g2.checkbox("Also add rows that failed a check", key="add_failed",
                                      help="A failed check means the quote or the value could not be found in the document text.")
            if g1.button(f"Add all {len(everything) if with_failed else len(passing)} to the fact sheet", type="primary"):
                kept, skipped = ex.merge_proposals(everything if with_failed else passing)
                if kept:
                    st.session_state.case = ex.apply_proposals(case, kept)
                    bump()
                    st.session_state.flash = (f"{len(kept)} fact(s) written to the fact sheet (page 2) with status 'needs review'."
                                              + (f" {len(skipped)} further value(s) for facts already filled were left out; "
                                                 "compare them in the tables on page 1." if skipped else ""))
                    st.rerun()
                else:
                    st.warning("Nothing to add.")
            if g3.button("Clear"):
                st.session_state.extractions = []
                st.rerun()
        for i, out in enumerate(extractions):
            n_ok = sum(p.ok for p in out.proposals)
            with st.expander(f"{out.source_name}: {len(out.proposals)} facts, {n_ok} pass the checks"
                             + (f", ${out.cost_usd:.4f}" if not out.cached else ", from cache")
                             + (", document cut short" if out.truncated else ""), expanded=True):
                st.write(out.summary)
                if out.proposals:
                    all_rows = st.checkbox("Select all rows", key=f"all_{i}")
                    rows = pd.DataFrame([{"accept": True if all_rows else p.ok, "fact": p.label,
                                          "goes to": "new row" if p.new else "listed fact",
                                          "value": f"{p.value:,.6g}" if isinstance(p.value, (int, float)) else str(p.value),
                                          "unit": p.template_unit,
                                          "as written": f"{p.value_text} {p.unit}".strip(), "checks": "; ".join(p.checks),
                                          "quote": p.quote, "where": p.location, "note": p.note} for p in out.proposals])
                    picked = st.data_editor(rows, key=f"props_{i}_{st.session_state.ver}_{int(all_rows)}", hide_index=True, num_rows="fixed",
                                            disabled=[c for c in rows.columns if c != "accept"],
                                            column_config={"accept": st.column_config.CheckboxColumn("Accept"),
                                                           "value": st.column_config.TextColumn("Value for the sheet")})
                    if st.button("Add ticked rows to the fact sheet", key=f"apply_{i}"):
                        chosen = [p for p, ok in zip(out.proposals, picked["accept"].tolist()) if ok]
                        kept, skipped = ex.merge_proposals(chosen)
                        if kept:
                            st.session_state.case = ex.apply_proposals(case, kept)
                            bump()
                            st.session_state.flash = (f"{len(kept)} fact(s) from {out.source_name} written to the fact sheet "
                                                      f"(page 2) with status 'needs review': " + ", ".join(p.label for p in kept))
                            st.rerun()
                        else:
                            st.warning("No row is ticked.")
                else:
                    st.write("No quantitative fact about the event was found in this document.")
                st.caption(f"Model {out.model}; tokens in {out.usage.get('input_tokens', 0):,}, out {out.usage.get('output_tokens', 0):,}.")
    nav_buttons()

# ----------------------------------------------------------------- 2 fact sheet
elif page == PAGES[2]:
    facts = case["facts"]
    n_review = sum(1 for f in facts if f.get("status") != "confirmed")
    st.write(f"{len(facts)} facts, {len(facts) - n_review} confirmed, {n_review} to review or fill. "
             "Edit a value, its basis or its status directly in the table. Add a row for a fact the template does not list.")

    def facts_table():
        df = pd.DataFrame(facts, columns=["key", "label", "value", "unit", "basis", "source", "status"])
        df["value"] = ["" if f.get("value") is None else str(f["value"]) for f in facts]
        return df

    edited = st.data_editor(
        editor_base("facts", facts_table), key=f"facts_editor_{st.session_state.ver}", hide_index=True, num_rows="dynamic",
        column_config={
            "key": st.column_config.TextColumn("Key", help="Name the engine uses; letters, digits and underscores"),
            "label": "Fact", "value": "Value", "unit": "Unit", "source": "Source",
            "basis": st.column_config.SelectboxColumn("Basis", options=["reported", "measured", "estimated"], required=True),
            "status": st.column_config.SelectboxColumn("Status", options=["confirmed", "needs review"], required=True),
        })
    new_facts = []
    for row in edited.to_dict("records"):
        key = str(row.get("key") or "").strip()
        if not key:
            continue
        new_facts.append({"key": key, "label": row.get("label") or key, "value": parse_value(row.get("value")),
                          "unit": row.get("unit") or "", "basis": row.get("basis") or "reported",
                          "source": row.get("source") or "", "status": row.get("status") or "needs review"})
    if new_facts != facts:
        candidate = copy.deepcopy(case)
        candidate["facts"] = new_facts
        if missing_facts(candidate) or try_apply(candidate):
            st.session_state.case = candidate
            st.rerun()

    if result is not None:
        st.markdown("**What follows from the facts**")
        cols = st.columns(max(len(tmpl.SITE_DISPLAY), 1))
        for i, (key, label, pattern) in enumerate(tmpl.SITE_DISPLAY):
            if key in result.site:
                cols[i].metric(label, pattern.format(result.site[key]))

    if case["template"] == "material_inventory":
        st.markdown("**Materials that burned**")
        st.caption("Mass in tonnes may be a number or an expression over fact keys and parameter names, e.g. "
                   "`product_volume_m3 * density_oil`. Emission factors are kg pollutant per kg burned; "
                   "`carbon_balance` for CO2 needs a carbon fraction.")

        def materials_table():
            rows = []
            for m in case.get("materials", []):
                rows.append({"name": m["name"], "group": m.get("group", "all"), "mass_t": str(m["mass_t"]),
                             "burned_fraction": float(m.get("burned_fraction", 1.0)),
                             **{f"EF_{p}": str(m["ef"].get(p, "")) for p in ("CO2", "CO", "PM", "VOC", "NOx")},
                             "carbon_fraction": "" if m.get("carbon_fraction") is None else str(m["carbon_fraction"]),
                             "basis": m.get("basis", "")})
            return pd.DataFrame(rows, columns=["name", "group", "mass_t", "burned_fraction", "EF_CO2", "EF_CO", "EF_PM",
                                               "EF_VOC", "EF_NOx", "carbon_fraction", "basis"])

        em = st.data_editor(editor_base("mats", materials_table), key=f"mats_editor_{st.session_state.ver}", hide_index=True,
                            num_rows="dynamic",
                            column_config={"burned_fraction": st.column_config.NumberColumn("Burned fraction", min_value=0.0, max_value=1.0)})
        if not case.get("materials"):
            st.info("To calculate, add at least one material: pick a factor set, pick the fact that holds its quantity (a mass, or a "
                    "volume for liquids) and press Add. One row with the whole product quantity is enough for a first estimate.")
        lib = case.get("ef_library", {})
        lib_names = [k for k in lib if k != "note"]
        qty_facts = [f for f in case["facts"] if f.get("unit") in ("t", "kg", "m3") and isinstance(f.get("value"), (int, float))]
        OTHER = "Type a number of tonnes or an expression"
        a1, a2, a3, a4 = st.columns([3, 3, 1, 1])
        pick_lib = a1.selectbox("Factor set", lib_names) if lib_names else None
        qty_pick = a2.selectbox("Quantity", [f["key"] for f in qty_facts] + [OTHER],
                                format_func=lambda k: k if k == OTHER else next(
                                    f"{f.get('label', k)}: {f['value']:,.4g} {f['unit']}" for f in qty_facts if f["key"] == k))
        burned = a3.number_input("Burned fraction", 0.0, 1.0, 1.0, step=0.05,
                                 help="Share of the quantity that burned. 1 if the fact is already the burned amount.")
        mass_expr = st.text_input("Mass in tonnes", value="0", help="Examples: 120, product_mass_t, n_containers * container_mass_kg / 1000") \
            if qty_pick == OTHER else None
        a4.write("")
        if lib_names and a4.button("Add", type="primary"):
            entry = lib[pick_lib]
            candidate = copy.deepcopy(case)
            problem = None
            if qty_pick == OTHER:
                mass_value = parse_value(mass_expr)
                mass_value = 0.0 if mass_value is None else mass_value
            else:
                fact_row = next(f for f in qty_facts if f["key"] == qty_pick)
                if fact_row["unit"] == "t":
                    mass_value = qty_pick
                elif fact_row["unit"] == "kg":
                    mass_value = f"{qty_pick} / 1000"
                elif "density_t_m3" not in entry:
                    problem = f"'{pick_lib}' has no density, so a volume cannot be turned into a mass. Pick a liquid factor set or a mass."
                else:
                    lo, mode_, hi = entry["density_t_m3"]
                    dens = "density_" + re.sub(r"[^a-z0-9]+", "_", pick_lib.lower()).strip("_")[:24]
                    candidate.setdefault("parameters", {})[dens] = {
                        "label": f"Density of {pick_lib.split(',')[0].lower()} (t/m3)", "low": lo, "mode": mode_, "high": hi,
                        "unit": "t/m3", "note": "Typical range; replace with the product's data sheet"}
                    mass_value = f"{qty_pick} * {dens}"
            if problem:
                st.error(problem)
            else:
                taken = {m["name"] for m in candidate.get("materials", [])}
                name_new, n_ = pick_lib.split(",")[0], 2
                while name_new in taken:
                    name_new, n_ = f"{pick_lib.split(',')[0]} {n_}", n_ + 1
                new_m = {"name": name_new, "group": "all", "mass_t": mass_value, "burned_fraction": float(burned),
                         "ef": dict(entry["ef"]), "basis": entry.get("basis", "")}
                if "carbon_fraction" in entry:
                    new_m["carbon_fraction"] = entry["carbon_fraction"]
                candidate.setdefault("materials", []).append(new_m)
                if try_apply(candidate):
                    bump()
                    st.session_state.flash = f"Material '{name_new}' added. Page 3 now shows the emissions."
                    st.rerun()
        new_mats = []
        for row in em.to_dict("records"):
            if not str(row.get("name") or "").strip():
                continue
            m = {"name": str(row["name"]).strip(), "group": str(row.get("group") or "all"),
                 "mass_t": parse_value(row.get("mass_t")) if parse_value(row.get("mass_t")) is not None else 0.0,
                 "burned_fraction": float(row.get("burned_fraction") if row.get("burned_fraction") is not None else 1.0),
                 "ef": {p: (parse_value(row.get(f"EF_{p}")) if parse_value(row.get(f"EF_{p}")) is not None else 0.0)
                        for p in ("CO2", "CO", "PM", "VOC", "NOx")},
                 "basis": str(row.get("basis") or "")}
            cf = parse_value(row.get("carbon_fraction"))
            if cf is not None:
                m["carbon_fraction"] = cf
            new_mats.append(m)
        old_mats = [{k: v for k, v in m.items() if k in ("name", "group", "mass_t", "burned_fraction", "ef", "basis", "carbon_fraction")}
                    for m in case.get("materials", [])]
        for m in old_mats:
            m.setdefault("group", "all"); m.setdefault("burned_fraction", 1.0); m.setdefault("basis", "")
        if new_mats != old_mats:
            candidate = copy.deepcopy(case)
            for m_new, m_old in zip(new_mats, case.get("materials", [])):
                if m_new["name"] == m_old["name"]:
                    for k, v in m_old.items():
                        m_new.setdefault(k, v)
            candidate["materials"] = new_mats
            if try_apply(candidate):
                st.rerun()

        st.markdown("**Fire phases**")
        st.caption("Leave empty for one fire. For several fires, the split rules in the case file share each material group "
                   "between phases (by trailer count, or in proportion to a reported quantity).")

        def phases_table():
            rows = []
            for ph in case.get("phases", []):
                rows.append({"id": ph["id"], "label": ph.get("label", ""), "n_trailers": ph.get("n_trailers"),
                             "burn_hours": ph.get("burn_hours"),
                             **{f"reported_{k}": v for k, v in ph.get("reported", {}).items()}, "note": ph.get("note", "")})
            cols = ["id", "label", "n_trailers", "burn_hours"] + sorted({c for r in rows for c in r if c.startswith("reported_")}) + ["note"]
            return pd.DataFrame(rows, columns=cols)

        ph_df = st.data_editor(editor_base("phases", phases_table), key=f"phases_editor_{st.session_state.ver}", hide_index=True,
                               num_rows="dynamic")
        new_ph = []
        for row in ph_df.to_dict("records"):
            if not str(row.get("id") or "").strip():
                continue
            reported = {c[len("reported_"):]: float(row[c]) for c in row if c.startswith("reported_")
                        and row[c] is not None and not pd.isna(row[c])}
            entry = {"id": str(row["id"]).strip(), "label": str(row.get("label") or ""),
                     "n_trailers": None if row.get("n_trailers") is None or pd.isna(row["n_trailers"]) else float(row["n_trailers"]),
                     "burn_hours": None if row.get("burn_hours") is None or pd.isna(row["burn_hours"]) else float(row["burn_hours"]),
                     "reported": reported, "note": str(row.get("note") or "")}
            new_ph.append(entry)
        old_ph = [{"id": p["id"], "label": p.get("label", ""), "n_trailers": None if p.get("n_trailers") is None else float(p["n_trailers"]),
                   "burn_hours": None if p.get("burn_hours") is None else float(p["burn_hours"]),
                   "reported": {k: float(v) for k, v in p.get("reported", {}).items()}, "note": p.get("note", "")}
                  for p in case.get("phases", [])]
        if new_ph != old_ph:
            candidate = copy.deepcopy(case)
            candidate["phases"] = new_ph
            if candidate.get("event", {}).get("phase") not in {p["id"] for p in new_ph}:
                candidate["event"].pop("phase", None)
            if try_apply(candidate):
                st.rerun()

    with st.expander("Assumption ranges (low, most likely, high) for all inputs"):
        st.write("Each uncertain input is a triangular distribution. The sliders on page 3 move the most likely value.")

        def par_table():
            return pd.DataFrame([{"parameter": k, "label": p.get("label", ""), "low": p["low"], "mode": p["mode"], "high": p["high"],
                                  "unit": p.get("unit", ""), "note": p.get("note", "")} for k, p in case.get("parameters", {}).items()],
                                columns=["parameter", "label", "low", "mode", "high", "unit", "note"])

        ep = st.data_editor(
            editor_base("pars", par_table), key=f"pars_editor_{st.session_state.ver}", hide_index=True,
            num_rows="dynamic" if case["template"] == "material_inventory" else "fixed",
            disabled=["unit"] if case["template"] != "material_inventory" else [],
            column_config={"parameter": "Input", "label": "Shown as", "low": st.column_config.NumberColumn("Low", format="%.4g"),
                           "mode": st.column_config.NumberColumn("Most likely", format="%.4g"),
                           "high": st.column_config.NumberColumn("High", format="%.4g"), "unit": "Unit", "note": "Basis"})
        candidate = copy.deepcopy(case)
        new_pars = {}
        for row in ep.to_dict("records"):
            name = str(row.get("parameter") or "").strip()
            if not name:
                continue
            old = case.get("parameters", {}).get(name, {})
            vals = {c: (float(row[c]) if row.get(c) is not None and not pd.isna(row[c]) else old.get(c, 0.0)) for c in ("low", "mode", "high")}
            new_pars[name] = {**old, **vals, "unit": row.get("unit") or old.get("unit", ""), "note": row.get("note") or old.get("note", "")}
            if row.get("label"):
                new_pars[name]["label"] = row["label"]
        if new_pars != case.get("parameters", {}):
            candidate["parameters"] = new_pars
            if try_apply(candidate):
                st.rerun()

    with st.expander("Event settings for the dispersion screening"):
        ev = case["event"]
        e1, e2, e3, e4 = st.columns(4)
        phases = case.get("phases", [])
        if phases:
            ids = [p["id"] for p in phases]
            cur = ev.get("phase") if ev.get("phase") in ids else ids[0]
            phase_pick = e1.selectbox("Fire phase to screen", ids, index=ids.index(cur),
                                      format_func=lambda i: next(p.get("label", i) for p in phases if p["id"] == i))
            hours = next((p.get("burn_hours") for p in phases if p["id"] == phase_pick), None)
            e2.write(f"Burning time: {hours} h (from the phase table)")
            fraction = None
        else:
            phase_pick = None
            hours = e1.number_input("Main phase, hours", 0.1, 500.0, float(ev.get("main_phase_hours", 12.0)))
            fraction = e2.number_input("Share of emissions in the main phase", 0.0, 1.0, float(ev.get("main_phase_fraction", 1.0)))
        height = e3.number_input("Source height (m)", 0.0, 500.0, float(ev.get("source_height_m", 0.0)))
        temp = e4.number_input("Ambient temperature (K)", 230.0, 330.0, float(ev.get("ambient_temp_k", 288.0)))
        new_ev = dict(ev)
        if phase_pick:
            new_ev["phase"] = phase_pick
        else:
            new_ev["main_phase_hours"], new_ev["main_phase_fraction"] = float(hours), float(fraction)
        new_ev["source_height_m"], new_ev["ambient_temp_k"] = float(height), float(temp)
        if new_ev != ev:
            candidate = copy.deepcopy(case)
            candidate["event"] = new_ev
            if missing or try_apply(candidate):
                st.session_state.case = candidate
                st.rerun()

    nav_buttons()

# ----------------------------------------------------------------- 3 assumptions and results
elif page == PAGES[3]:
    if need_result():
        groups = tmpl.SLIDER_GROUPS or {"All inputs": {k: p.get("label") or k for k, p in case.get("parameters", {}).items()}}
        left, right = st.columns([1, 2], gap="large")
        with left:
            st.markdown("**Assumptions**")
            st.caption("Move a slider and every result updates. The slider sets the most likely value; "
                       "its ends are the low and high of the range.")
            for group, items in groups.items():
                st.markdown(f"*{group}*")
                for name, label in items.items():
                    if name not in case["parameters"]:
                        continue
                    p = case["parameters"][name]
                    span = p["high"] - p["low"]
                    if span <= 0:
                        st.write(f"{label}: fixed at {p['mode']:g}")
                        continue
                    step = 10 ** math.floor(math.log10(span / 100))
                    decimals = max(0, -int(math.floor(math.log10(step))))
                    st.session_state[f"s_{name}"] = float(p["mode"])
                    st.slider(label, min_value=float(p["low"]), max_value=float(p["high"]), step=step,
                              format=f"%.{decimals}f", key=f"s_{name}", help=p.get("note"), on_change=on_slider, args=(name,))
        with right:
            st.markdown("**Emissions to air**")
            keys = [k for k in result.headline if k in result.central]
            cols = st.columns(3)
            for i, key in enumerate(keys):
                central, p5, p95 = result.range_of(key)
                base = saved.central.get(key, central)
                delta = None if abs(central - base) < 1e-9 * max(1.0, abs(base)) else f"{central - base:+,.1f} t vs opened case"
                with cols[i % 3]:
                    st.metric(LABELS.get(key, key).replace(" (t)", ""), f"{fmt(central)} t", delta=delta, delta_color="off", border=True)
                    st.caption(f"5 to 95 %: {fmt(p5)} to {fmt(p95)} t")
            st.caption("Large number: every input at its most likely value. Range: 5 % to 95 % of the Monte Carlo draws.")

            if not result.phases.empty:
                st.markdown("**By fire phase**")
                ph = result.phases.copy()
                show = ["label", "burn_hours", "combusted_t"] + [c for c in ("CO2_t", "CO_t", "PM_t", "VOC_t", "NOx_t") if c in ph.columns]
                names = {"label": "Phase", "burn_hours": "Hours", "combusted_t": "Burned (t)", "CO2_t": "CO2 (t)", "CO_t": "CO (t)",
                         "PM_t": "PM (t)", "VOC_t": "VOC (t)", "NOx_t": "NOx (t)"}
                st.dataframe(ph[show].rename(columns=names), hide_index=True,
                             column_config={names[c]: st.column_config.NumberColumn(format="%.2f") for c in show[1:]})

            st.markdown("**Three-way check: estimate against measured and reported values**")
            cmp = result.comparisons
            if cmp.empty:
                st.info("This case has no measured or reported value to compare with.")
            else:
                rows = []
                for _, r in cmp.iterrows():
                    rows.append({"output": r["label"], "basis": "estimate", "low": r["estimate_p5"], "high": r["estimate_p95"]})
                    if pd.notna(r["measured_low"]):
                        rows.append({"output": r["label"], "basis": "measured", "low": r["measured_low"], "high": r["measured_high"]})
                    if pd.notna(r["reported_low"]):
                        lo, hi = r["reported_low"], r["reported_high"]
                        rows.append({"output": r["label"], "basis": "reported", "low": lo * 0.98 if lo == hi else lo, "high": hi})
                tw = pd.DataFrame(rows)
                chart = alt.Chart(tw).mark_bar(cornerRadius=3).encode(
                    x=alt.X("low:Q", title="Tonnes", scale=alt.Scale(zero=True)), x2="high:Q",
                    y=alt.Y("basis:N", title=None, sort=["estimate", "measured", "reported"]),
                    color=alt.Color("basis:N", legend=None, scale=alt.Scale(domain=["estimate", "measured", "reported"], range=[GREEN, AMBER, GREY])),
                    row=alt.Row("output:N", title=None, header=alt.Header(labelAngle=0, labelAlign="left")),
                    tooltip=["output", "basis", alt.Tooltip("low:Q", format=".3g"), alt.Tooltip("high:Q", format=".3g")],
                ).properties(height=alt.Step(22)).resolve_scale(x="independent")
                st.altair_chart(chart)
                for _, r in cmp.iterrows():
                    parts = []
                    if pd.notna(r["measured_low"]):
                        parts.append("overlaps the measured range" if r["agrees_with_measured"] else "does not overlap the measured range")
                    if pd.notna(r["reported_low"]):
                        parts.append(f"{r['estimate_over_reported']:.2f} times the reported value"
                                     + ("" if r["agrees_with_reported"] else " (outside the 5 to 95 % range)"))
                    st.caption(f"{r['label']}: " + "; ".join(parts) + ".")

            st.markdown("**What drives the result**")
            outputs = list(result.sensitivity.columns)
            pick = st.selectbox("Output", outputs, index=outputs.index(keys[0]) if keys and keys[0] in outputs else 0,
                                format_func=lambda k: LABELS.get(k, k))
            rho = result.sensitivity[pick].sort_values(key=abs, ascending=False).head(8).reset_index()
            rho.columns = ["input", "rank_correlation"]
            rho["input"] = rho["input"].map(lambda k: case["parameters"][k].get("label") or case["parameters"][k].get("note", k).split(";")[0][:70])
            bars = alt.Chart(rho).mark_bar(color=GREEN).encode(
                x=alt.X("rank_correlation:Q", title="Rank correlation with the output", scale=alt.Scale(domain=[-1, 1])),
                y=alt.Y("input:N", sort=None, title=None, axis=alt.Axis(labelLimit=320)),
                tooltip=["input", alt.Tooltip("rank_correlation:Q", format="+.2f")]).properties(height=alt.Step(26))
            st.altair_chart(bars)

        st.markdown("**All outputs**")
        table = result.montecarlo.drop(columns=["output"]).rename(
            columns={"label": "Output", "central": "Central", "p5": "5 %", "p50": "50 %", "p95": "95 %", "top_inputs": "Most influential inputs"})
        st.dataframe(table, hide_index=True, column_config={c: st.column_config.NumberColumn(format="%.3g") for c in ("Central", "5 %", "50 %", "95 %")})
        if case["template"] == "material_inventory":
            st.markdown("**By material**")
            st.dataframe(result.inventory.reset_index(names="material"), hide_index=True,
                         column_config={c: st.column_config.NumberColumn(format="%.3g") for c in result.inventory.columns})
        worst = max(abs(v) for v in result.checks.values())
        if worst < 1e-6:
            st.caption(f"Self-check passed: the element balances close (largest residual {worst:.1e} t).")
        else:
            st.error(f"Self-check failed: a balance does not close (residual {worst:.3g} t).")

    nav_buttons()

# ----------------------------------------------------------------- 4 plume and deposition
elif page == PAGES[4]:
    if need_result():
        r = result.rates
        rate_names = [k[:-4] for k in r if k.endswith("_g_s")]
        cols = st.columns(min(5, len(rate_names) + 1))
        cols[0].metric("Main-phase heat release", f"{r['main_phase_heat_release_MW']:,.0f} MW")
        for i, name in enumerate(rate_names[:4], start=1):
            cols[i].metric(f"{name} rate", f"{r[name + '_g_s']:,.0f} g/s")
        st.caption("Screening level: a buoyant point source with Briggs plume rise and a Gaussian plume. "
                   "It gives orders of magnitude by distance, not concentrations at an address.")

        st.markdown("**Weather scenarios**")

        def scenario_table():
            df = pd.DataFrame(case.get("weather_scenarios", []))
            for c in ("heat_release_mw", "plume_rise", "source_height_m"):
                if c not in df.columns:
                    df[c] = None
            df["plume_rise"] = df["plume_rise"].map(lambda v: True if v is None or pd.isna(v) else bool(v))
            return df[["id", "label", "heat_release_mw", "stability", "wind_m_s", "plume_rise", "source_height_m"]]

        es = st.data_editor(
            editor_base("scen", scenario_table), key=f"scen_editor_{st.session_state.ver}", hide_index=True, num_rows="dynamic",
            column_config={
                "id": "ID", "label": "Scenario",
                "heat_release_mw": st.column_config.NumberColumn("Heat release (MW)", help="Leave empty to use the main-phase rate", min_value=0.0),
                "stability": st.column_config.SelectboxColumn("Stability class", options=list("ABCDEF"), required=True),
                "wind_m_s": st.column_config.NumberColumn("Wind (m/s)", min_value=0.5, max_value=20.0, required=True),
                "plume_rise": st.column_config.CheckboxColumn("Plume rise"),
                "source_height_m": st.column_config.NumberColumn("Source height (m)", help="Leave empty to use the event's value", min_value=0.0),
            })
        new_sc = []
        for row in es.to_dict("records"):
            if not str(row.get("id") or "").strip():
                continue
            hr, sh = row.get("heat_release_mw"), row.get("source_height_m")
            entry = {"id": str(row["id"]), "label": str(row.get("label") or row["id"]),
                     "heat_release_mw": None if hr is None or pd.isna(hr) or hr == 0 else float(hr),
                     "stability": row["stability"], "wind_m_s": float(row["wind_m_s"]), "plume_rise": bool(row["plume_rise"])}
            if sh is not None and not pd.isna(sh):
                entry["source_height_m"] = float(sh)
            new_sc.append(entry)
        old_sc = []
        for s_ in case.get("weather_scenarios", []):
            entry = {"id": str(s_["id"]), "label": str(s_.get("label", s_["id"])),
                     "heat_release_mw": None if not s_.get("heat_release_mw") else float(s_["heat_release_mw"]),
                     "stability": s_["stability"], "wind_m_s": float(s_["wind_m_s"]), "plume_rise": bool(s_.get("plume_rise", True))}
            if s_.get("source_height_m") is not None:
                entry["source_height_m"] = float(s_["source_height_m"])
            old_sc.append(entry)
        if new_sc != old_sc:
            candidate = copy.deepcopy(case)
            candidate["weather_scenarios"] = new_sc
            if try_apply(candidate):
                st.rerun()

        if case.get("weather_scenarios"):
            c1, c2 = st.columns(2)
            ids = [s_["id"] for s_ in case["weather_scenarios"]]
            sid = c1.selectbox("Scenario to plot", ids, index=min(2, len(ids) - 1),
                               format_func=lambda i: next(s_["label"] for s_ in case["weather_scenarios"] if s_["id"] == i))
            pol = c2.selectbox("Pollutant", rate_names)
            plume_case = {**case, "event": {**case["event"]}}
            if case["event"].get("phase") and not result.phases.empty:
                row = result.phases.set_index("phase").loc[case["event"]["phase"]]
                plume_case["event"]["main_phase_hours"] = float(row["burn_hours"])
                shares = {c: float(row[c]) / result.central[c] for c in result.phases.columns if c in result.central and result.central[c]}
                shares["heat_total_GJ"] = shares.get("CO2_t", 1.0)
                plume_case["event"]["_shares"] = shares
            profile, height = centreline_profile(plume_case, result.central, result.pollutants, sid, pol)
            peak = profile.loc[profile["ug_m3"].idxmax()]
            st.write(f"Effective plume height {height:,.0f} m. Highest ground-level centreline value within 40 km: "
                     f"{fmt(float(peak['ug_m3']))} ug/m3 at {peak['distance_km']:.1f} km.")
            shown = profile[profile["ug_m3"] > max(float(peak["ug_m3"]) * 1e-6, 1e-12)]
            if len(shown) > 1:
                line = alt.Chart(shown).mark_line(color=GREEN).encode(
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

        if not result.fallout.empty:
            with st.expander("Coarse-particle fallout: settling velocity and landing distance"):
                st.dataframe(result.fallout, hide_index=True,
                             column_config={c: st.column_config.NumberColumn(format="%.3g") for c in result.fallout.columns if c not in ("d_um", "density")})
        if not result.deposition.empty:
            with st.expander("Soil loading if the emitted material spread evenly over an area"):
                st.dataframe(result.deposition, hide_index=True,
                             column_config={c: st.column_config.NumberColumn(format="%.3g") for c in result.deposition.columns if c not in ("area", "case")})

    nav_buttons()

# ----------------------------------------------------------------- 5 export
elif page == PAGES[5]:
    cid = case.get("id", "case")
    st.write("Download the current event as a case file (to open again on page 0), and every result table.")
    c1, c2, c3 = st.columns(3)
    c1.download_button("Case file (JSON)", json.dumps(case, indent=2, ensure_ascii=False), file_name=f"{cid}_case.json", mime="application/json")
    if result is not None:
        c2.download_button("Result tables (Excel)", result.to_excel(), file_name=f"{cid}_results.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        c3.download_button("Result tables (CSV, zipped)", result.to_csv_zip(), file_name=f"{cid}_tables.zip", mime="application/zip")
        st.markdown("**Normalised results**")
        st.dataframe(result.normalised, hide_index=True,
                     column_config={c: st.column_config.NumberColumn(format="%.3g") for c in result.normalised.columns if c not in ("indicator", "unit_of_ratios")})
        st.caption("Ratios are in the unit shown per tonne combusted (and per tonne of rack mass and per MWh for battery storage).")
    else:
        st.info("Result tables appear once the event can be calculated.")
    nav_buttons()
