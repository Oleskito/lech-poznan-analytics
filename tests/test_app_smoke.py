"""Smoke tests for src/app.py helpers and pitch geometry."""

from __future__ import annotations

import sys
from pathlib import Path

import plotly.graph_objects as go

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import app  # noqa: E402


def test_get_database_url_defaults_to_port_5433() -> None:
    url = app.get_database_url()
    assert url.startswith("postgresql+psycopg2://")
    assert ":5433/" in url or "POSTGRES_PORT" in url


def test_add_pitch_shapes_full_and_half() -> None:
    full = app.add_pitch_shapes(go.Figure(), half_pitch=False)
    half = app.add_pitch_shapes(go.Figure(), half_pitch=True)
    assert len(full.layout.shapes) > len(half.layout.shapes)
    assert full.layout.xaxis.range[1] >= 105
    assert half.layout.xaxis.range[0] <= 52.5
    assert half.layout.yaxis.range[1] >= 68
