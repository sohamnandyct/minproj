from pathlib import Path

import polars as pl
import pytest

from minproj.joins import JoinCardinalityError, validated_left_join
from minproj.network import build_network_outputs
from minproj.optimization import shortest_supply_paths
from minproj.pipeline import (
    PipelineConfig,
    add_features,
    aggregate_subdistricts,
    assess_candidates,
    select_viirs,
)


def test_validated_join_preserves_unmatched_and_rejects_duplicate_right_keys():
    left = pl.DataFrame({"shrid2": ["a", "b"], "population": [1, 2]}).lazy()
    right = pl.DataFrame({"shrid2": ["a"], "power": [1]}).lazy()
    audits = []

    joined = validated_left_join(
        left, right, "shrid2", "power", audits, "one_to_one"
    ).collect()

    assert joined.height == 2
    assert joined.filter(pl.col("shrid2") == "b")["power"].item() is None
    assert audits[0].unmatched_left_rows == 1

    duplicate_right = pl.DataFrame({"shrid2": ["a", "a"], "power": [0, 1]}).lazy()
    with pytest.raises(JoinCardinalityError, match="right keys are not unique"):
        validated_left_join(left, duplicate_right, "shrid2", "power", [], "one_to_one")


def test_viirs_requires_exact_temporal_selection_and_unique_villages():
    frame = pl.DataFrame(
        {
            "shrid2": ["a", "a", "b"],
            "year": [2021, 2022, 2021],
            "category": ["median-masked", "median-masked", "average-masked"],
            "viirs_annual_mean": [1.0, 2.0, 3.0],
        }
    ).lazy()

    selected = select_viirs(frame, 2021, "median-masked").collect()
    assert selected.to_dicts() == [{"shrid2": "a", "viirs_annual_mean": 1.0}]

    duplicates = pl.concat([frame.collect(), frame.collect().head(1)]).lazy()
    with pytest.raises(JoinCardinalityError, match="duplicate shrid2"):
        select_viirs(duplicates, 2021, "median-masked")


def _feature_input(populations, households, powers, radiance) -> pl.LazyFrame:
    size = len(populations)
    data = {
        "shrid2": [f"v{index}" for index in range(size)],
        "village_name": [f"Village {index}" for index in range(size)],
        "pc11_pca_tot_p": populations,
        "pc11_pca_no_hh": households,
        "pc11_vd_power_dom": powers,
        "viirs_annual_mean": radiance,
        "pc11_subdistrict_id": ["001"] * size,
        "pc11_vd_area": [0.0] * size,
        "pc11_vd_land_un_irr": [0.0] * size,
        "pc11_vd_land_src_irr": [0.0] * size,
    }
    for name in (
        "pc11_vd_power_dom_sum",
        "pc11_vd_power_dom_win",
        "pc11_vd_power_agr_sum",
        "pc11_vd_power_agr_win",
        "pc11_vd_power_com_sum",
        "pc11_vd_power_com_win",
        "pc11_vd_power_all_sum",
        "pc11_vd_power_all_win",
    ):
        data[name] = [None] * size
    return pl.DataFrame(data).lazy()


def test_safe_ratios_leave_invalid_denominators_null():
    config = PipelineConfig(data_dir=Path("data"), output_dir=Path("output"))
    result = add_features(_feature_input([0.0], [0.0], [0.0], [0.0]), config).collect()

    assert result["population_per_household"].item() is None
    assert result["population_density_per_sq_km"].item() is None
    assert result["nighttime_radiance_per_capita"].item() is None
    assert result["irrigated_area_fraction"].item() is None
    assert result["agricultural_area_ha"].item() == 0


