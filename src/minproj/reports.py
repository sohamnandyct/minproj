from __future__ import annotations

from itertools import combinations
from pathlib import Path

import polars as pl

from .joins import JoinAudit
from .pipeline import PipelineConfig


def _format(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value).replace("|", "\\|").replace("\n", " ")


def markdown_table(frame: pl.DataFrame) -> str:
    if not frame.width:
        return "_No columns._"
    header = "| " + " | ".join(frame.columns) + " |"
    rule = "| " + " | ".join("---" for _ in frame.columns) + " |"
    body = [
        "| " + " | ".join(_format(value) for value in row) + " |"
        for row in frame.rows()
    ]
    return "\n".join([header, rule, *body])


def _reason_counts(frame: pl.DataFrame) -> pl.DataFrame:
    return (
        frame.select(pl.col("exclusion_reasons").explode().alias("rule"))
        .filter(pl.col("rule").is_not_null())
        .group_by("rule")
        .len(name="affected_villages")
        .sort("affected_villages", descending=True)
    )


def write_data_quality_report(
    villages: pl.DataFrame,
    candidates: pl.DataFrame,
    audits: list[JoinAudit],
    config: PipelineConfig,
    destination: Path,
) -> None:
    flag_columns = [
        column for column in candidates.columns if column.startswith("flag_")
    ]
    flag_counts = pl.DataFrame(
        {
            "flag": flag_columns + ["policy_extremely_small"],
            "affected_villages": [
                candidates.filter(pl.col("is_village_record"))
                .select(pl.col(column).sum())
                .item()
                for column in flag_columns + ["policy_extremely_small"]
            ],
        }
    ).sort("affected_villages", descending=True)
    reasons = _reason_counts(candidates.filter(pl.col("is_village_record")))

    reason_names = reasons["rule"].to_list()
    intersections = []
    village_candidates = candidates.filter(pl.col("is_village_record"))
    for left, right in combinations(reason_names, 2):
        count = village_candidates.select(
            (
                pl.col("exclusion_reasons").list.contains(left)
                & pl.col("exclusion_reasons").list.contains(right)
            ).sum()
        ).item()
        if count:
            intersections.append(
                {"rule_a": left, "rule_b": right, "intersection": count}
            )
    intersection_frame = (
        pl.DataFrame(intersections).sort("intersection", descending=True)
        if intersections
        else pl.DataFrame({"rule_a": [], "rule_b": [], "intersection": []})
    )

    summary = candidates.select(
        pl.len().alias("raw_primary_records"),
        pl.col("is_village_record").sum().alias("records_named_as_villages"),
        pl.col("planning_eligible").sum().alias("planning_eligible_records"),
    ).row(0, named=True)
    subdistrict_name_conflicts = (
        candidates.filter(
            pl.col("is_village_record") & pl.col("pc11_subdistrict_id").is_not_null()
        )
        .group_by(["pc11_state_id", "pc11_district_id", "pc11_subdistrict_id"])
        .agg(pl.col("subdistrict_name").drop_nulls().n_unique().alias("names"))
        .filter(pl.col("names") > 1)
        .height
    )
    join_frame = pl.DataFrame([audit.as_dict() for audit in audits])
    lines = [
        "# Data quality report",
        "",
        "## Scope and policy",
        "",
        (
            f"The primary 2011 PCA table contributes **{summary['raw_primary_records']:,}** raw SHRUG records; "
            f"**{summary['records_named_as_villages']:,}** have a nonblank village name. No raw record is deleted. "
            f"The separate candidate assessment marks **{summary['planning_eligible_records']:,}** records eligible."
        ),
        "",
        (
            f"Eligibility thresholds: population ≥ {config.min_population:,}, households ≥ {config.min_households:,}; "
            f"the descriptive extremely-small flag is population < {config.small_population:,}. "
            f"A population of zero or one is not called corrupt solely because it is small."
        ),
        "",
        (
            "Missing values remain null. Zero radiance is not treated as proof of no electricity. "
            "The domestic-power 0/1 interpretation follows the existing prototype and the variable label; "
            "the Stata metadata has no attached value-label table for those codes."
        ),
        "",
        "## Join audit",
        "",
        markdown_table(join_frame),
        "",
        (
            "The many-parent subdistrict relationship is expected and canonicalized by the largest summed "
            "source-census population. The original mapping count remains in `subdistrict_mapping_count`."
        ),
        "",
        (
            f"There are **{subdistrict_name_conflicts:,}** subdistrict IDs associated with multiple location-name "
            "strings. The subdistrict dataset remains one row per ID, uses the modal name, and retains every "
            "observed value in `subdistrict_name_variants`."
        ),
        "",
        "## Data-quality and consistency flags",
        "",
        markdown_table(flag_counts),
        "",
        (
            "`policy_extremely_small` and `flag_uninhabited` describe planning impact/observed population; "
            "they are not by themselves evidence of data corruption."
        ),
        "",
        "## Planning exclusion rules",
        "",
        markdown_table(reasons),
        "",
        "## Pairwise exclusion-rule intersections",
        "",
        markdown_table(intersection_frame),
        "",
        (
            "Candidate output retains all assessed records, `planning_eligible`, every quality flag, and the "
            "list-valued `exclusion_reasons`; filter on the boolean only when a planning sample is needed."
        ),
    ]
    destination.write_text("\n".join(lines) + "\n")


