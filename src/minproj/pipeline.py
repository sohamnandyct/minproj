from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import polars as pl

from .joins import JoinAudit, JoinCardinalityError, validated_left_join
from .stata import find_file, load_stata_lazy

PCA_COLUMNS = [
    "shrid2",
    "pc11_pca_tot_p",
    "pc11_pca_no_hh",
    "pc11_pca_tot_work_p",
    "pc11_pca_main_cl_p",
    "pc11_pca_main_al_p",
]

VD_COLUMNS = [
    "shrid2",
    "pc11_vd_t_p",
    "pc11_vd_t_hh",
    "pc11_vd_power_dom",
    "pc11_vd_power_dom_sum",
    "pc11_vd_power_dom_win",
    "pc11_vd_power_agr",
    "pc11_vd_power_agr_sum",
    "pc11_vd_power_agr_win",
    "pc11_vd_power_com",
    "pc11_vd_power_com_sum",
    "pc11_vd_power_com_win",
    "pc11_vd_power_all",
    "pc11_vd_power_all_sum",
    "pc11_vd_power_all_win",
    "pc11_vd_area",
    "pc11_vd_land_nt_swn",
    "pc11_vd_land_un_irr",
    "pc11_vd_land_src_irr",
    "pc11_vd_land_fores",
    "pc11_vd_land_non_agri",
    "pc11_vd_land_uncult",
    "pc11_vd_rd_nhw",
    "pc11_vd_rd_shw",
    "pc11_vd_rd_all_wthr",
    "pc11_vd_atm",
    "pc11_vd_comm_bank",
    "pc11_vd_mrkt",
    "pc11_vd_pds",
    "pc11_vd_subdistrict_hq_dist",
    "pc11_vd_district_hq_dist",
    "pc11_vd_town_dist",
    "land_flag",
]

NAME_COLUMNS = [
    "shrid2",
    "state_name",
    "district_name",
    "subdistrict_name",
    "town_name",
    "village_name",
    "place_name",
]

VIIRS_COLUMNS = [
    "shrid2",
    "year",
    "category",
    "viirs_annual_min",
    "viirs_annual_max",
    "viirs_annual_mean",
    "viirs_annual_sum",
    "viirs_annual_num_cells",
]

SPATIAL_COLUMNS = ["shrid2", "latitude", "longitude", "area_laea", "high_quality"]


@dataclass(frozen=True)
class PipelineConfig:
    data_dir: Path = Path("data")
    output_dir: Path = Path("output")
    viirs_year: int = 2021
    viirs_category: str = "median-masked"
    min_population: int = 50
    min_households: int = 10
    small_population: int = 100
    min_people_per_household: float = 0.5
    max_people_per_household: float = 20.0
    state: str | None = None
    district: str | None = None
    subdistrict: str | None = None
    include_spatial: bool = True
    cache: str = "use"

    @property
    def cache_dir(self) -> Path:
        return self.output_dir / "cache"


def select_viirs(frame: pl.LazyFrame, year: int, category: str) -> pl.LazyFrame:
    selected = frame.filter((pl.col("year") == year) & (pl.col("category") == category))
    summary = (
        selected.select(
            pl.len().alias("rows"), pl.col("shrid2").n_unique().alias("unique_shrid")
        )
        .collect()
        .row(0, named=True)
    )
    if not summary["rows"]:
        raise ValueError(f"No VIIRS rows for year={year}, category={category!r}")
    if summary["rows"] != summary["unique_shrid"]:
        raise JoinCardinalityError(
            f"VIIRS selection year={year}, category={category!r} has duplicate shrid2 rows"
        )
    return selected.drop("year", "category")


