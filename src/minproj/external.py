from __future__ import annotations

from pathlib import Path

import polars as pl


def write_public_data_status(
    registry: Path, external_data_dir: Path, destination: Path
) -> pl.DataFrame:
    if not registry.exists():
        raise FileNotFoundError(f"Public-data registry not found: {registry}")
    sources = pl.read_csv(registry)
    required = {
        "source_id",
        "dimension",
        "authority",
        "discovery_url",
        "expected_local_file",
        "integration_status",
    }
    missing = required - set(sources.columns)
    if missing:
        raise ValueError(f"Public-data registry is missing columns: {sorted(missing)}")

    files = sources["expected_local_file"].to_list()
    status = sources.with_columns(
        pl.Series(
            "local_file_present",
            [(external_data_dir / name).is_file() for name in files],
        ),
        pl.Series(
            "local_path",
            [str(external_data_dir / name) for name in files],
        ),
    ).with_columns(
        pl.when(pl.col("local_file_present"))
        .then(pl.lit("staged_unvalidated"))
        .otherwise(pl.col("integration_status"))
        .alias("observed_status")
    )
    status.write_csv(destination)
    return status


def read_power_assets(path: Path) -> pl.DataFrame | None:
    if not path.exists():
        return None
    frame = pl.read_parquet(path)
    required = {
        "asset_id",
        "asset_type",
        "asset_name",
        "latitude",
        "longitude",
        "source_url",
        "as_of_date",
    }
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"{path}: missing required columns {sorted(missing)}")
    if frame["asset_id"].null_count() or frame["asset_id"].n_unique() != frame.height:
        raise ValueError(f"{path}: asset_id must be non-null and unique")
    for column in ("asset_type", "asset_name", "source_url", "as_of_date"):
        if frame[column].null_count():
            raise ValueError(f"{path}: {column} must be non-null")
    invalid_types = set(frame["asset_type"].drop_nulls().unique()) - {
        "power_plant",
        "substation",
        "network_junction",
    }
    if invalid_types:
        raise ValueError(
            f"{path}: unsupported asset_type values {sorted(invalid_types)}"
        )
    invalid_coordinates = frame.filter(
        pl.col("latitude").is_null()
        | pl.col("longitude").is_null()
        | ~pl.col("latitude").is_finite()
        | ~pl.col("longitude").is_finite()
        | ~pl.col("latitude").is_between(-90, 90)
        | ~pl.col("longitude").is_between(-180, 180)
    ).height
    if invalid_coordinates:
        raise ValueError(f"{path}: {invalid_coordinates} rows have invalid coordinates")
    return frame


def read_power_edges(path: Path, node_ids: set[str]) -> pl.DataFrame | None:
    if not path.exists():
        return None
    frame = pl.read_parquet(path)
    required = {
        "edge_id",
        "source_node_id",
        "target_node_id",
        "routing_cost",
        "source_url",
        "as_of_date",
    }
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"{path}: missing required columns {sorted(missing)}")
    if frame["edge_id"].null_count() or frame["edge_id"].n_unique() != frame.height:
        raise ValueError(f"{path}: edge_id must be non-null and unique")
    for column in ("source_node_id", "target_node_id", "source_url", "as_of_date"):
        if frame[column].null_count():
            raise ValueError(f"{path}: {column} must be non-null")
    unknown = (
        set(frame["source_node_id"].drop_nulls())
        | set(frame["target_node_id"].drop_nulls())
    ) - node_ids
    if unknown:
        sample = sorted(unknown)[:5]
        raise ValueError(f"{path}: edges reference unknown assets, e.g. {sample}")
    invalid_costs = frame.filter(
        pl.col("routing_cost").is_null()
        | ~pl.col("routing_cost").is_finite()
        | (pl.col("routing_cost") < 0)
    ).height
    if invalid_costs:
        raise ValueError(f"{path}: {invalid_costs} rows have invalid routing_cost")
    return frame