def test_small_valid_village_is_policy_excluded_not_marked_corrupt():
    config = PipelineConfig(
        data_dir=Path("data"),
        output_dir=Path("output"),
        min_population=50,
        min_households=10,
    )
    featured = add_features(_feature_input([1.0], [1.0], [0.0], [0.0]), config)
    result = assess_candidates(featured, config).collect().row(0, named=True)

    assert result["planning_eligible"] is False
    assert "below_min_population" in result["exclusion_reasons"]
    assert "below_min_households" in result["exclusion_reasons"]
    assert result["quality_flags"] == []


def test_subdistrict_aggregation_sums_additive_fields_and_weights_radiance():
    frame = pl.DataFrame(
        {
            "is_village_record": [True, True],
            "pc11_state_id": ["01", "01"],
            "pc11_district_id": ["001", "001"],
            "pc11_subdistrict_id": ["00001", "00001"],
            "state_name": ["State", "State"],
            "district_name": ["District", "District"],
            "subdistrict_name": ["Subdistrict", "Subdistrict"],
            "pc11_pca_tot_p": [10.0, 30.0],
            "pc11_pca_no_hh": [2.0, 6.0],
            "agricultural_area_ha": [5.0, 7.0],
            "pc11_vd_land_src_irr": [2.0, 4.0],
            "pc11_vd_land_un_irr": [3.0, 3.0],
            "pc11_vd_power_dom": [1.0, 0.0],
            "planning_eligible": [True, False],
            "viirs_annual_mean": [10.0, 20.0],
            "shrid2": ["a", "b"],
        }
    ).lazy()

    result = (
        aggregate_subdistricts(frame, small_population=20).collect().row(0, named=True)
    )

    assert result["total_population"] == 40
    assert result["total_agricultural_area_ha"] == 12
    assert result["villages_with_recorded_domestic_power"] == 1
    assert result["low_population_villages"] == 1
    assert result["population_weighted_mean_radiance"] == pytest.approx(17.5)
    assert result["village_shrid2"] == ["a", "b"]


def test_network_exports_keep_administrative_edges_non_routable(tmp_path):
    candidates = pl.DataFrame(
        {
            "shrid2": ["a"],
            "is_village_record": [True],
            "pc11_state_id": ["01"],
            "pc11_district_id": ["001"],
            "pc11_subdistrict_id": ["00001"],
            "state_name": ["State"],
            "district_name": ["District"],
            "subdistrict_name": ["Subdistrict"],
            "village_name": ["Village"],
            "latitude": [20.0],
            "longitude": [80.0],
            "pc11_pca_tot_p": [100.0],
            "pc11_pca_no_hh": [20.0],
            "planning_eligible": [True],
            "exclusion_reasons": [[]],
            "pc11_vd_power_dom": [0.0],
            "pc11_vd_power_agr": [1.0],
            "pc11_vd_power_dom_sum": [8.0],
            "pc11_vd_power_dom_win": [9.0],
            "agricultural_area_ha": [12.0],
            "pc11_vd_land_src_irr": [3.0],
            "irrigated_area_fraction": [0.25],
            "pc11_pca_tot_work_p": [50.0],
            "pc11_pca_main_cl_p": [10.0],
            "pc11_pca_main_al_p": [15.0],
            "viirs_annual_mean": [0.2],
            "pc11_vd_rd_nhw": [0.0],
            "pc11_vd_rd_shw": [1.0],
            "pc11_vd_rd_all_wthr": [1.0],
            "pc11_vd_town_dist": [5.0],
            "pc11_vd_subdistrict_hq_dist": [10.0],
        }
    )
    subdistricts = pl.DataFrame(
        {
            "pc11_state_id": ["01"],
            "pc11_district_id": ["001"],
            "pc11_subdistrict_id": ["00001"],
            "state_name": ["State"],
            "district_name": ["District"],
            "subdistrict_name": ["Subdistrict"],
            "total_population": [100.0],
            "total_households": [20.0],
        }
    )

    nodes, edges, investment = build_network_outputs(
        candidates, subdistricts, tmp_path / "external", tmp_path
    )

    assert set(nodes["node_type"]) == {"village", "subdistrict"}
    assert edges["edge_kind"].to_list() == ["administrative_membership"]
    assert edges["routing_cost"].item() is None
    assert edges["is_existing_infrastructure"].item() is False
    assert investment["investment_model_ready"].item() is False
    assert (tmp_path / "optimization_readiness.md").exists()

    external = tmp_path / "external"
    external.mkdir()
    pl.DataFrame(
        {
            "asset_id": ["plant-1"],
            "asset_type": ["power_plant"],
            "asset_name": ["Test plant"],
            "latitude": [20.1],
            "longitude": [80.1],
            "source_url": ["https://example.test/source"],
            "as_of_date": ["2025-01-01"],
        }
    ).write_parquet(external / "power_assets.parquet")
    pl.DataFrame(
        {
            "edge_id": ["verified-1"],
            "source_node_id": ["asset:plant-1"],
            "target_node_id": ["village:a"],
            "routing_cost": [12.5],
            "routing_cost_unit": ["test_units"],
            "source_url": ["https://example.test/edge"],
            "as_of_date": ["2025-01-01"],
        }
    ).write_parquet(external / "power_edges.parquet")

    nodes, edges, _ = build_network_outputs(
        candidates, subdistricts, external, tmp_path
    )
    verified = edges.filter(pl.col("edge_kind") == "verified_power_link")
    assert "power_plant" in nodes["node_type"]
    assert verified["routing_cost"].item() == 12.5
    assert verified["is_existing_infrastructure"].item() is True


