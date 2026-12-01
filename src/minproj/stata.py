from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from pathlib import Path

import polars as pl
import pyreadstat
from rich.console import Console

_console = Console(highlight=False)


def find_file(name: str, data_dir: Path = Path("data")) -> Path:
    matches = list(data_dir.rglob(name))
    if len(matches) != 1:
        raise FileNotFoundError(
            f"{name}: found {len(matches)} matches under {data_dir}"
        )
    return matches[0]


def discover_stata(data_dir: Path) -> list[Path]:
    return sorted(data_dir.rglob("*.dta"))


def stata_metadata(path: Path):
    _, metadata = pyreadstat.read_dta(path, metadataonly=True, output_format="polars")
    return metadata


def _cache_path(path: Path, columns: list[str], cache_dir: Path) -> Path:
    identity = [str(path.resolve()), *columns]
    digest = hashlib.sha1("\0".join(identity).encode()).hexdigest()[:12]
    return cache_dir / f"{path.stem}.{digest}.parquet"


def load_stata_lazy(
    path: Path,
    columns: Iterable[str],
    cache_dir: Path,
    cache: str = "use",
) -> pl.LazyFrame:
    columns = list(dict.fromkeys(columns))
    metadata = stata_metadata(path)
    missing = sorted(set(columns) - set(metadata.column_names))
    if missing:
        raise ValueError(
            f"{path.name} is missing required columns: {', '.join(missing)}"
        )

    cached = _cache_path(path, columns, cache_dir)
    if (
        cache == "use"
        and cached.exists()
        and cached.stat().st_mtime >= path.stat().st_mtime
    ):
        _console.print(f"[dim]cache: {path.name} -> {cached.name}[/dim]")
        return pl.scan_parquet(cached)

    _console.print(
        f"stata: {path.name} ({metadata.number_rows:,} rows, {len(columns)} projected columns)"
    )
    frame, _ = pyreadstat.read_dta(path, usecols=columns, output_format="polars")
    if cache != "off":
        cache_dir.mkdir(parents=True, exist_ok=True)
        frame.write_parquet(cached, compression="zstd")
    return frame.lazy()


def _granularity(filename: str) -> str:
    if "key" in filename:
        return "geographic crosswalk"
    if filename.endswith("_shrid.dta"):
        return "SHRUG place/polygon"
    if "pc11subdist" in filename:
        return "2011 Census subdistrict"
    if "pc11dist" in filename:
        return "2011 Census district"
    if "con07" in filename:
        return "2007 constituency"
    if "con08" in filename:
        return "2008 constituency"
    if filename.endswith("_ua.dta"):
        return "urban agglomeration"
    return "not documented"


def _time_period(filename: str, file_label: str | None, columns: list[str]) -> str:
    if "year" in columns:
        return "row-specific: year"
    match = re.search(r"\b(19|20)\d{2}(?:\s*[-–]\s*(?:19|20)\d{2})?", file_label or "")
    if match:
        return match.group(0)
    if "pc11" in filename:
        return "2011 Census"
    if "pc01" in filename:
        return "2001 Census"
    if "pc91" in filename:
        return "1991 Census"
    return "not documented"


def _unit(column: str, label: str) -> str:
    text = f"{column} {label}".lower()
    if "hectare" in text:
        return "hectares"
    if "sq. km" in text or "square km" in text:
        return "square kilometres"
    if "per day" in text and "hour" in text:
        return "hours/day"
    if "dist (km)" in text or "distance in km" in text:
        return "kilometres"
    if "household" in text and ("number" in text or "total" in text):
        return "households"
    if "population" in text and any(
        word in text for word in ("count", "total", "number")
    ):
        return "people"
    return ""


def _aggregation(column: str, label: str) -> str:
    text = f"{column} {label}".lower()
    if column.endswith("_id") or column in {
        "shrid1",
        "shrid2",
        "year",
        "category",
        "index",
    }:
        return "not aggregate"
    if any(word in column for word in ("name", "polysource")):
        return "not aggregate"
    if "power supply for" in text and "hour" not in text:
        return "count/fraction by code"
    if "hour" in text or "mean" in text or "latitude" in text or "longitude" in text:
        return "weighted mean when weights exist"
    if any(
        word in text
        for word in (
            "population",
            "household",
            "area",
            "total night light",
            "number of",
        )
    ):
        return "sum"
    if "minimum" in text:
        return "minimum"
    if "maximum" in text:
        return "maximum"
    return "not documented"


def _profile_file(path: Path, chunk_size: int = 100_000) -> dict[str, dict]:
    metadata = stata_metadata(path)
    states = {
        column: {"missing": 0, "min": None, "max": None, "values": set(), "many": False}
        for column in metadata.column_names
    }
    total = 0
    for frame, _ in pyreadstat.read_file_in_chunks(
        pyreadstat.read_dta,
        path,
        chunksize=chunk_size,
        output_format="polars",
    ):
        total += frame.height
        nulls = frame.null_count().row(0)
        for column, dtype, null_count in zip(
            frame.columns, frame.dtypes, nulls, strict=True
        ):
            state = states[column]
            state["missing"] += null_count
            series = frame[column].drop_nulls()
            if dtype.is_numeric() and len(series):
                low, high = series.min(), series.max()
                state["min"] = low if state["min"] is None else min(state["min"], low)
                state["max"] = high if state["max"] is None else max(state["max"], high)
            if not state["many"]:
                state["values"].update(series.unique().head(21).to_list())
                if len(state["values"]) > 20 or series.n_unique() > 20:
                    state["many"] = True
                    state["values"].clear()
    for state in states.values():
        state["missing_pct"] = 100 * state.pop("missing") / total if total else None
    return states


def build_schema_inventory(data_dir: Path, destination: Path) -> pl.DataFrame:
    rows: list[dict] = []
    paths = discover_stata(data_dir)
    for index, path in enumerate(paths, 1):
        metadata = stata_metadata(path)
        print(f"inventory [{index}/{len(paths)}]: {path.name}")
        profiles = _profile_file(path)
        period = _time_period(path.name, metadata.file_label, metadata.column_names)
        for column in metadata.column_names:
            label = metadata.column_names_to_labels.get(column) or ""
            profile = profiles[column]
            rows.append(
                {
                    "dataset": str(path.relative_to(data_dir)),
                    "dataset_description": metadata.file_label or "",
                    "column": column,
                    "column_label": label,
                    "data_type": metadata.readstat_variable_types.get(column, ""),
                    "missing_pct": profile["missing_pct"],
                    "observed_min": profile["min"],
                    "observed_max": profile["max"],
                    "categorical_values": (
                        json.dumps(
                            sorted(profile["values"], key=lambda value: str(value))
                        )
                        if not profile["many"]
                        else ""
                    ),
                    "measurement_unit": _unit(column, label),
                    "geographic_granularity": _granularity(path.name),
                    "time_period": period,
                    "suitable_aggregation": _aggregation(column, label),
                }
            )
    inventory = pl.DataFrame(rows)
    destination.parent.mkdir(parents=True, exist_ok=True)
    inventory.write_csv(destination)
    return inventory
