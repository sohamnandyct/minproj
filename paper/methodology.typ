// Methodology paper. Every number in the tables is read from run_summary.json,
// which `uv run minproj` writes next to this file. Build with:
//   typst compile paper/methodology.typ

#let S = json("run_summary.json")
#let C = S.config

#let commas(n) = {
  if n == none { return "–" }
  let s = str(int(calc.round(n)))
  let neg = s.starts-with("-")
  if neg { s = s.slice(1) }
  let out = ""
  let L = s.len()
  for (i, c) in s.clusters().enumerate() {
    if i > 0 and calc.rem(L - i, 3) == 0 { out += "," }
    out += c
  }
  if neg { "-" + out } else { out }
}
#let pct(x, d: 1) = str(calc.round(100 * x, digits: d)) + "%"
#let fix(x, d: 2) = str(calc.round(x, digits: d))
#let label-of(key) = key.replace("_", " ")

#set document(title: "Finding and phasing India's remaining electrification gaps", author: "Soham Nandy")
#set page(paper: "a4", margin: (x: 2.2cm, y: 2.4cm), numbering: "1")
#set text(font: ("Libertinus Serif", "New Computer Modern"), size: 10.5pt)
#set par(justify: true, leading: 0.62em)
#set heading(numbering: "1.1")
#show heading.where(level: 1): set block(above: 1.4em, below: 0.8em)
#show table: set text(size: 8.6pt)
#show table: set par(justify: false)
#set table(stroke: (x, y) => if y == 0 { (bottom: 0.6pt) } else { none }, inset: (x: 5pt, y: 3.2pt))
#show figure.where(kind: table): set figure.caption(position: top)
#show raw: set text(size: 8.8pt)

#align(center)[
  #text(size: 16pt, weight: "bold")[Finding and phasing India's remaining electrification gaps]
  #v(0.3em)
  #text(size: 11pt)[A methodology combining census records, night lights, the mapped grid and published unit costs]
  #v(0.6em)
  Soham Nandy
]

#v(0.8em)
#block(inset: (x: 1.2cm))[
  #set par(justify: true)
  *Abstract.* We combine the 2011 Census village records, 2021 VIIRS night-time radiance and an OpenStreetMap
  model of the power grid to find villages that still lack reliable electricity, rank them, assign each the
  cheapest workable way to connect it, and phase and price the result. Of #commas(S.funnel.planning_eligible)
  planning-eligible villages, #commas(S.detection.persistent_gap) are unpowered in the census and still dark in
  2021, #commas(S.detection.weak_supply) are connected but receive fewer than #C.weak_supply_hours hours of
  supply a day, and #commas(S.detection.likely_electrified) disagree between the two sources and need a site check.
  Chaining villages onto shared feeders reaches #commas(S.feeders.villages) dark villages with
  #commas(S.feeders.new_line_km) km of new 11 kV line, against #commas(S.feeders.direct_line_km) km if each
  village had its own line. At published Indian unit costs the four programmes need about
  ₹#commas(S.budget.total_crore) crore of capital over #C.phases phases. Every figure in this paper is produced
  by one command and read from its run summary.
]

= Scope

The method answers three planning questions for each village: whether it has a gap, how urgent and
deliverable it is to close, and which kind of connection fits. It is a transparent ranking and costing
heuristic. It does not optimise network cost, check feeder capacity, or estimate demand from metered
consumption, because the data for those steps is not public.

= Data

#figure(
  table(
    columns: (1.5fr, 0.7fr, 1.5fr),
    align: (left, left, left),
    table.header[*Source*][*Vintage*][*Used for*],
    [Census Primary Census Abstract and Village Directory @pcindia, via SHRUG v2.2 @almn2021], [2011], [Population, households, workers; domestic power (0/1); summer and winter supply hours; roads; land],
    [VIIRS annual night-time radiance @elvidge2017, via SHRUG], [2021, median-masked], [Whether a village is lit now],
    [OpenStreetMap power data @osm], [#S.osm_as_of], [Plants, substations and lines, built into a routable graph],
    [NASA POWER climatology @nasapower], [long-term mean], [Solar irradiance for sizing mini-grids],
    [DHBVN cost data book @dhbvn2023], [FY 2023-24], [11 kV and LT line per km; pole-mounted transformers],
    [MNRE off-grid benchmark costs @mnre2021], [FY 2021-22], [Battery-backed solar per watt],
    [Saubhagya FAQ @saubhagya2021 and Brookings @brookings2017], [2017-21], [Home solar kit size; cost of a household connection],
  ),
  caption: [Data sources.],
)