def test_shortest_supply_paths_finds_least_cost_and_rejects_negative_cost():
    nodes = pl.DataFrame({"node_id": ["s", "a", "d", "isolated"]})
    edges = pl.DataFrame(
        {
            "edge_id": ["direct", "sa", "ad"],
            "source_node_id": ["s", "s", "a"],
            "target_node_id": ["d", "a", "d"],
            "routing_cost": [10.0, 2.0, 3.0],
        }
    )

    result = shortest_supply_paths(nodes, edges, {"s"}, {"d", "isolated"})
    route = result.filter(pl.col("demand_node_id") == "d").row(0, named=True)
    assert route["total_routing_cost"] == 5
    assert route["path_edge_ids"] == ["sa", "ad"]
    assert not result.filter(pl.col("demand_node_id") == "isolated")[
        "route_found"
    ].item()

    with pytest.raises(ValueError, match="invalid routing_cost"):
        shortest_supply_paths(
            nodes,
            edges.with_columns(
                pl.when(pl.col("edge_id") == "direct")
                .then(-1)
                .otherwise(pl.col("routing_cost"))
                .alias("routing_cost")
            ),
            {"s"},
            {"d"},
        )


def test_nearest_points_matches_great_circle_distance():
    from minproj.feasibility import nearest_points

    index, distance = nearest_points(
        [20.0, 28.6], [80.0, 77.2], [20.0, 28.6, 0.0], [80.1, 77.2, 0.0]
    )
    assert index.tolist() == [0, 1]
    # 0.1 degree of longitude at 20N is about 10.45 km
    assert abs(distance[0] - 10.45) < 0.05
    assert distance[1] < 1e-6


def test_osm_parsers_handle_units_lists_and_missing_tags():
    from minproj.osm import _parse_capacity_mw, _parse_voltage_kv, as_of_from_filename

    assert _parse_capacity_mw("1.2 GW") == 1200
    assert _parse_capacity_mw("500 kW") == 0.5
    assert _parse_capacity_mw("about 50") is None
    assert _parse_capacity_mw(None) is None
    assert _parse_voltage_kv("400000;220000") == 400
    assert _parse_voltage_kv("unknown") is None
    assert as_of_from_filename(Path("india-261009.osm.pbf")) == "2026-10-09"


