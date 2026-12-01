# Network and optimization readiness

- Location nodes: **688,786**
- Power plants/substations: **21,052**
- Plants/substations joined to a plant by mapped lines: **15,176**
- Administrative membership edges: **588,691**
- Routable power edges: **152,292**
- Villages with complete investment inputs: **0 / 588,720**

Administrative edges organize geography and are not electrical infrastructure. Their straight-line length is descriptive only and has no routing cost.

## Feasibility stage by village

- `no_supply_assets`: **0**
- `assets_only_straight_line`: **0**
- `mapped_grid_no_last_mile_link`: **588,720**
- `verified_route`: **0**

## Straight-line distance from eligible villages to the nearest plant/substation

- ≤5 km: **139,580**
- 5–10 km: **186,223**
- 10–20 km: **166,165**
- >20 km: **39,433**
- unknown: **26**

`mapped_grid_no_last_mile_link` means a line graph is staged but no edge reaches the village, so `nearest_supply_straight_line_km` and `nearest_power_line_km` are populated and `verified_route_cost` is not. Both distances are descriptive, not connection routes. `nearest_supply_reaches_plant` says whether mapped lines join that substation to any plant. It does not check capacity, voltage compatibility or ownership.

## Blocking inputs

1. Distribution-level (33/11 kV and LT) topology joining villages to substations.
2. Capacity, loading and status snapshots for substations and lines.
3. Demand estimates based on declared service levels and load assumptions.
4. Technology-specific capital/O&M costs, losses, reliability and capacity constraints.
5. Tariff, subsidy, productive-use or social-benefit assumptions needed to define return.

The shortest-path engine runs on any staged graph, but no village route or ROI is reported until an edge reaches the village. A nearest-coordinate line is not presented as a feasible grid connection.
