"""Integration tests verifying the loaded PostgreSQL star schema & invariants.

Requires the Docker PostgreSQL container to be running on 127.0.0.1:5433
(or overridden via POSTGRES_* env vars). Skips cleanly if unreachable.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import psycopg2
import pytest
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import etl  # noqa: E402

load_dotenv(override=True)

EXPECTED_TABLES = {
    "dim_teams",
    "dim_players",
    "dim_matches",
    "fact_team_match_stats",
    "fact_team_match_half_stats",
    "fact_player_match_stats",
    "fact_player_half_stats",
    "fact_shots",
    "fact_events",
    "fact_pass_network_nodes",
    "fact_pass_network_edges",
    "fact_team_heatmaps",
    "fact_player_heatmaps",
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


def test_all_expected_tables_exist(db_conn) -> None:
    with db_conn.cursor() as cur:
        cur.execute(
            """
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
            """
        )
        tables = {row[0] for row in cur.fetchall()}
    assert EXPECTED_TABLES.issubset(tables)


def test_fact_shots_has_composite_primary_key(db_conn) -> None:
    with db_conn.cursor() as cur:
        cur.execute(
            """
            SELECT a.attname
            FROM pg_index i
            JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
            WHERE i.indrelid = 'fact_shots'::regclass AND i.indisprimary
            ORDER BY array_position(i.indkey, a.attnum)
            """
        )
        pk_cols = [row[0] for row in cur.fetchall()]
    assert pk_cols == ["match_id", "shot_id"]


def test_core_row_counts_and_season_coverage(db_conn) -> None:
    with db_conn.cursor() as cur:
        cur.execute("SELECT season, COUNT(*) FROM dim_matches GROUP BY season ORDER BY season")
        seasons = dict(cur.fetchall())
    assert seasons == {"2025/2026": 306, "2026/2027": 162}
    assert _scalar(db_conn, "SELECT COUNT(*) FROM dim_teams") == 21
    assert _scalar(db_conn, "SELECT COUNT(*) FROM fact_team_match_stats") == 936
    assert _scalar(db_conn, "SELECT COUNT(*) FROM fact_team_match_half_stats") == 1872
    assert _scalar(db_conn, "SELECT COUNT(*) FROM fact_shots") == 13306
    assert _scalar(db_conn, "SELECT COUNT(*) FROM fact_events") == 7481
    assert _scalar(db_conn, "SELECT COUNT(*) FROM fact_pass_network_nodes") == 10271
    assert _scalar(db_conn, "SELECT COUNT(*) FROM fact_pass_network_edges") == 64043

    raw_root = Path("data/raw/matches")
    if raw_root.exists():
        raw_match_count = sum(
            1 for sd in raw_root.iterdir() if sd.is_dir()
            for md in sd.iterdir() if md.is_dir()
        )
        assert _scalar(db_conn, "SELECT COUNT(*) FROM dim_matches") == raw_match_count


def test_team_match_structure_and_opponent_xga_symmetry(db_conn) -> None:
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM (
            SELECT match_id FROM fact_team_match_stats
            GROUP BY match_id HAVING COUNT(*) <> 2
        ) t
        """,
    ) == 0
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM fact_team_match_stats a
        JOIN fact_team_match_stats b
          ON a.match_id = b.match_id AND a.opponent_team_id = b.team_id
        WHERE a.xga IS DISTINCT FROM b.xg
           OR a.xga_non_penalty IS DISTINCT FROM b.xg_non_penalty
           OR a.goals_for IS DISTINCT FROM b.goals_against
           OR a.is_home = b.is_home
        """,
    ) == 0
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM fact_team_match_stats
        WHERE points IS DISTINCT FROM CASE
            WHEN goals_for > goals_against THEN 3
            WHEN goals_for = goals_against THEN 1
            WHEN goals_for < goals_against THEN 0
            ELSE NULL END
        """,
    ) == 0


