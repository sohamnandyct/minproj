from __future__ import annotations

import html
from pathlib import Path

import polars as pl

from .feasibility import PROXIMITY_BANDS

POPULATION_ORDER = ["0-9", "10-49", "50-99", "100-499", "500-999", "1000+", "missing"]

# Dark theme shared by the standalone SVG plots and the dashboard. Series colors
# differ in lightness as well as hue so they stay distinguishable in grayscale.
THEME = {
    "bg": "#0b0f14",
    "panel": "#121821",
    "raised": "#18202b",
    "line": "#232c38",
    "grid": "#1b2430",
    "ink": "#e6edf3",
    "muted": "#93a1b3",
    "faint": "#7a8799",
    "accent": "#5aa9ff",
    "ok": "#3fb8a0",
    "warn": "#e3a23a",
    "bad": "#f0665c",
    "missing": "#5b6675",
}
SERIES = [THEME["accent"], "#b8d8ff", THEME["warn"]]
MONO = "ui-monospace,SFMono-Regular,Menlo,monospace"
SANS = "system-ui,-apple-system,'Segoe UI',sans-serif"


def _svg_text(value: object) -> str:
    return html.escape(str(value))


def _svg_open(width: int, height: int, title: str, description: str) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img">',
        f"<title>{_svg_text(title)}</title><desc>{_svg_text(description)}</desc>",
        f'<rect width="100%" height="100%" fill="{THEME["panel"]}" rx="8"/>',
        (
            f"<style>.title{{font:600 19px {SANS};fill:{THEME['ink']}}}"
            f".label{{font:12px {MONO};fill:{THEME['muted']}}}"
            f".value{{font:11px {MONO};fill:{THEME['ink']}}}"
            f".grid{{stroke:{THEME['grid']};stroke-width:1}}</style>"
        ),
    ]


def _bar_chart(
    title: str,
    description: str,
    labels: list[str],
    series: list[tuple[str, list[float]]],
    *,
    percent: bool = False,
) -> str:
    width, height = 900, 430
    left, top, plot_width, plot_height = 82, 70, 780, 275
    maximum = max((value for _, values in series for value in values), default=1) or 1
    if percent:
        maximum = 1
    group_width = plot_width / max(len(labels), 1)
    bar_width = min(40, group_width * 0.7 / max(len(series), 1))
    parts = _svg_open(width, height, title, description)
    parts.append(f'<text x="{left}" y="34" class="title">{_svg_text(title)}</text>')
    for tick in range(5):
        value = maximum * tick / 4
        y = top + plot_height - plot_height * tick / 4
        label = f"{value:.0%}" if percent else f"{value:,.0f}"
        parts.extend(
            [
                f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_width}" y2="{y:.1f}" class="grid"/>',
                f'<text x="{left - 10}" y="{y + 4:.1f}" text-anchor="end" class="label">{label}</text>',
            ]
        )
    for index, label in enumerate(labels):
        center = left + group_width * (index + 0.5)
        parts.append(
            f'<text x="{center:.1f}" y="{top + plot_height + 24}" text-anchor="middle" class="label">{_svg_text(label)}</text>'
        )
        for series_index, (name, values) in enumerate(series):
            value = values[index]
            bar_height = plot_height * value / maximum
            x = center - len(series) * bar_width / 2 + series_index * bar_width
            y = top + plot_height - bar_height
            shown = f"{value:.1%}" if percent else f"{value:,.0f}"
            parts.extend(
                [
                    f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_width - 3:.1f}" height="{bar_height:.1f}" fill="{SERIES[series_index]}" rx="2"><title>{_svg_text(label)} — {_svg_text(name)}: {shown}</title></rect>',
                    f'<text x="{x + (bar_width - 3) / 2:.1f}" y="{max(y - 5, 56):.1f}" text-anchor="middle" class="value">{shown}</text>',
                ]
            )
    legend_x = left
    for index, (name, _) in enumerate(series):
        parts.extend(
            [
                f'<rect x="{legend_x}" y="{height - 35}" width="12" height="12" rx="2" fill="{SERIES[index]}"/>',
                f'<text x="{legend_x + 18}" y="{height - 24}" class="label">{_svg_text(name)}</text>',
            ]
        )
        legend_x += 190
    return "".join(parts) + "</svg>"


