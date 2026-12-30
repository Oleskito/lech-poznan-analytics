"""Integration tests for analytical SQL views in db/views.sql."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import etl  # noqa: E402

load_dotenv(override=True)

EXPECTED_VIEWS = {
    "vw_team_match_analytics",
    "vw_team_season_summary",
    "vw_team_home_away",
    "vw_team_formations",
    "vw_player_season_per90",
    "vw_team_ga_dependency",
    "vw_opponent_tier_summary",
    "vw_opponent_calendar_summary",
    "vw_shots_map",
    "vw_team_half_comparison",
    "vw_pass_network_clean",
    "vw_heatmap_summary",
}


@pytest.fixture(scope="module")
def db_conn():
    try:
        conn = etl.get_db_conn()
    except Exception as exc:
        pytest.skip(f"PostgreSQL unavailable: {exc}")
    try:
        yield conn
    finally:
        conn.close()


def _scalar(conn, sql: str):
    with conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchone()[0]


def test_all_expected_views_exist(db_conn) -> None:
    with db_conn.cursor() as cur:
        cur.execute(
            """
            SELECT table_name FROM information_schema.views
            WHERE table_schema = 'public'
            """
        )
        views = {r[0] for r in cur.fetchall()}
    assert EXPECTED_VIEWS.issubset(views)


def test_poisson_xpts_probabilities_and_bounds(db_conn) -> None:
    # Equal xG yields symmetric p_win == p_loss and xpts > 1
    with db_conn.cursor() as cur:
        cur.execute("SELECT p_win, p_draw, p_loss, xpts FROM fn_poisson_xpts(1.5, 1.5)")
        pw, pd, pl, xpts = cur.fetchone()
    assert pw == pl
    assert abs(float(pw + pd + pl) - 1.0) < 0.002
    assert 1.3 < float(xpts) < 1.45

    # NULL input preserves NULL (NULL != 0)
    with db_conn.cursor() as cur:
        cur.execute("SELECT xpts FROM fn_poisson_xpts(NULL, 1.2)")
        assert cur.fetchone() is None

    # Every row in vw_team_match_analytics has normalized probs & valid xpts
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM vw_team_match_analytics
        WHERE xpts NOT BETWEEN 0 AND 3
           OR ABS((p_win + p_draw + p_loss) - 1.0) > 0.002
        """,
    ) == 0


def test_team_match_and_season_summary_integrity(db_conn) -> None:
    assert _scalar(db_conn, "SELECT COUNT(*) FROM vw_team_match_analytics") == 936
    assert _scalar(db_conn, "SELECT COUNT(*) FROM vw_team_season_summary") == 36
    assert _scalar(db_conn, "SELECT COUNT(*) FROM vw_team_home_away") == 72

    # Rolling 5-match window size is strictly 1..5
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM vw_team_match_analytics WHERE rolling_5_matches NOT BETWEEN 1 AND 5",
    ) == 0

    # Quadrant covers every team without NULLs
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM vw_team_season_summary
        WHERE xg_xga_quadrant NOT IN ('Dominant', 'Attack-heavy', 'Defensive', 'Struggling')
        """,
    ) == 0

    # Team xPts symmetry: sum of both teams' xPts in any match ~ 3.0 - p_draw
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM (
            SELECT match_id, SUM(xpts) AS sum_xpts, MAX(p_draw) AS pd
            FROM vw_team_match_analytics
            GROUP BY match_id
            HAVING ABS(SUM(xpts) - (3.0 - MAX(p_draw))) > 0.01
        ) t
        """,
    ) == 0

    # Event-based yellow cards catch the 4 matches where /stats had blank ""
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM vw_team_match_analytics
        WHERE yellow_cards_std IS NULL AND yellow_cards_events > 0
        """,
    ) == 4


def test_player_per90_positions_and_ga_dependency(db_conn) -> None:
    # Known Lech Poznań player position groups
    with db_conn.cursor() as cur:
        cur.execute(
            """
            SELECT player_name, position_group
            FROM vw_player_season_per90
            WHERE season = '2025/2026' AND is_lech_poznan
              AND player_name IN ('Bartosz Mrozek', 'Mikael Ishak', 'Antonio Milic', 'Antoni Kozubal')
            ORDER BY player_name
            """
        )
        pos_map = dict(cur.fetchall())
    assert pos_map["Bartosz Mrozek"] == "GK"
    assert pos_map["Mikael Ishak"] == "FWD"
    assert pos_map["Antonio Milic"] == "DEF"
    assert pos_map["Antoni Kozubal"] == "MID"

    # Zero-minute players have NULL per-90 rates (no division-by-zero or fake zeros)
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM vw_player_season_per90 WHERE minutes = 0 AND xg_p90 IS NOT NULL",
    ) == 0

    # G+A dependency has one row per team per season
    assert _scalar(db_conn, "SELECT COUNT(*) FROM vw_team_ga_dependency") == 36
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM vw_team_ga_dependency WHERE leader_share_of_team_ga_pct NOT BETWEEN 0 AND 100",
    ) == 0


def test_shots_halves_network_and_heatmaps_views(db_conn) -> None:
    assert _scalar(db_conn, "SELECT COUNT(*) FROM vw_shots_map") == 13306
    assert _scalar(db_conn, "SELECT COUNT(*) FROM vw_shots_map WHERE distance_to_goal_m < 0") == 0
    assert _scalar(db_conn, "SELECT COUNT(*) FROM vw_team_half_comparison") == 72

    # Clean pass network removes all 410 self-loops
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM vw_pass_network_clean WHERE from_player_id = to_player_id",
    ) == 0
    assert _scalar(db_conn, "SELECT COUNT(*) FROM vw_pass_network_clean") == 64043 - 410

    # Heatmap share sums to ~100% per team per season
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM (
            SELECT season, team_id, SUM(action_share_pct) AS s
            FROM vw_heatmap_summary
            GROUP BY season, team_id
            HAVING ABS(SUM(action_share_pct) - 100.0) > 0.5
        ) t
        """,
    ) == 0
