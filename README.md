# SHRUG village electrification data pipeline

This project builds reproducible village- and subdistrict-level analytical data from SHRUG v2.2. It uses `pyreadstat` to read Stata metadata/data, Polars lazy transformations for filtering and joins, and Parquet caches and outputs. It detects electrification gaps, scores and phases them with a transparent planning heuristic (`minproj.scoring`), and does **not** estimate electricity consumption or connection cost.

## Run

```bash
uv run minproj
```

The default VIIRS slice is the exact `2021` / `median-masked` category used by the prototype. A typical configured run is:

```bash
uv run minproj \
  --viirs-year 2021 \
  --viirs-category median-masked \
  --min-population 50 \
  --min-households 10 \
  --output-dir output
```

To stage power plants, substations and lines from OpenStreetMap, pass a Geofabrik extract:

```bash
uv run minproj --skip-inventory --osm-pbf ~/Downloads/india-261009.osm.pbf
```

The extract is parsed once (about two minutes for India) into `data/external/`; later runs reuse it unless the PBF, `config/osmconf_power.ini` or the extractor changes, or `--cache refresh` is passed.

Add `--fetch-public-data` once to download NASA POWER solar irradiance (free, no key) into `data/external/nasa_power_ghi.parquet`; it sizes mini-grids per location.

Each stage prints what it produced: the join series with match rates, the sample funnel, the grid graph, detection classes and signal agreement, score quantiles with a Spearman correlation matrix, feeder chaining, the programme and phase budget, and the sensitivity reruns. The same figures go to `output/run_summary.json`.

Use `uv run minproj --help` for geographic filters, spatial-data inclusion, and cache controls. `--cache refresh` reparses projected Stata columns; `--cache off` avoids writing caches. Full schema profiling reads every column of every `.dta`; `--skip-inventory` leaves an existing inventory untouched for quicker iteration. The same command builds the plots, dashboard, graph tables and investment-input contract; use `--no-analysis-assets` for a data-table-only run. Optional normalized public files belong in `data/external/` and are documented in `docs/public-data.md`.

## Outputs

- `villages.parquet`: all primary PCA records, validated left joins, derived features, provenance, and quality flags.
- `candidate_villages.parquet`: all assessed records plus `planning_eligible` and list-valued `exclusion_reasons`. It is deliberately not reduced to eligible rows.
- `subdistricts.parquet`: additive totals, distributions, availability fractions, a population-weighted radiance mean, and member SHRUG IDs.
- `schema_inventory.csv`: recursively discovered Stata columns, labels, types, missingness, observed range/low-cardinality values, documented units, time/granularity, and an aggregation recommendation.
- `join_audit.csv`: key/cardinality, unmatched-row, temporal-selection, and output-row checks.
- `data_quality_report.md` and `exploratory_analysis.md`: actual counts and future-scoring readiness.
- `dashboard.html` + `dashboard_data.js`: the strategy dashboard — headline gaps, a zoomable MapLibre map (CARTO dark basemap, needs internet) with an animated phase-by-phase rollout, programme cards and phase-1 districts. Keep both files together and open in a browser, or serve the folder with `python -m http.server -d output`.
- `presentation.html`: an 11-slide method deck plus an 8-slide technical appendix (data funnel, OSM graph build, distance maths, exact formulas, threshold sensitivity and weight robustness), all computed from the pipeline outputs. Arrow keys navigate, `f` is full screen, `#n` opens slide n, and it prints one slide per page.
- `village_scores.parquet`: every planning-eligible village with its detection class, need/impact/feasibility components, priority score, strategy, phase, feeder parent and span, and capital cost split into line, distribution, connections and generation.
- `plots/*.svg`: static EDA charts for the reports.
- `network_nodes.parquet` and `network_edges.parquet`: explicit location/asset nodes and typed edges. Administrative edges are not routable infrastructure.
- `investment_inputs.parquet`: observed planning inputs, grid-proximity screen (nearest plant/substation and line, straight-line km, whether that substation is linked to a plant by mapped lines, `grid_proximity_band`, `feasibility_stage`) plus deliberately null demand, cost, return and NPV fields.
- `supply_assets.parquet`: staged plants and substations with `reaches_plant` and `plant_route_km` over the mapped line graph.
- `public_data_status.csv` and `optimization_readiness.md`: public-source staging status and the inputs blocking a defensible route/ROI model.