def canonical_subdistrict(
    general_key: pl.LazyFrame,
    population_keys: pl.LazyFrame,
    audits: list[JoinAudit],
) -> pl.LazyFrame:
    general = general_key.unique(
        ["shrid2", "pc11_state_id", "pc11_district_id", "pc11_subdistrict_id"]
    )
    mapping_counts = general.group_by("shrid2").agg(
        pl.len().alias("subdistrict_mapping_count")
    )

    weighted = population_keys.group_by(
        ["shrid2", "pc11_state_id", "pc11_district_id", "pc11_subdistrict_id"]
    ).agg(pl.col("pc11_pca_tot_p").sum().alias("source_population_weight"))
    maximums = weighted.group_by("shrid2").agg(
        pl.col("source_population_weight").max().alias("maximum_weight")
    )
    top = weighted.join(maximums, on="shrid2").filter(
        pl.col("source_population_weight") == pl.col("maximum_weight")
    )
    ties = (
        top.group_by("shrid2")
        .len()
        .filter(pl.col("len") > 1)
        .select(pl.len())
        .collect()
        .item()
    )
    if ties:
        raise JoinCardinalityError(
            f"pc11r_shrid_key.dta: {ties} tied canonical subdistricts"
        )
    weighted_parent = top.select(
        "shrid2",
        pl.col("pc11_state_id").alias("weighted_state_id"),
        pl.col("pc11_district_id").alias("weighted_district_id"),
        pl.col("pc11_subdistrict_id").alias("weighted_subdistrict_id"),
        "source_population_weight",
    )

    candidates = general.join(weighted_parent, on="shrid2", how="left").filter(
        pl.col("weighted_subdistrict_id").is_null()
        | (
            (pl.col("pc11_state_id") == pl.col("weighted_state_id"))
            & (pl.col("pc11_district_id") == pl.col("weighted_district_id"))
            & (pl.col("pc11_subdistrict_id") == pl.col("weighted_subdistrict_id"))
        )
    )
    unsupported_multi = (
        candidates.join(mapping_counts, on="shrid2")
        .filter(
            pl.col("weighted_subdistrict_id").is_null()
            & (pl.col("subdistrict_mapping_count") > 1)
        )
        .select(pl.len())
        .collect()
        .item()
    )
    if unsupported_multi:
        raise JoinCardinalityError(
            f"shrid_pc11subdist_key.dta: {unsupported_multi} multi-parent places lack population weights"
        )

    canonical = candidates.join(mapping_counts, on="shrid2").select(
        "shrid2",
        "pc11_state_id",
        "pc11_district_id",
        "pc11_subdistrict_id",
        "subdistrict_mapping_count",
        "source_population_weight",
    )
    raw = (
        general_key.select(
            pl.len().alias("rows"), pl.col("shrid2").n_unique().alias("places")
        )
        .collect()
        .row(0, named=True)
    )
    result_rows = canonical.select(pl.len()).collect().item()
    audits.append(
        JoinAudit(
            dataset="shrid_pc11subdist_key.dta (relationship audit)",
            join_keys="shrid2",
            expected_cardinality="observed one-to-many; canonicalized",
            left_rows=raw["places"],
            right_rows=raw["rows"],
            left_duplicate_keys=0,
            right_duplicate_keys=raw["rows"] - raw["places"],
            unmatched_left_rows=0,
            output_rows=result_rows,
            selection="largest summed source-census population; single mapping fallback",
        )
    )
    return canonical


