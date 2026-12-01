"""Extract power plants, substations and a mapped line graph from an OSM PBF.

The output follows the normalized contract in docs/public-data.md, so the rest of
the pipeline treats OpenStreetMap like any other staged source. OSM is volunteer
mapped: every record keeps its element URL, and edge status says `osm_mapped`
rather than claiming utility verification.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np
import polars as pl
import pyogrio
import shapely
from scipy.spatial import cKDTree

from .feasibility import EARTH_RADIUS_KM, unit_vectors

OSM_CONFIG = Path(__file__).resolve().parents[2] / "config" / "osmconf_power.ini"
ASSET_TYPES = {"plant": "power_plant", "substation": "substation"}
LINE_TYPES = ["line", "minor_line", "cable"]
LINE_COST_UNIT = "km_along_osm_line"
# Coordinates are matched at 1e-7 degrees (about 1 cm): OSM ways that share a
# node share the exact coordinate, so this recovers the node identity GDAL drops.
COORD_SCALE = 10_000_000
# Vertex spacing used for village-to-line distance; bounds that error near 0.25 km.
DENSIFY_DEGREES = 0.005


@dataclass(frozen=True)
class OsmPowerFiles:
    assets: Path
    edges: Path
    line_vertices: Path


def osm_power_files(external_dir: Path) -> OsmPowerFiles:
    return OsmPowerFiles(
        external_dir / "power_assets.parquet",
        external_dir / "power_edges.parquet",
        external_dir / "power_line_vertices.parquet",
    )


def as_of_from_filename(path: Path) -> str:
    """Geofabrik extracts are named like `india-261009.osm.pbf` (YYMMDD)."""
    match = re.search(r"-(\d{2})(\d{2})(\d{2})\.osm\.pbf$", path.name)
    if not match:
        raise ValueError(
            f"cannot infer extract date from {path.name}; pass --osm-as-of"
        )
    year, month, day = (int(part) for part in match.groups())
    return date(2000 + year, month, day).isoformat()


def _read_layer(pbf: Path, layer: str):
    pyogrio.set_gdal_config_options(
        {"OSM_CONFIG_FILE": str(OSM_CONFIG), "OSM_MAX_TMPFILE_SIZE": "4000"}
    )
    return pyogrio.read_dataframe(pbf, layer=layer, where="power IS NOT NULL")


def _strings(values) -> list[str | None]:
    """GDAL/pandas give NaN for absent tags; normalize to None."""
    return [value if isinstance(value, str) and value else None for value in values]


def _parse_capacity_mw(value: str | None) -> float | None:
    """`plant:output:electricity` values such as `50 MW`, `1.2 GW`, `500 kW`."""
    if not value:
        return None
    match = re.fullmatch(
        r"\s*([0-9]+(?:\.[0-9]+)?)\s*(kW|MW|GW|MWp)?\s*", value, re.IGNORECASE
    )
    if not match:
        return None
    number = float(match.group(1))
    unit = (match.group(2) or "MW").lower()
    return number * {"kw": 1e-3, "mw": 1.0, "mwp": 1.0, "gw": 1e3}[unit]


def _parse_voltage_kv(value: str | None) -> float | None:
    """Highest of a `;`-separated volt list (`220000;132000` -> 220.0)."""
    if not value:
        return None
    volts = [float(part) for part in value.split(";") if part.strip().isdigit()]
    return max(volts) / 1000 if volts else None


def _assets(pbf: Path, as_of: str) -> pl.DataFrame:
    polygons = _read_layer(pbf, "multipolygons")
    polygons = polygons[polygons["power"].isin(list(ASSET_TYPES))].reset_index(
        drop=True
    )
    points = _read_layer(pbf, "points")
    points = points[points["power"].isin(list(ASSET_TYPES))].reset_index(drop=True)

    # A node tagged inside an already mapped footprint of the same type is the
    # same facility; keep the footprint.
    tree = shapely.STRtree(polygons.geometry.values)
    point_idx, polygon_idx = tree.query(points.geometry.values, predicate="within")
    duplicate = np.zeros(len(points), dtype=bool)
    same_type = (
        points["power"].to_numpy()[point_idx]
        == polygons["power"].to_numpy()[polygon_idx]
    )
    duplicate[point_idx[same_type]] = True
    points = points[~duplicate].reset_index(drop=True)

    way_ids = polygons["osm_way_id"]
    polygon_ids = np.where(
        way_ids.notna(),
        "w" + way_ids.astype(str),
        "r" + polygons["osm_id"].astype(str),
    )
    centers = shapely.point_on_surface(polygons.geometry.values)
    projected_area = polygons.geometry.to_crs("EPSG:7755").area.to_numpy()

    def frame(source, ids, geometry, radius_km) -> pl.DataFrame:
        kinds = {"w": "way", "r": "relation", "n": "node"}
        return pl.DataFrame(
            {
                "osm_ref": ids,
                "power": _strings(source["power"]),
                "name": _strings(source["name"]),
                "longitude": shapely.get_x(geometry),
                "latitude": shapely.get_y(geometry),
                "capacity_mw": [
                    _parse_capacity_mw(value)
                    for value in _strings(source["plant_output_electricity"])
                ],
                "voltage_kv": [
                    _parse_voltage_kv(value) for value in _strings(source["voltage"])
                ],
                "technology": _strings(source["plant_source"]),
                "footprint_radius_km": radius_km,
                "source_url": [
                    f"https://www.openstreetmap.org/{kinds[ref[0]]}/{ref[1:]}"
                    for ref in ids
                ],
            },
            schema_overrides={
                "name": pl.String,
                "technology": pl.String,
                "capacity_mw": pl.Float64,
                "voltage_kv": pl.Float64,
            },
        )

    combined = pl.concat(
        [
            frame(
                polygons,
                polygon_ids,
                centers,
                np.sqrt(projected_area / np.pi) / 1000,
            ),
            frame(
                points,
                "n" + points["osm_id"].astype(str).to_numpy(),
                points.geometry.values,
                np.zeros(len(points)),
            ),
        ]
    )
    return combined.select(
        (pl.lit("osm:") + pl.col("osm_ref")).alias("asset_id"),
        pl.col("power").replace_strict(ASSET_TYPES).alias("asset_type"),
        pl.coalesce(
            pl.col("name"),
            pl.lit("unnamed ") + pl.col("power") + pl.lit(" ") + pl.col("osm_ref"),
        ).alias("asset_name"),
        "latitude",
        "longitude",
        "capacity_mw",
        "voltage_kv",
        "technology",
        pl.lit("osm_mapped").alias("status"),
        "footprint_radius_km",
        "source_url",
        pl.lit(as_of).alias("as_of_date"),
    )


def _haversine_km(lat_a, lon_a, lat_b, lon_b) -> pl.Expr:
    d_lat = (lat_b - lat_a).radians() / 2
    d_lon = (lon_b - lon_a).radians() / 2
    value = d_lat.sin() ** 2 + lat_a.radians().cos() * lat_b.radians().cos() * (
        d_lon.sin() ** 2
    )
    return 2 * EARTH_RADIUS_KM * value.sqrt().arcsin()


def _line_graph(
    pbf: Path, as_of: str
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Split every power line at shared vertices; return junctions, pieces, vertices."""
    lines = _read_layer(pbf, "lines")
    lines = lines[lines["power"].isin(LINE_TYPES)].reset_index(drop=True)
    geometry = lines.geometry.values
    coords, way_index = shapely.get_coordinates(geometry, return_index=True)
    meta = pl.DataFrame(
        {
            "way": np.arange(len(lines)),
            "osm_id": lines["osm_id"].astype(str).to_numpy(),
            "power": _strings(lines["power"]),
            "voltage_kv": [
                _parse_voltage_kv(value) for value in _strings(lines["voltage"])
            ],
        }
    )
    vertices = (
        pl.DataFrame(
            {"way": way_index, "longitude": coords[:, 0], "latitude": coords[:, 1]}
        )
        .with_columns(
            pl.int_range(pl.len()).over("way").alias("seq"),
            pl.len().over("way").alias("way_vertices"),
            (pl.col("latitude") * COORD_SCALE).round().cast(pl.Int64).alias("lat_key"),
            (pl.col("longitude") * COORD_SCALE).round().cast(pl.Int64).alias("lon_key"),
        )
        .with_columns(
            (
                (pl.col("seq") == 0)
                | (pl.col("seq") == pl.col("way_vertices") - 1)
                | (pl.col("way").n_unique().over(["lat_key", "lon_key"]) > 1)
            ).alias("is_junction"),
            (
                pl.lit("osm:j")
                + pl.col("lat_key").cast(pl.String)
                + pl.lit("_")
                + pl.col("lon_key").cast(pl.String)
            ).alias("junction_id"),
        )
        .with_columns(
            pl.col("is_junction").cast(pl.Int32).cum_sum().over("way").alias("piece")
        )
    )

    segments = (
        vertices.with_columns(
            pl.col("latitude").shift(-1).over("way").alias("next_latitude"),
            pl.col("longitude").shift(-1).over("way").alias("next_longitude"),
            pl.col("junction_id").shift(-1).over("way").alias("next_junction_id"),
        )
        .filter(pl.col("next_latitude").is_not_null())
        .with_columns(
            _haversine_km(
                pl.col("latitude"),
                pl.col("longitude"),
                pl.col("next_latitude"),
                pl.col("next_longitude"),
            ).alias("segment_km")
        )
    )
    pieces = (
        segments.group_by(["way", "piece"], maintain_order=True)
        .agg(
            pl.col("junction_id").first().alias("source"),
            pl.col("next_junction_id").last().alias("target"),
            pl.col("segment_km").sum().alias("length_km"),
        )
        .filter(pl.col("source") != pl.col("target"))
        .join(meta, on="way")
    )
    edges = pieces.select(
        (
            pl.lit("osm:w")
            + pl.col("osm_id")
            + pl.lit(":")
            + pl.col("piece").cast(pl.String)
        ).alias("edge_id"),
        (pl.lit("asset:") + pl.col("source")).alias("source_node_id"),
        (pl.lit("asset:") + pl.col("target")).alias("target_node_id"),
        pl.col("length_km").alias("routing_cost"),
        pl.lit(LINE_COST_UNIT).alias("routing_cost_unit"),
        "length_km",
        "voltage_kv",
        pl.col("power").alias("line_type"),
        pl.lit("osm_mapped").alias("status"),
        (pl.lit("https://www.openstreetmap.org/way/") + pl.col("osm_id")).alias(
            "source_url"
        ),
        pl.lit(as_of).alias("as_of_date"),
    )
    used = pl.concat([pieces["source"], pieces["target"]]).unique()
    junctions = (
        vertices.filter(
            pl.col("is_junction") & pl.col("junction_id").is_in(used.implode())
        )
        .unique("junction_id", keep="first")
        .join(meta.select("way", "osm_id"), on="way")
        .select(
            pl.col("junction_id").alias("asset_id"),
            pl.lit("network_junction").alias("asset_type"),
            pl.lit("line junction").alias("asset_name"),
            "latitude",
            "longitude",
            (pl.lit("https://www.openstreetmap.org/way/") + pl.col("osm_id")).alias(
                "source_url"
            ),
            pl.lit(as_of).alias("as_of_date"),
        )
    )

    dense = shapely.segmentize(geometry, DENSIFY_DEGREES)
    dense_coords, dense_index = shapely.get_coordinates(dense, return_index=True)
    line_vertices = (
        pl.DataFrame(
            {
                "way": dense_index,
                "longitude": dense_coords[:, 0],
                "latitude": dense_coords[:, 1],
            }
        )
        .join(meta.select("way", "osm_id", "power", "voltage_kv"), on="way")
        .drop("way")
    )
    return junctions, edges, line_vertices