def test_possession_and_score_consistency_with_dim_matches(db_conn) -> None:
    # Scores on home/away fact rows match dim_matches exactly
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM dim_matches m
        JOIN fact_team_match_stats h ON h.match_id = m.match_id AND h.is_home
        JOIN fact_team_match_stats a ON a.match_id = m.match_id AND NOT a.is_home
        WHERE h.team_id <> m.home_team_id
           OR a.team_id <> m.away_team_id
           OR h.goals_for <> m.score_home
           OR a.goals_for <> m.score_away
        """,
    ) == 0

    # Standard possession sums to ~100 (allow 99..101 for integer rounding)
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM (
            SELECT match_id, SUM(possession_pct_std) AS psum
            FROM fact_team_match_stats
            GROUP BY match_id
            HAVING SUM(possession_pct_std) NOT BETWEEN 99 AND 101
        ) t
        """,
    ) == 0


def test_pitchapi_critical_invariants(db_conn) -> None:
    # NULL != 0 on unavailable analytics
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM fact_team_match_stats WHERE NOT has_advanced_analytics AND xt_total IS NOT NULL",
    ) == 0
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM fact_player_match_stats WHERE NOT has_advanced_analytics AND xt_total IS NOT NULL",
    ) == 0
    # adv_passes always includes crosses
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM fact_team_match_stats WHERE adv_passes < crosses",
    ) == 0
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM fact_player_match_stats WHERE adv_passes < crosses",
    ) == 0
    # xg_buildup <= xg_chain
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM fact_player_match_stats WHERE xg_buildup > xg_chain + 0.001",
    ) == 0
    # Starting keepers count = 468 matches * 2
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM fact_player_match_stats WHERE gk_claims IS NOT NULL",
    ) == 936
    # Documented PitchAPI SCA source discrepancies (baseline = 3 out of 936 team rows)
    sca_diffs = _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM (
            SELECT t.match_id, t.team_id
            FROM fact_team_match_stats t
            LEFT JOIN fact_player_match_stats p
              ON p.match_id = t.match_id AND p.team_id = t.team_id
             AND p.has_advanced_analytics
            WHERE t.has_advanced_analytics
            GROUP BY t.match_id, t.team_id, t.sca, t.sca_foul_drawn
            HAVING (t.sca - t.sca_foul_drawn) <> COALESCE(SUM(p.sca), 0)
        ) d
        """,
    )
    assert sca_diffs <= 3


def test_shots_events_networks_and_heatmaps_integrity(db_conn) -> None:
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM fact_shots WHERE x NOT BETWEEN 0 AND 105 OR y NOT BETWEEN 0 AND 68",
    ) == 0
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM fact_shots WHERE xg NOT BETWEEN 0 AND 1 OR xgot NOT BETWEEN 0 AND 1",
    ) == 0
    avg_xg_diff = _scalar(
        db_conn,
        """
        SELECT AVG(ABS(t.xg - COALESCE(s.sum_xg, 0)))
        FROM fact_team_match_stats t
        LEFT JOIN (
            SELECT match_id, team_id, SUM(xg) AS sum_xg
            FROM fact_shots WHERE NOT is_own_goal
            GROUP BY match_id, team_id
        ) s ON s.match_id = t.match_id AND s.team_id = t.team_id
        WHERE t.xg IS NOT NULL
        """,
    )
    assert avg_xg_diff < 0.05

    # Heatmaps strictly acting_ltr on 16x12 grid
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM fact_team_heatmaps WHERE frame <> 'acting_ltr' OR cell_x NOT BETWEEN 0 AND 15 OR cell_y NOT BETWEEN 0 AND 11 OR actions <= 0",
    ) == 0
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM fact_player_heatmaps WHERE frame <> 'acting_ltr' OR cell_x NOT BETWEEN 0 AND 15 OR cell_y NOT BETWEEN 0 AND 11 OR actions <= 0",
    ) == 0

    # Events sequence contiguous 1..N per match
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM (
            SELECT match_id, COUNT(*) AS cnt, MIN(event_seq) AS mn, MAX(event_seq) AS mx
            FROM fact_events GROUP BY match_id
            HAVING MIN(event_seq) <> 1 OR MAX(event_seq) <> COUNT(*)
        ) e
        """,
    ) == 0

    # Pass network windows & documented self-loops baseline
    with db_conn.cursor() as cur:
        cur.execute("SELECT DISTINCT window_kind FROM fact_pass_network_nodes ORDER BY window_kind")
        assert [r[0] for r in cur.fetchall()] == ["first_substitution", "full_match"]
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM fact_pass_network_edges WHERE from_player_id = to_player_id",
    ) == 410


