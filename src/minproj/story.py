"""Build the strategy dashboard and the method presentation from scored villages.

Outputs (all standalone, open from disk):
  dashboard.html       zoomable map with animated phase rollout and strategy summary
  dashboard_data.js    columnar village/asset payload the dashboard loads
  presentation.html    keyboard-driven slides explaining detection and scoring
"""

from __future__ import annotations

import html
import json
from importlib.resources import files
from pathlib import Path

import polars as pl

from .scoring import BUILD_STRATEGIES, STRATEGIES, ScoringConfig

DARK_STRATEGIES = BUILD_STRATEGIES[:3]

STRATEGY_META = {
    "grid_extension": {
        "label": "Grid extension",
        "color": "#f2b632",
        "mark": "fill",
        "rule": "Still dark, and reachable on a feeder chained from a plant-linked substation (spans ≤ {hop_km:g} km, route ≤ {feeder_km:g} km)",
        "why": "One 11 kV feeder runs village to village from a substation that mapped lines connect to a power plant.",
    },
    "mini_grid": {
        "label": "Solar mini-grid",
        "color": "#9085e9",
        "mark": "fill",
        "rule": "Still dark, too far for the grid, at least {minigrid_households} households",
        "why": "Enough households in one place to share local generation and run 3-phase loads.",
    },
    "solar_home_systems": {
        "label": "Solar home systems",
        "color": "#199e70",
        "mark": "fill",
        "rule": "Still dark, too far for the grid, fewer than {minigrid_households} households",
        "why": "For small, remote villages, household kits cost less per home than any network.",
    },
    "reliability_upgrade": {
        "label": "Reliability upgrade",
        "color": "#a8a79e",
        "mark": "ring",
        "rule": "Connected, but under {weak_supply_hours:g} hours of supply a day",
        "why": "The wires are in place but supply is short. Upgrade transformers, feeders and supply scheduling.",
    },
    "verify_first": {
        "label": "Verify first",
        "color": "#6b6a64",
        "mark": "fill",
        "rule": "Census 2011 says unpowered, 2021 night light says lit",
        "why": "Probably connected after 2011. Confirm on site before spending.",
    },
}
DETECTION_META = {
    "persistent_gap": "Still dark",
    "likely_electrified": "Likely electrified since 2011",
    "weak_supply": "Weak supply",
    "served": "Served",
}
HOUR_BINS = [(0, 4), (4, 8), (8, 12), (12, 16), (16, 20), (20, 24.01)]


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace(
        "</", "<\\/"
    )


def _template(name: str) -> str:
    return files("minproj").joinpath("templates", name).read_text()


def _render(template: str, values: dict[str, str]) -> str:
    for key, value in values.items():
        template = template.replace(f"{{{{{key}}}}}", value)
    return template


def _strategies(config: ScoringConfig) -> list[dict[str, str]]:
    params = config.as_dict()
    return [
        {
            "key": key,
            **{
                field: value.format(**params) if field == "rule" else value
                for field, value in STRATEGY_META[key].items()
            },
        }
        for key in STRATEGIES
    ]