def _access_color(access: float | None) -> str:
    if access is None:
        return THEME["missing"]
    return (
        THEME["bad"]
        if access < 0.6
        else THEME["warn"]
        if access < 0.85
        else THEME["ok"]
    )


def _location_chart(points: list[dict[str, object]]) -> str:
    width, height, left, top = 900, 540, 55, 55
    plot_width, plot_height = 790, 410
    lon_min, lon_max, lat_min, lat_max = 67.5, 98.5, 6.0, 38.5
    title = "Subdistrict recorded electricity availability"
    parts = _svg_open(
        width,
        height,
        title,
        "Coordinate plot of subdistrict representative points colored by the fraction "
        "of villages with recorded domestic electricity availability. It is not an "
        "electrical network map.",
    )
    parts.extend(
        [
            f'<text x="{left}" y="32" class="title">{title}</text>',
            f'<rect x="{left}" y="{top}" width="{plot_width}" height="{plot_height}" fill="{THEME["bg"]}" stroke="{THEME["line"]}"/>',
        ]
    )
    for point in points:
        lon, lat = point["longitude"], point["latitude"]
        if lon is None or lat is None:
            continue
        x = left + (float(lon) - lon_min) / (lon_max - lon_min) * plot_width
        y = top + (lat_max - float(lat)) / (lat_max - lat_min) * plot_height
        access = point["access_fraction"]
        parts.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.2" fill="{_access_color(access)}" fill-opacity=".8"><title>{_svg_text(point["name"])} — recorded access {"missing" if access is None else f"{access:.1%}"}</title></circle>'
        )
    legend_x = 60
    for label, access in (
        ("≥85% recorded access", 0.9),
        ("60–85%", 0.7),
        ("&lt;60%", 0.1),
        ("missing", None),
    ):
        parts.append(
            f'<circle cx="{legend_x}" cy="501" r="4" fill="{_access_color(access)}"/><text x="{legend_x + 10}" y="505" class="label">{label}</text>'
        )
        legend_x += 175
    parts.append(
        '<text x="55" y="526" class="label">Representative coordinates are means of mapped village points; borders and infrastructure are not shown.</text></svg>'
    )
    return "".join(parts)


def _proximity_chart(band_counts: dict[str, int]) -> str:
    return _bar_chart(
        "Eligible villages by distance to nearest plant/substation",
        "Straight-line distance from each planning-eligible village to the nearest "
        "mapped plant or substation. Descriptive only; not a connection route.",
        PROXIMITY_BANDS,
        [("Eligible villages", [band_counts.get(band, 0) for band in PROXIMITY_BANDS])],
    )