def test_lech_poznan_opening_match_spot_check(db_conn) -> None:
    """Spot-check real values for m_1IjP5w (2025-07-18 Lech Poznań 1-4 Cracovia)."""
    with db_conn.cursor() as cur:
        cur.execute(
            """
            SELECT season, match_date::text, score_home, score_away,
                   stadium, referee, home_formation, away_formation
            FROM dim_matches WHERE match_id = 'm_1IjP5w'
            """
        )
        assert cur.fetchone() == (
            "2025/2026", "2025-07-18", 1, 4,
            "Enea Stadion", "Damian Sylwestrzak", "4-3-1-2", "3-4-3",
        )

        cur.execute(
            """
            SELECT tm.name, t.is_home, t.points, t.possession_pct_std,
                   t.xg, t.xga, t.adv_passes, t.crosses, t.key_passes,
                   t.sca, t.sca_foul_drawn
            FROM fact_team_match_stats t
            JOIN dim_teams tm ON tm.team_id = t.team_id
            WHERE t.match_id = 'm_1IjP5w'
            ORDER BY t.is_home DESC
            """
        )
        lech, cracovia = cur.fetchall()
        assert lech[0] == "Lech Poznań"
        assert lech[1] is True
        assert lech[2] == 0
        assert float(lech[3]) == 75.0
        assert float(lech[4]) == 1.43
        assert float(lech[5]) == 0.73
        assert lech[6:] == (653, 22, 7, 20, 2)

        assert cracovia[0] == "Cracovia"
        assert cracovia[2] == 3
        assert float(cracovia[3]) == 25.0
        assert float(cracovia[4]) == 0.73
        assert float(cracovia[5]) == 1.43

        assert _scalar(db_conn, "SELECT COUNT(*) FROM fact_shots WHERE match_id = 'm_1IjP5w'") == 17


def test_lech_poznan_match_count_and_no_unnamed_players_except_staff_card(db_conn) -> None:
    lech_matches = _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM fact_team_match_stats t
        JOIN dim_teams tm ON tm.team_id = t.team_id
        WHERE tm.name = 'Lech Poznań'
        """,
    )
    assert lech_matches == 52  # 34 in 2025/2026 + 18 in 2026/2027

    # All 7 Unknown (...) records come strictly from unattributed /events rows
    # (staff/bench cards or unattributed goals), never from player stats or shots.
    with db_conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) FROM dim_players p
            WHERE p.name LIKE 'Unknown (%'
              AND (
                EXISTS (SELECT 1 FROM fact_player_match_stats pm WHERE pm.player_id = p.player_id)
                OR EXISTS (SELECT 1 FROM fact_shots s WHERE s.player_id = p.player_id)
              )
            """
        )
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT COUNT(*) FROM dim_players WHERE name LIKE 'Unknown (%'")
        assert cur.fetchone()[0] == 7