## Geographic relationship

`shrid_pc11subdist_key.dta` contains legitimate one-to-many mappings. The one-row village table selects the parent whose component 2011 rural/urban Census records have the largest summed population; ties or unsupported multi-parent mappings are explicit errors. `subdistrict_mapping_count` preserves the original relationship complexity. Every analytical join is by key and preserves unmatched primary records.

## Feature semantics

Population and households come from the 2011 PCA. Availability and seasonal hours, land, roads, and local infrastructure come from the 2011 Village Directory. Agricultural area is irrigated-by-source plus total-unirrigated area only when both are present and nonnegative. VIIRS fields retain the selected year/category. Radiance is not kWh consumption, zero radiance does not prove no electricity, and missing values are never filled with zero.

No rainfall/precipitation file is present in the supplied `data/` directory, so rainfall is inventoried as unavailable and is not joined or imputed.

## Detection, scoring and strategy

`minproj/scoring.py` documents every rule; `ScoringConfig` holds every threshold and weight, and the main ones are CLI flags (`--dark-radiance`, `--weak-supply-hours`, `--grid-km`, `--minigrid-households`).

- **Detect**: Census 2011 power × VIIRS 2021 light gives *still dark* (unpowered, ≤ 0.25 nW), *likely electrified since 2011* (unpowered but lit → verify first), *weak supply* (powered, mean summer/winter hours < 8) and *served*.
- **Score** (0–100): 40% need (access gap, darkness rank), 35% impact (household rank, farm-worker share), 25% feasibility (all-weather road, `exp(-km/15)` to the nearest substation).
- **Assign**: weak supply → reliability upgrade; still dark and reachable on a feeder chained village to village from a plant-linked substation (each new span ≤ `--hop-km` 10, route ≤ `--feeder-km` 20; `minproj/feeders.py`, Prim's algorithm) → grid extension; otherwise ≥ 150 households → solar mini-grid, else solar home systems. `--tap-powered-villages` also lets dark villages tap already-powered neighbours.
- **Cost**: `minproj/costs.py` prices each village from `config/cost_assumptions.csv`. Every published row carries its source URL and date (DHBVN cost data book 2023-24 for 11 kV/LT lines and transformers, MNRE off-grid benchmarks 2021-22, Saubhagya specifications); rows marked `assumption` (households per transformer, LT km per transformer, mini-grid service level, PV performance ratio) have no public norm and are the ones to change first. Mini-grid PV is sized with NASA POWER irradiance. Figures are capital cost excluding GST and land.
- **Phase**: quartiles of score within each programme, so all four advance together; a chained village is never phased before the village feeding it.

`minproj/technical.py` reruns the scoring across threshold and weight alternatives for the appendix. This is a planning heuristic for ranking and presentation, not a cost model.

## Public infrastructure and routing

`minproj.osm` reads plants and substations (footprints and nodes) and `power=line|minor_line|cable` ways from an OSM PBF with GDAL's OSM driver. Lines are split wherever ways share a vertex, giving a junction graph whose edge cost is km along the mapped line. Every junction within a plant or substation footprint plus `--osm-snap-km` is attached to that facility. All records keep their OpenStreetMap URL and carry status `osm_mapped` or `osm_snapped`, not utility verification.

The least-cost path routine (`minproj.optimization.shortest_supply_paths`) runs over that graph to mark which substations a plant reaches. Villages are never joined to the graph by proximity. Their nearest-substation and nearest-line distances are straight-line descriptors, and `verified_route_cost` stays null until a staged edge explicitly references a village node. OSM in India is mostly transmission (66 kV and above) with sparse 11 kV coverage, so line distance says little about feeder reach. Capacity, loading and voltage compatibility are not checked.

## Methodology paper

`paper/methodology.typ` describes the method and reads every table from `paper/run_summary.json`, a copy of `output/run_summary.json` that each pipeline run writes (`--paper-dir`). Rebuild it after a run:

```bash
typst compile paper/methodology.typ
```

## Tests

```bash
uv run pytest -q
uv run ruff check src tests
```
