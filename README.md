# Fire Impact Workbench

A calculation engine for the environmental impact of a fire event, with a small
Streamlit page on top. Pages 1 to 4 (step 1 of the planned site) call no language
model: you enter facts, move assumptions and read results. Page 5 (step 2) lets
Claude read documents and propose facts, which you check and accept.

The engine was built from the MOSS25 case study (Moss Landing BESS fire,
16 January 2025) and reproduces its tables exactly.

## Quick start

Python 3.10 or later.

```
pip install -r requirements.txt
streamlit run app.py
```

The page follows the order of the work:

0. **Start**: open a saved event (Moss Landing 2025, Arkema Crosby 2017) or describe a
   new one. A new event starts from a template with its assumption ranges and scenario
   settings filled in; its facts are empty.
1. **Sources**: Claude searches the web for documents about the event (investigation
   reports, regulator records, specifications, papers, filings), or you paste links,
   upload PDFs or paste text. Claude reads each document once and proposes values
   for the fact sheet, each with a verbatim quote and location. Code checks that the
   quote occurs in the document and that the value is in the quote, parses the number
   and converts a few units. You tick the rows to accept; they land on page 2 as
   "needs review". The model never computes: it copies what the document says.
   Quantities the fact sheet does not list (storage capacity, site area, waste
   recovered) are offered as new rows. Code converts units of the same kind
   (gallons to m3, miles to km, weeks to h, lb to t) and reads magnitude words
   ("8.7 million gallons"); a volume is never written into a mass fact. One button
   adds every fact that passed the checks.
2. **Fact sheet**: the facts with basis, source and review status. For the listed-
   materials template also the materials with their emission factors and the fire
   phases. Assumption ranges and the dispersion settings are in expanders.
3. **Assumptions and results**: sliders, emissions with 5 to 95 % ranges, results by
   fire phase, the three-way check against measured and reported values, sensitivity.
4. **Plume and deposition**: editable weather scenarios, ground-level concentration
   by distance, coarse-particle fallout, soil loading bounds.
5. **Export**: the case file (to reopen on page 0), result tables as Excel or CSV.

## Templates

A case names its template. The template's Python module is the emission model; its
JSON file in `fire_impact/templates/` holds defaults that a case may override.

| Template | Model | Checked against |
|---|---|---|
| `bess_lithium_ion` | element balance from cell counts and cathode chemistry (C, F, Ni, Mn, Co, Li) | MOSS25 case study, every table |
| `material_inventory` | emission factors per listed material, CO2 by carbon balance, fires in phases | ARK17 case study, every table |

For a new `material_inventory` event, add the materials on page 2: pick a factor set
from the small library, pick the fact that holds the quantity (a mass, or a volume
for liquids, which adds a density range) and the burned fraction. Only facts that a
material uses must have a value; other empty facts do not block the calculation.

## Turning on page 1

Page 1 stays off until both settings exist, in `.streamlit/secrets.toml` locally
or under Settings > Secrets on Streamlit Community Cloud:

```toml
ANTHROPIC_API_KEY = "sk-ant-..."      # from platform.claude.com/settings/keys
APP_PASSWORD = "choose a password"   # asked once per browser session
DAILY_CAP_USD = 2.0                  # optional; searching and reading stop at this daily spend
```

Never put the key in `app.py` or in the repository. `.gitignore` excludes
`.streamlit/secrets.toml` and the `.cache/` folder.

Costs at the prices in `fire_impact/extract.py` and `search.py` (checked 2026-12-24):
a web search run of 8 searches is about $0.08 plus tokens; reading one document of
30k tokens with `claude-haiku-5-5` is about $0.005. The page shows the estimate
before each call and the actual cost after. A document already read is served from
`.cache/extract/` at no cost. On Community Cloud that cache and the daily counter are
lost when the app reboots.

## Using the engine without the page

```python
from fire_impact import run_case

result = run_case("cases/moss_landing_2025.json")
result.central["CO2_t"]          # 2582.86
result.range_of("NiMnCo_t")      # (central, 5 %, 95 %)
result.montecarlo                # all outputs with ranges
result.plume                     # concentrations by scenario and distance
result.three_way                 # estimate against measured and reported

# Change an assumption for one run
run_case("cases/moss_landing_2025.json", overrides={"f_cathode_airborne": 0.03})
```

From a terminal:

```
python -m fire_impact cases/moss_landing_2025.json --out results
```

## Folder layout

```
app.py                  Streamlit page
cases/                  one JSON file per fire event (all event data lives here)
fire_impact/
  case.py               reading and checking a case file
  materials.py          atomic masses, cathode formulas, element contents
  emissions.py          M0 inventory and M1 emissions by element balance
  montecarlo.py         triangular draws, percentiles, rank sensitivity
  plume.py              M3 Briggs plume rise and Gaussian plume
  extract.py            reading documents: sources, Claude call, quote checks, spend ledger
  search.py             finding documents with Claude's web search tool
  templates/            event templates: emission models and their default settings
  deposition.py         particle fallout, deposition bounds, three-way check
  engine.py             run_case and the Result object
tests/                  self-checks against the MOSS25 and ARK17 tables, the page, search and extraction
```

## A new event by hand

Use page 0, or copy `cases/moss_landing_2025.json` or `cases/arkema_crosby_2017.json`,
rename it and change:

- `facts`: counts, masses and chemistry of what burned, each with its basis
  (reported, measured or estimated), source and status.
- `parameters`: low, most likely and high value of every uncertain input.
- `event` and `weather_scenarios`: main-phase duration and the weather to screen.
- `measured` and `reported`: field or agency values to compare the estimate with.

The file then appears in the page's case list. The calculation code holds no
event numbers, so nothing else needs to change.

## What is and is not covered

Covered: burned inventory (M0), air emissions (M1), screening dispersion and
deposition (M3), normalised results and the three-way check (M5), finding and
reading documents.

Not covered yet: suppression water and runoff (M2), post-fire burden (M4), which
in both case studies were assembled from agency data rather than calculated, and
the written report (step 3 of the site).

The template is a lithium-ion battery storage fire. Cathodes NMC111, NMC532,
NMC622, NMC811, NCA and LFP are defined by formula; only NMC532 has been
checked against a worked case. Metals are reported as element mass. Lithium in
the cathode particulate uses the discharged formula, so it is an upper value
for cells that burned fully charged.

The plume model is screening level: it gives orders of magnitude by distance,
not concentrations at an address.

## Self-checks

```
python -m pytest
```

The tests confirm that the engine reproduces the MOSS25 central case, the
Monte Carlo table (50,000 draws, seed 20250116), the screening concentrations,
the fallout and deposition tables, and that the carbon and element balances
close. Run them after any change to the engine.