def _payload(scored: pl.DataFrame, nodes: pl.DataFrame) -> dict[str, object]:
    targets = scored.filter(
        pl.col("strategy").is_not_null() & pl.col("latitude").is_not_null()
    ).sort("priority_score", descending=True, nulls_last=True)
    places = (
        targets.select("state_name", "district_name")
        .unique(maintain_order=True)
        .with_row_index("place")
    )
    targets = targets.join(places, on=["state_name", "district_name"], how="left")
    strategy_index = {key: index for index, key in enumerate(STRATEGIES)}

    def ints(column: str, scale: float = 1) -> list[int | None]:
        if column not in targets.columns:
            return [None] * targets.height
        return [
            None if value is None else round(value * scale)
            for value in targets[column].to_list()
        ]

    assets = nodes.filter(
        pl.col("node_type").is_in(["power_plant", "substation"])
        & pl.col("latitude").is_not_null()
    )
    targets = targets.with_row_index("idx").with_columns(
        pl.col("priority_score")
        .rank("ordinal", descending=True)
        .over("strategy")
        .alias("strategy_rank")
    )
    index_of = dict(zip(targets["shrid2"], targets["idx"]))
    kinds = {"substation": 0, "village": 1, "powered_village": 2}
    spurs = targets.filter(pl.col("feeder_parent_latitude").is_not_null())
    taps = spurs.filter(pl.col("feeder_parent_kind") != "village")

    def ints_k(column: str) -> list[int | None]:
        """INR in thousands."""
        if column not in targets.columns:
            return [None] * targets.height
        return ints(column, 1 / 1000)

    def coords(column: str) -> list[float | None]:
        return [None if v is None else round(v, 4) for v in targets[column]]

    states = (
        targets.group_by("state_name")
        .agg(
            pl.col("longitude").quantile(0.01).alias("west"),
            pl.col("latitude").quantile(0.01).alias("south"),
            pl.col("longitude").quantile(0.99).alias("east"),
            pl.col("latitude").quantile(0.99).alias("north"),
        )
        .sort("state_name")
    )
    return {
        "villages": {
            "x": targets["longitude"].round(4).to_list(),
            "y": targets["latitude"].round(4).to_list(),
            "s": [strategy_index[value] for value in targets["strategy"]],
            "p": targets["phase"].fill_null(0).to_list(),
            "h": ints("beneficiary_households"),
            "score": ints("priority_score"),
            "need": ints("need_score", 100),
            "impact": ints("impact_score", 100),
            "feas": ints("feasibility_score", 100),
            "km": ints("nearest_supply_straight_line_km", 10),
            "hours": ints("mean_supply_hours"),
            "rad": ints("nighttime_radiance_mean", 100),
            "rank": targets["strategy_rank"].to_list(),
            "span": ints("new_line_km", 10),
            "route": ints("feeder_route_km", 10),
            "pk": [kinds.get(kind, -1) for kind in targets["feeder_parent_kind"]],
            "par": [
                index_of.get(parent, -1) if kind == "village" else -1
                for kind, parent in targets.select(
                    "feeder_parent_kind", "feeder_parent_id"
                ).iter_rows()
            ],
            "cost": ints_k("capex_inr"),
            "c_line": ints_k("capex_line_inr"),
            "c_dist": ints_k("capex_distribution_inr"),
            "c_conn": ints_k("capex_connections_inr"),
            "c_gen": ints_k("capex_generation_inr"),
            "dtn": ints("transformers"),
            "kwp": ints("minigrid_kwp", 10),
            "ghi": ints("ghi_kwh_m2_day", 100),
            "sp": [
                1 if v else 0 for v in targets["mnre_special_category"].fill_null(False)
            ],
            "px": coords("feeder_parent_longitude"),
            "py": coords("feeder_parent_latitude"),
            "name": targets["village_name"].to_list(),
            "place": targets["place"].to_list(),
        },
        "places": [
            f"{district}, {state}".title()
            for state, district in places.select(
                "state_name", "district_name"
            ).iter_rows()
        ],
        "feeders": taps.group_by(
            "feeder_parent_longitude", "feeder_parent_latitude", "feeder_parent_kind"
        )
        .agg(pl.len().alias("villages"), pl.col("phase").min().alias("phase"))
        .select(
            pl.col("feeder_parent_longitude").round(4),
            pl.col("feeder_parent_latitude").round(4),
            "villages",
            "phase",
            pl.col("feeder_parent_kind").replace_strict(kinds, return_dtype=pl.Int8),
        )
        .rows(),
        "spurs": spurs.select(
            pl.col("longitude").round(4),
            pl.col("latitude").round(4),
            pl.col("feeder_parent_longitude").round(4),
            pl.col("feeder_parent_latitude").round(4),
            "phase",
            pl.col("feeder_parent_kind").replace_strict(kinds, return_dtype=pl.Int8),
        ).rows(),
        "assets": assets.select(
            pl.col("longitude").round(3),
            pl.col("latitude").round(3),
            (pl.col("node_type") == "power_plant").cast(pl.Int8),
        ).rows(),
        "states": [
            {
                "name": row["state_name"].title(),
                "bounds": [row["west"], row["south"], row["east"], row["north"]],
            }
            for row in states.to_dicts()
        ],
    }


