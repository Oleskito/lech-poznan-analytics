"""Unit tests for src/etl.py parsing helpers and schema alignment."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import etl  # noqa: E402


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("   ", None),
        (0, 0),
        ("0", 0),
        ("14", 14),
        ("446 (87%)", 446),
        (True, 1),
        (False, 0),
    ],
)
def test_parse_int_never_turns_null_or_empty_into_zero(raw: object, expected: int | None) -> None:
    assert etl.parse_int(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("0.00", 0.0),
        ("1.43", 1.43),
        (0.73, 0.73),
    ],
)
def test_parse_float_preserves_none(raw: object, expected: float | None) -> None:
    assert etl.parse_float(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, (None, None)),
        ("", (None, None)),
        ("446 (87%)", (446, 87.0)),
        ("0 (0%)", (0, 0.0)),
        ("21 (53%)", (21, 53.0)),
        ("12", (12, None)),
    ],
)
def test_parse_val_pct(raw: object, expected: tuple[int | None, float | None]) -> None:
    assert etl.parse_val_pct(raw) == expected


@pytest.mark.parametrize(
    ("round_name", "expected"),
    [("1", 1), ("34", 34), (" 12 ", 12), ("Playoff", None), (None, None), ("", None)],
)
def test_parse_round_number(round_name: str | None, expected: int | None) -> None:
    assert etl.parse_round_number(round_name) == expected


@pytest.mark.parametrize(
    ("gf", "ga", "expected"),
    [(2, 1, 3), (1, 1, 1), (0, 4, 0), (None, 1, None), (1, None, None)],
)
def test_compute_points(gf: int | None, ga: int | None, expected: int | None) -> None:
    assert etl.compute_points(gf, ga) == expected


def test_flatten_player_stats_skips_blank_key_and_preserves_zero_vs_none() -> None:
    groups = [
        {
            "key": "top_stats",
            "stats": {
                "Blank": {"key": "", "stat": {"type": "boolean", "value": 1}},
                "Goals": {"key": "goals", "stat": {"type": "integer", "value": 0}},
                "Assists": {"key": "assists", "stat": None},
                "Accurate passes": {
                    "key": "accurate_passes",
                    "stat": {"type": "fractionWithPercentage", "value": 9, "total": 12},
                },
            },
        },
        {
            "key": "attack",
            "stats": {
                "Line breaking passes": {
                    "key": "line_breaking_passes",
                    "stat": {"type": "integer", "value": 3},
                },
                "Goals dup": {"key": "goals", "stat": {"type": "integer", "value": 99}},
            },
        },
    ]
    merged = etl.flatten_player_stats(groups)
    assert "" not in merged
    assert "assists" not in merged
    assert etl.p_int(merged, "goals") == 0
    assert etl.p_int(merged, "assists") is None
    assert etl.p_int(merged, "line_breaking_passes") == 3
    assert etl.p_frac(merged, "accurate_passes") == (9, 12)


def test_register_player_handles_empty_name_and_upgrades_later() -> None:
    dim: dict[str, tuple[str, int | None, str | None]] = {}
    pid = etl.register_player(dim, {"id": "p_x", "name": "", "position_id": None, "image_url": None})
    assert pid == "p_x"
    assert dim["p_x"][0] == "Unknown (p_x)"

    # Later richer payload replaces Unknown sentinel and keeps non-null fields
    etl.register_player(
        dim,
        {"id": "p_x", "name": "Jan Kowalski", "position_id": 11, "image_url": "https://img"},
    )
    assert dim["p_x"] == ("Jan Kowalski", 11, "https://img")

    # Subsequent empty payload must NOT overwrite real metadata
    etl.register_player(dim, {"id": "p_x", "name": "", "position_id": None, "image_url": None})
    assert dim["p_x"] == ("Jan Kowalski", 11, "https://img")


def test_unavailable_advanced_keeps_all_metrics_null() -> None:
    team_adv = etl.parse_team_adv(None)
    assert team_adv[0] is False
    assert all(v is None for v in team_adv[1:])

    player_adv = etl.parse_player_adv(None)
    assert player_adv[0] is False
    assert all(v is None for v in player_adv[1:])


def test_column_tuple_lengths_match_sql_lists() -> None:
    assert len(etl.TEAM_STD_COLS) == len(etl.parse_team_std_stats({}, 0))
    assert len(etl.TEAM_HALF_COLS) == len(etl.TEAM_STD_COLS)
    assert len(etl.TEAM_ADV_COLS) == len(etl.parse_team_adv(None))
    assert len(etl.STD_PLAYER_COLS) == len(etl.build_std_player_tuple({}))
    assert len(etl.HALF_PLAYER_COLS) == len(etl.STD_PLAYER_COLS)
    assert len(etl.PLAYER_ADV_COLS) == len(etl.parse_player_adv(None))


def test_real_cached_match_m_1IjP5w_parsing() -> None:
    match_dir = Path("data/raw/matches/2025_2026/m_1IjP5w")
    if not match_dir.exists():
        pytest.skip("data/raw cache not available")

    stats = json.loads((match_dir / "stats.json").read_text(encoding="utf-8"))
    all_period = next(p for p in stats["periods"] if p["period"] == "All")
    smap = etl.flatten_stats_period(all_period)
    home_std = etl.parse_team_std_stats(smap, 0)
    away_std = etl.parse_team_std_stats(smap, 1)
    assert home_std[0] == 75.0  # BallPossesion -> possession_pct_std
    assert away_std[0] == 25.0
    assert home_std[1] == 1.43  # xg
    assert away_std[1] == 0.73

    adv = json.loads((match_dir / "advanced.json").read_text(encoding="utf-8"))
    lech_adv = next(t for t in adv["teams"] if t["team"]["name"] == "Lech Poznań")
    parsed = dict(zip(etl.TEAM_ADV_COLS, etl.parse_team_adv(lech_adv)))
    assert parsed["has_advanced_analytics"] is True
    assert parsed["adv_passes"] == 653
    assert parsed["crosses"] == 22
    assert parsed["adv_passes"] >= parsed["crosses"]
    assert parsed["key_passes"] == 7
    assert parsed["sca"] == 20
    assert parsed["sca_foul_drawn"] == 2


def test_missing_minutes_in_players_exists_in_advanced_players_regression() -> None:
    """m_0aqBuJ / p_0Y8lQS had minutes_played=None in /players but 76 in /advanced/players."""
    match_dir = Path("data/raw/matches/2025_2026/m_0aqBuJ")
    if not match_dir.exists():
        pytest.skip("data/raw cache not available")

    pl = json.loads((match_dir / "players.json").read_text(encoding="utf-8"))
    ap = json.loads((match_dir / "advanced_players.json").read_text(encoding="utf-8"))
    std_row = next(r for r in pl if r["player"]["id"] == "p_0Y8lQS")
    adv_row = next(r for r in ap["players"] if r["player"]["id"] == "p_0Y8lQS")
    assert etl.p_int(etl.flatten_player_stats(std_row["stats"]), "minutes_played") is None
    assert adv_row["minutes_played"] == 76
