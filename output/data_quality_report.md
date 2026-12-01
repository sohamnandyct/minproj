# Data quality report

## Scope and policy

The primary 2011 PCA table contributes **596,393** raw SHRUG records; **588,720** have a nonblank village name. No raw record is deleted. The separate candidate assessment marks **531,427** records eligible.

Eligibility thresholds: population ≥ 50, households ≥ 10; the descriptive extremely-small flag is population < 100. A population of zero or one is not called corrupt solely because it is small.

Missing values remain null. Zero radiance is not treated as proof of no electricity. The domestic-power 0/1 interpretation follows the existing prototype and the variable label; the Stata metadata has no attached value-label table for those codes.

## Join audit

| dataset | join_keys | expected_cardinality | left_rows | right_rows | left_duplicate_keys | right_duplicate_keys | unmatched_left_rows | output_rows | selection |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| shrid_pc11subdist_key.dta (relationship audit) | shrid2 | observed one-to-many; canonicalized | 596393 | 597401 | 0 | 1008 | 0 | 596393 | largest summed source-census population; single mapping fallback |
| pc11_vd_clean_shrid.dta | shrid2 | one_to_one | 596393 | 588973 | 0 | 0 | 7420 | 596393 |  |
| shrid_loc_names.dta | shrid2 | one_to_one | 596393 | 596389 | 0 | 0 | 4 | 596393 |  |
| canonical 2011 subdistrict | shrid2 | one_to_one | 596393 | 596393 | 0 | 0 | 0 | 596393 |  |
| viirs_annual_shrid.dta | shrid2 | one_to_one | 596393 | 596173 | 0 | 0 | 220 | 596393 | year=2021; category=median-masked |
| shrid2_spatial_stats.dta | shrid2 | one_to_one | 596393 | 596358 | 0 | 0 | 35 | 596393 |  |

The many-parent subdistrict relationship is expected and canonicalized by the largest summed source-census population. The original mapping count remains in `subdistrict_mapping_count`.

There are **22** subdistrict IDs associated with multiple location-name strings. The subdistrict dataset remains one row per ID, uses the modal name, and retains every observed value in `subdistrict_name_variants`.

## Data-quality and consistency flags

| flag | affected_villages |
| --- | --- |
| flag_no_power_positive_radiance | 49165 |
| flag_power_nonpositive_radiance | 48055 |
| policy_extremely_small | 38982 |
| flag_missing_domestic_electricity | 37587 |
| flag_implausible_population_household_ratio | 86 |
| flag_missing_population | 0 |
| flag_missing_households | 0 |
| flag_negative_demographics | 0 |
| flag_uninhabited | 0 |
| flag_incomplete_subdistrict_mapping | 0 |
| flag_invalid_supply_hours | 0 |
| flag_negative_area | 0 |

`policy_extremely_small` and `flag_uninhabited` describe planning impact/observed population; they are not by themselves evidence of data corruption.

## Planning exclusion rules

| rule | affected_villages |
| --- | --- |
| missing_domestic_electricity | 37587 |
| below_min_population | 19499 |
| below_min_households | 17916 |
| implausible_population_household_ratio | 86 |

## Pairwise exclusion-rule intersections

| rule_a | rule_b | intersection |
| --- | --- | --- |
| below_min_population | below_min_households | 16685 |
| missing_domestic_electricity | below_min_population | 1015 |
| missing_domestic_electricity | below_min_households | 878 |
| below_min_households | implausible_population_household_ratio | 64 |
| below_min_population | implausible_population_household_ratio | 22 |
| missing_domestic_electricity | implausible_population_household_ratio | 9 |

Candidate output retains all assessed records, `planning_eligible`, every quality flag, and the list-valued `exclusion_reasons`; filter on the boolean only when a planning sample is needed.