def test_mapped_grid_marks_substation_reach_without_inventing_village_routes(tmp_path):
    candidates = pl.DataFrame(
        {
            "shrid2": ["a", "b"],
            "is_village_record": [True, True],
            "pc11_state_id": ["01", "01"],
            "pc11_district_id": ["001", "001"],
            "pc11_subdistrict_id": ["00001", "00001"],
            "state_name": ["State"] * 2,
            "district_name": ["District"] * 2,
            "subdistrict_name": ["Subdistrict"] * 2,
            "village_name": ["Near", "Far"],
            "latitude": [20.0, 21.0],
            "longitude": [80.02, 80.0],
            "pc11_pca_tot_p": [100.0, 100.0],
            "pc11_pca_no_hh": [20.0, 20.0],
            "planning_eligible": [True, True],
            "exclusion_reasons": [[], []],
            **{
                column: [1.0, 0.0]
                for column in (
                    "pc11_vd_power_dom",
                    "pc11_vd_power_agr",
                    "pc11_vd_power_dom_sum",
                    "pc11_vd_power_dom_win",
                    "agricultural_area_ha",
                    "pc11_vd_land_src_irr",
                    "irrigated_area_fraction",
                    "pc11_pca_tot_work_p",
                    "pc11_pca_main_cl_p",
                    "pc11_pca_main_al_p",
                    "viirs_annual_mean",
                    "pc11_vd_rd_nhw",
                    "pc11_vd_rd_shw",
                    "pc11_vd_rd_all_wthr",
                    "pc11_vd_town_dist",
                    "pc11_vd_subdistrict_hq_dist",
                )
            },
        }
    )
    subdistricts = pl.DataFrame(
        {
            "pc11_state_id": ["01"],
            "pc11_district_id": ["001"],
            "pc11_subdistrict_id": ["00001"],
            "state_name": ["State"],
            "district_name": ["District"],
            "subdistrict_name": ["Subdistrict"],
            "total_population": [200.0],
            "total_households": [40.0],
        }
    )
    external = tmp_path / "external"
    external.mkdir()
    pl.DataFrame(
        {
            "asset_id": ["plant", "sub", "orphan", "j1"],
            "asset_type": ["power_plant", "substation", "substation", "network_junction"],
            "asset_name": ["P", "S", "O", "junction"],
            "latitude": [19.0, 20.0, 21.0, 19.5],
            "longitude": [80.0, 80.0, 80.0, 80.0],
            "source_url": ["https://example.test"] * 4,
            "as_of_date": ["2026-10-09"] * 4,
        }
    ).write_parquet(external / "power_assets.parquet")
    pl.DataFrame(
        {
            "edge_id": ["e1", "e2"],
            "source_node_id": ["asset:plant", "asset:j1"],
            "target_node_id": ["asset:j1", "asset:sub"],
            "routing_cost": [55.0, 56.0],
            "source_url": ["https://example.test"] * 2,
            "as_of_date": ["2026-10-09"] * 2,
        }
    ).write_parquet(external / "power_edges.parquet")
    pl.DataFrame(
        {"latitude": [20.0], "longitude": [80.5], "voltage_kv": [220.0]}
    ).write_parquet(external / "power_line_vertices.parquet")

    _, _, investment = build_network_outputs(
        candidates, subdistricts, external, tmp_path
    )
    near = investment.filter(pl.col("shrid2") == "a").row(0, named=True)
    far = investment.filter(pl.col("shrid2") == "b").row(0, named=True)
    assert near["nearest_supply_asset_id"] == "sub"
    assert near["nearest_supply_reaches_plant"] is True
    assert near["nearest_supply_plant_route_km"] == 111.0
    assert near["grid_proximity_band"] == "≤5 km"
    assert near["nearest_power_line_voltage_kv"] == 220.0
    assert far["nearest_supply_asset_id"] == "orphan"
    assert far["nearest_supply_reaches_plant"] is False
    # No staged edge reaches a village, so none gets a route or route cost.
    assert investment["verified_route_cost"].null_count() == investment.height
    assert set(investment["feasibility_stage"]) == {"mapped_grid_no_last_mile_link"}


