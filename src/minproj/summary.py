"""Console run log and machine-readable run summary.

Each pipeline stage prints what it produced as it finishes, and every printed
figure is also stored in `RunLog.data`, which is written to run_summary.json.
The methodology paper reads that file, so the paper and the terminal always
show the same run.
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from pathlib import Path

import polars as pl
from rich.console import Console
from rich.table import Table

from .joins import JoinAudit
from .scoring import BUILD_STRATEGIES, ScoringConfig

COMPONENTS = ["need_score", "impact_score", "feasibility_score", "priority_score"]
QUANTILES = [0.1, 0.25, 0.5, 0.75, 0.9]


def _n(value: float | None, digits: int = 0) -> str:
    if value is None:
        return "-"
    return f"{value:,.{digits}f}"


def _pct(part: float, whole: float, digits: int = 1) -> str:
    return f"{100 * part / whole:.{digits}f}%" if whole else "-"


class RunLog:
    def __init__(self, console: Console | None = None) -> None:
        self.console = console or Console(highlight=False)
        self.data: dict[str, object] = {"stages": []}
        self._index = 0

    @contextmanager
    def stage(self, title: str):
        self._index += 1
        self.console.rule(f"[bold]{self._index}. {title}", align="left", style="dim")
        start = time.perf_counter()
        yield
        seconds = time.perf_counter() - start
        self.data["stages"].append({"stage": title, "seconds": round(seconds, 1)})
        self.console.print(f"[dim]done in {seconds:.1f}s[/dim]")

    def _table(
        self,
        title: str,
        columns: list[str],
        rows: list[list[str]],
        left_columns: int = 1,
    ) -> None:
        table = Table(
            title=title, title_justify="left", title_style="bold", header_style="dim"
        )
        for index, column in enumerate(columns):
            table.add_column(
                column, justify="left" if index < left_columns else "right"
            )
        for row in rows:
            table.add_row(*row)
        self.console.print(table)

    def joins(self, audits: list[JoinAudit]) -> None:
        rows = []
        records = []
        for audit in audits:
            matched = audit.left_rows - audit.unmatched_left_rows
            records.append({**audit.as_dict(), "matched_rows": matched})
            rows.append(
                [
                    audit.dataset,
                    audit.expected_cardinality,
                    _n(audit.left_rows),
                    _n(audit.right_rows),
                    _n(audit.right_duplicate_keys),
                    _n(audit.unmatched_left_rows),
                    _pct(matched, audit.left_rows, 2),
                    _n(audit.output_rows),
                ]
            )
        self.data["joins"] = records
        self._table(
            "Join series (left joins on shrid2, applied in order)",
            [
                "dataset",
                "cardinality",
                "left",
                "right",
                "right dup keys",
                "unmatched",
                "match",
                "out",
            ],
            rows,
        )

    def funnel(self, candidates: pl.DataFrame) -> None:
        named = candidates.filter(pl.col("is_village_record"))
        reasons = (
            named.select(pl.col("exclusion_reasons").explode().alias("rule"))
            .drop_nulls()
            .group_by("rule")
            .len()
            .sort("len", descending=True)
        )
        funnel = {
            "raw_records": candidates.height,
            "named_villages": named.height,
            "planning_eligible": int(named["planning_eligible"].sum()),
            "exclusions": dict(reasons.iter_rows()),
        }
        self.data["funnel"] = funnel
        self._table(
            "Sample funnel",
            ["step", "records", "share of raw"],
            [
                ["SHRUG primary records", _n(funnel["raw_records"]), "100.0%"],
                [
                    "named villages",
                    _n(funnel["named_villages"]),
                    _pct(funnel["named_villages"], funnel["raw_records"]),
                ],
                [
                    "planning eligible",
                    _n(funnel["planning_eligible"]),
                    _pct(funnel["planning_eligible"], funnel["raw_records"]),
                ],
                *[
                    [f"  excluded: {rule}", _n(count), ""]
                    for rule, count in reasons.iter_rows()
                ],
            ],
        )

    def grid(self, technical: dict) -> None:
        grid = technical["grid"]
        self.data["grid"] = grid
        self._table(
            "Grid graph from OpenStreetMap",
            ["element", "count"],
            [
                ["power plants", _n(grid["plants"])],
                ["substations", _n(grid["substations"])],
                ["line junctions (graph nodes)", _n(grid["junctions"])],
                ["line pieces (edges)", _n(grid["line_pieces"])],
                ["mapped line length, km", _n(grid["line_km"])],
                ["footprint attachments (edges)", _n(grid["attachments"])],
                [
                    "substations a plant reaches (Dijkstra)",
                    f"{_n(grid['substations_linked'])} ({_pct(grid['substations_linked'], grid['substations'])})",
                ],
            ],
        )

    def detection(self, scored: pl.DataFrame, technical: dict) -> None:
        counts = dict(scored["detection_class"].value_counts().iter_rows())
        self.data["detection"] = counts
        self.data["agreement"] = technical["agreement"]
        total = scored.height
        self._table(
            "Detection (census 2011 power x VIIRS 2021 light x supply hours)",
            ["class", "villages", "share"],
            [
                [key, _n(value), _pct(value, total)]
                for key, value in sorted(counts.items(), key=lambda kv: -kv[1])
            ],
        )
        self._table(
            "Signal agreement: share lit from space by census status",
            ["census power", "villages", "lit share", "median radiance"],
            [
                [
                    str(row["census_power"]),
                    _n(row["villages"]),
                    f"{100 * row['lit_share']:.1f}%",
                    f"{row['median_radiance']:.3f}",
                ]
                for row in technical["agreement"]
            ],
        )

    def scores(self, scored: pl.DataFrame) -> None:
        stats = {
            column: [
                round(float(scored[column].quantile(q) or 0), 4) for q in QUANTILES
            ]
            for column in COMPONENTS
        }
        corr = {
            a: {
                b: round(
                    float(scored.select(pl.corr(a, b, method="spearman")).item()), 3
                )
                for b in COMPONENTS
            }
            for a in COMPONENTS
        }
        self.data["score_quantiles"] = {"q": QUANTILES, **stats}
        self.data["score_spearman"] = corr
        self._table(
            "Score distribution over planning-eligible villages",
            ["component", *[f"p{int(q * 100)}" for q in QUANTILES]],
            [
                [
                    column,
                    *[
                        f"{v:.3f}" if column != "priority_score" else f"{v:.1f}"
                        for v in stats[column]
                    ],
                ]
                for column in COMPONENTS
            ],
        )
        self._table(
            "Spearman rank correlation between components",
            ["", *[c.replace("_score", "") for c in COMPONENTS]],
            [
                [a.replace("_score", ""), *[f"{corr[a][b]:.3f}" for b in COMPONENTS]]
                for a in COMPONENTS
            ],
        )

    def feeders(self, scored: pl.DataFrame) -> None:
        grid = scored.filter(pl.col("strategy") == "grid_extension")
        span = grid["new_line_km"]
        feeder = {
            "villages": grid.height,
            "direct_from_substation": int(
                (grid["feeder_parent_kind"] != "village").sum()
            ),
            "chained": int((grid["feeder_parent_kind"] == "village").sum()),
            "new_line_km": round(float(span.sum() or 0)),
            "direct_line_km": round(float(grid["direct_tap_km"].sum() or 0)),
            "span_km_quantiles": [
                round(float(span.quantile(q) or 0), 2) for q in QUANTILES
            ],
            "route_km_max": round(float(grid["feeder_route_km"].max() or 0), 2),
        }
        self.data["feeders"] = feeder
        self._table(
            "Feeder chaining (Prim's algorithm from plant-linked substations)",
            ["measure", "value"],
            [
                ["villages reached", _n(feeder["villages"])],
                ["  first hop from a substation", _n(feeder["direct_from_substation"])],
                ["  chained through a village", _n(feeder["chained"])],
                ["new line, km", _n(feeder["new_line_km"])],
                ["one line per village instead, km", _n(feeder["direct_line_km"])],
                [
                    "line saved by chaining",
                    _pct(
                        feeder["direct_line_km"] - feeder["new_line_km"],
                        feeder["direct_line_km"],
                    ),
                ],
                [
                    "span km p10/p25/p50/p75/p90",
                    " / ".join(f"{v:.1f}" for v in feeder["span_km_quantiles"]),
                ],
            ],
        )

    def budget(self, scored: pl.DataFrame, config: ScoringConfig) -> None:
        plan = scored.filter(pl.col("strategy").is_in(BUILD_STRATEGIES))
        table = (
            plan.group_by("strategy", "phase")
            .agg(
                pl.len().alias("villages"),
                pl.col("beneficiary_households").sum().alias("households"),
                (pl.col("capex_inr").sum() / 1e7).alias("crore"),
            )
            .sort("strategy", "phase")
        )
        self.data["strategy_phase"] = table.to_dicts()
        parts = plan.select(
            *[
                (pl.col(c).sum() / 1e7).alias(
                    c.removeprefix("capex_").removesuffix("_inr")
                )
                for c in (
                    "capex_line_inr",
                    "capex_distribution_inr",
                    "capex_connections_inr",
                    "capex_generation_inr",
                )
            ]
        ).row(0, named=True)
        total = float(plan["capex_inr"].sum() or 0) / 1e7
        self.data["budget"] = {
            "total_crore": round(total, 1),
            "components_crore": {k: round(v, 1) for k, v in parts.items()},
        }
        rows = []
        for key in BUILD_STRATEGIES:
            sub = table.filter(pl.col("strategy") == key)
            cells = [
                f"{_n(r['villages'])} / {_n(r['crore'], 0)}"
                for r in sub.sort("phase").to_dicts()
            ]
            rows.append([key, *cells, _n(sub["crore"].sum(), 0)])
        totals = [
            _n(table.filter(pl.col("phase") == p)["crore"].sum(), 0)
            for p in range(1, config.phases + 1)
        ]
        rows.append(["all programmes, INR crore", *totals, _n(total, 0)])
        self._table(
            "Villages / INR crore by programme and phase",
            [
                "programme",
                *[f"phase {p}" for p in range(1, config.phases + 1)],
                "total crore",
            ],
            rows,
        )
        self.console.print(
            "capex split, INR crore: "
            + ", ".join(
                f"{k} {v:,.0f}"
                for k, v in self.data["budget"]["components_crore"].items()
            )
        )

    def sensitivity(self, technical: dict) -> None:
        self.data["sensitivity"] = {
            "feeder": technical["grid_sweep"],
            "radiance": technical["radiance_sweep"],
            "weights": technical["robustness"],
        }
        self._table(
            "Feeder rule sensitivity (full rescore per row)",
            ["rule", "grid ext.", "new line km", "mini-grid", "solar"],
            [
                [
                    ("* " if r["current"] else "  ") + r["label"],
                    _n(r["grid_extension"]),
                    _n(r["line_km"]),
                    _n(r["mini_grid"]),
                    _n(r["solar_home_systems"]),
                ]
                for r in technical["grid_sweep"]
            ],
        )
        self._table(
            "Weight robustness against the base weights",
            ["alternative", "phase 1 kept", "Spearman rho"],
            [
                [
                    r["label"],
                    f"{100 * r['phase_one_kept']:.1f}%",
                    f"{r['spearman']:.3f}",
                ]
                for r in technical["robustness"]
            ],
        )

    def outputs(self, paths: list[Path]) -> None:
        self.data["outputs"] = [str(p) for p in paths]
        for path in paths:
            if path.exists():
                self.console.print(
                    f"  {path}  [dim]{path.stat().st_size / 1e6:,.1f} MB[/dim]"
                )

    def write(
        self, destination: Path, config: ScoringConfig, extra: dict | None = None
    ) -> None:
        self.data["config"] = config.as_dict()
        if extra:
            self.data.update(extra)
        destination.write_text(json.dumps(self.data, indent=2, default=str))
