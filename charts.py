"""Turn a DataFrame + chart config into Chart.js-ready data.

Bar/line/pie aggregate Y over X (sum/avg/count/min/max). Scatter just needs
two numeric columns and returns raw points (capped so huge datasets don't
freeze the browser).
"""
import math

import pandas as pd

AGG_FUNCS = {
    "sum": "sum",
    "avg": "mean",
    "count": "count",
    "min": "min",
    "max": "max",
}

CHART_TYPES = ("bar", "line", "pie", "scatter")
MAX_SCATTER_POINTS = 500
MAX_PIE_SLICES = 12
MAX_BAR_LABELS = 100


def compute_chart_data(df, chart_type, x_col, y_col=None, agg="sum"):
    if chart_type not in CHART_TYPES:
        raise ValueError(f"unknown chart type: {chart_type}")
    # JSON callers can send a list/dict here; the membership test below
    # would raise TypeError (unhashable) instead of the ValueError the
    # routes turn into a 400, so check the type first
    if not isinstance(x_col, str) or (
        y_col is not None and not isinstance(y_col, str)
    ):
        raise ValueError("x_col and y_col must be column names")
    if x_col not in df.columns:
        raise ValueError(f"unknown column: {x_col}")

    if chart_type == "scatter":
        return _scatter(df, x_col, y_col)
    return _aggregated(df, chart_type, x_col, y_col, agg)


def _scatter(df, x_col, y_col):
    if not y_col or y_col not in df.columns:
        raise ValueError("scatter charts need both an X and a Y column")
    # built column by column: df[[c, c]] gives duplicate columns, and
    # selecting one of them returns a DataFrame, which to_numeric rejects.
    # inf/-inf are valid floats to to_numeric and survive dropna, but
    # they are not valid JSON -- jsonify would emit a bare Infinity
    # token the browser can't parse, so treat them as missing here
    axes = {}
    for axis, col in (("x", x_col), ("y", y_col)):
        coerced = pd.to_numeric(df[col], errors="coerce").replace(
            [float("inf"), float("-inf")], float("nan")
        )
        # a text axis coerces to all-NaN and dropna() would hand back
        # a silently blank chart (which then saves that way); say so
        # instead, like _aggregated does. An all-null axis is just
        # empty data, not an error.
        if coerced.isna().all() and not df[col].dropna().empty:
            raise ValueError(
                f"column '{col}' has no numeric values to plot"
            )
        axes[axis] = coerced
    sub = pd.DataFrame(axes).dropna()
    if len(sub) > MAX_SCATTER_POINTS:
        # deterministic sample so the chart doesn't change on every load
        sub = sub.sample(MAX_SCATTER_POINTS, random_state=42).sort_index()
    points = [
        {"x": round(float(r["x"]), 4), "y": round(float(r["y"]), 4)}
        for _, r in sub.iterrows()
    ]
    return {"points": points}


def _combine(values, agg, counts=None):
    """Combine the lumped groups into the "Other" value using the same
    aggregation as the chart. Summing is only right for sum/count: an
    avg chart needs the count-weighted mean of the lumped averages,
    and min/max need the lumped extreme, not a sum of extremes."""
    if agg == "avg":
        if counts is not None:
            total = sum(counts)
            if total:
                return round(
                    sum(v * c for v, c in zip(values, counts)) / total, 4
                )
        return round(sum(values) / len(values), 4)
    if agg == "min":
        return round(min(values), 4)
    if agg == "max":
        return round(max(values), 4)
    return round(sum(values), 4)


def _cap_labels(labels, values, limit, agg="sum", counts=None):
    """Cap the number of categories: keep the largest `limit - 1` by value,
    lump the rest into "Other". Kept labels stay in their original order."""
    if len(labels) <= limit:
        return labels, values
    order = sorted(range(len(values)), key=lambda i: values[i], reverse=True)
    keep_idx = sorted(order[: limit - 1])
    lump_idx = order[limit - 1 :]
    lump_counts = [counts[i] for i in lump_idx] if counts is not None else None
    other = _combine([values[i] for i in lump_idx], agg, lump_counts)
    return [labels[i] for i in keep_idx] + ["Other"], [
        values[i] for i in keep_idx
    ] + [other]