def _scoring_frame(**overrides):
    base = {
        "shrid2": ["dark-near", "dark-far-big", "dark-far-small", "weak", "lit", "ok"],
        "state_name": ["S"] * 6,
        "district_name": ["D"] * 6,
        "subdistrict_name": ["SD"] * 6,
        "village_name": list("abcdef"),
        "latitude": [20.0] * 6,
        "longitude": [80.0] * 6,
        "planning_eligible": [True] * 6,
        "beneficiary_population": [900.0, 1500.0, 200.0, 800.0, 700.0, 600.0],
        "beneficiary_households": [180.0, 300.0, 40.0, 160.0, 140.0, 120.0],
        "recorded_domestic_power_available": [0.0, 0.0, 0.0, 1.0, 0.0, 1.0],
        "domestic_supply_hours_summer": [None, None, None, 4.0, None, 18.0],
        "domestic_supply_hours_winter": [None, None, None, 6.0, None, 20.0],
        "nighttime_radiance_mean": [0.1, 0.0, 0.05, 0.5, 2.0, 1.5],
        "workers": [100.0] * 6,
        "main_cultivators": [30.0] * 6,
        "main_agricultural_labourers": [20.0] * 6,
        "last_mile_road_access": ["all_weather"] * 6,
        "nearest_supply_asset_id": ["x"] * 6,
        "nearest_supply_straight_line_km": [4.0, 30.0, 30.0, 6.0, 5.0, 3.0],
        "nearest_supply_reaches_plant": [True] * 6,
    }
    base.update(overrides)
    return pl.DataFrame(base)


def test_detection_strategy_and_phases_follow_documented_rules():
    from minproj.scoring import ScoringConfig, score_villages

    scored = score_villages(_scoring_frame(), ScoringConfig(phases=1))
    by_id = {row["shrid2"]: row for row in scored.to_dicts()}
    assert by_id["dark-near"]["detection_class"] == "persistent_gap"
    assert by_id["dark-near"]["strategy"] == "grid_extension"
    assert by_id["dark-far-big"]["strategy"] == "mini_grid"
    assert by_id["dark-far-small"]["strategy"] == "solar_home_systems"
    assert by_id["weak"]["strategy"] == "reliability_upgrade"
    assert by_id["lit"]["detection_class"] == "likely_electrified"
    assert by_id["lit"]["strategy"] == "verify_first"
    assert by_id["lit"]["phase"] is None
    assert by_id["ok"]["strategy"] is None
    assert all(0 <= row["priority_score"] <= 100 for row in by_id.values())
    assert by_id["dark-near"]["phase"] == 1


def test_grid_extension_requires_plant_linked_substation():
    from minproj.scoring import score_villages

    frame = _scoring_frame(nearest_supply_reaches_plant=[False] * 6)
    scored = score_villages(frame)
    row = scored.filter(pl.col("shrid2") == "dark-near").row(0, named=True)
    assert row["strategy"] == "mini_grid"


def test_scoring_config_rejects_weights_not_summing_to_one():
    from minproj.scoring import ScoringConfig

    with pytest.raises(ValueError, match="sum to 1"):
        ScoringConfig(w_need=0.5)


