from __future__ import annotations

from dataclasses import asdict, dataclass

import polars as pl


class JoinCardinalityError(ValueError):
    pass


@dataclass
class JoinAudit:
    dataset: str
    join_keys: str
    expected_cardinality: str
    left_rows: int
    right_rows: int
    left_duplicate_keys: int
    right_duplicate_keys: int
    unmatched_left_rows: int
    output_rows: int
    selection: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _key_counts(frame: pl.LazyFrame, keys: list[str]) -> tuple[int, int]:
    result = (
        frame.select(
            pl.len().alias("rows"),
            pl.struct(keys).n_unique().alias("unique_keys"),
        )
        .collect()
        .row(0, named=True)
    )
    return result["rows"], result["rows"] - result["unique_keys"]


def validated_left_join(
    left: pl.LazyFrame,
    right: pl.LazyFrame,
    keys: str | list[str],
    dataset: str,
    audits: list[JoinAudit],
    expected: str = "many_to_one",
    selection: str = "",
) -> pl.LazyFrame:
    keys = [keys] if isinstance(keys, str) else keys
    left_rows, left_duplicates = _key_counts(left, keys)
    right_rows, right_duplicates = _key_counts(right, keys)
    if expected == "one_to_one" and left_duplicates:
        raise JoinCardinalityError(
            f"{dataset}: left keys are not unique ({left_duplicates} duplicate rows)"
        )
    if expected in {"one_to_one", "many_to_one"} and right_duplicates:
        raise JoinCardinalityError(
            f"{dataset}: right keys are not unique ({right_duplicates} duplicate rows)"
        )

    marker = "__join_match"
    joined = left.join(
        right.with_columns(pl.lit(True).alias(marker)), on=keys, how="left"
    )
    result = (
        joined.select(
            pl.len().alias("output_rows"),
            pl.col(marker).is_null().sum().alias("unmatched"),
        )
        .collect()
        .row(0, named=True)
    )
    if result["output_rows"] != left_rows:
        raise JoinCardinalityError(
            f"{dataset}: left join changed row count from {left_rows} to {result['output_rows']}"
        )
    audits.append(
        JoinAudit(
            dataset=dataset,
            join_keys=",".join(keys),
            expected_cardinality=expected,
            left_rows=left_rows,
            right_rows=right_rows,
            left_duplicate_keys=left_duplicates,
            right_duplicate_keys=right_duplicates,
            unmatched_left_rows=result["unmatched"],
            output_rows=result["output_rows"],
            selection=selection,
        )
    )
    return joined.drop(marker)
