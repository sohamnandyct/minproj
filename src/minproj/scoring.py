"""Gap detection, priority scoring, strategy assignment and phasing.

This is a transparent planning heuristic, not a cost optimisation. Every
threshold and weight lives in `ScoringConfig` and is echoed into the outputs so a
presentation can state exactly what was assumed.

Detection (planning-eligible villages only):
  persistent_gap      census 2011 records no domestic power AND 2021 night light
                      is at or below `dark_radiance` -> still dark ten years on
  likely_electrified  census records no power BUT 2021 light is above the
                      threshold -> probably connected since 2011; verify first
  weak_supply         census records power but mean summer/winter supply hours
                      are below `weak_supply_hours`
  served              everything else (not targeted)

Score (0-100) = 100 * (w_need * need + w_impact * impact + w_feasibility * feasibility)
  need         access gap (1 if unpowered, else 1 - hours/24) blended with
               darkness (1 - percentile rank of radiance)
  impact       percentile rank of households, blended with productive-use
               potential (agricultural workers share of workers)
  feasibility  all-weather road access blended with a distance decay to the
               nearest plant-linked substation

Strategy:
  weak_supply                                  -> reliability_upgrade
  gap & reachable on a chained feeder          -> grid_extension
  gap & households >= minigrid_households      -> mini_grid
  gap otherwise                                -> solar_home_systems
  likely_electrified                           -> verify_first

  "Reachable" comes from `feeders.plan_feeders`: still-dark villages are chained
  village to village from plant-linked substations (and, with
  `tap_powered_villages`, from already-powered villages), with every new span
  <= hop_km and the route back to the tap <= feeder_km. Without substation
  coordinates it falls back to a direct span <= hop_km.

Phase: score quantile within each build strategy (1 = top), so each programme
runs as its own track and every phase advances all four in parallel. A chained
village is never phased before the village that feeds it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import polars as pl

from .feeders import plan_feeders

STRATEGIES = [
    "grid_extension",
    "mini_grid",
    "solar_home_systems",
    "reliability_upgrade",
    "verify_first",
]
BUILD_STRATEGIES = STRATEGIES[:4]


@dataclass(frozen=True)
class ScoringConfig:
    dark_radiance: float = 0.25
    weak_supply_hours: float = 8.0
    hop_km: float = 10.0
    feeder_km: float = 20.0
    tap_powered_villages: bool = False
    distance_decay_km: float = 15.0
    minigrid_households: int = 150
    w_need: float = 0.40
    w_impact: float = 0.35
    w_feasibility: float = 0.25
    phases: int = 4

    def __post_init__(self) -> None:
        total = self.w_need + self.w_impact + self.w_feasibility
        if abs(total - 1) > 1e-9:
            raise ValueError(f"scoring weights must sum to 1, got {total}")
        if self.phases < 1:
            raise ValueError("phases must be at least 1")
        if self.hop_km <= 0 or self.feeder_km < self.hop_km:
            raise ValueError("need 0 < hop_km <= feeder_km")

    def as_dict(self) -> dict[str, float]:
        return asdict(self)


def _rank(column: str) -> pl.Expr:
    """Percentile rank in [0, 1]; nulls stay null."""
    values = pl.col(column)
    return (values.rank("average") - 1) / (values.count() - 1).clip(lower_bound=1)


def _mean_hours() -> pl.Expr:
    return pl.mean_horizontal(
        "domestic_supply_hours_summer", "domestic_supply_hours_winter"
    )


def detect(config: ScoringConfig) -> pl.Expr:
    power = pl.col("recorded_domestic_power_available")
    radiance = pl.col("nighttime_radiance_mean")
    hours = _mean_hours()
    return (
        pl.when(power.is_null())
        .then(pl.lit("insufficient_data"))
        .when((power == 0) & (radiance <= config.dark_radiance))
        .then(pl.lit("persistent_gap"))
        .when((power == 0) & (radiance > config.dark_radiance))
        .then(pl.lit("likely_electrified"))
        .when(power == 0)
        .then(pl.lit("persistent_gap"))
        .when(hours < config.weak_supply_hours)
        .then(pl.lit("weak_supply"))
        .otherwise(pl.lit("served"))
        .alias("detection_class")
    )


def _feeders(
    eligible: pl.DataFrame,
    substations: pl.DataFrame | None,
    config: ScoringConfig,
) -> pl.DataFrame:
    dark = eligible.filter(pl.col("detection_class") == "persistent_gap")
    if substations is None:
        # No coordinates for taps: a direct span to the nearest plant-linked substation.
        return dark.filter(
            pl.col("nearest_supply_reaches_plant").fill_null(False)
            & (pl.col("nearest_supply_straight_line_km") <= config.hop_km)
        ).select(
            "shrid2",
            pl.lit("substation").alias("feeder_parent_kind"),
            pl.col("nearest_supply_asset_id").alias("feeder_parent_id"),
            pl.lit(None, dtype=pl.Float64).alias("feeder_parent_latitude"),
            pl.lit(None, dtype=pl.Float64).alias("feeder_parent_longitude"),
            pl.col("nearest_supply_asset_id").alias("feeder_tap_id"),
            pl.col("nearest_supply_straight_line_km").alias("new_line_km"),
            pl.col("nearest_supply_straight_line_km").alias("feeder_route_km"),
            pl.col("nearest_supply_straight_line_km").alias("direct_tap_km"),
            pl.int_range(pl.len()).cast(pl.Int64).alias("feeder_order"),
        )
    taps = [
        substations.filter(pl.col("reaches_plant").fill_null(False)).select(
            pl.col("asset_id").alias("tap_id"),
            pl.lit("substation").alias("kind"),
            "latitude",
            "longitude",
        )
    ]
    if config.tap_powered_villages:
        taps.append(
            eligible.filter(
                pl.col("detection_class").is_in(["served", "weak_supply"])
                & pl.col("latitude").is_not_null()
            ).select(
                pl.col("shrid2").alias("tap_id"),
                pl.lit("powered_village").alias("kind"),
                "latitude",
                "longitude",
            )
        )
    return plan_feeders(
        dark.select("shrid2", "latitude", "longitude"),
        pl.concat(taps),
        hop_km=config.hop_km,
        feeder_km=config.feeder_km,
    )


def _respect_feeder_order(scored: pl.DataFrame) -> pl.DataFrame:
    """A chained village cannot be built before the village feeding it."""
    chained = scored.filter(pl.col("feeder_order").is_not_null()).sort("feeder_order")
    phase = dict(zip(chained["shrid2"], chained["phase"]))
    for village, kind, parent in chained.select(
        "shrid2", "feeder_parent_kind", "feeder_parent_id"
    ).iter_rows():
        if kind == "village" and phase[parent] > phase[village]:
            phase[village] = phase[parent]
    return scored.with_columns(
        pl.col("shrid2")
        .replace_strict(phase, default=None, return_dtype=pl.Int8)
        .fill_null(pl.col("phase"))
        .alias("phase")
    )


def score_villages(
    investment: pl.DataFrame,
    config: ScoringConfig | None = None,
    substations: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Score planning-eligible villages. `substations` (asset_id, latitude,
    longitude, reaches_plant) enables chained feeders; see module docstring."""
    config = config or ScoringConfig()
    eligible = investment.filter(pl.col("planning_eligible")).with_columns(
        detect(config),
        _mean_hours().alias("mean_supply_hours"),
    )
    eligible = eligible.join(
        _feeders(eligible, substations, config), on="shrid2", how="left"
    )
    components = eligible.with_columns(
        pl.when(pl.col("recorded_domestic_power_available") == 0)
        .then(1.0)
        .otherwise((1 - pl.col("mean_supply_hours") / 24).clip(0, 1))
        .alias("_access_gap"),
        (1 - _rank("nighttime_radiance_mean")).alias("_darkness"),
        _rank("beneficiary_households").alias("_size"),
        pl.when(pl.col("workers") > 0)
        .then(
            (
                (pl.col("main_cultivators") + pl.col("main_agricultural_labourers"))
                / pl.col("workers")
            ).clip(0, 1)
        )
        .alias("_productive"),
        pl.col("last_mile_road_access")
        .replace_strict(
            {
                "all_weather": 1.0,
                "highway_adjacent": 1.0,
                "no_all_weather_road": 0.0,
            },
            default=None,
            return_dtype=pl.Float64,
        )
        .alias("_road"),
        (-pl.col("nearest_supply_straight_line_km") / config.distance_decay_km)
        .exp()
        .alias("_proximity"),
    ).with_columns(
        pl.mean_horizontal("_access_gap", "_darkness").alias("need_score"),
        (0.7 * pl.col("_size") + 0.3 * pl.col("_productive").fill_null(0.5)).alias(
            "impact_score"
        ),
        (
            0.5 * pl.col("_road").fill_null(0.5)
            + 0.5 * pl.col("_proximity").fill_null(0.0)
        ).alias("feasibility_score"),
    )
    scored = components.with_columns(
        (
            100
            * (
                config.w_need * pl.col("need_score")
                + config.w_impact * pl.col("impact_score")
                + config.w_feasibility * pl.col("feasibility_score")
            )
        ).alias("priority_score"),
        _strategy(config).alias("strategy"),
    )
    rank_desc = (
        pl.col("priority_score").rank("ordinal", descending=True).over("strategy") - 1
    )
    phase = (
        pl.when(pl.col("strategy").is_in(BUILD_STRATEGIES))
        .then(1 + rank_desc * config.phases // pl.len().over("strategy"))
        .cast(pl.Int8)
        .alias("phase")
    )
    return _respect_feeder_order(scored.with_columns(phase)).select(
        "shrid2",
        "state_name",
        "district_name",
        "subdistrict_name",
        "village_name",
        "latitude",
        "longitude",
        "beneficiary_population",
        "beneficiary_households",
        "recorded_domestic_power_available",
        "mean_supply_hours",
        "nighttime_radiance_mean",
        "nearest_supply_asset_id",
        "nearest_supply_straight_line_km",
        "nearest_supply_reaches_plant",
        "last_mile_road_access",
        "detection_class",
        "need_score",
        "impact_score",
        "feasibility_score",
        "priority_score",
        "strategy",
        "phase",
        "feeder_parent_kind",
        "feeder_parent_id",
        "feeder_parent_latitude",
        "feeder_parent_longitude",
        "feeder_tap_id",
        "new_line_km",
        "feeder_route_km",
        "direct_tap_km",
        "feeder_order",
    )


def _strategy(config: ScoringConfig) -> pl.Expr:
    detection = pl.col("detection_class")
    gap = detection == "persistent_gap"
    return (
        pl.when(detection == "weak_supply")
        .then(pl.lit("reliability_upgrade"))
        .when(gap & pl.col("feeder_order").is_not_null())
        .then(pl.lit("grid_extension"))
        .when(gap & (pl.col("beneficiary_households") >= config.minigrid_households))
        .then(pl.lit("mini_grid"))
        .when(gap)
        .then(pl.lit("solar_home_systems"))
        .when(detection == "likely_electrified")
        .then(pl.lit("verify_first"))
        .otherwise(None)
    )
