"""Fetch long-term solar irradiance for India from NASA POWER.

NASA POWER's climatology endpoint returns monthly and annual all-sky surface
shortwave downward irradiance (ALLSKY_SFC_SW_DWN, kWh/m2/day) on a 1-degree
grid. The regional endpoint takes at most a 10x10-degree box, so India is
covered with a handful of requests. No API key is needed.
"""

from __future__ import annotations

import json
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import polars as pl

API = "https://power.larc.nasa.gov/api/temporal/climatology/regional"
PARAMETER = "ALLSKY_SFC_SW_DWN"
LAT_BANDS = [(6, 16), (16, 26), (26, 36), (28, 38)]
LON_BANDS = [(68, 78), (78, 88), (88, 98)]
MONTHS = [
    "JAN",
    "FEB",
    "MAR",
    "APR",
    "MAY",
    "JUN",
    "JUL",
    "AUG",
    "SEP",
    "OCT",
    "NOV",
    "DEC",
]


def _url(lat: tuple[int, int], lon: tuple[int, int]) -> str:
    return (
        f"{API}?latitude-min={lat[0]}&latitude-max={lat[1]}"
        f"&longitude-min={lon[0]}&longitude-max={lon[1]}"
        f"&parameters={PARAMETER}&community=RE&format=JSON"
    )


def fetch_ghi_grid(destination: Path, *, timeout: int = 120) -> pl.DataFrame:
    rows = []
    for lat in LAT_BANDS:
        for lon in LON_BANDS:
            url = _url(lat, lon)
            with urllib.request.urlopen(url, timeout=timeout) as response:
                payload = json.load(response)
            for feature in payload.get("features", []):
                x, y = feature["geometry"]["coordinates"][:2]
                values = feature["properties"]["parameter"][PARAMETER]
                monthly = [values[m] for m in MONTHS]
                if values.get("ANN") is None or min(monthly) < 0:
                    continue  # NASA POWER marks missing cells with -999
                rows.append(
                    {
                        "latitude": float(y),
                        "longitude": float(x),
                        "ghi_kwh_m2_day": float(values["ANN"]),
                        "ghi_worst_month_kwh_m2_day": float(min(monthly)),
                    }
                )
    if not rows:
        raise RuntimeError("NASA POWER returned no irradiance cells")
    grid = (
        pl.DataFrame(rows)
        .unique(["latitude", "longitude"], keep="first")
        .with_columns(
            pl.lit(API).alias("source_url"),
            pl.lit(datetime.now(UTC).date().isoformat()).alias("retrieved"),
        )
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    grid.write_parquet(destination, compression="zstd")
    return grid


def read_ghi_grid(path: Path) -> pl.DataFrame | None:
    if not path.exists():
        return None
    grid = pl.read_parquet(path)
    required = {"latitude", "longitude", "ghi_kwh_m2_day", "ghi_worst_month_kwh_m2_day"}
    if missing := required - set(grid.columns):
        raise ValueError(f"{path}: missing columns {sorted(missing)}")
    return grid