def add_features(frame: pl.LazyFrame, config: PipelineConfig) -> pl.LazyFrame:
    population = pl.col("pc11_pca_tot_p")
    households = pl.col("pc11_pca_no_hh")
    ratio_valid = population.is_not_null() & households.is_not_null() & (households > 0)
    ag_valid = (
        pl.col("pc11_vd_land_un_irr").is_not_null()
        & pl.col("pc11_vd_land_src_irr").is_not_null()
        & (pl.col("pc11_vd_land_un_irr") >= 0)
        & (pl.col("pc11_vd_land_src_irr") >= 0)
    )
    agricultural_area = pl.col("pc11_vd_land_un_irr") + pl.col("pc11_vd_land_src_irr")
    is_village = pl.col("village_name").fill_null("").str.strip_chars() != ""

    frame = frame.with_columns(
        is_village.alias("is_village_record"),
        pl.when(ratio_valid)
        .then(population / households)
        .alias("population_per_household"),
        pl.when((population >= 0) & (pl.col("pc11_vd_area") > 0))
        .then(population / (pl.col("pc11_vd_area") / 100))
        .alias("population_density_per_sq_km"),
        pl.when(ag_valid).then(agricultural_area).alias("agricultural_area_ha"),
        pl.when(ag_valid & (agricultural_area > 0))
        .then(pl.col("pc11_vd_land_src_irr") / agricultural_area)
        .alias("irrigated_area_fraction"),
        pl.when(ag_valid & (agricultural_area > 0))
        .then(pl.col("pc11_vd_land_un_irr") / agricultural_area)
        .alias("unirrigated_area_fraction"),
        pl.when((population > 0) & pl.col("viirs_annual_mean").is_not_null())
        .then(pl.col("viirs_annual_mean") / population)
        .alias("nighttime_radiance_per_capita"),
        pl.when(population.is_null())
        .then(pl.lit("missing"))
        .when(population < 10)
        .then(pl.lit("0-9"))
        .when(population < 50)
        .then(pl.lit("10-49"))
        .when(population < 100)
        .then(pl.lit("50-99"))
        .when(population < 500)
        .then(pl.lit("100-499"))
        .when(population < 1000)
        .then(pl.lit("500-999"))
        .otherwise(pl.lit("1000+"))
        .alias("population_category"),
        pl.when(households.is_null())
        .then(pl.lit("missing"))
        .when(households < 10)
        .then(pl.lit("0-9"))
        .when(households < 50)
        .then(pl.lit("10-49"))
        .when(households < 100)
        .then(pl.lit("50-99"))
        .otherwise(pl.lit("100+"))
        .alias("household_count_category"),
        pl.when(
            pl.col("pc11_vd_power_dom").is_null()
            | pl.col("viirs_annual_mean").is_null()
        )
        .then(pl.lit("not_comparable"))
        .when((pl.col("pc11_vd_power_dom") == 0) & (pl.col("viirs_annual_mean") > 0))
        .then(pl.lit("no_recorded_power_positive_radiance"))
        .when((pl.col("pc11_vd_power_dom") == 1) & (pl.col("viirs_annual_mean") <= 0))
        .then(pl.lit("recorded_power_nonpositive_radiance"))
        .otherwise(pl.lit("no_flagged_disagreement"))
        .alias("electricity_radiance_comparison"),
        pl.lit("pc11_pca_clean_shrid.dta (2011 Census)").alias(
            "demographics_provenance"
        ),
        pl.lit("pc11_vd_clean_shrid.dta (2011 Census)").alias(
            "electricity_agriculture_provenance"
        ),
        pl.lit(config.viirs_year).alias("viirs_year"),
        pl.lit(config.viirs_category).alias("viirs_category"),
    )

    hour_columns = [
        column
        for column in VD_COLUMNS
        if "power_" in column and column.endswith(("_sum", "_win"))
    ]
    invalid_hours = pl.any_horizontal(
        [
            ((pl.col(column) < -0.001) | (pl.col(column) > 24.001)).fill_null(False)
            for column in hour_columns
        ]
    )
    frame = frame.with_columns(
        population.is_null().alias("flag_missing_population"),
        households.is_null().alias("flag_missing_households"),
        ((population < 0) | (households < 0))
        .fill_null(False)
        .alias("flag_negative_demographics"),
        (population == 0).fill_null(False).alias("flag_uninhabited"),
        (population < config.small_population)
        .fill_null(False)
        .alias("policy_extremely_small"),
        (
            (
                ratio_valid
                & (
                    (population / households < config.min_people_per_household)
                    | (population / households > config.max_people_per_household)
                )
            )
            | ((population > 0) & (households == 0))
        )
        .fill_null(False)
        .alias("flag_implausible_population_household_ratio"),
        pl.col("pc11_vd_power_dom")
        .is_null()
        .alias("flag_missing_domestic_electricity"),
        pl.col("pc11_subdistrict_id")
        .is_null()
        .alias("flag_incomplete_subdistrict_mapping"),
        ((pl.col("pc11_vd_power_dom") == 0) & (pl.col("viirs_annual_mean") > 0))
        .fill_null(False)
        .alias("flag_no_power_positive_radiance"),
        ((pl.col("pc11_vd_power_dom") == 1) & (pl.col("viirs_annual_mean") <= 0))
        .fill_null(False)
        .alias("flag_power_nonpositive_radiance"),
        invalid_hours.alias("flag_invalid_supply_hours"),
        (
            (pl.col("pc11_vd_area") < 0)
            | (pl.col("pc11_vd_land_un_irr") < 0)
            | (pl.col("pc11_vd_land_src_irr") < 0)
        )
        .fill_null(False)
        .alias("flag_negative_area"),
    )
    quality_flags = [
        "flag_missing_population",
        "flag_missing_households",
        "flag_negative_demographics",
        "flag_implausible_population_household_ratio",
        "flag_missing_domestic_electricity",
        "flag_incomplete_subdistrict_mapping",
        "flag_no_power_positive_radiance",
        "flag_power_nonpositive_radiance",
        "flag_invalid_supply_hours",
        "flag_negative_area",
    ]
    return frame.with_columns(
        pl.concat_list(
            [
                pl.when(pl.col(flag)).then(pl.lit(flag)).otherwise(None)
                for flag in quality_flags
            ]
        )
        .list.drop_nulls()
        .alias("quality_flags")
    )