def _rollout(scored: pl.DataFrame, phases: int) -> dict[str, list[list[int]]]:
    """Per strategy: [villages, households, capex in INR crore] by phase (index 0 = phase 1)."""
    grouped = (
        scored.filter(pl.col("phase").is_not_null())
        .group_by("strategy", "phase")
        .agg(
            pl.len().alias("villages"),
            pl.col("beneficiary_households").sum(),
            pl.col("capex_inr").sum()
            if "capex_inr" in scored.columns
            else pl.lit(0.0).alias("capex_inr"),
        )
    )
    table = {(row["strategy"], row["phase"]): row for row in grouped.to_dicts()}
    return {
        key: [
            [
                int(table.get((key, phase), {}).get("villages", 0)),
                int(table.get((key, phase), {}).get("beneficiary_households", 0) or 0),
                round(
                    float(table.get((key, phase), {}).get("capex_inr", 0) or 0) / 1e7, 2
                ),
            ]
            for phase in range(1, phases + 1)
        ]
        for key in BUILD_STRATEGIES
    }


def _summary(scored: pl.DataFrame, config: ScoringConfig) -> dict[str, object]:
    detection = dict(scored["detection_class"].value_counts().iter_rows())
    by_strategy = {
        row["strategy"]: row
        for row in scored.filter(pl.col("strategy").is_not_null())
        .group_by("strategy")
        .agg(
            pl.len().alias("villages"),
            pl.col("beneficiary_households").sum().alias("households"),
            pl.col("priority_score").median().alias("median_score"),
            pl.col("nearest_supply_straight_line_km").median().alias("median_km"),
        )
        .to_dicts()
    }
    powered = scored.filter(
        (pl.col("recorded_domestic_power_available") == 1)
        & pl.col("mean_supply_hours").is_not_null()
    )["mean_supply_hours"]
    hours = [
        int(((powered >= low) & (powered < high)).sum()) for low, high in HOUR_BINS
    ]
    plan = scored.filter(pl.col("strategy").is_in(BUILD_STRATEGIES))
    example = (
        scored.filter((pl.col("strategy") == "grid_extension") & (pl.col("phase") == 1))
        .sort("priority_score", descending=True)
        .head(1)
        .to_dicts()
    )
    phase_one = plan.filter(pl.col("phase") == 1)
    dark = pl.col("strategy").is_in(DARK_STRATEGIES)
    districts = (
        phase_one.group_by("state_name", "district_name")
        .agg(
            dark.sum().alias("villages"),
            pl.col("beneficiary_households").filter(dark).sum().alias("households"),
            *[(pl.col("strategy") == key).sum().alias(key) for key in BUILD_STRATEGIES],
        )
        .filter(pl.col("villages") > 0)
        .sort("households", descending=True)
        .head(12)
        .to_dicts()
    )
    dark_plan = plan.filter(dark)
    return {
        "eligible": scored.height,
        "detection": {key: int(detection.get(key, 0)) for key in DETECTION_META},
        "strategy": {
            key: {
                "villages": int(row["villages"]),
                "households": int(row["households"] or 0),
                "median_score": round(row["median_score"] or 0, 1),
                "median_km": round(row["median_km"] or 0, 1),
            }
            for key, row in by_strategy.items()
        },
        "plan_villages": plan.height,
        "dark_villages": dark_plan.height,
        "feeder": _feeder_summary(scored),
        "strategy_cost": {
            key: round(float(value) / 1e7)
            for key, value in plan.group_by("strategy")
            .agg(pl.col("capex_inr").sum())
            .iter_rows()
        }
        if "capex_inr" in plan.columns
        else {},
        "budget_crore": round(float(plan["capex_inr"].sum() or 0) / 1e7)
        if "capex_inr" in plan.columns
        else 0,
        "per_household": {
            key: round(float(value))
            for key, value in plan.filter(
                pl.col("capex_per_household_inr").is_not_null()
            )
            .group_by("strategy")
            .agg(pl.col("capex_per_household_inr").median())
            .iter_rows()
        }
        if "capex_per_household_inr" in plan.columns
        else {},
        "dark_households": int(dark_plan["beneficiary_households"].sum() or 0),
        "plan_households": int(plan["beneficiary_households"].sum() or 0),
        "hours": hours,
        "hour_labels": ["0–4", "4–8", "8–12", "12–16", "16–20", "20–24"],
        "example": {
            key: (round(value, 3) if isinstance(value, float) else value)
            for key, value in example[0].items()
            if key
            in {
                "village_name",
                "district_name",
                "state_name",
                "beneficiary_population",
                "beneficiary_households",
                "nighttime_radiance_mean",
                "nearest_supply_straight_line_km",
                "last_mile_road_access",
                "need_score",
                "impact_score",
                "feasibility_score",
                "priority_score",
            }
        }
        if example
        else None,
        "districts": districts,
        "config": config.as_dict(),
        "rollout": _rollout(scored, config.phases),
    }


