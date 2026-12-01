# Public-data integration contract

The pipeline records authoritative discovery pages in
`config/public_data_sources.csv`; it does not silently scrape or reinterpret them.
Source releases vary in format and licensing, so downloaded data is staged under
`data/external/` only after its fields and date are checked.

## Normalized power assets

Optional file: `data/external/power_assets.parquet`

Required columns:

| Column | Meaning |
| --- | --- |
| `asset_id` | Stable source-qualified identifier |
| `asset_type` | `power_plant`, `substation`, or `network_junction` |
| `asset_name` | Published name |
| `latitude`, `longitude` | WGS84 coordinates |
| `source_url` | Record-level or dataset provenance |
| `as_of_date` | Source observation/release date |

Optional columns: `capacity_mw`, `voltage_kv`, `technology`, and `status`. Unknown
values stay null. Capacity is not assumed to be power available for a new connection.

## Normalized routable edges

Optional file: `data/external/power_edges.parquet`

Required columns: `edge_id`, `source_node_id`, `target_node_id`, `routing_cost`,
`source_url`, and `as_of_date`. `routing_cost` must be finite and nonnegative and
must have a documented unit/objective supplied by the research configuration.
Optional descriptive columns include `length_km`, `voltage_kv`, `capacity_mw`, and
`status`.

Endpoints use exported graph IDs: `asset:<asset_id>`, `village:<shrid2>`, or
`subdistrict:<state>/<district>/<subdistrict>`. A village connection is routable only
when a verified/designed edge explicitly references its village node; the pipeline
does not manufacture that edge from coordinate proximity.

The optimizer only consumes these verified routable edges. Administrative membership
edges and their descriptive straight-line lengths are exported for analysis but never
treated as existing grid links.

## OpenStreetMap staging

`--osm-pbf` writes all three files above from an OSM extract: plants and substations
(`osm:w…`, `osm:r…`, `osm:n…`), line junctions (`osm:j<lat×1e7>_<lon×1e7>`,
`network_junction`), line pieces (`routing_cost` = km along the line,
`routing_cost_unit` = `km_along_osm_line`) and footprint attachments. It also writes
`power_line_vertices.parquet` (lines densified to ~0.005°) for village-to-line
distance. A node lying inside a footprint of the same type is dropped as a duplicate.

## Economic and investment inputs

`output/investment_inputs.parquet` contains observed beneficiaries, access,
agriculture, luminosity and road/distance proxies. Demand, capital cost, annual
return and NPV fields remain null until documented engineering/economic assumptions
are supplied. Income proxies must retain source year and provenance; they are not
interchangeable with household cash income.