= Integration

== Keyed joins and their audit

All village tables share the SHRUG identifier `shrid2`. The Primary Census Abstract is the spine; every other
table is left-joined onto it in a fixed order, so no primary record is ever dropped by a join. Before each
join the pipeline counts rows and duplicate keys on both sides and fails if a table declared one-to-one has
duplicate keys. After the join it records how many spine rows found no match. Missing values stay null; they
are never filled with zero.

#figure(
  table(
    columns: (1.6fr, 1.2fr, auto, auto, auto, auto, auto),
    align: (left, left, right, right, right, right, right),
    table.header[*Dataset*][*Cardinality*][*Left*][*Right*][*Dup. keys (right)*][*Unmatched*][*Match*],
    ..S.joins.map(j => (
      j.dataset, label-of(j.expected_cardinality), commas(j.left_rows), commas(j.right_rows),
      commas(j.right_duplicate_keys), commas(j.unmatched_left_rows), pct(j.matched_rows / j.left_rows, d: 2),
    )).flatten(),
  ),
  caption: [Join series, in the order applied. Output rows equal the spine (#commas(S.joins.at(0).left_rows)) after every join.],
)

Two joins need a rule rather than a key match. The subdistrict key is genuinely one-to-many
(#commas(S.joins.at(0).right_duplicate_keys) duplicate keys): a village can map to several 2011 subdistricts.
We keep the parent whose component rural and urban census records have the largest summed population, and
store the original number of mappings so the ambiguity stays visible. VIIRS has one row per village, year
and product; selecting exactly year 2021 and the median-masked product makes it one-to-one.

== Planning sample

#let F = S.funnel
#figure(
  table(
    columns: (1fr, auto),
    align: (left, right),
    table.header[*Step*][*Records*],
    [SHRUG primary records], commas(F.raw_records),
    [Named villages], commas(F.named_villages),
    [Planning eligible], commas(F.planning_eligible),
    ..F.exclusions.pairs().map(((k, v)) => ([#h(1em) excluded: #label-of(k)], commas(v))).flatten(),
  ),
  caption: [Sample funnel. Exclusion rules overlap, so their counts do not sum to the difference.],
)

A village is planning-eligible when it has a name, a non-missing census power field, at least 50 people and
10 households, and a plausible number of people per household. Small villages are excluded for planning
impact, not because their data is wrong.

= Grid network from OpenStreetMap

== Assets and lines

We read the India extract with GDAL's OSM driver, restricted to elements carrying a `power` tag. Plants and
substations come from both closed footprints and single nodes; a node that falls inside a footprint of the
same type is dropped as a duplicate. Line ways (`power=line|minor_line|cable`) are read as coordinate
sequences. GDAL does not keep OSM node identity, so we recover it by matching coordinates at 10#super[-7]
degrees: ways that share an OSM node share that exact coordinate.

== Graph construction

Each line is split at its endpoints and at every vertex it shares with another line. The split points become
junction nodes and each piece becomes an edge weighted by its great-circle length. A plant or substation is
joined to every junction within its footprint radius $r = sqrt(A slash pi)$ (area $A$ measured in an
equal-area projection) plus a #(0.3) km tolerance, with edge weight equal to that distance.

#let G = S.grid
#figure(
  table(
    columns: (1fr, auto),
    align: (left, right),
    table.header[*Element*][*Count*],
    [Power plants], commas(G.plants),
    [Substations], commas(G.substations),
    [Line junctions (nodes)], commas(G.junctions),
    [Line pieces (edges)], commas(G.line_pieces),
    [Mapped line length, km], commas(G.line_km),
    [Footprint attachments (edges)], commas(G.attachments),
    [Substations reached from a plant], [#commas(G.substations_linked) (#pct(G.substations_linked / G.substations))],
  ),
  caption: [Grid graph built from OpenStreetMap.],
)

A multi-source Dijkstra search @dijkstra1959 from all plants gives, for every substation, whether mapped
lines connect it to a plant and the line distance to the nearest one. Only plant-linked substations are used
as feeder sources. Most mapped Indian lines are 66 kV and above, so the graph shows transmission reach, not
the 11 kV distribution network.

= Distances

Every nearest-neighbour query (village to substation, village to line, village to irradiance cell) uses the
same method. A point at latitude $phi$ and longitude $lambda$ is embedded on the unit sphere as
$v = (cos phi cos lambda, cos phi sin lambda, sin phi)$. Chord length increases monotonically with arc length,
so a Euclidean k-d tree @bentley1975 over these vectors returns the exact great-circle nearest neighbour, and
the distance is $d = 2 R arcsin(c slash 2)$ for chord $c$ and $R = 6371.0088$ km. Lines are densified to a
vertex every 0.005° before indexing, which bounds the error of village-to-line distance at roughly 0.25 km.

= Detection

Each planning-eligible village gets one class from census power $p in {0, 1}$, 2021 radiance $ell$ and mean
daily supply hours $h$ (average of summer and winter):

$ "class" = cases(
  "still dark" & "if" p = 0 "and" ell <= #C.dark_radiance,
  "verify first" & "if" p = 0 "and" ell > #C.dark_radiance,
  "weak supply" & "if" p = 1 "and" h < #C.weak_supply_hours,
  "served" & "otherwise",
) $

#figure(
  grid(
    columns: 2, gutter: 1.2em,
    table(
      columns: (1fr, auto, auto),
      align: (left, right, right),
      table.header[*Class*][*Villages*][*Share*],
      ..S.detection.pairs().sorted(key: kv => -kv.at(1)).map(((k, v)) => (label-of(k), commas(v), pct(v / S.funnel.planning_eligible))).flatten(),
    ),
    table(
      columns: (auto, auto, auto, auto),
      align: (left, right, right, right),
      table.header[*Census power*][*Villages*][*Lit share*][*Median radiance*],
      ..S.agreement.map(r => (str(r.census_power), commas(r.villages), pct(r.lit_share), fix(r.median_radiance, d: 3))).flatten(),
    ),
  ),
  caption: [Detection classes (left) and signal agreement (right): the share of villages above the darkness threshold by census power status.],
)

The two signals agree in direction: census-powered villages are lit more often. Most villages the census
listed as unpowered are lit by 2021, which fits the 2017-19 household electrification drive. Those villages
are set aside for a site check rather than placed in a build programme.

= Scoring

== Components

All components are bounded to $[0, 1]$. Continuous inputs are converted to percentile ranks over the
planning-eligible villages, $"rank"(x_i) = (r_i - 1) slash (n - 1)$ with $r_i$ the average rank, so units
never mix and no distributional form is assumed.

- *Need* is the mean of the access gap (1 if unpowered, otherwise $1 - h slash 24$) and darkness, $1 - "rank"(ell)$.
- *Impact* is $0.7 dot "rank"("households") + 0.3 dot$ the share of workers who are cultivators or agricultural labourers.
- *Feasibility* is $0.5 dot "road" + 0.5 dot exp(-d slash #C.distance_decay_km)$, with road equal to 1 for all-weather access and $d$ the distance in km to the nearest substation.

Missing road access and farm share are set to 0.5, and a missing distance gives zero proximity. The priority
score is
$ P = 100 (#C.w_need dot "need" + #C.w_impact dot "impact" + #C.w_feasibility dot "feasibility"). $

#let Q = S.score_quantiles
#let comps = ("need_score", "impact_score", "feasibility_score", "priority_score")
#figure(
  grid(
    columns: 2, gutter: 1.2em,
    table(
      columns: 6,
      align: (left, right, right, right, right, right),
      table.header[*Component*][*p10*][*p25*][*p50*][*p75*][*p90*],
      ..comps.map(c => (label-of(c.replace("_score", "")), ..Q.at(c).map(v => fix(v, d: if c == "priority_score" { 1 } else { 3 })))).flatten(),
    ),
    table(
      columns: 5,
      align: (left, right, right, right, right),
      table.header[][*Need*][*Impact*][*Feas.*][*Priority*],
      ..comps.map(a => (label-of(a.replace("_score", "")), ..comps.map(b => fix(S.score_spearman.at(a).at(b), d: 3)))).flatten(),
    ),
  ),
  caption: [Score distribution (left) and Spearman rank correlations @spearman1904 between components (right).],
)

Need is negatively correlated with feasibility (ρ = #fix(S.score_spearman.need_score.feasibility_score, d: 3)):
the darkest villages tend to be the hardest to reach. The weights decide how that trade-off is resolved, which
is why @sens tests them.

= Strategy assignment and feeder chaining

Weak-supply villages get a reliability upgrade and verify-first villages get no build. Every still-dark
village is offered to the grid first. Rural 11 kV feeders run village to village, so instead of one line per
village we grow a forest from the plant-linked substations with Prim's algorithm @prim1957: repeatedly add the
shortest new span from the connected set to an unconnected dark village, subject to

$ "span" <= #C.hop_km "km" quad "and" quad "route back to the substation" <= #C.feeder_km "km". $

Prim's rule picks the minimum total new line for the villages it reaches; the route limit makes the result a
feasible constrained forest, not a proven optimum. Villages the forest reaches become grid extension. The rest
become solar mini-grids if they have at least #C.minigrid_households households and solar home systems
otherwise. The `--tap-powered-villages` option also lets dark villages tap lines at already-powered neighbours.

#let FE = S.feeders
#figure(
  table(
    columns: (1fr, auto),
    align: (left, right),
    table.header[*Measure*][*Value*],
    [Dark villages reached by grid extension], commas(FE.villages),
    [#h(1em) first hop from a substation], commas(FE.direct_from_substation),
    [#h(1em) chained through another village], commas(FE.chained),
    [New 11 kV line, km], commas(FE.new_line_km),
    [One line per village instead, km], commas(FE.direct_line_km),
    [Span length p10 / p25 / p50 / p75 / p90, km], FE.span_km_quantiles.map(v => fix(v, d: 1)).join(" / "),
  ),
  caption: [Feeder chaining results.],
)

= Phasing

Within each programme, villages are ranked by priority and split into #C.phases equal waves:
$"phase" = 1 + floor(r dot #C.phases slash n)$ for descending rank $r in {0, dots, n - 1}$. Running the four
programmes in parallel keeps one large programme from filling the early phases. A chained village is then
moved, if needed, to no earlier than the phase of the village that feeds it, so no feeder end is built before
its trunk.

= Costing

Each village is priced from the unit costs in @costs, at the price date of each source, excluding GST and land:

- *Grid extension*: span km × 11 kV line cost, plus $ceil("households" slash 50)$ transformers each with 1 km of LT line, plus a connection per household.
- *Solar mini-grid*: PV and battery sized as $"kWp" = "households" times 1 "kWh" slash ("GHI" times 0.75)$ at the MNRE rate for 10 to 25 kW systems, plus the LT network and connections. GHI is the NASA POWER long-term mean at the nearest 1° cell.
- *Solar home systems*: 250 Wp per household at the MNRE rate for systems up to 10 kW.
- *Reliability upgrade*: one 63 kVA transformer augmentation per village.

North-eastern and hilly states and island territories use MNRE's higher special-category rates.

#figure(
  table(
    columns: (1.1fr, auto, 2.4fr, auto),
    align: (left, right, left, left),
    table.header[*Item*][*Value*][*Source*][*Date*],
    ..S.cost_sources.map(r => (
      label-of(r.item),
      [#(if r.value < 10 { str(r.value) } else { commas(r.value) }) #text(size: 7pt)[#r.unit.replace("INR", "₹")]],
      [#(if r.kind == "assumption" { text(fill: rgb("#b42318"))[assumption · ] }) #r.source],
      if r.as_of == none { "–" } else { r.as_of },
    )).flatten(),
  ),
  caption: [Unit costs. Rows marked as assumptions have no public norm.],
) <costs>

#let SP = S.strategy_phase
#let progs = ("grid_extension", "mini_grid", "solar_home_systems", "reliability_upgrade")
#let cell(k, p) = {
  let r = SP.filter(x => x.strategy == k and x.phase == p)
  if r.len() == 0 { "–" } else { [#commas(r.at(0).villages) / ₹#commas(r.at(0).crore)] }
}
#figure(
  table(
    columns: 2 + C.phases,
    align: (left,) + (right,) * (C.phases + 1),
    table.header[*Programme*][*Phase 1*][*Phase 2*][*Phase 3*][*Phase 4*][*Total ₹ crore*],
    ..progs.map(k => (label-of(k), ..range(1, C.phases + 1).map(p => cell(k, p)), commas(SP.filter(x => x.strategy == k).map(x => x.crore).sum()))).flatten(),
    [*All*], ..range(1, C.phases + 1).map(p => [*#commas(SP.filter(x => x.phase == p).map(x => x.crore).sum())*]), [*#commas(S.budget.total_crore)*],
  ),
  caption: [Villages and capital (₹ crore) by programme and phase.],
)

The capital splits into ₹#commas(S.budget.components_crore.line) crore of 11 kV line,
₹#commas(S.budget.components_crore.distribution) crore of transformers and LT network,
₹#commas(S.budget.components_crore.connections) crore of household connections and
₹#commas(S.budget.components_crore.generation) crore of solar generation.

= Sensitivity and robustness <sens>

Each row below is a full rescore of all planning-eligible villages with one setting changed.

#figure(
  table(
    columns: (1fr, auto, auto, auto, auto),
    align: (left, right, right, right, right),
    table.header[*Feeder rule*][*Grid ext.*][*New line km*][*Mini-grid*][*Solar*],
    ..S.sensitivity.feeder.map(r => (
      if r.current { [*#r.label* (current)] } else { r.label },
      commas(r.grid_extension), commas(r.line_km), commas(r.mini_grid), commas(r.solar_home_systems),
    )).flatten(),
  ),
  caption: [Sensitivity of the strategy mix to the feeder rule.],
)

#let cur = S.sensitivity.feeder.filter(r => r.current).at(0)
#let direct = S.sensitivity.feeder.filter(r => r.label.starts-with("Direct") and r.label.ends-with(str(C.hop_km) + " km")).at(0, default: S.sensitivity.feeder.at(1))
The feeder limits move the plan more than any other setting. Chaining at the current limits reaches
#commas(cur.grid_extension) villages, against #commas(direct.grid_extension) with direct lines at the same span
limit. Tapping powered neighbours would move almost every dark village onto the grid, but only if their
local lines have spare capacity, which no public data shows.

#figure(
  grid(
    columns: 2, gutter: 1.2em,
    table(
      columns: 3,
      align: (left, right, right),
      table.header[*Dark if ≤ (nW)*][*Still dark*][*Verify first*],
      ..S.sensitivity.radiance.map(r => (str(r.value), commas(r.persistent_gap), commas(r.likely_electrified))).flatten(),
    ),
    table(
      columns: 3,
      align: (left, right, right),
      table.header[*Alternative weights*][*Phase 1 kept*][*Spearman ρ*],
      ..S.sensitivity.weights.map(r => (r.label, pct(r.phase_one_kept), fix(r.spearman, d: 3))).flatten(),
    ),
  ),
  caption: [Darkness threshold (left) and weight robustness against the base weights (right).],
)

The darkness threshold only moves villages between "still dark" and "verify first"; their total is fixed by
the census. Weight changes mostly reshuffle villages near the phase cut-offs: equal weights keep
#pct(S.sensitivity.weights.at(0).phase_one_kept) of phase 1 and give a rank correlation of
#fix(S.sensitivity.weights.at(0).spearman, d: 3) across all villages. Villages that stay in phase 1 under every
weighting are the safest first investments.

= Limitations

Census availability and hours date from 2011. Radiance measures light, not consumption. OpenStreetMap is
volunteer-mapped and mostly transmission, so 11 kV feeder reach is unknown and the plant-linked test depends on
how completely lines are mapped. Spans are straight lines and therefore lower bounds on real line length. The
cost model leaves out capacity reinforcement upstream of the substation, operating cost and land, and four of
its inputs (@costs) are design assumptions. The method ranks and prices villages; a utility survey still has to
confirm each one.

= Reproducibility

```
uv run minproj --skip-inventory \
  --osm-pbf india-261009.osm.pbf --fetch-public-data \
  --hop-km 10 --feeder-km 20 \
  --dark-radiance 0.25 --weak-supply-hours 8 \
  --minigrid-households 150
```

The command prints each stage's tables (the join series, funnel, grid graph, detection, score statistics,
feeders, budget and sensitivity) and writes them to `output/run_summary.json`, with a copy beside this paper, which reads it. Village-level
results are in `output/village_scores.parquet`.

#bibliography("refs.bib", style: "ieee")
