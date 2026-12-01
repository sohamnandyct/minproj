"""Chain still-dark villages into feeders grown from grid tap points.

Rural 11 kV feeders run village to village rather than one line per village.
This grows a forest from every tap point (plant-linked substations, and
optionally already-powered villages) with Prim's algorithm: repeatedly add the
shortest new span from the connected set to an unconnected village, subject to

  span  <= hop_km     longest single new line
  route <= feeder_km  length along the new line back to the tap point

Prim on span length gives the minimum total new line for the villages reached.
Spans are straight lines, so lengths are lower bounds on real line routes, and
no capacity or voltage-drop check is made.
"""

from __future__ import annotations

import heapq

import numpy as np
import polars as pl
from scipy.spatial import cKDTree

from .feasibility import EARTH_RADIUS_KM, unit_vectors

FEEDER_SCHEMA = {
    "shrid2": pl.String,
    "feeder_parent_kind": pl.String,
    "feeder_parent_id": pl.String,
    "feeder_parent_latitude": pl.Float64,
    "feeder_parent_longitude": pl.Float64,
    "feeder_tap_id": pl.String,
    "new_line_km": pl.Float64,
    "feeder_route_km": pl.Float64,
    "direct_tap_km": pl.Float64,
    "feeder_order": pl.Int64,
}


def _chord(km: float) -> float:
    return 2 * np.sin(km / (2 * EARTH_RADIUS_KM))


def _km(chord: np.ndarray | float) -> np.ndarray | float:
    return 2 * EARTH_RADIUS_KM * np.arcsin(np.minimum(np.asarray(chord) / 2, 1.0))


def plan_feeders(
    villages: pl.DataFrame,
    taps: pl.DataFrame,
    *,
    hop_km: float,
    feeder_km: float,
) -> pl.DataFrame:
    """Connect `villages` (shrid2, latitude, longitude) to `taps` (tap_id, kind,
    latitude, longitude). Returns one row per connected village."""
    villages = villages.filter(
        pl.col("latitude").is_not_null() & pl.col("longitude").is_not_null()
    )
    if not villages.height or not taps.height:
        return pl.DataFrame(schema=FEEDER_SCHEMA)
    points = unit_vectors(villages["latitude"], villages["longitude"])
    tap_points = unit_vectors(taps["latitude"], taps["longitude"])
    tree = cKDTree(points)
    direct_chord, nearest_tap = cKDTree(tap_points).query(points)
    direct = _km(direct_chord)

    # heap entries: (span_km, route_km, village, parent_village or -1, tap_index)
    heap = [
        (direct[i], direct[i], i, -1, nearest_tap[i])
        for i in range(len(points))
        if direct[i] <= min(hop_km, feeder_km)
    ]
    heapq.heapify(heap)
    connected = np.zeros(len(points), dtype=bool)
    rows: list[tuple] = []
    reach = _chord(hop_km)
    while heap:
        span, route, index, parent, tap = heapq.heappop(heap)
        if connected[index]:
            continue
        connected[index] = True
        rows.append((index, parent, tap, span, route))
        for neighbour in tree.query_ball_point(points[index], reach):
            if connected[neighbour]:
                continue
            step = float(_km(np.linalg.norm(points[index] - points[neighbour])))
            if route + step <= feeder_km:
                heapq.heappush(heap, (step, route + step, neighbour, index, tap))

    ids = villages["shrid2"].to_list()
    lat = villages["latitude"].to_numpy()
    lon = villages["longitude"].to_numpy()
    tap_ids = taps["tap_id"].to_list()
    tap_kind = taps["kind"].to_list()
    tap_lat = taps["latitude"].to_numpy()
    tap_lon = taps["longitude"].to_numpy()
    return pl.DataFrame(
        [
            (
                ids[index],
                "village" if parent >= 0 else tap_kind[tap],
                ids[parent] if parent >= 0 else tap_ids[tap],
                float(lat[parent] if parent >= 0 else tap_lat[tap]),
                float(lon[parent] if parent >= 0 else tap_lon[tap]),
                tap_ids[tap],
                float(span),
                float(route),
                float(direct[index]),
                order,
            )
            for order, (index, parent, tap, span, route) in enumerate(rows)
        ],
        schema=FEEDER_SCHEMA,
        orient="row",
    )
