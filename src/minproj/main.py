from __future__ import annotations

import argparse
import shutil
from dataclasses import fields
from pathlib import Path

import polars as pl

from .analysis import build_analysis_assets
from .costs import cost_villages, load_costs
from .external import write_public_data_status
from .nasa_power import fetch_ghi_grid, read_ghi_grid
from .network import build_network_outputs
from .osm import extract_osm_power, osm_outputs_current
from .pipeline import PipelineConfig, build_datasets
from .reports import write_data_quality_report, write_exploratory_report
from .scoring import ScoringConfig, score_villages
from .stata import build_schema_inventory
from .story import build_story
from .summary import RunLog
from .technical import technical_stats


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="Build validated SHRUG electrification analysis datasets"
    )
    result.add_argument("--data-dir", type=Path, default=Path("data"))
    result.add_argument("--output-dir", type=Path, default=Path("output"))
    result.add_argument("--viirs-year", type=int, default=2021)
    result.add_argument("--viirs-category", default="median-masked")
    result.add_argument("--min-population", type=int, default=50)
    result.add_argument("--min-households", type=int, default=10)
    result.add_argument("--small-population", type=int, default=100)
    result.add_argument("--min-people-per-household", type=float, default=0.5)
    result.add_argument("--max-people-per-household", type=float, default=20.0)
    result.add_argument("--state", help="Case-insensitive exact state name")
    result.add_argument("--district", help="Case-insensitive exact district name")
    result.add_argument("--subdistrict", help="Case-insensitive exact subdistrict name")
    result.add_argument(
        "--include-spatial", action=argparse.BooleanOptionalAction, default=True
    )
    result.add_argument("--cache", choices=("use", "refresh", "off"), default="use")
    result.add_argument(
        "--skip-inventory",
        action="store_true",
        help="Skip the expensive all-DTA schema profile (existing inventory is left untouched)",
    )
    result.add_argument(
        "--analysis-assets",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Build plots, dashboard, graph tables and investment-input contract",
    )
    result.add_argument(
        "--external-data-dir",
        type=Path,
        help="Normalized public datasets (default: DATA_DIR/external)",
    )
    result.add_argument(
        "--public-data-registry",
        type=Path,
        default=Path("config/public_data_sources.csv"),
    )
    result.add_argument(
        "--osm-pbf",
        type=Path,
        help="OpenStreetMap .osm.pbf extract; stages plants, substations and lines",
    )
    result.add_argument(
        "--osm-as-of", help="Extract date (default: parsed from a Geofabrik filename)"
    )
    defaults = ScoringConfig()
    result.add_argument(
        "--dark-radiance",
        type=float,
        default=defaults.dark_radiance,
        help="VIIRS radiance at or below which an unpowered village counts as still dark",
    )
    result.add_argument(
        "--weak-supply-hours",
        type=float,
        default=defaults.weak_supply_hours,
        help="Mean daily supply hours below which a powered village is weak supply",
    )
    result.add_argument(
        "--paper-dir",
        type=Path,
        default=Path("paper"),
        help="Copy run_summary.json here for the Typst methodology paper",
    )
    result.add_argument(
        "--cost-assumptions",
        type=Path,
        default=Path("config/cost_assumptions.csv"),
        help="Sourced unit costs used to budget each strategy",
    )
    result.add_argument(
        "--fetch-public-data",
        action="store_true",
        help="Download NASA POWER solar irradiance into the external data dir if missing",
    )
    result.add_argument(
        "--hop-km",
        type=float,
        default=defaults.hop_km,
        help="Longest single new line span when chaining villages onto a feeder",
    )
    result.add_argument(
        "--feeder-km",
        type=float,
        default=defaults.feeder_km,
        help="Longest new-line route from a tap point to a chained village",
    )
    result.add_argument(
        "--tap-powered-villages",
        action="store_true",
        help="Also let dark villages tap lines at already-powered neighbours",
    )
    result.add_argument(
        "--minigrid-households",
        type=int,
        default=defaults.minigrid_households,
        help="Households at or above which an off-grid village gets a mini-grid",
    )
    result.add_argument(
        "--osm-snap-km",
        type=float,
        default=0.3,
        help="Tolerance beyond a plant/substation footprint for joining line ends",
    )
    return result


