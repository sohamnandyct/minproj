"""Capital cost of each village's assigned strategy, from sourced unit costs.

Unit costs live in config/cost_assumptions.csv with their source, URL and date;
rows marked `assumption` are design choices with no public norm. All figures
are capital cost in INR at the source's price date, excluding GST and land.

  grid_extension      new 11 kV span + transformers + LT network + connections
  mini_grid           PV + battery sized from NASA POWER irradiance
                      + LT network + connections
  solar_home_systems  one standalone pack per household
  reliability_upgrade one 63 kVA transformer augmentation per village
  verify_first        nothing until verified
"""

from __future__ import annotations

from pathlib import Path

import polars as pl

from .feasibility import nearest_points

REQUIRED = {
    "line_11kv_per_km",
    "lt_line_per_km",
    "dt_25kva",
    "dt_63kva",
    "household_connection",
    "solar_pack_per_w",
    "solar_pack_per_w_special",
    "minigrid_per_w",
    "minigrid_per_w_special",
    "shs_wp_per_household",
    "households_per_dt",
    "lt_km_per_dt",
    "minigrid_kwh_per_household_day",
    "minigrid_performance_ratio",
}
# MNRE "special category": north-eastern and hilly states, islands and UTs.
SPECIAL_STATES = {
    "arunachal pradesh",
    "assam",
    "manipur",
    "meghalaya",
    "mizoram",
    "nagaland",
    "sikkim",
    "tripura",
    "himachal pradesh",
    "uttarakhand",
    "jammu kashmir",
    "andaman nicobar islands",
    "lakshadweep",
}
DEFAULT_GHI = 5.0


def load_costs(path: Path) -> tuple[dict[str, float], pl.DataFrame]:
    table = pl.read_csv(path)
    if missing := REQUIRED - set(table["item"]):
        raise ValueError(f"{path}: missing cost items {sorted(missing)}")
    if table.filter(pl.col("value") <= 0).height:
        raise ValueError(f"{path}: cost values must be positive")
    bad = table.filter((pl.col("kind") == "published") & pl.col("source_url").is_null())
    if bad.height:
        raise ValueError(
            f"{path}: published items need a source_url: {bad['item'].to_list()}"
        )
    return dict(zip(table["item"], table["value"].cast(pl.Float64))), table


def attach_irradiance(scored: pl.DataFrame, ghi: pl.DataFrame | None) -> pl.DataFrame:
    located = scored.filter(pl.col("latitude").is_not_null())
    if ghi is None or not ghi.height or not located.height:
        return scored.with_columns(
            pl.lit(DEFAULT_GHI).alias("ghi_kwh_m2_day"),
            pl.lit("default").alias("ghi_source"),
        )
    index, _ = nearest_points(
        located["latitude"].to_numpy(),
        located["longitude"].to_numpy(),
        ghi["latitude"].to_numpy(),
        ghi["longitude"].to_numpy(),
    )
    values = pl.DataFrame(
        {
            "shrid2": located["shrid2"],
            "ghi_kwh_m2_day": ghi["ghi_kwh_m2_day"].gather(index),
        }
    )
    return (
        scored.join(values, on="shrid2", how="left")
        .with_columns(
            pl.when(pl.col("ghi_kwh_m2_day").is_null())
            .then(pl.lit("default"))
            .otherwise(pl.lit("nasa_power"))
            .alias("ghi_source")
        )
        .with_columns(pl.col("ghi_kwh_m2_day").fill_null(DEFAULT_GHI))
    )


def cost_villages(
    scored: pl.DataFrame, costs: dict[str, float], ghi: pl.DataFrame | None = None
) -> pl.DataFrame:
    c = costs
    frame = attach_irradiance(scored, ghi)
    hh = pl.col("beneficiary_households").fill_null(0).clip(lower_bound=0)
    special = pl.col("state_name").is_in(list(SPECIAL_STATES))
    strategy = pl.col("strategy")
    dts = (hh / c["households_per_dt"]).ceil().clip(lower_bound=1)
    kwp = (
        hh
        * c["minigrid_kwh_per_household_day"]
        / (pl.col("ghi_kwh_m2_day") * c["minigrid_performance_ratio"])
    )
    networked = strategy.is_in(["grid_extension", "mini_grid"])
    frame = frame.with_columns(
        pl.when(networked).then(dts).otherwise(None).alias("transformers"),
        pl.when(strategy == "mini_grid")
        .then(kwp)
        .otherwise(None)
        .alias("minigrid_kwp"),
    )
    parts = frame.with_columns(
        pl.when(strategy == "grid_extension")
        .then(pl.col("new_line_km").fill_null(0) * c["line_11kv_per_km"])
        .otherwise(0.0)
        .alias("capex_line_inr"),
        pl.when(networked)
        .then(
            pl.col("transformers")
            * (
                pl.when(strategy == "grid_extension").then(c["dt_25kva"]).otherwise(0.0)
                + c["lt_km_per_dt"] * c["lt_line_per_km"]
            )
        )
        .when(strategy == "reliability_upgrade")
        .then(c["dt_63kva"])
        .otherwise(0.0)
        .alias("capex_distribution_inr"),
        pl.when(networked)
        .then(hh * c["household_connection"])
        .otherwise(0.0)
        .alias("capex_connections_inr"),
        pl.when(strategy == "mini_grid")
        .then(
            pl.col("minigrid_kwp")
            * 1000
            * pl.when(special)
            .then(c["minigrid_per_w_special"])
            .otherwise(c["minigrid_per_w"])
        )
        .when(strategy == "solar_home_systems")
        .then(
            hh
            * c["shs_wp_per_household"]
            * pl.when(special)
            .then(c["solar_pack_per_w_special"])
            .otherwise(c["solar_pack_per_w"])
        )
        .otherwise(0.0)
        .alias("capex_generation_inr"),
        special.alias("mnre_special_category"),
    )
    return parts.with_columns(
        pl.when(strategy.is_null() | (strategy == "verify_first"))
        .then(None)
        .otherwise(
            pl.sum_horizontal(
                "capex_line_inr",
                "capex_distribution_inr",
                "capex_connections_inr",
                "capex_generation_inr",
            )
        )
        .alias("capex_inr")
    ).with_columns(
        pl.when(hh > 0).then(pl.col("capex_inr") / hh).alias("capex_per_household_inr")
    )