def _feeder_summary(scored: pl.DataFrame) -> dict[str, float]:
    grid = scored.filter(pl.col("strategy") == "grid_extension")
    return {
        "villages": grid.height,
        "chained": int((grid["feeder_parent_kind"] == "village").sum()),
        "line_km": round(float(grid["new_line_km"].sum() or 0)),
        "direct_km": round(float(grid["direct_tap_km"].sum() or 0)),
        "taps": grid.filter(pl.col("feeder_parent_kind") != "village")[
            "feeder_tap_id"
        ].n_unique(),
    }


def _fmt(value: float) -> str:
    return f"{value:,.0f}"


def _strategy_cards(summary: dict, strategies: list[dict[str, str]]) -> str:
    cards = []
    rollout = summary["rollout"]
    for meta in strategies:
        key = meta["key"]
        stats = summary["strategy"].get(key)
        if not stats or key not in BUILD_STRATEGIES:
            continue
        phases = rollout.get(key)
        bars = ""
        if phases:
            peak = max(households for _, households, _ in phases) or 1
            bars = "".join(
                f'<div class="pbar" data-tip="Phase {index + 1}: {_fmt(villages)} villages, '
                f'{_fmt(households)} households, ₹{_fmt(crore)} crore"><i class="{meta["mark"]}" style="--c:{meta["color"]};height:{max(4, 100 * households / peak):.0f}%"></i>'
                f"<span>P{index + 1}</span></div>"
                for index, (villages, households, crore) in enumerate(phases)
            )
            bars = f'<div class="pbars" aria-label="Households by phase">{bars}</div>'
        swatch = (
            f'<i class="sw ring" style="--c:{meta["color"]}"></i>'
            if meta["mark"] == "ring"
            else f'<i class="sw" style="--c:{meta["color"]}"></i>'
        )
        cards.append(
            f'<article class="card"><h3>{swatch}{html.escape(meta["label"])}</h3>'
            f'<p class="rule">{html.escape(meta["rule"])}</p>'
            f'<p class="why">{html.escape(meta["why"])}</p>'
            f"<dl><div><dt>Villages</dt><dd>{_fmt(stats['villages'])}</dd></div>"
            f"<div><dt>Households</dt><dd>{_fmt(stats['households'])}</dd></div></dl>"
            f'<p class="km">Median {stats["median_km"]:.1f} km to the nearest substation'
            + (
                f" · ₹{_fmt(summary['strategy_cost'][key])} crore,"
                f" median ₹{_fmt(summary['per_household'].get(key, 0))} per household"
                if summary.get("strategy_cost", {}).get(key)
                else ""
            )
            + "</p>"
            f"{bars}</article>"
        )
    return "".join(cards)


