from __future__ import annotations

from pathlib import Path

import polars as pl

from .external import read_power_assets, read_power_edges
from .feasibility import (
    PROXIMITY_BANDS,
    STAGES,
    nearest_lines,
    nearest_substations,
    proximity_band,
    road_access_class,
    stage_expr,
)
from .optimization import shortest_supply_paths


def _subdistrict_key() -> pl.Expr:
    return pl.concat_str(
        ["pc11_state_id", "pc11_district_id", "pc11_subdistrict_id"], separator="/"
    )


def _haversine_km(
    latitude_a: pl.Expr,
    longitude_a: pl.Expr,
    latitude_b: pl.Expr,
    longitude_b: pl.Expr,
) -> pl.Expr:
    lat_a = latitude_a.radians()
    lat_b = latitude_b.radians()
    delta_lat = (latitude_b - latitude_a).radians()
    delta_lon = (longitude_b - longitude_a).radians()
    value = (delta_lat / 2).sin() ** 2 + lat_a.cos() * lat_b.cos() * (
        (delta_lon / 2).sin() ** 2
    )
    return 2 * 6371.0088 * value.sqrt().arcsin()


def _null(name: str, dtype: pl.DataType) -> pl.Expr:
    return pl.lit(None, dtype=dtype).alias(name)


def _location_nodes(
    candidates: pl.DataFrame, subdistricts: pl.DataFrame
) -> tuple[pl.DataFrame, pl.DataFrame]:
    valid_villages = candidates.filter(
        pl.col("is_village_record")
        & pl.col("latitude").is_not_null()
        & pl.col("longitude").is_not_null()
        & pl.col("latitude").is_between(-90, 90)
        & pl.col("longitude").is_between(-180, 180)
    ).with_columns(_subdistrict_key().alias("subdistrict_key"))

    coordinates = valid_villages.group_by("subdistrict_key").agg(
        pl.col("latitude").mean().alias("latitude"),
        pl.col("longitude").mean().alias("longitude"),
    )
    subdistrict_locations = subdistricts.with_columns(
        _subdistrict_key().alias("subdistrict_key")
    ).join(coordinates, on="subdistrict_key", how="left")

    village_nodes = valid_villages.select(
        (pl.lit("village:") + pl.col("shrid2")).alias("node_id"),
        pl.lit("village").alias("node_type"),
        "shrid2",
        "subdistrict_key",
        pl.col("village_name").alias("name"),
        "state_name",
        "district_name",
        "subdistrict_name",
        "latitude",
        "longitude",
        pl.col("pc11_pca_tot_p").alias("population"),
        pl.col("pc11_pca_no_hh").alias("households"),
        "planning_eligible",
        _null("capacity_mw", pl.Float64),
        _null("voltage_kv", pl.Float64),
        _null("asset_status", pl.String),
        _null("source_url", pl.String),
        _null("as_of_date", pl.String),
    )
    subdistrict_nodes = subdistrict_locations.select(
        (pl.lit("subdistrict:") + pl.col("subdistrict_key")).alias("node_id"),
        pl.lit("subdistrict").alias("node_type"),
        _null("shrid2", pl.String),
        "subdistrict_key",
        pl.col("subdistrict_name").alias("name"),
        "state_name",
        "district_name",
        "subdistrict_name",
        "latitude",
        "longitude",
        pl.col("total_population").alias("population"),
        pl.col("total_households").alias("households"),
        _null("planning_eligible", pl.Boolean),
        _null("capacity_mw", pl.Float64),
        _null("voltage_kv", pl.Float64),
        _null("asset_status", pl.String),
        _null("source_url", pl.String),
        _null("as_of_date", pl.String),
    )
    return pl.concat([village_nodes, subdistrict_nodes]), subdistrict_locations


def _administrative_edges(
    candidates: pl.DataFrame, subdistrict_locations: pl.DataFrame
) -> pl.DataFrame:
    villages = candidates.filter(
        pl.col("is_village_record")
        & pl.col("pc11_subdistrict_id").is_not_null()
        & pl.col("latitude").is_not_null()
        & pl.col("longitude").is_not_null()
    ).with_columns(_subdistrict_key().alias("subdistrict_key"))
    return villages.join(
        subdistrict_locations.select(
            "subdistrict_key",
            pl.col("latitude").alias("parent_latitude"),
            pl.col("longitude").alias("parent_longitude"),
        ),
        on="subdistrict_key",
        how="inner",
    ).select(
        (pl.lit("admin:") + pl.col("shrid2")).alias("edge_id"),
        (pl.lit("village:") + pl.col("shrid2")).alias("source_node_id"),
        (pl.lit("subdistrict:") + pl.col("subdistrict_key")).alias("target_node_id"),
        pl.lit("administrative_membership").alias("edge_kind"),
        pl.lit("not_infrastructure").alias("edge_status"),
        _haversine_km(
            pl.col("latitude"),
            pl.col("longitude"),
            pl.col("parent_latitude"),
            pl.col("parent_longitude"),
        ).alias("length_km"),
        _null("routing_cost", pl.Float64),
        _null("routing_cost_unit", pl.String),
        pl.lit(False).alias("is_existing_infrastructure"),
        _null("source_url", pl.String),
        _null("as_of_date", pl.String),
    )


