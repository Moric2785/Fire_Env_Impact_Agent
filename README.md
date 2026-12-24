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

A browser tab opens with four pages:

1. **Fact sheet**: the event facts with basis, source and review status, all editable.
2. **Assumptions and results**: sliders for the main assumptions, emissions with
   5 to 95 % ranges, the three-way check and the sensitivity ranking.
3. **Plume and deposition**: editable weather scenarios, ground-level
   concentration by distance, particle fallout and soil loading bounds.
4. **Export**: result tables as Excel or CSV, and the current case as JSON.
5. **Sources**: paste links, upload PDFs or paste text. Claude reads each document
   once and proposes values for the fact sheet with a verbatim quote and location.
   Code checks that the quote occurs in the document and that the value is in the
   quote, parses the number and converts a few units (lb to kg, MWh to kWh). You
   tick the rows to accept; they land on page 1 with status "needs review".

## Turning on page 5

Page 5 stays off until both settings exist, in `.streamlit/secrets.toml` locally
or under Settings > Secrets on Streamlit Community Cloud:

```toml
ANTHROPIC_API_KEY = "sk-ant-..."      # from platform.claude.com/settings/keys
APP_PASSWORD = "choose a password"   # asked once per browser session
DAILY_CAP_USD = 2.0                  # optional; extraction stops at this daily spend
```

Never put the key in `app.py` or in the repository. `.gitignore` excludes
`.streamlit/secrets.toml` and the `.cache/` folder.

What a call costs: one document of 30k tokens read by `claude-haiku-5-5` is about
$0.005 at the prices in `fire_impact/extract.py` (checked 2026-12-24); the page
shows the estimate before each call and the actual cost after. A document already
read is served from `.cache/extract/` at no cost. On Community Cloud that cache
and the daily counter are lost when the app reboots.

The model never computes: it copies values as written. Anything it could not
quote verbatim, or whose unit code cannot convert, is shown unticked with the
reason in the "checks" column.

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
  extract.py            step 2: sources, Claude call, quote checks, spend ledger
  deposition.py         particle fallout, deposition bounds, three-way check
  engine.py             run_case and the Result object
tests/                  self-checks against the MOSS25 tables
```

## A new event

Copy `cases/moss_landing_2025.json`, rename it and change:

- `facts`: counts, masses and chemistry of what burned, each with its basis
  (reported, measured or estimated), source and status.
- `parameters`: low, most likely and high value of every uncertain input.
- `event` and `weather_scenarios`: main-phase duration and the weather to screen.
- `measured` and `reported`: field or agency values to compare the estimate with.

The file then appears in the page's case list. The calculation code holds no
event numbers, so nothing else needs to change.

## What is and is not covered

Covered: burned inventory (M0), air emissions of CO2, CO, soot, VOC, NOx, HF,
cathode metals and lithium (M1), screening dispersion and deposition (M3),
normalised results and the three-way check (M5).

Not covered yet: suppression water and runoff (M2) and post-fire burden (M4),
which in the MOSS25 study were assembled from agency data rather than calculated.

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