def _district_rows(summary: dict, strategies: list[dict[str, str]]) -> str:
    meta = {item["key"]: item for item in strategies}
    rows = []
    for row in summary["districts"]:
        mix = "".join(
            f'<i style="flex:{row[key]};--c:{meta[key]["color"]}" '
            f'data-tip="{html.escape(meta[key]["label"])}: {_fmt(row[key])} villages"></i>'
            for key in DARK_STRATEGIES
            if row[key]
        )
        rows.append(
            f"<tr><td>{html.escape(str(row['district_name']).title())}"
            f'<span class="sub">{html.escape(str(row["state_name"]).title())}</span></td>'
            f'<td class="num">{_fmt(row["villages"])}</td>'
            f'<td class="num">{_fmt(row["households"])}</td>'
            f'<td><div class="mix">{mix}</div></td>'
            f'<td class="num">{_fmt(row["reliability_upgrade"])}</td></tr>'
        )
    return "".join(rows)


def _detection_bars(summary: dict, strategies: list[dict[str, str]]) -> str:
    detection = summary["detection"]
    total = sum(detection.values()) or 1
    meta = {item["key"]: item for item in strategies}
    rows = [
        (
            "Still dark",
            detection["persistent_gap"],
            "#e5484d",
            "connect: grid, mini-grid or solar",
        ),
        (
            "Weak supply",
            detection["weak_supply"],
            meta["reliability_upgrade"]["color"],
            "upgrade reliability",
        ),
        (
            "Verify first",
            detection["likely_electrified"],
            meta["verify_first"]["color"],
            "site check before spending",
        ),
        ("Served", detection["served"], "#3a3f47", "not in the plan"),
    ]
    return "".join(
        f'<div class="drow"><div class="dl"><span>{label}</span><span class="num">{_fmt(count)}</span></div>'
        f'<div class="dtrack"><i style="width:{max(0.6, 100 * count / total):.2f}%;background:{color}"></i></div>'
        f"<small>{100 * count / total:.1f}% · {note}</small></div>"
        for label, count, color, note in rows
    )


def build_story(
    scored: pl.DataFrame,
    nodes: pl.DataFrame,
    output_dir: Path,
    config: ScoringConfig,
    *,
    source_note: str,
    technical: dict[str, object] | None = None,
    costs: dict[str, float] | None = None,
    cost_table: pl.DataFrame | None = None,
) -> None:
    strategies = _strategies(config)
    summary = _summary(scored, config)
    payload = _payload(scored, nodes)
    payload["strategies"] = strategies
    payload["rollout"] = summary["rollout"]
    payload["phases"] = config.phases
    payload["config"] = config.as_dict()
    payload["costs"] = costs or {}

    (output_dir / "dashboard_data.js").write_text(
        "window.MINPROJ=" + _json(payload) + ";\n"
    )
    detection = summary["detection"]
    values = {
        "still_dark": _fmt(detection["persistent_gap"]),
        "weak_supply": _fmt(detection["weak_supply"]),
        "verify_first": _fmt(detection["likely_electrified"]),
        "plan_households": _fmt(summary["plan_households"]),
        "plan_villages": _fmt(summary["plan_villages"]),
        "dark_villages": _fmt(summary["dark_villages"]),
        "dark_households": _fmt(summary["dark_households"]),
        "served": _fmt(detection["served"]),
        "detection_bars": _detection_bars(summary, strategies),
        "eligible": _fmt(summary["eligible"]),
        "weak_hours": f"{config.weak_supply_hours:g}",
        "phases": str(config.phases),
        "hop_km": f"{config.hop_km:g}",
        "feeder_km": f"{config.feeder_km:g}",
        "strategy_cards": _strategy_cards(summary, strategies),
        "district_rows": _district_rows(summary, strategies),
        "source_note": html.escape(source_note),
        "budget_crore": _fmt(summary["budget_crore"]),
        "deck": _json(
            {
                **summary,
                "strategies": strategies,
                "tech": technical or {},
                "costs": costs or {},
                "cost_sources": cost_table.to_dicts() if cost_table is not None else [],
            }
        ),
    }
    (output_dir / "dashboard.html").write_text(
        _render(_template("dashboard.html"), values)
    )
    (output_dir / "presentation.html").write_text(
        _render(_template("presentation.html"), values)
    )