def test_deep_cross_table_reconciliation(db_conn) -> None:
    """Verify full-match vs halves, goals, fixtures, and minutes consistency."""
    # No duplicate (season, home_team, away_team) fixtures
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM (
            SELECT season, home_team_id, away_team_id FROM dim_matches
            GROUP BY season, home_team_id, away_team_id HAVING COUNT(*) > 1
        ) t
        """,
    ) == 0

    # FirstHalf + SecondHalf shots and xG match full-match stats
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM fact_team_match_stats f
        JOIN (
            SELECT match_id, team_id, SUM(shots_total) AS hs
            FROM fact_team_match_half_stats GROUP BY match_id, team_id
        ) h ON h.match_id = f.match_id AND h.team_id = f.team_id
        WHERE f.shots_total IS DISTINCT FROM h.hs
        """,
    ) == 0
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM fact_team_match_stats f
        JOIN (
            SELECT match_id, team_id, SUM(xg) AS hxg
            FROM fact_team_match_half_stats GROUP BY match_id, team_id
        ) h ON h.match_id = f.match_id AND h.team_id = f.team_id
        WHERE ABS(f.xg - h.hxg) > 0.05
        """,
    ) == 0

    # Every goal in dim_matches matches fact_shots (Goal) and player goals + opponent own goals
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM dim_matches m
        LEFT JOIN (
            SELECT match_id, COUNT(*) AS sg FROM fact_shots
            WHERE event_type = 'Goal' GROUP BY match_id
        ) s ON s.match_id = m.match_id
        WHERE (m.score_home + m.score_away) <> COALESCE(s.sg, 0)
        """,
    ) == 0
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM fact_team_match_stats t
        LEFT JOIN (
            SELECT match_id, team_id, COALESCE(SUM(goals), 0) AS pg
            FROM fact_player_match_stats GROUP BY match_id, team_id
        ) p ON p.match_id = t.match_id AND p.team_id = t.team_id
        LEFT JOIN (
            SELECT match_id, team_id, COALESCE(SUM(own_goals), 0) AS ogs
            FROM fact_player_match_stats GROUP BY match_id, team_id
        ) og ON og.match_id = t.match_id AND og.team_id = t.opponent_team_id
        WHERE t.goals_for <> COALESCE(p.pg, 0) + COALESCE(og.ogs, 0)
        """,
    ) == 0

    # Every player in halves exists in full-match player stats
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM (
            SELECT DISTINCT h.match_id, h.player_id
            FROM fact_player_half_stats h
            LEFT JOIN fact_player_match_stats f
              ON f.match_id = h.match_id AND f.player_id = h.player_id
            WHERE f.player_id IS NULL
        ) t
        """,
    ) == 0

    # Regression guard: backfilled minutes_played from /advanced/players (was 7 NULLs)
    assert _scalar(
        db_conn,
        "SELECT COUNT(*) FROM fact_player_match_stats WHERE has_advanced_analytics AND minutes_played IS NULL",
    ) == 0

    # NULL != 0 preserved for empty yellow_cards strings in /stats
    assert _scalar(db_conn, "SELECT COUNT(*) FROM fact_team_match_stats WHERE yellow_cards IS NULL") == 83

    # Documented upstream PitchAPI baselines (fail only on unexpected regressions)
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM dim_matches m
        LEFT JOIN (
            SELECT match_id, COUNT(*) AS eg FROM fact_events
            WHERE event_type = 'goal' GROUP BY match_id
        ) e ON e.match_id = m.match_id
        WHERE (m.score_home + m.score_away) <> COALESCE(e.eg, 0)
        """,
    ) <= 4
    assert _scalar(
        db_conn,
        """
        SELECT COUNT(*) FROM fact_team_match_stats t
        LEFT JOIN (
            SELECT match_id, team_id, COUNT(*) AS sc FROM fact_shots
            WHERE NOT is_own_goal GROUP BY match_id, team_id
        ) s ON s.match_id = t.match_id AND s.team_id = t.team_id
        WHERE t.shots_total IS DISTINCT FROM COALESCE(s.sc, 0)
        """,
    ) <= 5


def test_etl_reload_is_idempotent(db_conn) -> None:
    match_dir = Path("data/raw/matches/2025_2026/m_1IjP5w")
    if not match_dir.exists():
        pytest.skip("data/raw cache not available")

    before = {
        tbl: _scalar(db_conn, f"SELECT COUNT(*) FROM {tbl} WHERE match_id = 'm_1IjP5w'")
        for tbl in (
            "fact_team_match_stats",
            "fact_team_match_half_stats",
            "fact_player_match_stats",
            "fact_player_half_stats",
            "fact_shots",
            "fact_events",
            "fact_pass_network_nodes",
            "fact_pass_network_edges",
            "fact_team_heatmaps",
            "fact_player_heatmaps",
        )
    }
    etl.load_batch(db_conn, [match_dir])
    after = {
        tbl: _scalar(db_conn, f"SELECT COUNT(*) FROM {tbl} WHERE match_id = 'm_1IjP5w'")
        for tbl in before
    }
    assert after == before