def _aggregated(df, chart_type, x_col, y_col, agg):
    # validate the aggregation before branching: the count branch used
    # to swallow an unknown agg (no Y column -> count) and silently
    # return counts for e.g. "median" instead of erroring
    if agg is None:
        agg = "sum"
    if not isinstance(agg, str):
        # same unhashable-JSON guard as compute_chart_data
        raise ValueError(f"unknown aggregation: {agg}")
    if agg not in AGG_FUNCS:
        raise ValueError(f"unknown aggregation: {agg}")
    if agg == "count" or not y_col:
        grouped = df.groupby(x_col, dropna=False).size()
        labels = [str(v) for v in grouped.index]
        values = [int(v) for v in grouped.values]
        counts = values
    else:
        if y_col not in df.columns:
            raise ValueError(f"unknown column: {y_col}")
        func = AGG_FUNCS[agg]
        # non-finite Y values count as missing, like non-numeric cells:
        # left in, sum/avg produce inf or NaN, which jsonify emits as
        # bare Infinity/NaN tokens -- invalid JSON the frontend rejects
        y = pd.to_numeric(df[y_col], errors="coerce").replace(
            [float("inf"), float("-inf")], float("nan")
        )
        tmp = pd.DataFrame({"_x": df[x_col], "_y": y})
        tmp = tmp.dropna(subset=["_y"])
        if tmp.empty:
            if df[y_col].dropna().empty:
                # column is all null -- nothing to aggregate
                return {"labels": [], "values": []}
            # has values, just none of them numeric: say so instead of
            # handing the chart builder an empty chart with no explanation
            raise ValueError(
                f"column '{y_col}' has no numeric values to aggregate"
            )
        # finite inputs can still overflow while aggregating: two
        # 1e308 cells sum to inf, and even their average (1e308,
        # perfectly representable) comes back inf from the mean.
        # Aggregate in scaled units and un-scale after, so avg stays
        # exact; a sum that truly exceeds the float range is caught
        # by the finite check below instead of leaking Infinity JSON.
        scale = float(tmp["_y"].abs().max())
        if not scale > 1e150:
            scale = 1.0
        tmp["_y"] = tmp["_y"] / scale
        grouped = tmp.groupby("_x", dropna=False)["_y"].agg(func)
        labels = [str(v) for v in grouped.index]
        values = [round(float(v) * scale, 4) for v in grouped.values]
        # per-group row counts, so an avg "Other" can be count-weighted
        counts = [
            int(v)
            for v in tmp.groupby("_x", dropna=False)["_y"]
            .count()
            .reindex(grouped.index)
            .values
        ]

    if chart_type == "pie" and len(labels) > MAX_PIE_SLICES:
        # keep the biggest slices, lump the rest into "Other"
        order = sorted(range(len(values)), key=lambda i: values[i], reverse=True)
        keep_idx = order[: MAX_PIE_SLICES - 1]
        lump_idx = order[MAX_PIE_SLICES - 1 :]
        other = _combine(
            [values[i] for i in lump_idx], agg, [counts[i] for i in lump_idx]
        )
        labels = [labels[i] for i in keep_idx] + ["Other"]
        values = [values[i] for i in keep_idx] + [other]
    elif chart_type in ("bar", "line"):
        labels, values = _cap_labels(labels, values, MAX_BAR_LABELS, agg, counts)

    # last line of defense (also covers the lumped "Other" combine):
    # a non-finite value would serialize as a bare Infinity/NaN token
    # the browser's JSON parser rejects, so fail loudly instead
    if not all(math.isfinite(v) for v in values):
        raise ValueError(
            f"column '{y_col}' values are too large to aggregate"
        )
    return {"labels": labels, "values": values}
