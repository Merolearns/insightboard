"""Unit tests for charts.compute_chart_data (no HTTP, no database)."""
import pandas as pd
import pytest

from charts import compute_chart_data


def test_bar_chart_caps_high_cardinality_x():
    # 250 distinct X values: keep the 99 largest, lump the rest into "Other"
    df = pd.DataFrame(
        {"id": [f"row-{i}" for i in range(250)], "val": [1] * 250}
    )
    data = compute_chart_data(df, "bar", "id", "val", "sum")
    assert len(data["labels"]) == 100
    assert data["labels"][-1] == "Other"
    assert data["values"][-1] == 151  # 250 - 99
    assert sum(data["values"]) == 250  # nothing lost in the lump


def test_line_chart_caps_too():
    df = pd.DataFrame(
        {"id": [f"row-{i}" for i in range(150)], "val": [2] * 150}
    )
    data = compute_chart_data(df, "line", "id", "val", "sum")
    assert len(data["labels"]) == 100
    assert data["labels"][-1] == "Other"


def test_small_bar_chart_unchanged():
    df = pd.DataFrame({"region": ["East", "West"], "revenue": [10.0, 20.0]})
    data = compute_chart_data(df, "bar", "region", "revenue", "sum")
    assert data == {"labels": ["East", "West"], "values": [10.0, 20.0]}


def test_scatter_same_column_for_x_and_y():
    # plotting a column against itself is a valid diagonal, not a crash:
    # df[[c, c]] has duplicate columns, so the old code handed a
    # DataFrame to to_numeric and the request 500'd
    df = pd.DataFrame({"a": [1, 2, "x", 4]})
    data = compute_chart_data(df, "scatter", "a", "a")
    assert data == {"points": [
        {"x": 1.0, "y": 1.0}, {"x": 2.0, "y": 2.0}, {"x": 4.0, "y": 4.0},
    ]}


def test_invalid_agg_rejected_even_without_y_col():
    # an unknown aggregation must error even when there is no Y column:
    # the count branch used to swallow it and silently return counts
    df = pd.DataFrame({"region": ["East", "West"], "revenue": [10.0, 20.0]})
    with pytest.raises(ValueError, match="unknown aggregation"):
        compute_chart_data(df, "bar", "region", None, "median")