def _attachments(
    assets: pl.DataFrame, junctions: pl.DataFrame, snap_km: float, as_of: str
) -> pl.DataFrame:
    """Join each plant/substation to every line junction inside its footprint + snap."""
    tree = cKDTree(unit_vectors(junctions["latitude"], junctions["longitude"]))
    radius_km = assets["footprint_radius_km"].fill_null(0).to_numpy() + snap_km
    chord = 2 * np.sin(radius_km / (2 * EARTH_RADIUS_KM))
    centers = unit_vectors(assets["latitude"], assets["longitude"])
    asset_ids = assets["asset_id"].to_list()
    junction_ids = junctions["asset_id"].to_list()
    rows_asset, rows_junction, rows_km = [], [], []
    for position, hits in enumerate(tree.query_ball_point(centers, chord)):
        for hit in hits:
            gap = np.linalg.norm(centers[position] - tree.data[hit])
            rows_asset.append(asset_ids[position])
            rows_junction.append(junction_ids[hit])
            rows_km.append(2 * EARTH_RADIUS_KM * np.arcsin(min(gap / 2, 1.0)))
    frame = pl.DataFrame(
        {"asset": rows_asset, "junction": rows_junction, "km": rows_km},
        schema={"asset": pl.String, "junction": pl.String, "km": pl.Float64},
    )
    return frame.select(
        (
            pl.lit("osm:attach:") + pl.col("asset") + pl.lit(":") + pl.col("junction")
        ).alias("edge_id"),
        (pl.lit("asset:") + pl.col("asset")).alias("source_node_id"),
        (pl.lit("asset:") + pl.col("junction")).alias("target_node_id"),
        pl.col("km").alias("routing_cost"),
        pl.lit(LINE_COST_UNIT).alias("routing_cost_unit"),
        pl.col("km").alias("length_km"),
        pl.lit(None, dtype=pl.Float64).alias("voltage_kv"),
        pl.lit("footprint_attachment").alias("line_type"),
        pl.lit("osm_snapped").alias("status"),
        pl.lit("derived: footprint radius plus snap tolerance").alias("source_url"),
        pl.lit(as_of).alias("as_of_date"),
    )


