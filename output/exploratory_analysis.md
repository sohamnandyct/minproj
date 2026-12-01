# Exploratory analysis

VIIRS selection: **2021 / median-masked**. Counts below concern records with a nonblank village name.

## Core counts

| measure | count |
| --- | --- |
| villages | 588720 |
| population_0 | 0 |
| population_1 | 436 |
| population_lt_10 | 3987 |
| population_lt_50 | 19499 |
| population_lt_100 | 38982 |
| domestic_power_recorded_available | 483886 |
| domestic_power_nonmissing | 551133 |
| zero_mean_radiance | 68454 |
| no_recorded_power_and_zero_radiance | 18048 |
| no_recorded_power_and_positive_radiance | 49165 |
| planning_eligible | 531427 |

## Electricity availability by population

| population_category | villages | nonmissing_power | power_available | available_fraction_of_nonmissing |
| --- | --- | --- | --- | --- |
| 0-9 | 3987 | 3769 | 1931 | 0.5123 |
| 10-49 | 15512 | 14715 | 9791 | 0.6654 |
| 50-99 | 19483 | 18732 | 13420 | 0.7164 |
| 100-499 | 151743 | 143016 | 117434 | 0.8211 |
| 500-999 | 139614 | 129430 | 115717 | 0.8941 |
| 1000+ | 258381 | 241471 | 225593 | 0.9342 |

Availability rates use only nonmissing domestic-power observations. These are Census availability indicators, not kWh consumption.

## Agriculture and irrigation

| measure | value |
| --- | --- |
| ag_area_nonmissing | 5.879e+05 |
| ag_area_median_ha | 125.6 |
| ag_area_p90_ha | 572 |
| irrigated_area_median_ha | 44.26 |
| unirrigated_area_median_ha | 33.63 |
| irrigated_fraction_median | 0.4983 |

`agricultural_area_ha` is the sum of the separately labelled irrigated-by-source and total-unirrigated land fields when both are nonnegative and present. Rainfall is not used as a causal explanation.

## Useful-field missingness

| field | missing_count | missing_pct |
| --- | --- | --- |
| pc11_vd_power_dom_sum | 59793 | 10.16 |
| pc11_vd_power_dom_win | 59446 | 10.1 |
| pc11_vd_power_dom | 37587 | 6.385 |
| agricultural_area_ha | 858 | 0.1457 |
| pc11_vd_land_src_irr | 636 | 0.108 |
| pc11_vd_land_un_irr | 232 | 0.03941 |
| viirs_annual_mean | 214 | 0.03635 |
| pc11_pca_tot_p | 0 | 0 |
| pc11_pca_no_hh | 0 | 0 |
| pc11_subdistrict_id | 0 | 0 |

## Before and after planning eligibility

| sample | records | population_sum | population_median | households_sum | recorded_domestic_power | missing_domestic_power | mean_radiance_unweighted | agricultural_area_ha_sum |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| all named villages | 588720 | 8.312e+08 | 846 | 1.68e+08 | 483886 | 37587 | 0.8784 | 1.458e+08 |
| planning eligible | 531427 | 7.806e+08 | 885 | 1.572e+08 | 471352 | 0 | 0.8833 | 1.306e+08 |

The radiance mean shown here is unweighted and descriptive; subdistrict output instead includes a population-weighted mean. Neither is electricity consumption.

## Rainfall availability

No rainfall or precipitation dataset/field exists in the supplied `data/` directory, so no rainfall distribution or relationship was estimated.

## Discovered source selection

| Source | Use in analytical tables | Reason |
| --- | --- | --- |
| `pc11_pca_clean_shrid.dta` | Primary rows, demographics and worker counts | One `shrid2` row per primary record |
| `pc11_vd_clean_shrid.dta` | Electricity, seasonal hours, land, roads and local infrastructure | Verified unique `shrid2`; unmatched primary rows retained |
| `shrid_loc_names.dta` | Administrative/place names | Verified unique `shrid2` |
| 2011 rural/urban and subdistrict keys | Canonical parent and mapping complexity | Actual one-to-many relationship resolved with source-population evidence |
| `viirs_annual_shrid.dta` | Selected night-radiance slice | Exact year/category makes the join one row per `shrid2` |
| `shrid2_spatial_stats.dta` | Optional coordinates, polygon area and geometry-quality indicator | Compatible `shrid2` granularity |
| DMSP and pre-aggregated district/subdistrict/constituency files | Inventory only | Historical/redundant or incompatible with the village primary table |
| Rainfall/precipitation | Not available | No matching local dataset was discovered |

## Readiness for future scoring

| Dimension | Supported feature(s) | Limitation / preparation |
| --- | --- | --- |
| Population benefiting | population, households, population/household | Normalize; Census 2011 is temporally old |
| Current access | domestic/agricultural/commercial/all-user indicators and seasonal hours | Availability codes and hours are not demand or consumption |
| Agriculture/irrigation | cultivated-area components, irrigated fraction, agricultural workers | Area can be missing; avoid double-counting correlated land measures |
| Rainfall/seasonality | none in supplied data | Add a geocoded, time-defined precipitation source before use |
| Economic activity | VIIRS mean, worker counts, market/bank/road indicators | VIIRS is a proxy and overlaps with access/economic activity |
| Infrastructure feasibility | road indicators, coordinates, distances to headquarters/town | No grid, feeder, transformer, terrain, reliability, or connection-cost data |
| Investment cost / demand | not supported | Requires load surveys or demand coefficients plus network/technology cost data |

Continuous population, area, distance, hours, and radiance features would require robust normalization before scoring. Binary access and infrastructure indicators need explicit directionality. Correlated access, radiance, population, and economic proxies should be checked before assigning weights.

Exclude from scoring records with missing/negative demographics, implausible household ratios, missing required access data, or no usable geographic mapping. Valid but tiny settlements should remain in the data and normally receive low policy impact or fail an explicit eligibility threshold—not be called corrupt. Contradictory access/radiance observations should be reviewed or down-weighted, not silently discarded.