def _asset_nodes(assets: pl.DataFrame) -> pl.DataFrame:
    def optional(column: str, dtype: pl.DataType) -> pl.Expr:
        return (
            pl.col(column).cast(dtype)
            if column in assets.columns
            else _null(column, dtype)
        )

    return assets.select(
        (pl.lit("asset:") + pl.col("asset_id")).alias("node_id"),
        pl.col("asset_type").alias("node_type"),
        _null("shrid2", pl.String),
        _null("subdistrict_key", pl.String),
        pl.col("asset_name").alias("name"),
        _null("state_name", pl.String),
        _null("district_name", pl.String),
        _null("subdistrict_name", pl.String),
        pl.col("latitude").cast(pl.Float64),
        pl.col("longitude").cast(pl.Float64),
        _null("population", pl.Float64),
        _null("households", pl.Float64),
        _null("planning_eligible", pl.Boolean),
        optional("capacity_mw", pl.Float64).alias("capacity_mw"),
        optional("voltage_kv", pl.Float64).alias("voltage_kv"),
        optional("status", pl.String).alias("asset_status"),
        pl.col("source_url").cast(pl.String),
        pl.col("as_of_date").cast(pl.String),
    )


def _power_edges(edges: pl.DataFrame) -> pl.DataFrame:
    def optional(column: str, dtype: pl.DataType) -> pl.Expr:
        return (
            pl.col(column).cast(dtype)
            if column in edges.columns
            else _null(column, dtype)
        )

    return edges.select(
        pl.col("edge_id").cast(pl.String),
        pl.col("source_node_id").cast(pl.String),
        pl.col("target_node_id").cast(pl.String),
        pl.lit("verified_power_link").alias("edge_kind"),
        optional("status", pl.String).alias("edge_status"),
        optional("length_km", pl.Float64).alias("length_km"),
        pl.col("routing_cost").cast(pl.Float64),
        optional("routing_cost_unit", pl.String).alias("routing_cost_unit"),
        pl.lit(True).alias("is_existing_infrastructure"),
        pl.col("source_url").cast(pl.String),
        pl.col("as_of_date").cast(pl.String),
    )


SUPPLY_TYPES = ["power_plant", "substation"]


def _empty(schema: dict[str, pl.DataType]) -> pl.DataFrame:
    return pl.DataFrame(schema=schema)


