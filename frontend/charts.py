"""Safe Plotly chart builder driven by backend ChartConfig and query result rows."""

from __future__ import annotations

from typing import Any

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go


def build_plotly_chart(
    rows: list[dict[str, Any]],
    columns: list[str],
    chart_config: dict[str, Any] | None,
) -> go.Figure | None:
    """Build a Plotly Figure from rows and ChartConfig, returning None safely when inapplicable."""
    if not rows or not chart_config:
        return None

    chart_type = str(chart_config.get("chart_type") or "none").strip().lower()
    if chart_type not in ("bar", "line", "pie"):
        return None

    df = pd.DataFrame(rows)
    if df.empty:
        return None

    valid_cols = set(columns) & set(df.columns) if columns else set(df.columns)
    x_col = chart_config.get("x_col")
    raw_y_cols = chart_config.get("y_cols") or []
    y_cols = [col for col in raw_y_cols if isinstance(col, str) and col in valid_cols]

    if not isinstance(x_col, str) or x_col not in valid_cols or not y_cols:
        return None

    # Coerce y columns to numeric safely; drop any that fail completely
    numeric_y_cols: list[str] = []
    for col in y_cols:
        converted = pd.to_numeric(df[col], errors="coerce")
        if converted.notna().any():
            df[col] = converted
            numeric_y_cols.append(col)

    if not numeric_y_cols:
        return None

    title = chart_config.get("title") or ""
    y_arg: str | list[str] = numeric_y_cols[0] if len(numeric_y_cols) == 1 else numeric_y_cols

    if chart_type == "bar":
        fig = px.bar(
            df,
            x=x_col,
            y=y_arg,
            title=title,
            barmode="group",
        )
        fig.update_layout(
            xaxis_title=x_col,
            yaxis_title=numeric_y_cols[0] if len(numeric_y_cols) == 1 else "Value",
            hovermode="x unified",
        )
    elif chart_type == "line":
        fig = px.line(
            df,
            x=x_col,
            y=y_arg,
            title=title,
            markers=True,
        )
        fig.update_layout(
            xaxis_title=x_col,
            yaxis_title=numeric_y_cols[0] if len(numeric_y_cols) == 1 else "Value",
            hovermode="x unified",
        )
    else:  # pie
        primary_y = numeric_y_cols[0]
        positive_df = df[df[primary_y].fillna(0) > 0]
        if positive_df.empty:
            return None
        fig = px.pie(
            positive_df,
            names=x_col,
            values=primary_y,
            title=title,
            hole=0.35,
        )
        fig.update_traces(textposition="inside", textinfo="percent+label")

    fig.update_layout(
        margin=dict(l=24, r=24, t=48, b=24),
        legend=dict(orientation="h", yanchor="bottom", y=-0.22, xanchor="center", x=0.5),
    )
    return fig
