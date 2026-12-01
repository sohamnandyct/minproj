"""Numbers behind the technical appendix of the presentation.

Everything here is recomputed from pipeline frames, so the slides never carry a
hand-typed figure. The sensitivity and robustness runs rescore the full table
with one parameter changed at a time.
"""

from __future__ import annotations

from dataclasses import replace

import polars as pl

from .scoring import ScoringConfig, score_villages

HOP_KM_SWEEP = [5.0, 10.0, 15.0]
RADIANCE_SWEEP = [0.1, 0.25, 0.5, 1.0]
CONNECT = ["grid_extension", "mini_grid", "solar_home_systems"]


def _counts(scored: pl.DataFrame, column: str) -> dict[str, int]:
    return {
        key: int(value)
        for key, value in scored[column].value_counts().iter_rows()
        if key is not None
    }


def _funnel(candidates: pl.DataFrame) -> dict[str, object]:
    named = candidates.filter(pl.col("is_village_record"))
    reasons = (
        named.select(pl.col("exclusion_reasons").explode().alias("reason"))
        .drop_nulls()
        .group_by("reason")
        .len()
        .sort("len", descending=True)
    )
    return {
        "raw": candidates.height,
        "named": named.height,
        "eligible": int(named["planning_eligible"].sum()),
        "reasons": [[reason, int(count)] for reason, count in reasons.iter_rows()],
    }


def _grid(
    nodes: pl.DataFrame, edges: pl.DataFrame, supply: pl.DataFrame | None
) -> dict:
    power = edges.filter(pl.col("edge_kind") == "verified_power_link")
    lines = power.filter(pl.col("edge_id").str.starts_with("osm:w"))
    attach = power.filter(pl.col("edge_id").str.starts_with("osm:attach:"))
    types = _counts(nodes, "node_type")
    substations = (
        supply.filter(pl.col("asset_type") == "substation")
        if supply is not None
        else pl.DataFrame({"reaches_plant": []})
    )
    return {
        "plants": types.get("power_plant", 0),
        "substations": types.get("substation", 0),
        "junctions": types.get("network_junction", 0),
        "line_pieces": lines.height,
        "line_km": round(float(lines["length_km"].sum() or 0)),
        "attachments": attach.height,
        "substations_linked": int(substations["reaches_plant"].fill_null(False).sum()),
    }


def _agreement(scored: pl.DataFrame, config: ScoringConfig) -> list[dict]:
    """Share lit from space, by census power status: a consistency check."""
    known = scored.filter(
        pl.col("recorded_domestic_power_available").is_not_null()
        & pl.col("nighttime_radiance_mean").is_not_null()
    )
    rows = (
        known.group_by("recorded_domestic_power_available")
        .agg(
            pl.len().alias("villages"),
            (pl.col("nighttime_radiance_mean") > config.dark_radiance)
            .mean()
            .alias("lit_share"),
            pl.col("nighttime_radiance_mean").median().alias("median_radiance"),
        )
        .sort("recorded_domestic_power_available")
    )
    return [
        {
            "census_power": int(row["recorded_domestic_power_available"]),
            "villages": int(row["villages"]),
            "lit_share": round(row["lit_share"], 4),
            "median_radiance": round(row["median_radiance"], 3),
        }
        for row in rows.to_dicts()
    ]


def _components(scored: pl.DataFrame) -> list[dict]:
    rows = (
        scored.filter(pl.col("strategy").is_not_null())
        .group_by("strategy")
        .agg(
            *[
                pl.col(column).quantile(q).alias(f"{column}_{name}")
                for column in ("need_score", "impact_score", "feasibility_score")
                for q, name in ((0.25, "q1"), (0.5, "med"), (0.75, "q3"))
            ]
        )
        .to_dicts()
    )
    return [
        {
            key: round(value, 3) if isinstance(value, float) else value
            for key, value in row.items()
        }
        for row in rows
    ]


def _phase_one(scored: pl.DataFrame) -> set[str]:
    return set(scored.filter(pl.col("phase") == 1)["shrid2"])


def technical_stats(
    investment: pl.DataFrame,
    scored: pl.DataFrame,
    candidates: pl.DataFrame,
    nodes: pl.DataFrame,
    edges: pl.DataFrame,
    supply: pl.DataFrame | None,
    config: ScoringConfig,
) -> dict[str, object]:
    substations = (
        supply.filter(pl.col("asset_type") == "substation")
        if supply is not None
        else None
    )

    def rescore(alt: ScoringConfig) -> pl.DataFrame:
        return score_villages(investment, alt, substations)

    scenarios = [
        (f"Direct only, ≤ {km:g} km", replace(config, hop_km=km, feeder_km=km))
        for km in HOP_KM_SWEEP
    ] + [
        (
            f"Chained, spans ≤ {km:g} km, route ≤ {max(km, config.feeder_km):g} km",
            replace(config, hop_km=km, feeder_km=max(km, config.feeder_km)),
        )
        for km in HOP_KM_SWEEP
    ]
    scenarios.append(
        ("Chained + tap powered villages", replace(config, tap_powered_villages=True))
    )
    grid_sweep = []
    for label, alt in scenarios:
        alt_scored = rescore(alt)
        counts = _counts(alt_scored, "strategy")
        grid = alt_scored.filter(pl.col("strategy") == "grid_extension")
        grid_sweep.append(
            {
                "label": label,
                "current": alt == config,
                "line_km": round(float(grid["new_line_km"].sum() or 0)),
                **{key: counts.get(key, 0) for key in CONNECT},
            }
        )
    radiance_sweep = []
    for threshold in RADIANCE_SWEEP:
        counts = _counts(
            rescore(replace(config, dark_radiance=threshold)), "detection_class"
        )
        radiance_sweep.append(
            {
                "value": threshold,
                "persistent_gap": counts.get("persistent_gap", 0),
                "likely_electrified": counts.get("likely_electrified", 0),
            }
        )

    base_phase_one = _phase_one(scored)
    robustness = []
    for label, weights in (
        ("Equal weights", (1 / 3, 1 / 3, 1 / 3)),
        ("Need-heavy 60/25/15", (0.60, 0.25, 0.15)),
        ("Feasibility-heavy 25/25/50", (0.25, 0.25, 0.50)),
    ):
        alt = rescore(
            replace(
                config, w_need=weights[0], w_impact=weights[1], w_feasibility=weights[2]
            ),
        )
        kept = len(base_phase_one & _phase_one(alt)) / max(len(base_phase_one), 1)
        joined = scored.select("shrid2", "priority_score").join(
            alt.select("shrid2", pl.col("priority_score").alias("alt")), on="shrid2"
        )
        rho = joined.select(pl.corr("priority_score", "alt", method="spearman")).item()
        robustness.append(
            {
                "label": label,
                "phase_one_kept": round(kept, 4),
                "spearman": round(rho, 4),
            }
        )

    radiance = scored["nighttime_radiance_mean"].drop_nulls()
    return {
        "funnel": _funnel(candidates),
        "grid": _grid(nodes, edges, supply),
        "agreement": _agreement(scored, config),
        "radiance_quantiles": [
            round(float(radiance.quantile(q)), 3) for q in (0.1, 0.25, 0.5, 0.75, 0.9)
        ],
        "components": _components(scored),
        "grid_sweep": grid_sweep,
        "radiance_sweep": radiance_sweep,
        "robustness": robustness,
    }