def _investment_inputs(
    candidates: pl.DataFrame,
    supply: pl.DataFrame | None = None,
    lines: pl.DataFrame | None = None,
    routes: pl.DataFrame | None = None,
    *,
    has_graph: bool = False,
) -> pl.DataFrame:
    base = candidates.filter(pl.col("is_village_record")).select(
        "shrid2",
        "state_name",
        "district_name",
        "subdistrict_name",
        "village_name",
        "latitude",
        "longitude",
        "planning_eligible",
        "exclusion_reasons",
        pl.col("pc11_pca_tot_p").alias("beneficiary_population"),
        pl.col("pc11_pca_no_hh").alias("beneficiary_households"),
        pl.col("pc11_vd_power_dom").alias("recorded_domestic_power_available"),
        pl.col("pc11_vd_power_agr").alias("recorded_agricultural_power_available"),
        pl.col("pc11_vd_power_dom_sum").alias("domestic_supply_hours_summer"),
        pl.col("pc11_vd_power_dom_win").alias("domestic_supply_hours_winter"),
        "agricultural_area_ha",
        pl.col("pc11_vd_land_src_irr").alias("irrigated_area_ha"),
        "irrigated_area_fraction",
        pl.col("pc11_pca_tot_work_p").alias("workers"),
        pl.col("pc11_pca_main_cl_p").alias("main_cultivators"),
        pl.col("pc11_pca_main_al_p").alias("main_agricultural_labourers"),
        pl.col("viirs_annual_mean").alias("nighttime_radiance_mean"),
        "pc11_vd_rd_nhw",
        "pc11_vd_rd_shw",
        "pc11_vd_rd_all_wthr",
        "pc11_vd_town_dist",
        "pc11_vd_subdistrict_hq_dist",
        _null("income_estimate_inr_per_year", pl.Float64),
        _null("demand_estimate_kwh_per_year", pl.Float64),
        _null("connection_capital_cost_inr", pl.Float64),
        _null("annual_return_estimate_inr", pl.Float64),
        _null("net_present_value_inr", pl.Float64),
        road_access_class(),
        pl.lit(False).alias("investment_model_ready"),
        pl.lit(
            "missing documented demand, tariff/revenue, technology cost, and verified grid route"
        ).alias("investment_model_blockers"),
    )
    villages = candidates.filter(pl.col("is_village_record"))
    has_assets = supply is not None and supply.height > 0
    near_supply = (
        nearest_substations(villages, supply)
        if has_assets
        else nearest_substations(villages.clear(), _empty({}))
    )
    near_line = nearest_lines(
        villages if lines is not None else villages.clear(),
        lines if lines is not None else _empty({}),
    )
    routes = (
        routes
        if routes is not None
        else _empty(
            {
                "shrid2": pl.String,
                "nearest_verified_supply_node_id": pl.String,
                "verified_route_cost": pl.Float64,
            }
        )
    )
    return (
        base.join(near_supply, on="shrid2", how="left")
        .join(near_line, on="shrid2", how="left")
        .join(routes, on="shrid2", how="left")
        .with_columns(
            proximity_band(),
            stage_expr(has_assets=has_assets, has_graph=has_graph),
        )
    )


def _routes(
    nodes: pl.DataFrame,
    verified_edges: pl.DataFrame,
    supply_node_ids: set[str],
    demand_node_ids: set[str],
) -> pl.DataFrame:
    """Least-cost routes over verified edges only; unreachable demand is omitted."""
    return (
        shortest_supply_paths(
            nodes.select("node_id"), verified_edges, supply_node_ids, demand_node_ids
        )
        .filter(pl.col("route_found"))
        .select("demand_node_id", "supply_node_id", "total_routing_cost")
    )


def _supply_reachability(
    nodes: pl.DataFrame, assets: pl.DataFrame, verified_edges: pl.DataFrame | None
) -> pl.DataFrame:
    """Plants and substations, each flagged by whether mapped lines reach a plant."""
    supply = assets.filter(pl.col("asset_type").is_in(SUPPLY_TYPES)).with_columns(
        pl.col("voltage_kv").cast(pl.Float64)
        if "voltage_kv" in assets.columns
        else _null("voltage_kv", pl.Float64)
    )
    plants = supply.filter(pl.col("asset_type") == "power_plant")
    if verified_edges is None or not plants.height:
        return supply.with_columns(
            _null("reaches_plant", pl.Boolean), _null("plant_route_km", pl.Float64)
        )
    reach = _routes(
        nodes,
        verified_edges,
        {f"asset:{asset_id}" for asset_id in plants["asset_id"]},
        {f"asset:{asset_id}" for asset_id in supply["asset_id"]},
    ).select(
        pl.col("demand_node_id").str.strip_prefix("asset:").alias("asset_id"),
        pl.col("total_routing_cost").alias("plant_route_km"),
    )
    return supply.join(reach, on="asset_id", how="left").with_columns(
        pl.col("plant_route_km").is_not_null().alias("reaches_plant")
    )