def assess_candidates(frame: pl.LazyFrame, config: PipelineConfig) -> pl.LazyFrame:
    exclusions = {
        "not_village_record": ~pl.col("is_village_record"),
        "below_min_population": pl.col("pc11_pca_tot_p").is_null()
        | (pl.col("pc11_pca_tot_p") < config.min_population),
        "below_min_households": pl.col("pc11_pca_no_hh").is_null()
        | (pl.col("pc11_pca_no_hh") < config.min_households),
        "negative_demographics": pl.col("flag_negative_demographics"),
        "uninhabited": pl.col("flag_uninhabited"),
        "implausible_population_household_ratio": pl.col(
            "flag_implausible_population_household_ratio"
        ),
        "missing_domestic_electricity": pl.col("flag_missing_domestic_electricity"),
        "incomplete_subdistrict_mapping": pl.col("flag_incomplete_subdistrict_mapping"),
    }
    return frame.with_columns(
        pl.concat_list(
            [
                pl.when(condition).then(pl.lit(reason)).otherwise(None)
                for reason, condition in exclusions.items()
            ]
        )
        .list.drop_nulls()
        .alias("exclusion_reasons")
    ).with_columns(
        (pl.col("exclusion_reasons").list.len() == 0).alias("planning_eligible")
    )


def aggregate_subdistricts(frame: pl.LazyFrame, small_population: int) -> pl.LazyFrame:
    villages = frame.filter(
        pl.col("is_village_record") & pl.col("pc11_subdistrict_id").is_not_null()
    )
    valid_radiance_weight = pl.col("viirs_annual_mean").is_not_null() & (
        pl.col("pc11_pca_tot_p") > 0
    )

    def nullable_sum(column: str, alias: str) -> pl.Expr:
        return (
            pl.when(pl.col(column).count() > 0).then(pl.col(column).sum()).alias(alias)
        )

    return villages.group_by(
        [
            "pc11_state_id",
            "pc11_district_id",
            "pc11_subdistrict_id",
        ]
    ).agg(
        pl.col("state_name").drop_nulls().mode().sort().first().alias("state_name"),
        pl.col("district_name")
        .drop_nulls()
        .mode()
        .sort()
        .first()
        .alias("district_name"),
        pl.col("subdistrict_name")
        .drop_nulls()
        .mode()
        .sort()
        .first()
        .alias("subdistrict_name"),
        pl.col("subdistrict_name")
        .drop_nulls()
        .unique()
        .sort()
        .alias("subdistrict_name_variants"),
        pl.col("subdistrict_name")
        .drop_nulls()
        .n_unique()
        .alias("subdistrict_name_variant_count"),
        pl.len().alias("village_count"),
        nullable_sum("pc11_pca_tot_p", "total_population"),
        nullable_sum("pc11_pca_no_hh", "total_households"),
        nullable_sum("agricultural_area_ha", "total_agricultural_area_ha"),
        nullable_sum("pc11_vd_land_src_irr", "total_irrigated_area_ha"),
        nullable_sum("pc11_vd_land_un_irr", "total_unirrigated_area_ha"),
        (pl.col("pc11_vd_power_dom") == 1)
        .sum()
        .alias("villages_with_recorded_domestic_power"),
        (pl.col("pc11_pca_tot_p") < small_population)
        .sum()
        .alias("low_population_villages"),
        pl.col("pc11_vd_power_dom")
        .is_null()
        .sum()
        .alias("villages_missing_domestic_power"),
        pl.col("planning_eligible").sum().alias("planning_eligible_villages"),
        pl.col("pc11_pca_tot_p").mean().alias("mean_village_population"),
        pl.col("pc11_pca_tot_p").median().alias("median_village_population"),
        pl.col("pc11_pca_tot_p").quantile(0.1).alias("p10_village_population"),
        pl.col("pc11_pca_tot_p").quantile(0.9).alias("p90_village_population"),
        pl.when(pl.col("pc11_vd_power_dom").is_not_null().sum() > 0)
        .then(
            (pl.col("pc11_vd_power_dom") == 1).sum()
            / pl.col("pc11_vd_power_dom").is_not_null().sum()
        )
        .alias("fraction_villages_with_recorded_domestic_power"),
        pl.col("pc11_vd_power_dom")
        .is_null()
        .mean()
        .alias("fraction_villages_missing_domestic_power"),
        pl.when(pl.col("agricultural_area_ha").sum() > 0)
        .then(
            pl.col("pc11_vd_land_src_irr").sum() / pl.col("agricultural_area_ha").sum()
        )
        .alias("irrigated_area_fraction"),
        pl.when(pl.when(valid_radiance_weight).then(pl.col("pc11_pca_tot_p")).sum() > 0)
        .then(
            pl.when(valid_radiance_weight)
            .then(pl.col("viirs_annual_mean") * pl.col("pc11_pca_tot_p"))
            .sum()
            / pl.when(valid_radiance_weight).then(pl.col("pc11_pca_tot_p")).sum()
        )
        .alias("population_weighted_mean_radiance"),
        pl.col("shrid2").alias("village_shrid2"),
    )