def main(argv: list[str] | None = None) -> None:
    args = parser().parse_args(argv)
    if args.min_population < 0 or args.min_households < 0 or args.small_population < 0:
        raise SystemExit("population and household thresholds must be nonnegative")
    if (
        args.min_people_per_household < 0
        or args.max_people_per_household <= args.min_people_per_household
    ):
        raise SystemExit("people-per-household bounds are invalid")
    config = PipelineConfig(
        **{field.name: getattr(args, field.name) for field in fields(PipelineConfig)}
    )
    log = RunLog()
    out = config.output_dir
    with log.stage("Read SHRUG tables and join on shrid2"):
        villages, candidates, subdistricts, audits = build_datasets(config)
        write_data_quality_report(
            villages, candidates, audits, config, out / "data_quality_report.md"
        )
        write_exploratory_report(candidates, config, out / "exploratory_analysis.md")
        if not args.skip_inventory:
            build_schema_inventory(config.data_dir, out / "schema_inventory.csv")
    log.joins(audits)
    log.funnel(candidates)

    external_dir = args.external_data_dir or config.data_dir / "external"
    with log.stage("Stage public data"):
        if args.osm_pbf:
            if not args.osm_pbf.is_file():
                raise SystemExit(f"OSM extract not found: {args.osm_pbf}")
            if args.cache == "use" and osm_outputs_current(args.osm_pbf, external_dir):
                log.console.print(f"osm: reusing staged power files in {external_dir}")
            else:
                extract_osm_power(
                    args.osm_pbf,
                    external_dir,
                    as_of=args.osm_as_of,
                    snap_km=args.osm_snap_km,
                )
        ghi_path = external_dir / "nasa_power_ghi.parquet"
        if args.fetch_public_data and (
            args.cache == "refresh" or not ghi_path.exists()
        ):
            fetch_ghi_grid(ghi_path)
            log.console.print(f"nasa power: irradiance grid written to {ghi_path}")
        write_public_data_status(
            args.public_data_registry, external_dir, out / "public_data_status.csv"
        )

    if not args.analysis_assets:
        log.write(out / "run_summary.json", ScoringConfig())
        return
    if not config.include_spatial:
        raise SystemExit(
            "analysis assets require spatial columns; omit --no-include-spatial"
        )

    with log.stage("Build the network graph and grid distances"):
        nodes, edges, investment = build_network_outputs(
            candidates, subdistricts, external_dir, out
        )
        build_analysis_assets(
            candidates, subdistricts, nodes, out, investment=investment
        )
        supply_path = out / "supply_assets.parquet"
        supply = pl.read_parquet(supply_path) if supply_path.exists() else None

    scoring = ScoringConfig(
        dark_radiance=args.dark_radiance,
        weak_supply_hours=args.weak_supply_hours,
        hop_km=args.hop_km,
        feeder_km=args.feeder_km,
        tap_powered_villages=args.tap_powered_villages,
        minigrid_households=args.minigrid_households,
    )
    with log.stage("Detect gaps, chain feeders, score and phase"):
        substations = (
            supply.filter(pl.col("asset_type") == "substation")
            if supply is not None
            else None
        )
        scored = score_villages(investment, scoring, substations)
    with log.stage("Price the plan"):
        costs, cost_table = load_costs(args.cost_assumptions)
        scored = cost_villages(scored, costs, read_ghi_grid(ghi_path))
        scored.write_parquet(out / "village_scores.parquet", compression="zstd")
    with log.stage("Sensitivity and robustness reruns"):
        technical = technical_stats(
            investment, scored, candidates, nodes, edges, supply, scoring
        )
    log.grid(technical)
    log.detection(scored, technical)
    log.scores(scored)
    log.feeders(scored)
    log.budget(scored, scoring)
    log.sensitivity(technical)

    with log.stage("Write dashboard, presentation and run summary"):
        as_of = nodes.filter(pl.col("node_type") == "substation")["as_of_date"].max()
        build_story(
            scored,
            nodes,
            out,
            scoring,
            technical=technical,
            costs=costs,
            cost_table=cost_table,
            source_note=(
                f"Grid assets: OpenStreetMap contributors (ODbL), extract of {as_of}"
                if as_of
                else "No grid assets staged"
            ),
        )
        log.write(
            out / "run_summary.json",
            scoring,
            {"cost_sources": cost_table.to_dicts(), "osm_as_of": as_of},
        )
        if args.paper_dir.is_dir():
            # Typst only reads files under the document's folder by default.
            shutil.copyfile(out / "run_summary.json", args.paper_dir / "run_summary.json")
    log.outputs(
        [
            out / name
            for name in (
                "village_scores.parquet",
                "dashboard.html",
                "dashboard_data.js",
                "presentation.html",
                "run_summary.json",
                "join_audit.csv",
                "optimization_readiness.md",
            )
        ]
    )


if __name__ == "__main__":
    main()