def test_plan_feeders_chains_villages_within_span_and_route_limits():
    from minproj.feeders import plan_feeders

    # Villages every ~4.4 km due north of a substation (0.04 degrees latitude).
    villages = pl.DataFrame(
        {
            "shrid2": ["v1", "v2", "v3", "v4", "lonely"],
            "latitude": [20.04, 20.08, 20.12, 20.16, 21.0],
            "longitude": [80.0, 80.0, 80.0, 80.0, 80.0],
        }
    )
    taps = pl.DataFrame(
        {"tap_id": ["sub"], "kind": ["substation"], "latitude": [20.0], "longitude": [80.0]}
    )
    plan = plan_feeders(villages, taps, hop_km=5, feeder_km=14)
    rows = {row["shrid2"]: row for row in plan.to_dicts()}

    assert set(rows) == {"v1", "v2", "v3"}  # v4 would exceed 14 km of route
    assert rows["v1"]["feeder_parent_kind"] == "substation"
    assert rows["v2"]["feeder_parent_id"] == "v1"
    assert rows["v3"]["feeder_parent_id"] == "v2"
    assert abs(rows["v3"]["feeder_route_km"] - 13.34) < 0.05
    # chaining needs one span each; direct lines would need 4.4 + 8.9 + 13.3 km
    assert abs(sum(r["new_line_km"] for r in rows.values()) - 13.34) < 0.05
    assert sum(r["direct_tap_km"] for r in rows.values()) > 26


def test_chained_village_is_never_phased_before_its_feeder():
    from minproj.scoring import ScoringConfig, score_villages

    frame = _scoring_frame(
        latitude=[20.04, 20.08, 25.0, 20.0, 20.0, 20.0],
        longitude=[80.0, 80.0, 80.0, 80.0, 80.0, 80.0],
        beneficiary_households=[20.0, 400.0, 40.0, 160.0, 140.0, 120.0],
    )
    substations = pl.DataFrame(
        {"asset_id": ["sub"], "latitude": [20.0], "longitude": [80.0], "reaches_plant": [True]}
    )
    scored = score_villages(frame, ScoringConfig(phases=2, hop_km=5, feeder_km=10), substations)
    near = scored.filter(pl.col("shrid2") == "dark-near").row(0, named=True)
    far = scored.filter(pl.col("shrid2") == "dark-far-big").row(0, named=True)
    assert far["strategy"] == "grid_extension"
    assert far["feeder_parent_id"] == "dark-near"
    # the bigger far village outscores its feeder but cannot be built first
    assert far["phase"] >= near["phase"]


def test_cost_model_prices_each_strategy_from_unit_costs():
    from minproj.costs import cost_villages, load_costs

    costs, table = load_costs(Path("config/cost_assumptions.csv"))
    assert table.filter(pl.col("kind") == "published")["source_url"].null_count() == 0
    frame = pl.DataFrame(
        {
            "shrid2": ["g", "m", "s", "r", "v"],
            "state_name": ["bihar", "bihar", "assam", "bihar", "bihar"],
            "latitude": [25.0] * 5,
            "longitude": [85.0] * 5,
            "beneficiary_households": [100.0, 200.0, 10.0, 80.0, 50.0],
            "strategy": [
                "grid_extension",
                "mini_grid",
                "solar_home_systems",
                "reliability_upgrade",
                "verify_first",
            ],
            "new_line_km": [2.0, None, None, None, None],
        }
    )
    ghi = pl.DataFrame({"latitude": [25.0], "longitude": [85.0], "ghi_kwh_m2_day": [5.0]})
    out = {row["shrid2"]: row for row in cost_villages(frame, costs, ghi).to_dicts()}

    grid = out["g"]
    assert grid["transformers"] == 2  # 100 households / 50 per transformer
    expected = (
        2 * costs["line_11kv_per_km"]
        + 2 * (costs["dt_25kva"] + costs["lt_km_per_dt"] * costs["lt_line_per_km"])
        + 100 * costs["household_connection"]
    )
    assert abs(grid["capex_inr"] - expected) < 1e-6
    kwp = 200 * costs["minigrid_kwh_per_household_day"] / (5.0 * costs["minigrid_performance_ratio"])
    assert abs(out["m"]["minigrid_kwp"] - kwp) < 1e-9
    # Assam is an MNRE special-category state
    assert out["s"]["capex_inr"] == 10 * costs["shs_wp_per_household"] * costs["solar_pack_per_w_special"]
    assert out["r"]["capex_inr"] == costs["dt_63kva"]
    assert out["v"]["capex_inr"] is None