def build_network_outputs(
    candidates: pl.DataFrame,
    subdistricts: pl.DataFrame,
    external_dir: Path,
    output_dir: Path,
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    nodes, subdistrict_locations = _location_nodes(candidates, subdistricts)
    edges = _administrative_edges(candidates, subdistrict_locations)

    assets = read_power_assets(external_dir / "power_assets.parquet")
    power_edges = None
    edge_path = external_dir / "power_edges.parquet"
    if assets is None and edge_path.exists():
        raise ValueError(f"{edge_path}: power_assets.parquet must be staged first")
    if assets is not None:
        nodes = pl.concat([nodes, _asset_nodes(assets)], how="vertical")
        power_edges = read_power_edges(edge_path, set(nodes["node_id"]))
        if power_edges is not None:
            edges = pl.concat([edges, _power_edges(power_edges)], how="vertical")

    if nodes["node_id"].n_unique() != nodes.height:
        raise ValueError("Network node IDs are not unique")
    if edges["edge_id"].n_unique() != edges.height:
        raise ValueError("Network edge IDs are not unique")

    verified = (
        edges.filter(pl.col("edge_kind") == "verified_power_link")
        if power_edges is not None
        else None
    )
    supply = None
    routes = None
    if assets is not None:
        supply = _supply_reachability(nodes, assets, verified)
        supply.write_parquet(output_dir / "supply_assets.parquet", compression="zstd")
        touches_village = verified is not None and (
            verified["source_node_id"].str.starts_with("village:").any()
            or verified["target_node_id"].str.starts_with("village:").any()
        )
        if touches_village and supply.height:
            routes = _routes(
                nodes,
                verified,
                {f"asset:{asset_id}" for asset_id in supply["asset_id"]},
                set(
                    nodes.filter(
                        (pl.col("node_type") == "village")
                        & pl.col("planning_eligible").fill_null(False)
                    )["node_id"]
                ),
            ).select(
                pl.col("demand_node_id").str.strip_prefix("village:").alias("shrid2"),
                pl.col("supply_node_id").alias("nearest_verified_supply_node_id"),
                pl.col("total_routing_cost").alias("verified_route_cost"),
            )
    line_path = external_dir / "power_line_vertices.parquet"
    lines = pl.read_parquet(line_path) if line_path.exists() else None

    investment = _investment_inputs(
        candidates, supply, lines, routes, has_graph=verified is not None
    )
    nodes.write_parquet(output_dir / "network_nodes.parquet", compression="zstd")
    edges.write_parquet(output_dir / "network_edges.parquet", compression="zstd")
    investment.write_parquet(
        output_dir / "investment_inputs.parquet", compression="zstd"
    )
    _write_readiness_report(
        nodes, edges, investment, supply, output_dir / "optimization_readiness.md"
    )
    return nodes, edges, investment


def _write_readiness_report(
    nodes: pl.DataFrame,
    edges: pl.DataFrame,
    investment: pl.DataFrame,
    supply: pl.DataFrame | None,
    destination: Path,
) -> None:
    assets = nodes.filter(pl.col("node_type").is_in(SUPPLY_TYPES))
    routable = edges.filter(pl.col("edge_kind") == "verified_power_link")
    ready = investment.filter(pl.col("investment_model_ready")).height
    stage_counts = dict(investment["feasibility_stage"].value_counts().iter_rows())
    eligible = investment.filter(pl.col("planning_eligible"))
    band_counts = dict(eligible["grid_proximity_band"].value_counts().iter_rows())
    connected = (
        supply.filter(pl.col("reaches_plant").fill_null(False)).height
        if supply is not None
        else 0
    )
    lines = [
        "# Network and optimization readiness",
        "",
        f"- Location nodes: **{nodes.height:,}**",
        f"- Power plants/substations: **{assets.height:,}**",
        f"- Plants/substations joined to a plant by mapped lines: **{connected:,}**",
        f"- Administrative membership edges: **{edges.filter(pl.col('edge_kind') == 'administrative_membership').height:,}**",
        f"- Routable power edges: **{routable.height:,}**",
        f"- Villages with complete investment inputs: **{ready:,} / {investment.height:,}**",
        "",
        "Administrative edges organize geography and are not electrical infrastructure. Their straight-line length is descriptive only and has no routing cost.",
        "",
        "## Feasibility stage by village",
        "",
        *[f"- `{stage}`: **{stage_counts.get(stage, 0):,}**" for stage in STAGES],
        "",
        "## Straight-line distance from eligible villages to the nearest plant/substation",
        "",
        *[f"- {band}: **{band_counts.get(band, 0):,}**" for band in PROXIMITY_BANDS],
        "",
        "`mapped_grid_no_last_mile_link` means a line graph is staged but no edge reaches the village, so `nearest_supply_straight_line_km` and `nearest_power_line_km` are populated and `verified_route_cost` is not. Both distances are descriptive, not connection routes. `nearest_supply_reaches_plant` says whether mapped lines join that substation to any plant. It does not check capacity, voltage compatibility or ownership.",
        "",
        "## Blocking inputs",
        "",
        "1. Distribution-level (33/11 kV and LT) topology joining villages to substations.",
        "2. Capacity, loading and status snapshots for substations and lines.",
        "3. Demand estimates based on declared service levels and load assumptions.",
        "4. Technology-specific capital/O&M costs, losses, reliability and capacity constraints.",
        "5. Tariff, subsidy, productive-use or social-benefit assumptions needed to define return.",
        "",
        "The shortest-path engine runs on any staged graph, but no village route or ROI is reported until an edge reaches the village. A nearest-coordinate line is not presented as a feasible grid connection.",
    ]
    destination.write_text("\n".join(lines) + "\n")