def _apply_geographic_filters(
    frame: pl.LazyFrame, config: PipelineConfig
) -> pl.LazyFrame:
    for column, value in (
        ("state_name", config.state),
        ("district_name", config.district),
        ("subdistrict_name", config.subdistrict),
    ):
        if value:
            frame = frame.filter(
                pl.col(column).str.to_lowercase() == value.strip().lower()
            )
    return frame


def build_datasets(
    config: PipelineConfig,
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame, list[JoinAudit]]:
    config.output_dir.mkdir(parents=True, exist_ok=True)
    audits: list[JoinAudit] = []

    villages = load_stata_lazy(
        find_file("pc11_pca_clean_shrid.dta", config.data_dir),
        PCA_COLUMNS,
        config.cache_dir,
        config.cache,
    )
    vd = load_stata_lazy(
        find_file("pc11_vd_clean_shrid.dta", config.data_dir),
        VD_COLUMNS,
        config.cache_dir,
        config.cache,
    )
    names = load_stata_lazy(
        find_file("shrid_loc_names.dta", config.data_dir),
        NAME_COLUMNS,
        config.cache_dir,
        config.cache,
    )
    general_key = load_stata_lazy(
        find_file("shrid_pc11subdist_key.dta", config.data_dir),
        ["shrid2", "pc11_state_id", "pc11_district_id", "pc11_subdistrict_id"],
        config.cache_dir,
        config.cache,
    )
    source_key_columns = [
        "shrid2",
        "pc11_state_id",
        "pc11_district_id",
        "pc11_subdistrict_id",
        "pc11_pca_tot_p",
    ]
    rural_key = load_stata_lazy(
        find_file("pc11r_shrid_key.dta", config.data_dir),
        source_key_columns,
        config.cache_dir,
        config.cache,
    )
    urban_key = load_stata_lazy(
        find_file("pc11u_shrid_key.dta", config.data_dir),
        source_key_columns,
        config.cache_dir,
        config.cache,
    )
    subdistrict = canonical_subdistrict(
        general_key, pl.concat([rural_key, urban_key]), audits
    )
    viirs_raw = load_stata_lazy(
        find_file("viirs_annual_shrid.dta", config.data_dir),
        VIIRS_COLUMNS,
        config.cache_dir,
        config.cache,
    )
    viirs = select_viirs(viirs_raw, config.viirs_year, config.viirs_category)

    villages = validated_left_join(
        villages, vd, "shrid2", "pc11_vd_clean_shrid.dta", audits, "one_to_one"
    )
    villages = validated_left_join(
        villages, names, "shrid2", "shrid_loc_names.dta", audits, "one_to_one"
    )
    villages = validated_left_join(
        villages,
        subdistrict,
        "shrid2",
        "canonical 2011 subdistrict",
        audits,
        "one_to_one",
    )
    villages = validated_left_join(
        villages,
        viirs,
        "shrid2",
        "viirs_annual_shrid.dta",
        audits,
        "one_to_one",
        f"year={config.viirs_year}; category={config.viirs_category}",
    )
    if config.include_spatial:
        spatial = load_stata_lazy(
            find_file("shrid2_spatial_stats.dta", config.data_dir),
            SPATIAL_COLUMNS,
            config.cache_dir,
            config.cache,
        )
        villages = validated_left_join(
            villages,
            spatial,
            "shrid2",
            "shrid2_spatial_stats.dta",
            audits,
            "one_to_one",
        )

    villages = _apply_geographic_filters(add_features(villages, config), config)
    candidates = assess_candidates(villages, config)
    subdistricts = aggregate_subdistricts(candidates, config.small_population)

    village_frame, candidate_frame, subdistrict_frame = pl.collect_all(
        [villages, candidates, subdistricts], engine="streaming"
    )
    village_frame.write_parquet(
        config.output_dir / "villages.parquet", compression="zstd"
    )
    candidate_frame.write_parquet(
        config.output_dir / "candidate_villages.parquet", compression="zstd"
    )
    subdistrict_frame.write_parquet(
        config.output_dir / "subdistricts.parquet", compression="zstd"
    )
    pl.DataFrame([audit.as_dict() for audit in audits]).write_csv(
        config.output_dir / "join_audit.csv"
    )
    return village_frame, candidate_frame, subdistrict_frame, audits
