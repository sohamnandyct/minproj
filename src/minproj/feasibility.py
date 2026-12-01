"""Descriptive grid-proximity screen for villages.

Everything here is straight-line distance to mapped infrastructure. It ranks how
far a village is from the nearest substation or line; it is not a connection
route, a capacity check or a cost.
"""

from __future__ import annotations

import numpy as np
import polars as pl
from scipy.spatial import cKDTree

EARTH_RADIUS_KM = 6371.0088

STAGE_NO_ASSETS = "no_supply_assets"
STAGE_STRAIGHT_LINE = "assets_only_straight_line"
STAGE_NO_LAST_MILE = "mapped_grid_no_last_mile_link"
STAGE_ROUTED = "verified_route"
STAGES = [STAGE_NO_ASSETS, STAGE_STRAIGHT_LINE, STAGE_NO_LAST_MILE, STAGE_ROUTED]

PROXIMITY_BANDS = ["≤5 km", "5–10 km", "10–20 km", ">20 km", "unknown"]


def unit_vectors(latitude, longitude) -> np.ndarray:
    lat = np.radians(np.asarray(latitude, dtype=np.float64))
    lon = np.radians(np.asarray(longitude, dtype=np.float64))
    return np.column_stack(
        [np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)]
    )


def nearest_points(
    latitude, longitude, target_latitude, target_longitude
) -> tuple[np.ndarray, np.ndarray]:
    """Index and great-circle km of the nearest target for every query point.

    A KD-tree over unit-sphere vectors: chord order equals great-circle order, so
    the nearest neighbour is exact without projecting.
    """
    if not len(target_latitude):
        raise ValueError("at least one target point is required")
    tree = cKDTree(unit_vectors(target_latitude, target_longitude))
    chord, index = tree.query(unit_vectors(latitude, longitude))
    return index, 2 * EARTH_RADIUS_KM * np.arcsin(np.minimum(chord / 2, 1.0))


def _located(villages: pl.DataFrame) -> pl.DataFrame:
    return villages.filter(
        pl.col("latitude").is_not_null() & pl.col("longitude").is_not_null()
    )


def nearest_substations(
    villages: pl.DataFrame, substations: pl.DataFrame
) -> pl.DataFrame:
    """Nearest plant/substation per village, carrying its grid-reachability fields."""
    located = _located(villages)
    schema = {
        "shrid2": pl.String,
        "nearest_supply_asset_id": pl.String,
        "nearest_supply_asset_type": pl.String,
        "nearest_supply_voltage_kv": pl.Float64,
        "nearest_supply_straight_line_km": pl.Float64,
        "nearest_supply_reaches_plant": pl.Boolean,
        "nearest_supply_plant_route_km": pl.Float64,
    }
    if not located.height or not substations.height:
        return pl.DataFrame(schema=schema)
    index, distance = nearest_points(
        located["latitude"].to_numpy(),
        located["longitude"].to_numpy(),
        substations["latitude"].to_numpy(),
        substations["longitude"].to_numpy(),
    )
    picked = substations[index]
    return pl.DataFrame(
        {
            "shrid2": located["shrid2"],
            "nearest_supply_asset_id": picked["asset_id"],
            "nearest_supply_asset_type": picked["asset_type"],
            "nearest_supply_voltage_kv": picked["voltage_kv"],
            "nearest_supply_straight_line_km": distance,
            "nearest_supply_reaches_plant": picked["reaches_plant"],
            "nearest_supply_plant_route_km": picked["plant_route_km"],
        },
        schema=schema,
    )


def nearest_lines(villages: pl.DataFrame, line_vertices: pl.DataFrame) -> pl.DataFrame:
    located = _located(villages)
    schema = {
        "shrid2": pl.String,
        "nearest_power_line_km": pl.Float64,
        "nearest_power_line_voltage_kv": pl.Float64,
    }
    if not located.height or not line_vertices.height:
        return pl.DataFrame(schema=schema)
    index, distance = nearest_points(
        located["latitude"].to_numpy(),
        located["longitude"].to_numpy(),
        line_vertices["latitude"].to_numpy(),
        line_vertices["longitude"].to_numpy(),
    )
    return pl.DataFrame(
        {
            "shrid2": located["shrid2"],
            "nearest_power_line_km": distance,
            "nearest_power_line_voltage_kv": line_vertices["voltage_kv"].gather(index),
        },
        schema=schema,
    )


def road_access_class() -> pl.Expr:
    """Census road-access class. Describes last-mile access, not grid topology."""
    return (
        pl.when(pl.col("pc11_vd_rd_all_wthr") == 1)
        .then(pl.lit("all_weather"))
        .when((pl.col("pc11_vd_rd_nhw") == 1) | (pl.col("pc11_vd_rd_shw") == 1))
        .then(pl.lit("highway_adjacent"))
        .when(pl.col("pc11_vd_rd_all_wthr") == 0)
        .then(pl.lit("no_all_weather_road"))
        .otherwise(pl.lit("unknown"))
        .alias("last_mile_road_access")
    )


def proximity_band() -> pl.Expr:
    km = pl.col("nearest_supply_straight_line_km")
    return (
        pl.when(km.is_null())
        .then(pl.lit(PROXIMITY_BANDS[4]))
        .when(km <= 5)
        .then(pl.lit(PROXIMITY_BANDS[0]))
        .when(km <= 10)
        .then(pl.lit(PROXIMITY_BANDS[1]))
        .when(km <= 20)
        .then(pl.lit(PROXIMITY_BANDS[2]))
        .otherwise(pl.lit(PROXIMITY_BANDS[3]))
        .alias("grid_proximity_band")
    )


def stage_expr(*, has_assets: bool, has_graph: bool) -> pl.Expr:
    if not has_assets:
        return pl.lit(STAGE_NO_ASSETS).alias("feasibility_stage")
    fallback = STAGE_NO_LAST_MILE if has_graph else STAGE_STRAIGHT_LINE
    return (
        pl.when(pl.col("verified_route_cost").is_not_null())
        .then(pl.lit(STAGE_ROUTED))
        .otherwise(pl.lit(fallback))
        .alias("feasibility_stage")
    )