def build_analysis_assets(
    candidates: pl.DataFrame,
    subdistricts: pl.DataFrame,
    network_nodes: pl.DataFrame,
    output_dir: Path,
    *,
    investment: pl.DataFrame | None = None,
) -> None:
    plots = output_dir / "plots"
    plots.mkdir(parents=True, exist_ok=True)
    villages = candidates.filter(pl.col("is_village_record"))
    charts: list[str] = []

    def plot(name: str, svg: str) -> None:
        (plots / name).write_text(svg)
        charts.append(svg)

    population = (
        villages.group_by("population_category")
        .agg(
            pl.len().alias("all"),
            pl.col("planning_eligible").sum().alias("eligible"),
            pl.col("pc11_vd_power_dom").is_not_null().sum().alias("known_power"),
            (pl.col("pc11_vd_power_dom") == 1).sum().alias("available_power"),
        )
        .with_columns(
            pl.when(pl.col("known_power") > 0)
            .then(pl.col("available_power") / pl.col("known_power"))
            .alias("access_fraction")
        )
    )
    by_category = {row["population_category"]: row for row in population.to_dicts()}
    labels = [label for label in POPULATION_ORDER if label in by_category]
    plot(
        "population_distribution.svg",
        _bar_chart(
            "Village population distribution",
            "Counts by population category for all named villages and planning-eligible villages.",
            labels,
            [
                ("All named villages", [by_category[x]["all"] for x in labels]),
                ("Planning eligible", [by_category[x]["eligible"] for x in labels]),
            ],
        ),
    )
    access_labels = [
        label for label in labels if by_category[label]["access_fraction"] is not None
    ]
    plot(
        "electricity_by_population.svg",
        _bar_chart(
            "Recorded domestic access by population",
            "Fraction of nonmissing 2011 domestic electricity availability records equal to one.",
            access_labels,
            [
                (
                    "Available / nonmissing",
                    [by_category[x]["access_fraction"] for x in access_labels],
                )
            ],
            percent=True,
        ),
    )

    band_counts: dict[str, int] = {}
    if investment is not None and "grid_proximity_band" in investment.columns:
        band_counts = dict(
            investment.filter(pl.col("planning_eligible"))["grid_proximity_band"]
            .value_counts()
            .iter_rows()
        )
        plot("grid_proximity.svg", _proximity_chart(band_counts))

    irrigation = (
        villages.with_columns(
            pl.when(pl.col("irrigated_area_fraction").is_null())
            .then(pl.lit("missing"))
            .when(pl.col("irrigated_area_fraction") == 0)
            .then(pl.lit("0%"))
            .when(pl.col("irrigated_area_fraction") <= 0.25)
            .then(pl.lit("0–25%"))
            .when(pl.col("irrigated_area_fraction") <= 0.5)
            .then(pl.lit("25–50%"))
            .when(pl.col("irrigated_area_fraction") <= 0.75)
            .then(pl.lit("50–75%"))
            .otherwise(pl.lit("75–100%"))
            .alias("irrigation_band")
        )
        .group_by("irrigation_band")
        .len(name="count")
    )
    irrigation_order = ["0%", "0–25%", "25–50%", "50–75%", "75–100%", "missing"]
    irrigation_counts = dict(irrigation.iter_rows())
    plot(
        "irrigation_distribution.svg",
        _bar_chart(
            "Irrigated share of agricultural area",
            "Village counts by irrigated fraction. Missing land components remain a separate category.",
            irrigation_order,
            [
                (
                    "Named villages",
                    [irrigation_counts.get(x, 0) for x in irrigation_order],
                )
            ],
        ),
    )

    reasons = (
        villages.select(pl.col("exclusion_reasons").explode().alias("reason"))
        .drop_nulls()
        .group_by("reason")
        .len(name="count")
        .sort("count", descending=True)
    )
    short_reason = {
        "missing_domestic_electricity": "missing power",
        "below_min_population": "population below min",
        "below_min_households": "households below min",
        "implausible_population_household_ratio": "implausible ratio",
        "incomplete_subdistrict_mapping": "missing subdistrict",
        "negative_demographics": "negative demographics",
        "uninhabited": "uninhabited",
        "not_village_record": "not a named village",
    }
    plot(
        "exclusion_rules.svg",
        _bar_chart(
            "Planning exclusion rules",
            "Counts are not mutually exclusive; one village may trigger multiple rules.",
            [short_reason.get(value, value) for value in reasons["reason"].to_list()],
            [("Affected villages", reasons["count"].to_list())],
        ),
    )

    coordinates = network_nodes.filter(pl.col("node_type") == "subdistrict").select(
        "subdistrict_key", "latitude", "longitude"
    )
    locations = subdistricts.with_columns(
        pl.concat_str(
            ["pc11_state_id", "pc11_district_id", "pc11_subdistrict_id"],
            separator="/",
        ).alias("subdistrict_key")
    ).join(coordinates, on="subdistrict_key", how="left")
    points = locations.select(
        pl.col("subdistrict_key").alias("id"),
        pl.col("state_name").alias("state"),
        pl.col("district_name").alias("district"),
        pl.col("subdistrict_name").alias("name"),
        pl.col("latitude").round(4),
        pl.col("longitude").round(4),
        pl.col("village_count").alias("villages"),
        pl.col("planning_eligible_villages").alias("eligible_villages"),
        pl.col("total_population").alias("population"),
        pl.col("fraction_villages_with_recorded_domestic_power").alias(
            "access_fraction"
        ),
    ).to_dicts()
    (plots / "subdistrict_access_map.svg").write_text(_location_chart(points))