def extract_osm_power(
    pbf: Path,
    external_dir: Path,
    *,
    as_of: str | None = None,
    snap_km: float = 0.3,
) -> OsmPowerFiles:
    as_of = as_of or as_of_from_filename(pbf)
    files = osm_power_files(external_dir)
    external_dir.mkdir(parents=True, exist_ok=True)

    assets = _assets(pbf, as_of)
    junctions, line_edges, line_vertices = _line_graph(pbf, as_of)
    attachments = _attachments(assets, junctions, snap_km, as_of)

    all_assets = pl.concat([assets, junctions], how="diagonal_relaxed")
    all_assets.write_parquet(files.assets, compression="zstd")
    pl.concat([line_edges, attachments], how="vertical").write_parquet(
        files.edges, compression="zstd"
    )
    line_vertices.write_parquet(files.line_vertices, compression="zstd")
    return files


def osm_outputs_current(pbf: Path, external_dir: Path) -> bool:
    files = osm_power_files(external_dir)
    paths = [files.assets, files.edges, files.line_vertices]
    if not all(path.exists() for path in paths):
        return False
    newest_input = max(
        pbf.stat().st_mtime,
        OSM_CONFIG.stat().st_mtime,
        Path(__file__).stat().st_mtime,
    )
    return min(path.stat().st_mtime for path in paths) > newest_input
