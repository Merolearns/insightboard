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


def test_bar_chart_avg_other_is_average_not_sum():
    # every category averages 10, so the lumped "Other" must average
    # 10 too -- summing the averages reported 510 and dwarfed the chart
    df = pd.DataFrame(
        {"id": [f"row-{i}" for i in range(150)], "val": [10.0] * 150}
    )
    data = compute_chart_data(df, "bar", "id", "val", "avg")
    assert data["labels"][-1] == "Other"
    assert data["values"][-1] == 10.0


def test_bar_chart_avg_other_is_count_weighted():
    # lumped groups: one 100 (1 row), one 40 (1 row), one 0 (9 rows).
    # weighted mean = 140/11; a plain mean of the three averages (46.67)
    # would pretend the 9-row group counts the same as the 1-row groups
    rows = [(f"row-{i}", 100.0) for i in range(100)]
    rows.append(("light", 40.0))
    rows += [("heavy", 0.0)] * 9
    df = pd.DataFrame(rows, columns=["id", "val"])
    data = compute_chart_data(df, "bar", "id", "val", "avg")
    assert data["labels"][-1] == "Other"
    assert data["values"][-1] == pytest.approx(140 / 11, abs=1e-4)


def test_bar_chart_min_max_other_uses_aggregation():
    # values 1..150: the 99 largest (52..150) are kept, 1..51 lumped,
    # so Other is 1 for min and 51 for max -- never their sum (1326)
    df = pd.DataFrame(
        {"id": [f"row-{i}" for i in range(150)], "val": list(range(1, 151))}
    )
    data_min = compute_chart_data(df, "bar", "id", "val", "min")
    assert data_min["values"][-1] == 1.0
    data_max = compute_chart_data(df, "bar", "id", "val", "max")
    assert data_max["values"][-1] == 51.0


def test_pie_avg_other_is_average_not_sum():
    df = pd.DataFrame(
        {"id": [f"row-{i}" for i in range(20)], "val": [10.0] * 20}
    )
    data = compute_chart_data(df, "pie", "id", "val", "avg")
    assert data["labels"][-1] == "Other"
    assert data["values"][-1] == 10.0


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


def test_nonfinite_y_values_do_not_leak_into_chart_json():
    # a CSV cell reading "inf" parses to float64 inf; left in, the
    # chart payload carries a bare Infinity token that the browser's
    # JSON parser rejects and the chart never renders
    import json

    df = pd.DataFrame(
        {"region": ["East", "West", "West"], "revenue": [10.0, 5.0, float("inf")]}
    )
    data = compute_chart_data(df, "bar", "region", "revenue", "sum")
    assert data == {"labels": ["East", "West"], "values": [10.0, 5.0]}
    json.dumps(data, allow_nan=False)  # strict JSON must accept it


def test_all_nonfinite_y_is_a_clean_error():
    # inf and -inf average to NaN; with both treated as missing the
    # column has no numeric values, which is a clean 400, not a NaN
    df = pd.DataFrame(
        {"region": ["East", "East"], "revenue": [float("inf"), float("-inf")]}
    )
    with pytest.raises(ValueError, match="no numeric values"):
        compute_chart_data(df, "bar", "region", "revenue", "avg")


def test_scatter_drops_nonfinite_points():
    df = pd.DataFrame({"x": [1.0, float("inf"), 3.0], "y": [2.0, 3.0, float("-inf")]})
    data = compute_chart_data(df, "scatter", "x", "y")
    assert data == {"points": [{"x": 1.0, "y": 2.0}]}


def test_non_string_chart_params_are_value_errors():
    # JSON can send a list for a chart field; the membership tests used
    # to raise TypeError (unhashable), which the routes don't catch,
    # so the API answered 500 instead of 400
    df = pd.DataFrame({"region": ["East", "West"], "revenue": [10.0, 20.0]})
    with pytest.raises(ValueError, match="must be column names"):
        compute_chart_data(df, "bar", ["region"], "revenue", "sum")
    with pytest.raises(ValueError, match="must be column names"):
        compute_chart_data(df, "bar", "region", ["revenue"], "sum")
    with pytest.raises(ValueError, match="unknown aggregation"):
        compute_chart_data(df, "bar", "region", "revenue", ["sum"])


def test_invalid_agg_rejected_even_without_y_col():
    # an unknown aggregation must error even when there is no Y column:
    # the count branch used to swallow it and silently return counts
    df = pd.DataFrame({"region": ["East", "West"], "revenue": [10.0, 20.0]})
    with pytest.raises(ValueError, match="unknown aggregation"):
        compute_chart_data(df, "bar", "region", None, "median")


def test_scatter_non_numeric_axis_is_a_clean_error():
    # a text axis coerced to all-NaN and the chart came back silently
    # blank (and saved that way); it should error like bar/line/pie
    df = pd.DataFrame({"region": ["East", "West"], "revenue": [10.0, 20.0]})
    with pytest.raises(ValueError, match="no numeric values"):
        compute_chart_data(df, "scatter", "region", "revenue")
    with pytest.raises(ValueError, match="no numeric values"):
        compute_chart_data(df, "scatter", "revenue", "region")


def test_huge_finite_values_dont_overflow_to_infinity():
    # two 1e308 cells are finite, but summing/averaging them in raw
    # units overflowed to inf -- a bare Infinity token in the JSON.
    # The average is representable and must come back exact; the sum
    # truly exceeds the float range and must be a clean error.
    df = pd.DataFrame({"cat": ["a", "a"], "val": [1e308, 1e308]})
    data = compute_chart_data(df, "bar", "cat", "val", "avg")
    assert data == {"labels": ["a"], "values": [1e308]}
    with pytest.raises(ValueError, match="too large to aggregate"):
        compute_chart_data(df, "bar", "cat", "val", "sum")