def _stats(frame: pl.DataFrame) -> pl.DataFrame:
    return frame.select(
        pl.len().alias("records"),
        pl.col("pc11_pca_tot_p").sum().alias("population_sum"),
        pl.col("pc11_pca_tot_p").median().alias("population_median"),
        pl.col("pc11_pca_no_hh").sum().alias("households_sum"),
        (pl.col("pc11_vd_power_dom") == 1).sum().alias("recorded_domestic_power"),
        pl.col("pc11_vd_power_dom").is_null().sum().alias("missing_domestic_power"),
        pl.col("viirs_annual_mean").mean().alias("mean_radiance_unweighted"),
        pl.col("agricultural_area_ha").sum().alias("agricultural_area_ha_sum"),
    )


def write_exploratory_report(
    candidates: pl.DataFrame,
    config: PipelineConfig,
    destination: Path,
) -> None:
    frame = candidates.filter(pl.col("is_village_record"))
    counts = frame.select(
        pl.len().alias("villages"),
        (pl.col("pc11_pca_tot_p") == 0).sum().alias("population_0"),
        (pl.col("pc11_pca_tot_p") == 1).sum().alias("population_1"),
        (pl.col("pc11_pca_tot_p") < 10).sum().alias("population_lt_10"),
        (pl.col("pc11_pca_tot_p") < 50).sum().alias("population_lt_50"),
        (pl.col("pc11_pca_tot_p") < 100).sum().alias("population_lt_100"),
        (pl.col("pc11_vd_power_dom") == 1)
        .sum()
        .alias("domestic_power_recorded_available"),
        pl.col("pc11_vd_power_dom")
        .is_not_null()
        .sum()
        .alias("domestic_power_nonmissing"),
        (pl.col("viirs_annual_mean") == 0).sum().alias("zero_mean_radiance"),
        ((pl.col("pc11_vd_power_dom") == 0) & (pl.col("viirs_annual_mean") == 0))
        .sum()
        .alias("no_recorded_power_and_zero_radiance"),
        ((pl.col("pc11_vd_power_dom") == 0) & (pl.col("viirs_annual_mean") > 0))
        .sum()
        .alias("no_recorded_power_and_positive_radiance"),
        pl.col("planning_eligible").sum().alias("planning_eligible"),
    ).transpose(include_header=True, header_name="measure", column_names=["count"])

    electricity_by_population = (
        frame.group_by("population_category")
        .agg(
            pl.len().alias("villages"),
            pl.col("pc11_vd_power_dom").is_not_null().sum().alias("nonmissing_power"),
            (pl.col("pc11_vd_power_dom") == 1).sum().alias("power_available"),
            pl.when(pl.col("pc11_vd_power_dom").is_not_null().sum() > 0)
            .then(
                (pl.col("pc11_vd_power_dom") == 1).sum()
                / pl.col("pc11_vd_power_dom").is_not_null().sum()
            )
            .alias("available_fraction_of_nonmissing"),
        )
        .with_columns(
            pl.col("population_category")
            .replace_strict(
                {
                    "0-9": 0,
                    "10-49": 1,
                    "50-99": 2,
                    "100-499": 3,
                    "500-999": 4,
                    "1000+": 5,
                    "missing": 6,
                }
            )
            .alias("__order")
        )
        .sort("__order")
        .drop("__order")
    )
    agriculture = frame.select(
        pl.col("agricultural_area_ha").count().alias("ag_area_nonmissing"),
        pl.col("agricultural_area_ha").median().alias("ag_area_median_ha"),
        pl.col("agricultural_area_ha").quantile(0.9).alias("ag_area_p90_ha"),
        pl.col("pc11_vd_land_src_irr").median().alias("irrigated_area_median_ha"),
        pl.col("pc11_vd_land_un_irr").median().alias("unirrigated_area_median_ha"),
        pl.col("irrigated_area_fraction").median().alias("irrigated_fraction_median"),
    ).transpose(include_header=True, header_name="measure", column_names=["value"])
    useful = [
        "pc11_pca_tot_p",
        "pc11_pca_no_hh",
        "pc11_vd_power_dom",
        "pc11_vd_power_dom_sum",
        "pc11_vd_power_dom_win",
        "viirs_annual_mean",
        "agricultural_area_ha",
        "pc11_vd_land_src_irr",
        "pc11_vd_land_un_irr",
        "pc11_subdistrict_id",
    ]
    missingness = pl.DataFrame(
        {
            "field": useful,
            "missing_count": [frame[column].null_count() for column in useful],
            "missing_pct": [
                100 * frame[column].null_count() / frame.height for column in useful
            ],
        }
    ).sort("missing_pct", descending=True)
    comparison = pl.concat(
        [
            _stats(frame).with_columns(pl.lit("all named villages").alias("sample")),
            _stats(frame.filter(pl.col("planning_eligible"))).with_columns(
                pl.lit("planning eligible").alias("sample")
            ),
        ],
        how="vertical",
    ).select("sample", pl.exclude("sample"))

    rain_columns = [
        column
        for column in candidates.columns
        if "rain" in column.lower() or "precip" in column.lower()
    ]
    rain_note = (
        "Rainfall fields present: "
        + ", ".join(f"`{column}`" for column in rain_columns)
        if rain_columns
        else "No rainfall or precipitation dataset/field exists in the supplied `data/` directory, so no rainfall distribution or relationship was estimated."
    )
    lines = [
        "# Exploratory analysis",
        "",
        f"VIIRS selection: **{config.viirs_year} / {config.viirs_category}**. Counts below concern records with a nonblank village name.",
        "",
        "## Core counts",
        "",
        markdown_table(counts),
        "",
        "## Electricity availability by population",
        "",
        markdown_table(electricity_by_population),
        "",
        "Availability rates use only nonmissing domestic-power observations. These are Census availability indicators, not kWh consumption.",
        "",
        "## Agriculture and irrigation",
        "",
        markdown_table(agriculture),
        "",
        "`agricultural_area_ha` is the sum of the separately labelled irrigated-by-source and total-unirrigated land fields when both are nonnegative and present. Rainfall is not used as a causal explanation.",
        "",
        "## Useful-field missingness",
        "",
        markdown_table(missingness),
        "",
        "## Before and after planning eligibility",
        "",
        markdown_table(comparison),
        "",
        "The radiance mean shown here is unweighted and descriptive; subdistrict output instead includes a population-weighted mean. Neither is electricity consumption.",
        "",
        "## Rainfall availability",
        "",
        rain_note,
        "",
        "## Discovered source selection",
        "",
        "| Source | Use in analytical tables | Reason |",
        "| --- | --- | --- |",
        "| `pc11_pca_clean_shrid.dta` | Primary rows, demographics and worker counts | One `shrid2` row per primary record |",
        "| `pc11_vd_clean_shrid.dta` | Electricity, seasonal hours, land, roads and local infrastructure | Verified unique `shrid2`; unmatched primary rows retained |",
        "| `shrid_loc_names.dta` | Administrative/place names | Verified unique `shrid2` |",
        "| 2011 rural/urban and subdistrict keys | Canonical parent and mapping complexity | Actual one-to-many relationship resolved with source-population evidence |",
        "| `viirs_annual_shrid.dta` | Selected night-radiance slice | Exact year/category makes the join one row per `shrid2` |",
        "| `shrid2_spatial_stats.dta` | Optional coordinates, polygon area and geometry-quality indicator | Compatible `shrid2` granularity |",
        "| DMSP and pre-aggregated district/subdistrict/constituency files | Inventory only | Historical/redundant or incompatible with the village primary table |",
        "| Rainfall/precipitation | Not available | No matching local dataset was discovered |",
        "",
        "## Readiness for future scoring",
        "",
        "| Dimension | Supported feature(s) | Limitation / preparation |",
        "| --- | --- | --- |",
        "| Population benefiting | population, households, population/household | Normalize; Census 2011 is temporally old |",
        "| Current access | domestic/agricultural/commercial/all-user indicators and seasonal hours | Availability codes and hours are not demand or consumption |",
        "| Agriculture/irrigation | cultivated-area components, irrigated fraction, agricultural workers | Area can be missing; avoid double-counting correlated land measures |",
        "| Rainfall/seasonality | none in supplied data | Add a geocoded, time-defined precipitation source before use |",
        "| Economic activity | VIIRS mean, worker counts, market/bank/road indicators | VIIRS is a proxy and overlaps with access/economic activity |",
        "| Infrastructure feasibility | road indicators, coordinates, distances to headquarters/town | No grid, feeder, transformer, terrain, reliability, or connection-cost data |",
        "| Investment cost / demand | not supported | Requires load surveys or demand coefficients plus network/technology cost data |",
        "",
        "Continuous population, area, distance, hours, and radiance features would require robust normalization before scoring. Binary access and infrastructure indicators need explicit directionality. Correlated access, radiance, population, and economic proxies should be checked before assigning weights.",
        "",
        "Exclude from scoring records with missing/negative demographics, implausible household ratios, missing required access data, or no usable geographic mapping. Valid but tiny settlements should remain in the data and normally receive low policy impact or fail an explicit eligibility threshold—not be called corrupt. Contradictory access/radiance observations should be reviewed or down-weighted, not silently discarded.",
    ]
    destination.write_text("\n".join(lines) + "\n")
