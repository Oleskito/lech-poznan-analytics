"""Idempotent ETL pipeline: local PitchAPI JSON cache -> PostgreSQL star schema.

Usage:
    python src/etl.py              # Load all cached finished matches + run DQ checks
    python src/etl.py --dq-only    # Run data quality checks only
    python src/etl.py --limit 10   # Smoke test on first 10 cached matches
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Optional

import psycopg2
from dotenv import load_dotenv
from psycopg2.extras import execute_values

RAW_MATCHES_DIR = Path("data/raw/matches")

logger = logging.getLogger("etl")

_FRACTION_PCT_RE = re.compile(
    r"^\s*(-?\d+(?:\.\d+)?)\s*(?:\(\s*(-?\d+(?:\.\d+)?)\s*%\s*\))?\s*$"
)


def is_unavailable(payload: Any) -> bool:
    return isinstance(payload, dict) and payload.get("_unavailable") is True


def read_json_optional(path: Path) -> Optional[Any]:
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if is_unavailable(data):
        return None
    return data


def parse_int(val: Any) -> Optional[int]:
    if val is None:
        return None
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, (int, float)):
        return int(val)
    s = str(val).strip()
    if s == "":
        return None
    m = _FRACTION_PCT_RE.match(s)
    if not m:
        return None
    return int(round(float(m.group(1))))


def parse_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if s == "":
        return None
    m = _FRACTION_PCT_RE.match(s)
    if not m:
        return None
    return float(m.group(1))


def parse_val_pct(val: Any) -> tuple[Optional[int], Optional[float]]:
    """Parse values like '446 (87%)' -> (446, 87.0), '' -> (None, None)."""
    if val is None:
        return None, None
    s = str(val).strip()
    if s == "":
        return None, None
    m = _FRACTION_PCT_RE.match(s)
    if not m:
        return None, None
    num = int(round(float(m.group(1))))
    pct = float(m.group(2)) if m.group(2) is not None else None
    return num, pct


def parse_round_number(round_name: Optional[str]) -> Optional[int]:
    if round_name is None:
        return None
    s = str(round_name).strip()
    return int(s) if s.isdigit() else None


def flatten_stats_period(period_obj: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    """Map stats item key -> (home_raw, away_raw) for one period."""
    out: dict[str, tuple[Any, Any]] = {}
    for group in period_obj.get("groups", []):
        for item in group.get("items", []):
            key = item.get("key")
            if key:
                out[key] = (item.get("home"), item.get("away"))
    return out


def flatten_player_stats(groups: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Merge player stat entries across groups by stable key, ignoring blank keys."""
    merged: dict[str, dict[str, Any]] = {}
    for g in groups or []:
        for entry in (g.get("stats") or {}).values():
            key = entry.get("key") or ""
            if not key:
                continue
            stat = entry.get("stat")
            if stat is None:
                continue
            if key not in merged:
                merged[key] = stat
    return merged


def p_num(stats: dict[str, dict[str, Any]], key: str) -> Optional[float]:
    st = stats.get(key)
    if not st:
        return None
    v = st.get("value")
    return None if v is None else v


def p_int(stats: dict[str, dict[str, Any]], key: str) -> Optional[int]:
    v = p_num(stats, key)
    return None if v is None else int(round(v))


def p_frac(stats: dict[str, dict[str, Any]], key: str) -> tuple[Optional[int], Optional[int]]:
    st = stats.get(key)
    if not st:
        return None, None
    v = st.get("value")
    t = st.get("total")
    return (
        None if v is None else int(round(v)),
        None if t is None else int(round(t)),
    )


def register_player(
    players_dim: dict[str, tuple[str, Optional[int], Optional[str]]],
    player_obj: Optional[dict[str, Any]],
    position_id: Optional[int] = None,
) -> Optional[str]:
    """Merge player metadata keeping non-null fields."""
    if not player_obj:
        return None
    pid = player_obj.get("id") or player_obj.get("player_id")
    if not pid:
        return None
    name = (player_obj.get("name") or "").strip() or f"Unknown ({pid})"
    pos = position_id if position_id is not None else player_obj.get("position_id")
    img = player_obj.get("image_url")
    if pid in players_dim:
        old_name, old_pos, old_img = players_dim[pid]
        best_name = old_name
        if old_name.startswith("Unknown (") and not name.startswith("Unknown ("):
            best_name = name
        players_dim[pid] = (
            best_name,
            old_pos if old_pos is not None else pos,
            old_img or img,
        )
    else:
        players_dim[pid] = (name, pos, img)
    return pid


def register_team(
    teams_dim: dict[str, tuple[str, Optional[str]]],
    team_obj: Optional[dict[str, Any]],
) -> Optional[str]:
    if not team_obj:
        return None
    tid = team_obj.get("id")
    if not tid:
        return None
    name = team_obj.get("name") or ""
    img = team_obj.get("image_url")
    if tid in teams_dim:
        old_name, old_img = teams_dim[tid]
        teams_dim[tid] = (old_name or name, old_img or img)
    else:
        teams_dim[tid] = (name, img)
    return tid


def compute_points(gf: Optional[int], ga: Optional[int]) -> Optional[int]:
    if gf is None or ga is None:
        return None
    if gf > ga:
        return 3
    if gf == ga:
        return 1
    return 0


def build_std_player_tuple(stats: dict[str, dict[str, Any]]) -> tuple[Any, ...]:
    """Extract the 59 standard box-score columns shared by full-match and half tables."""
    sa_m, sa_t = p_frac(stats, "shot_accuracy")
    ap_m, ap_t = p_frac(stats, "accurate_passes")
    ac_m, ac_t = p_frac(stats, "accurate_crosses")
    lb_m, lb_t = p_frac(stats, "long_balls_accurate")
    dr_m, dr_t = p_frac(stats, "dribbles_succeeded")
    gd_m, gd_t = p_frac(stats, "ground_duels_won")
    ae_m, ae_t = p_frac(stats, "aerials_won")
    return (
        p_int(stats, "minutes_played"),
        p_int(stats, "goals"),
        p_int(stats, "assists"),
        p_int(stats, "owngoal"),
        p_num(stats, "expected_goals"),
        p_num(stats, "expected_goals_non_penalty"),
        p_num(stats, "expected_assists"),
        p_num(stats, "xg_and_xa"),
        p_num(stats, "expected_goals_on_target_variant"),
        p_int(stats, "total_shots"),
        p_int(stats, "ShotsOnTarget"),
        p_int(stats, "ShotsOffTarget"),
        p_int(stats, "blocked_shots"),
        p_int(stats, "shots_woodwork"),
        sa_m,
        sa_t,
        p_int(stats, "big_chance_created_team_title"),
        p_int(stats, "big_chance_missed_title"),
        p_int(stats, "chances_created"),
        p_int(stats, "penalties_won"),
        p_int(stats, "missed_penalty"),
        p_int(stats, "conceded_penalties"),
        p_int(stats, "errors_led_to_goal"),
        p_int(stats, "errors_led_to_shot"),
        p_int(stats, "fantasy_assists"),
        ap_m,
        ap_t,
        p_int(stats, "passes_into_final_third"),
        p_int(stats, "line_breaking_passes"),
        ac_m,
        ac_t,
        p_int(stats, "crosses"),
        lb_m,
        lb_t,
        p_int(stats, "corners"),
        p_int(stats, "player_throws"),
        p_int(stats, "touches"),
        p_int(stats, "touches_opp_box"),
        p_int(stats, "Offsides"),
        p_int(stats, "dispossessed"),
        dr_m,
        dr_t,
        p_int(stats, "duel_won"),
        p_int(stats, "duel_lost"),
        gd_m,
        gd_t,
        ae_m,
        ae_t,
        p_int(stats, "fouls"),
        p_int(stats, "was_fouled"),
        p_int(stats, "matchstats.headers.tackles"),
        p_int(stats, "last_man_tackle"),
        p_int(stats, "interceptions"),
        p_int(stats, "clearances"),
        p_int(stats, "headed_clearance"),
        p_int(stats, "clearance_off_the_line"),
        p_int(stats, "shot_blocks"),
        p_int(stats, "defensive_actions"),
        p_int(stats, "recoveries"),
        p_int(stats, "dribbled_past"),
        p_num(stats, "expected_goals_on_target_faced"),
        p_num(stats, "goals_prevented"),
        p_int(stats, "goals_conceded"),
        p_int(stats, "saves"),
        p_int(stats, "saves_inside_box"),
        p_int(stats, "saved_penalties"),
        p_int(stats, "keeper_diving_save"),
        p_int(stats, "keeper_high_claim"),
        p_int(stats, "keeper_sweeper"),
        p_int(stats, "punches"),
    )


STD_PLAYER_COLS = (
    "minutes_played", "goals", "assists", "own_goals", "xg", "xg_non_penalty",
    "xa", "xg_and_xa", "xgot_variant", "shots_total", "shots_on_target",
    "shots_off_target", "shots_blocked", "shots_woodwork", "shot_accuracy_made",
    "shot_accuracy_total", "big_chances_created", "big_chances_missed",
    "chances_created_std", "penalties_won", "missed_penalties",
    "conceded_penalties", "errors_led_to_goal", "errors_led_to_shot",
    "fantasy_assists", "accurate_passes_std", "passes_attempted_std",
    "passes_into_final_third_std", "line_breaking_passes_std",
    "accurate_crosses_std", "crosses_attempted_std", "crosses_std",
    "long_balls_accurate_std", "long_balls_attempted_std", "corners_std",
    "player_throws_std", "touches", "touches_opp_box", "offsides",
    "dispossessed_std", "dribbles_succeeded_std", "dribbles_attempted_std",
    "duels_won_std", "duels_lost_std", "ground_duels_won_std",
    "ground_duels_total_std", "aerials_won_std", "aerials_total_std", "fouls",
    "was_fouled", "tackles_std", "last_man_tackles", "interceptions_std",
    "clearances_std", "headed_clearances", "clearances_off_line",
    "shot_blocks_std", "defensive_actions_std", "recoveries_std",
    "dribbled_past", "xgot_faced", "goals_prevented", "goals_conceded", "saves",
    "saves_inside_box", "saved_penalties", "keeper_diving_saves",
    "keeper_high_claims", "keeper_sweeper_std", "punches",
)

HALF_PLAYER_COLS = tuple(
    c.removesuffix("_std") if c != "xgot_variant" else c
    for c in STD_PLAYER_COLS
)


def parse_team_std_stats(smap: dict[str, tuple[Any, Any]], side_idx: int) -> tuple[Any, ...]:
    """Parse 44 standard team stat values for home (0) or away (1)."""
    def g(k: str) -> Any:
        pair = smap.get(k)
        return None if pair is None else pair[side_idx]

    ap_v, ap_p = parse_val_pct(g("accurate_passes"))
    ac_v, ac_p = parse_val_pct(g("accurate_crosses"))
    lb_v, lb_p = parse_val_pct(g("long_balls_accurate"))
    gd_v, gd_p = parse_val_pct(g("ground_duels_won"))
    ae_v, ae_p = parse_val_pct(g("aerials_won"))
    dr_v, dr_p = parse_val_pct(g("dribbles_succeeded"))
    return (
        parse_float(g("BallPossesion")),  # API typo: single 's'
        parse_float(g("expected_goals")),
        parse_float(g("expected_goals_non_penalty")),
        parse_float(g("expected_goals_on_target")),
        parse_float(g("expected_goals_open_play")),
        parse_float(g("expected_goals_set_play")),
        parse_int(g("total_shots")),
        parse_int(g("ShotsOnTarget")),
        parse_int(g("ShotsOffTarget")),
        parse_int(g("blocked_shots")),
        parse_int(g("shots_inside_box")),
        parse_int(g("shots_outside_box")),
        parse_int(g("shots_woodwork")),
        parse_int(g("big_chance")),
        parse_int(g("big_chance_missed_title")),
        parse_int(g("passes")),
        ap_v,
        ap_p,
        parse_int(g("own_half_passes")),
        parse_int(g("opposition_half_passes")),
        ac_v,
        ac_p,
        lb_v,
        lb_p,
        parse_int(g("touches_opp_box")),
        parse_int(g("player_throws")),
        parse_int(g("corners")),
        parse_int(g("Offsides")),
        parse_int(g("fouls")),
        parse_int(g("yellow_cards")),
        parse_int(g("red_cards")),
        parse_int(g("duel_won")),
        gd_v,
        gd_p,
        ae_v,
        ae_p,
        dr_v,
        dr_p,
        parse_int(g("matchstats.headers.tackles")),
        parse_int(g("interceptions")),
        parse_int(g("clearances")),
        parse_int(g("shot_blocks")),
        parse_int(g("keeper_saves")),
    )


TEAM_STD_COLS = (
    "possession_pct_std", "xg", "xg_non_penalty", "xg_on_target", "xg_open_play",
    "xg_set_play", "shots_total", "shots_on_target", "shots_off_target",
    "shots_blocked", "shots_inside_box", "shots_outside_box", "shots_woodwork",
    "big_chances", "big_chances_missed", "passes_std", "accurate_passes_std",
    "accurate_passes_pct_std", "own_half_passes", "opposition_half_passes",
    "accurate_crosses", "accurate_crosses_pct", "long_balls_accurate",
    "long_balls_accurate_pct", "touches_opp_box", "player_throws", "corners",
    "offsides", "fouls", "yellow_cards", "red_cards", "duels_won_std",
    "ground_duels_won", "ground_duels_won_pct", "aerials_won_std",
    "aerials_won_pct", "dribbles_succeeded", "dribbles_succeeded_pct",
    "tackles_std", "interceptions_std", "clearances_std", "shot_blocks",
    "keeper_saves",
)

TEAM_HALF_COLS = (
    "possession_pct", "xg", "xg_non_penalty", "xg_on_target", "xg_open_play",
    "xg_set_play", "shots_total", "shots_on_target", "shots_off_target",
    "shots_blocked", "shots_inside_box", "shots_outside_box", "shots_woodwork",
    "big_chances", "big_chances_missed", "passes", "accurate_passes",
    "accurate_passes_pct", "own_half_passes", "opposition_half_passes",
    "accurate_crosses", "accurate_crosses_pct", "long_balls_accurate",
    "long_balls_accurate_pct", "touches_opp_box", "player_throws", "corners",
    "offsides", "fouls", "yellow_cards", "red_cards", "duels_won",
    "ground_duels_won", "ground_duels_won_pct", "aerials_won",
    "aerials_won_pct", "dribbles_succeeded", "dribbles_succeeded_pct",
    "tackles", "interceptions", "clearances", "shot_blocks", "keeper_saves",
)

TEAM_ADV_COLS = (
    "has_advanced_analytics", "actions", "xt_total", "vaep_total",
    "vaep_offensive", "vaep_defensive", "pv_total", "pv_offensive",
    "pv_defensive", "adv_passes", "adv_pass_accuracy", "progressive_passes",
    "progressive_pass_distance", "passes_into_box", "key_passes", "adv_assists",
    "through_balls", "crosses", "switches", "carries", "carry_distance",
    "progressive_carries", "progressive_carry_distance",
    "carries_into_final_third", "carries_into_box", "take_ons", "take_ons_won",
    "miscontrols", "dispossessed", "sca", "gca", "second_assists",
    "sca_pass_live", "sca_pass_dead", "sca_take_on", "sca_shot",
    "sca_foul_drawn", "sca_defensive", "xag", "tackles", "interceptions",
    "blocks", "clearances", "duels_won", "aerials", "aerials_won", "ppda",
    "opponent_passes", "defensive_actions", "challenges",
    "avg_defensive_action_x", "high_turnovers", "counterpress_regains_5s",
    "ball_recovery_time", "possession_pct_adv", "field_tilt",
    "final_third_entries", "box_entries", "avg_action_x", "passes_per_sequence",
    "sequence_time", "direct_speed", "buildup_attacks", "direct_attacks",
)


def parse_team_adv(adv: Optional[dict[str, Any]]) -> tuple[Any, ...]:
    if not adv:
        return (False,) + (None,) * (len(TEAM_ADV_COLS) - 1)
    pv = adv.get("possession_value") or {}
    pa = adv.get("passing") or {}
    ca = adv.get("carrying") or {}
    cr = adv.get("creation") or {}
    sb = cr.get("sca_breakdown") or {}
    de = adv.get("defending") or {}
    te = adv.get("territory") or {}
    tm = adv.get("tempo") or {}
    return (
        True,
        adv.get("actions"),
        pv.get("xt_total"),
        pv.get("vaep_total"),
        pv.get("vaep_offensive"),
        pv.get("vaep_defensive"),
        pv.get("pv_total"),
        pv.get("pv_offensive"),
        pv.get("pv_defensive"),
        pa.get("passes"),
        pa.get("pass_accuracy"),
        pa.get("progressive_passes"),
        pa.get("progressive_pass_distance"),
        pa.get("passes_into_box"),
        pa.get("key_passes"),
        pa.get("assists"),
        pa.get("through_balls"),
        pa.get("crosses"),
        pa.get("switches"),
        ca.get("carries"),
        ca.get("carry_distance"),
        ca.get("progressive_carries"),
        ca.get("progressive_carry_distance"),
        ca.get("carries_into_final_third"),
        ca.get("carries_into_box"),
        ca.get("take_ons"),
        ca.get("take_ons_won"),
        ca.get("miscontrols"),
        ca.get("dispossessed"),
        cr.get("sca"),
        cr.get("gca"),
        cr.get("second_assists"),
        sb.get("pass_live"),
        sb.get("pass_dead"),
        sb.get("take_on"),
        sb.get("shot"),
        sb.get("foul_drawn"),
        sb.get("defensive"),
        cr.get("xag"),
        de.get("tackles"),
        de.get("interceptions"),
        de.get("blocks"),
        de.get("clearances"),
        de.get("duels_won"),
        de.get("aerials"),
        de.get("aerials_won"),
        de.get("ppda"),
        de.get("opponent_passes"),
        de.get("defensive_actions"),
        de.get("challenges"),
        de.get("avg_defensive_action_x"),
        de.get("high_turnovers"),
        de.get("counterpress_regains_5s"),
        de.get("ball_recovery_time"),
        te.get("possession_pct"),
        te.get("field_tilt"),
        te.get("final_third_entries"),
        te.get("box_entries"),
        te.get("avg_action_x"),
        tm.get("passes_per_sequence"),
        tm.get("sequence_time"),
        tm.get("direct_speed"),
        tm.get("buildup_attacks"),
        tm.get("direct_attacks"),
    )


PLAYER_ADV_COLS = (
    "has_advanced_analytics", "actions", "xt_total", "vaep_total",
    "vaep_offensive", "vaep_defensive", "pv_total", "pv_offensive",
    "pv_defensive", "adv_passes", "adv_pass_accuracy", "progressive_passes",
    "progressive_pass_distance", "passes_into_box", "key_passes", "adv_assists",
    "through_balls", "crosses", "switches", "carries", "carry_distance",
    "progressive_carries", "progressive_carry_distance",
    "carries_into_final_third", "carries_into_box", "take_ons", "take_ons_won",
    "miscontrols", "dispossessed", "sca", "gca", "second_assists",
    "sca_pass_live", "sca_pass_dead", "sca_take_on", "sca_shot",
    "sca_defensive", "xag", "xg_chain", "xg_buildup", "tackles",
    "interceptions", "blocks", "clearances", "duels_won", "aerials",
    "aerials_won", "gk_claims", "gk_claims_won", "gk_claim_rate",
    "gk_sweeper_actions", "gk_distributions", "gk_launches", "gk_launch_pct",
    "gk_avg_pass_length", "gk_distribution_accuracy",
)


def parse_player_adv(adv: Optional[dict[str, Any]]) -> tuple[Any, ...]:
    if not adv:
        return (False,) + (None,) * (len(PLAYER_ADV_COLS) - 1)
    pv = adv.get("possession_value") or {}
    pa = adv.get("passing") or {}
    ca = adv.get("carrying") or {}
    cr = adv.get("creation") or {}
    sb = cr.get("sca_breakdown") or {}
    de = adv.get("defending") or {}
    gk = adv.get("goalkeeping") or {}
    return (
        True,
        adv.get("actions"),
        pv.get("xt_total"),
        pv.get("vaep_total"),
        pv.get("vaep_offensive"),
        pv.get("vaep_defensive"),
        pv.get("pv_total"),
        pv.get("pv_offensive"),
        pv.get("pv_defensive"),
        pa.get("passes"),
        pa.get("pass_accuracy"),
        pa.get("progressive_passes"),
        pa.get("progressive_pass_distance"),
        pa.get("passes_into_box"),
        pa.get("key_passes"),
        pa.get("assists"),
        pa.get("through_balls"),
        pa.get("crosses"),
        pa.get("switches"),
        ca.get("carries"),
        ca.get("carry_distance"),
        ca.get("progressive_carries"),
        ca.get("progressive_carry_distance"),
        ca.get("carries_into_final_third"),
        ca.get("carries_into_box"),
        ca.get("take_ons"),
        ca.get("take_ons_won"),
        ca.get("miscontrols"),
        ca.get("dispossessed"),
        cr.get("sca"),
        cr.get("gca"),
        cr.get("second_assists"),
        sb.get("pass_live"),
        sb.get("pass_dead"),
        sb.get("take_on"),
        sb.get("shot"),
        sb.get("defensive"),
        cr.get("xag"),
        cr.get("xg_chain"),
        cr.get("xg_buildup"),
        de.get("tackles"),
        de.get("interceptions"),
        de.get("blocks"),
        de.get("clearances"),
        de.get("duels_won"),
        de.get("aerials"),
        de.get("aerials_won"),
        gk.get("claims") if gk else None,
        gk.get("claims_won") if gk else None,
        gk.get("claim_rate") if gk else None,
        gk.get("sweeper_actions") if gk else None,
        gk.get("distributions") if gk else None,
        gk.get("launches") if gk else None,
        gk.get("launch_pct") if gk else None,
        gk.get("avg_pass_length") if gk else None,
        gk.get("distribution_accuracy") if gk else None,
    )


def get_db_conn() -> psycopg2.extensions.connection:
    return psycopg2.connect(
        host=os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        port=int(os.environ.get("POSTGRES_PORT", "5433")),
        dbname=os.environ.get("POSTGRES_DB", "lech_analytics"),
        user=os.environ.get("POSTGRES_USER", "lech_user"),
        password=os.environ.get("POSTGRES_PASSWORD", "lech_password"),
    )


def load_batch(conn: psycopg2.extensions.connection, match_dirs: list[Path]) -> dict[str, int]:
    """Parse and upsert a batch of match directories in one DB transaction."""
    teams_dim: dict[str, tuple[str, Optional[str]]] = {}
    players_dim: dict[str, tuple[str, Optional[int], Optional[str]]] = {}
    matches_rows: list[tuple[Any, ...]] = []
    team_match_rows: list[tuple[Any, ...]] = []
    team_half_rows: list[tuple[Any, ...]] = []
    player_match_rows: list[tuple[Any, ...]] = []
    player_half_rows: list[tuple[Any, ...]] = []
    shot_rows: list[tuple[Any, ...]] = []
    event_rows: list[tuple[Any, ...]] = []
    net_node_rows: list[tuple[Any, ...]] = []
    net_edge_rows: list[tuple[Any, ...]] = []
    team_hm_rows: list[tuple[Any, ...]] = []
    player_hm_rows: list[tuple[Any, ...]] = []
    batch_match_ids: list[str] = []

    for md in match_dirs:
        match = read_json_optional(md / "match.json")
        if not match:
            continue
        mid = match["id"]
        batch_match_ids.append(mid)

        home_id = register_team(teams_dim, match["home_team"])
        away_id = register_team(teams_dim, match["away_team"])
        assert home_id and away_id

        lineups = read_json_optional(md / "lineups.json")
        lu_home = (lineups or {}).get("home") or {}
        lu_away = (lineups or {}).get("away") or {}
        lineup_map: dict[str, dict[str, Any]] = {}
        for side_lu in (lu_home, lu_away):
            for is_starter, group_key in ((True, "starters"), (False, "subs")):
                for lp in side_lu.get(group_key, []):
                    pid = register_player(players_dim, lp, position_id=lp.get("position_id"))
                    if pid:
                        lineup_map[pid] = {
                            "is_starter": is_starter,
                            "is_captain": lp.get("is_captain"),
                            "shirt_number": str(lp["shirt_number"]) if lp.get("shirt_number") is not None else None,
                            "position_id": lp.get("position_id"),
                            "pitch_x": lp.get("pitch_x") if is_starter else None,
                            "pitch_y": lp.get("pitch_y") if is_starter else None,
                        }

        home_confirmed = lu_home.get("confirmed")
        away_confirmed = lu_away.get("confirmed")
        lineup_confirmed = (
            bool(home_confirmed and away_confirmed)
            if home_confirmed is not None and away_confirmed is not None
            else None
        )

        matches_rows.append((
            mid,
            match["league"]["id"],
            match["league"]["name"],
            match["season"],
            match.get("round_name"),
            parse_round_number(match.get("round_name")),
            match["date"],
            match.get("time_utc"),
            match["status"],
            home_id,
            away_id,
            match.get("score_home"),
            match.get("score_away"),
            bool(match.get("has_playoff", False)),
            match.get("referee"),
            match.get("stadium"),
            lu_home.get("formation"),
            lu_away.get("formation"),
            (lu_home.get("coach") or {}).get("name"),
            (lu_away.get("coach") or {}).get("name"),
            lineup_confirmed,
        ))

        # --- Team stats (/stats + /advanced) ---
        stats_json = read_json_optional(md / "stats.json") or {}
        stats_by_period = {
            p["period"]: flatten_stats_period(p)
            for p in stats_json.get("periods", [])
        }
        all_map = stats_by_period.get("All", {})
        home_std = parse_team_std_stats(all_map, 0)
        away_std = parse_team_std_stats(all_map, 1)
        # xg is index 1, xg_non_penalty is index 2 in TEAM_STD_COLS
        home_xga, home_xga_np = away_std[1], away_std[2]
        away_xga, away_xga_np = home_std[1], home_std[2]

        adv_json = read_json_optional(md / "advanced.json")
        adv_by_team = {
            t["team"]["id"]: t
            for t in (adv_json or {}).get("teams", [])
            if t.get("team", {}).get("id")
        }

        sh_home = match.get("score_home")
        sh_away = match.get("score_away")
        team_match_rows.append((
            mid, home_id, away_id, True, lu_home.get("formation"),
            sh_home, sh_away, compute_points(sh_home, sh_away),
            *home_std[:6], home_xga, home_xga_np, *home_std[6:],
            *parse_team_adv(adv_by_team.get(home_id)),
        ))
        team_match_rows.append((
            mid, away_id, home_id, False, lu_away.get("formation"),
            sh_away, sh_home, compute_points(sh_away, sh_home),
            *away_std[:6], away_xga, away_xga_np, *away_std[6:],
            *parse_team_adv(adv_by_team.get(away_id)),
        ))

        for per in ("FirstHalf", "SecondHalf"):
            pmap = stats_by_period.get(per)
            if pmap:
                team_half_rows.append((mid, home_id, per, *parse_team_std_stats(pmap, 0)))
                team_half_rows.append((mid, away_id, per, *parse_team_std_stats(pmap, 1)))

        # --- Player stats (/players + /lineups + /advanced/players) ---
        players_json = read_json_optional(md / "players.json") or []
        adv_players_json = read_json_optional(md / "advanced_players.json")
        adv_player_by_id: dict[str, dict[str, Any]] = {}
        if adv_players_json:
            for ap in adv_players_json.get("players", []):
                pid = register_player(players_dim, ap.get("player"))
                if pid:
                    adv_player_by_id[pid] = ap

        seen_players_in_match: set[str] = set()
        for pl in players_json:
            pid = register_player(players_dim, pl.get("player"))
            if not pid or pid in seen_players_in_match:
                continue
            seen_players_in_match.add(pid)
            lu = lineup_map.get(pid, {})
            merged_stats = flatten_player_stats(pl.get("stats", []))
            std_vals = list(build_std_player_tuple(merged_stats))
            adv_obj = adv_player_by_id.get(pid)
            # In rare PitchAPI rows (e.g. 7 active subs), /players omits minutes_played
            # while /advanced/players carries it — backfill instead of leaving NULL.
            if std_vals[0] is None and adv_obj and adv_obj.get("minutes_played") is not None:
                std_vals[0] = adv_obj["minutes_played"]
            player_match_rows.append((
                mid, pid, pl["team_id"],
                lu.get("is_starter"), lu.get("is_captain"),
                lu.get("shirt_number"), lu.get("position_id"),
                lu.get("pitch_x"), lu.get("pitch_y"),
                *std_vals,
                *parse_player_adv(adv_obj),
            ))

        # --- Player halves (/players/halves) ---
        ph_json = read_json_optional(md / "players_halves.json")
        if ph_json:
            for row in ph_json.get("players", []):
                pid = register_player(players_dim, row.get("player"))
                if not pid:
                    continue
                seen_per: set[str] = set()
                for per_obj in row.get("periods", []):
                    per = per_obj.get("period")
                    if per not in ("FirstHalf", "SecondHalf") or per in seen_per:
                        continue
                    seen_per.add(per)
                    merged_h = flatten_player_stats(per_obj.get("stats", []))
                    player_half_rows.append((
                        mid, pid, row["team_id"], per,
                        *build_std_player_tuple(merged_h),
                    ))

        # --- Shots (/shots) ---
        shots_json = read_json_optional(md / "shots.json")
        if shots_json:
            for per_obj in shots_json.get("periods", []):
                per = per_obj.get("period", "")
                for s in per_obj.get("shots", []):
                    pid = register_player(players_dim, s.get("player"))
                    kid = register_player(players_dim, s.get("keeper"))
                    if not pid:
                        continue
                    shot_rows.append((
                        mid, s["id"], per, s["team_id"], pid, kid,
                        s["minute"], s.get("minute_added"),
                        s["x"], s["y"],
                        s.get("expected_goals"), s.get("expected_goals_on_target"),
                        s["event_type"], s["shot_type"], s["situation"],
                        bool(s.get("is_on_target", False)),
                        bool(s.get("is_inside_box", False)),
                        bool(s.get("is_blocked", False)),
                        bool(s.get("is_own_goal", False)),
                        bool(s.get("is_saved_off_line", False)),
                        s.get("blocked_x"), s.get("blocked_y"),
                        s.get("goal_crossed_y"), s.get("goal_crossed_z"),
                    ))

        # --- Events (/events) ---
        ev_json = read_json_optional(md / "events.json")
        if ev_json:
            for seq, e in enumerate(ev_json.get("events", []), start=1):
                pid = register_player(players_dim, e.get("player"))
                sub_pid = register_player(players_dim, e.get("sub_in_player"))
                event_rows.append((
                    mid, seq, e.get("period", ""), e["minute"],
                    e.get("minute_added") or 0, e["event_type"],
                    e.get("team_id"), pid, sub_pid,
                    e.get("score_home"), e.get("score_away"),
                    bool(e.get("is_own_goal", False)),
                    bool(e.get("is_penalty", False)),
                ))

        # --- Pass networks (/advanced/network) ---
        net_json = read_json_optional(md / "advanced_network.json")
        if net_json:
            for net in net_json.get("networks", []):
                tid = register_team(teams_dim, net.get("team"))
                if not tid:
                    continue
                win = net.get("window") or {}
                wkind = win.get("kind") or "unknown"
                wsec = win.get("until_seconds")
                cent = net.get("centralization")
                seen_nodes: set[str] = set()
                for n in net.get("nodes", []):
                    pid = register_player(players_dim, n.get("player"))
                    if not pid or pid in seen_nodes:
                        continue
                    seen_nodes.add(pid)
                    net_node_rows.append((
                        mid, tid, pid, wkind, wsec, cent,
                        n.get("avg_x"), n.get("avg_y"),
                        n.get("passes", 0), n.get("passes_received", 0),
                        n.get("degree"), n.get("strength"),
                        n.get("betweenness"), n.get("clustering"),
                    ))
                # Deduplicate edge keys defensively (sum passes if duplicate ever appears)
                edge_agg: dict[tuple[str, str], int] = {}
                for e in net.get("edges", []):
                    fp = register_player(players_dim, e.get("from"))
                    tp = register_player(players_dim, e.get("to"))
                    passes = e.get("passes", 0)
                    if fp and tp and passes > 0:
                        edge_agg[(fp, tp)] = edge_agg.get((fp, tp), 0) + passes
                for (fp, tp), passes in edge_agg.items():
                    net_edge_rows.append((mid, tid, fp, tp, wkind, passes))

        # --- Heatmaps (/heatmaps) ---
        hm_json = read_json_optional(md / "heatmaps.json")
        if hm_json:
            frame = (hm_json.get("grid") or {}).get("frame", "acting_ltr")
            for t in hm_json.get("teams", []):
                tid = register_team(teams_dim, t.get("team"))
                side = t.get("side") or ""
                if not tid or side not in ("home", "away"):
                    continue
                for cx, cy, acts in t.get("cells", []):
                    if acts > 0:
                        team_hm_rows.append((mid, tid, frame, side, cx, cy, acts))
            for pl in hm_json.get("players", []):
                pid = register_player(players_dim, pl.get("player"))
                tid = register_team(teams_dim, pl.get("team"))
                side = pl.get("side") or ""
                if not pid or side not in ("home", "away"):
                    continue
                for cx, cy, acts in pl.get("cells", []):
                    if acts > 0:
                        player_hm_rows.append((mid, pid, tid, frame, side, cx, cy, acts))

    if not batch_match_ids:
        return {}

    with conn.cursor() as cur:
        # 1. Upsert dimensions
        execute_values(
            cur,
            """
            INSERT INTO dim_teams (team_id, name, image_url)
            VALUES %s
            ON CONFLICT (team_id) DO UPDATE SET
                name = EXCLUDED.name,
                image_url = COALESCE(EXCLUDED.image_url, dim_teams.image_url),
                updated_at = NOW()
            """,
            [(tid, v[0], v[1]) for tid, v in teams_dim.items()],
        )
        execute_values(
            cur,
            """
            INSERT INTO dim_players (player_id, name, position_id, image_url)
            VALUES %s
            ON CONFLICT (player_id) DO UPDATE SET
                name = CASE
                    WHEN EXCLUDED.name NOT LIKE 'Unknown (%%' THEN EXCLUDED.name
                    ELSE dim_players.name
                END,
                position_id = COALESCE(EXCLUDED.position_id, dim_players.position_id),
                image_url = COALESCE(EXCLUDED.image_url, dim_players.image_url),
                updated_at = NOW()
            """,
            [(pid, v[0], v[1], v[2]) for pid, v in players_dim.items()],
        )
        execute_values(
            cur,
            """
            INSERT INTO dim_matches (
                match_id, league_id, league_name, season, round_name, round_number,
                match_date, kickoff_utc, status, home_team_id, away_team_id,
                score_home, score_away, has_playoff, referee, stadium,
                home_formation, away_formation, home_coach, away_coach, lineup_confirmed
            )
            VALUES %s
            ON CONFLICT (match_id) DO UPDATE SET
                season = EXCLUDED.season,
                round_name = EXCLUDED.round_name,
                round_number = EXCLUDED.round_number,
                match_date = EXCLUDED.match_date,
                kickoff_utc = EXCLUDED.kickoff_utc,
                status = EXCLUDED.status,
                score_home = EXCLUDED.score_home,
                score_away = EXCLUDED.score_away,
                has_playoff = EXCLUDED.has_playoff,
                referee = EXCLUDED.referee,
                stadium = EXCLUDED.stadium,
                home_formation = EXCLUDED.home_formation,
                away_formation = EXCLUDED.away_formation,
                home_coach = EXCLUDED.home_coach,
                away_coach = EXCLUDED.away_coach,
                lineup_confirmed = EXCLUDED.lineup_confirmed,
                updated_at = NOW()
            """,
            matches_rows,
        )

        # 2. Replace child facts cleanly for this batch (idempotent reloads)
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
        ):
            cur.execute(f"DELETE FROM {tbl} WHERE match_id = ANY(%s)", (batch_match_ids,))

        # 3. Bulk insert facts
        tm_cols = (
            "match_id", "team_id", "opponent_team_id", "is_home", "formation",
            "goals_for", "goals_against", "points",
            *TEAM_STD_COLS[:6], "xga", "xga_non_penalty", *TEAM_STD_COLS[6:],
            *TEAM_ADV_COLS,
        )
        execute_values(
            cur,
            f"INSERT INTO fact_team_match_stats ({', '.join(tm_cols)}) VALUES %s",
            team_match_rows,
            page_size=200,
        )
        if team_half_rows:
            th_cols = ("match_id", "team_id", "period", *TEAM_HALF_COLS)
            execute_values(
                cur,
                f"INSERT INTO fact_team_match_half_stats ({', '.join(th_cols)}) VALUES %s",
                team_half_rows,
                page_size=400,
            )
        if player_match_rows:
            pm_cols = (
                "match_id", "player_id", "team_id", "is_starter", "is_captain",
                "shirt_number", "position_id", "lineup_pitch_x", "lineup_pitch_y",
                *STD_PLAYER_COLS, *PLAYER_ADV_COLS,
            )
            execute_values(
                cur,
                f"INSERT INTO fact_player_match_stats ({', '.join(pm_cols)}) VALUES %s",
                player_match_rows,
                page_size=500,
            )
        if player_half_rows:
            ph_cols = ("match_id", "player_id", "team_id", "period", *HALF_PLAYER_COLS)
            execute_values(
                cur,
                f"INSERT INTO fact_player_half_stats ({', '.join(ph_cols)}) VALUES %s",
                player_half_rows,
                page_size=500,
            )
        if shot_rows:
            execute_values(
                cur,
                """
                INSERT INTO fact_shots (
                    match_id, shot_id, period, team_id, player_id, keeper_id,
                    minute, minute_added, x, y, xg, xgot, event_type, shot_type,
                    situation, is_on_target, is_inside_box, is_blocked,
                    is_own_goal, is_saved_off_line, blocked_x, blocked_y,
                    goal_crossed_y, goal_crossed_z
                ) VALUES %s
                """,
                shot_rows,
                page_size=1000,
            )
        if event_rows:
            execute_values(
                cur,
                """
                INSERT INTO fact_events (
                    match_id, event_seq, period, minute, minute_added,
                    event_type, team_id, player_id, sub_in_player_id,
                    score_home, score_away, is_own_goal, is_penalty
                ) VALUES %s
                """,
                event_rows,
                page_size=1000,
            )
        if net_node_rows:
            execute_values(
                cur,
                """
                INSERT INTO fact_pass_network_nodes (
                    match_id, team_id, player_id, window_kind, window_until_sec,
                    team_centralization, avg_x, avg_y, passes, passes_received,
                    degree, strength, betweenness, clustering
                ) VALUES %s
                """,
                net_node_rows,
                page_size=1000,
            )
        if net_edge_rows:
            execute_values(
                cur,
                """
                INSERT INTO fact_pass_network_edges (
                    match_id, team_id, from_player_id, to_player_id, window_kind, passes
                ) VALUES %s
                """,
                net_edge_rows,
                page_size=1000,
            )
        if team_hm_rows:
            execute_values(
                cur,
                """
                INSERT INTO fact_team_heatmaps (
                    match_id, team_id, frame, side, cell_x, cell_y, actions
                ) VALUES %s
                """,
                team_hm_rows,
                page_size=2000,
            )
        if player_hm_rows:
            execute_values(
                cur,
                """
                INSERT INTO fact_player_heatmaps (
                    match_id, player_id, team_id, frame, side, cell_x, cell_y, actions
                ) VALUES %s
                """,
                player_hm_rows,
                page_size=2000,
            )
    conn.commit()
    return {
        "matches": len(batch_match_ids),
        "shots": len(shot_rows),
        "players": len(player_match_rows),
    }


def run_dq_checks(conn: psycopg2.extensions.connection) -> int:
    """Run PitchAPI & star-schema data quality checks. Returns count of hard failures."""
    failures = 0
    with conn.cursor() as cur:
        logger.info("=== TABLE ROW COUNTS ===")
        for tbl in (
            "dim_teams", "dim_players", "dim_matches",
            "fact_team_match_stats", "fact_team_match_half_stats",
            "fact_player_match_stats", "fact_player_half_stats",
            "fact_shots", "fact_events",
            "fact_pass_network_nodes", "fact_pass_network_edges",
            "fact_team_heatmaps", "fact_player_heatmaps",
        ):
            cur.execute(f"SELECT COUNT(*) FROM {tbl}")
            logger.info("  %-28s %8d", tbl, cur.fetchone()[0])

        logger.info("=== DATA QUALITY CHECKS ===")

        def check_zero(label: str, sql: str, hard: bool = True) -> None:
            nonlocal failures
            cur.execute(sql)
            cnt = cur.fetchone()[0]
            if cnt == 0:
                logger.info("  [PASS] %s (0)", label)
            elif hard:
                logger.error("  [FAIL] %s (%d)", label, cnt)
                failures += 1
            else:
                logger.warning("  [INFO] %s (%d)", label, cnt)

        check_zero(
            "Every match has exactly 2 rows in fact_team_match_stats",
            """
            SELECT COUNT(*) FROM (
                SELECT match_id FROM fact_team_match_stats
                GROUP BY match_id HAVING COUNT(*) <> 2
            ) t
            """,
        )
        check_zero(
            "Points match goals_for vs goals_against",
            """
            SELECT COUNT(*) FROM fact_team_match_stats
            WHERE points IS DISTINCT FROM CASE
                WHEN goals_for > goals_against THEN 3
                WHEN goals_for = goals_against THEN 1
                WHEN goals_for < goals_against THEN 0
                ELSE NULL END
            """,
        )
        check_zero(
            "SUM(player.sca) = team.sca - team.sca_foul_drawn",
            """
            SELECT COUNT(*) FROM (
                SELECT t.match_id, t.team_id,
                       (t.sca - t.sca_foul_drawn) AS expected_sca,
                       COALESCE(SUM(p.sca), 0) AS player_sca
                FROM fact_team_match_stats t
                LEFT JOIN fact_player_match_stats p
                  ON p.match_id = t.match_id AND p.team_id = t.team_id
                 AND p.has_advanced_analytics
                WHERE t.has_advanced_analytics
                GROUP BY t.match_id, t.team_id, t.sca, t.sca_foul_drawn
                HAVING (t.sca - t.sca_foul_drawn) <> COALESCE(SUM(p.sca), 0)
            ) diff
            """,
            hard=False,  # report exact mismatches if any exist in PitchAPI
        )
        check_zero(
            "NULL != 0: unavailable advanced team rows keep xt_total IS NULL",
            "SELECT COUNT(*) FROM fact_team_match_stats WHERE NOT has_advanced_analytics AND xt_total IS NOT NULL",
        )
        check_zero(
            "NULL != 0: unavailable advanced player rows keep xt_total IS NULL",
            "SELECT COUNT(*) FROM fact_player_match_stats WHERE NOT has_advanced_analytics AND xt_total IS NOT NULL",
        )
        check_zero(
            "adv_passes >= crosses (team)",
            "SELECT COUNT(*) FROM fact_team_match_stats WHERE adv_passes < crosses",
        )
        check_zero(
            "adv_passes >= crosses (player)",
            "SELECT COUNT(*) FROM fact_player_match_stats WHERE adv_passes < crosses",
        )
        check_zero(
            "xg_buildup <= xg_chain + 0.001 (player)",
            "SELECT COUNT(*) FROM fact_player_match_stats WHERE xg_buildup > xg_chain + 0.001",
        )
        check_zero(
            "Active advanced players have minutes_played populated",
            "SELECT COUNT(*) FROM fact_player_match_stats WHERE has_advanced_analytics AND minutes_played IS NULL",
        )
        check_zero(
            "Player goals + opponent own goals equal team goals_for",
            """
            SELECT COUNT(*) FROM (
                SELECT t.match_id, t.team_id
                FROM fact_team_match_stats t
                LEFT JOIN (
                    SELECT match_id, team_id, COALESCE(SUM(goals), 0) AS pg
                    FROM fact_player_match_stats GROUP BY match_id, team_id
                ) p ON p.match_id = t.match_id AND p.team_id = t.team_id
                LEFT JOIN (
                    SELECT match_id, team_id, COALESCE(SUM(own_goals), 0) AS ogs
                    FROM fact_player_match_stats GROUP BY match_id, team_id
                ) og ON og.match_id = t.match_id AND og.team_id = t.opponent_team_id
                WHERE t.goals_for <> COALESCE(p.pg, 0) + COALESCE(og.ogs, 0)
            ) g
            """,
        )
        check_zero(
            "Pass network self-loops (from_player_id = to_player_id)",
            "SELECT COUNT(*) FROM fact_pass_network_edges WHERE from_player_id = to_player_id",
            hard=False,
        )

        # Compare stats.xg vs SUM(non-own-goal shots.xg)
        cur.execute(
            """
            SELECT ROUND(AVG(ABS(t.xg - COALESCE(s.sum_xg, 0)))::numeric, 4),
                   ROUND(MAX(ABS(t.xg - COALESCE(s.sum_xg, 0)))::numeric, 4),
                   COUNT(*) FILTER (WHERE ABS(t.xg - COALESCE(s.sum_xg, 0)) > 0.15)
            FROM fact_team_match_stats t
            LEFT JOIN (
                SELECT match_id, team_id, SUM(xg) AS sum_xg
                FROM fact_shots WHERE NOT is_own_goal
                GROUP BY match_id, team_id
            ) s ON s.match_id = t.match_id AND s.team_id = t.team_id
            WHERE t.xg IS NOT NULL
            """
        )
        avg_diff, max_diff, gt_015 = cur.fetchone()
        logger.info(
            "  [INFO] stats.xg vs SUM(shots.xg): avg_abs_diff=%s, max_abs_diff=%s, teams_diff_gt_0.15=%d",
            avg_diff, max_diff, gt_015,
        )

    return failures


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Load cached PitchAPI JSON files into PostgreSQL.")
    parser.add_argument("--raw-dir", type=Path, default=RAW_MATCHES_DIR)
    parser.add_argument("--batch-size", type=int, default=40)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--dq-only", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    load_dotenv(override=True)

    with get_db_conn() as conn:
        if not args.dq_only:
            match_dirs = sorted(
                p for sd in args.raw_dir.iterdir() if sd.is_dir()
                for p in sd.iterdir() if p.is_dir()
            )
            if args.limit is not None:
                match_dirs = match_dirs[: args.limit]
            logger.info("Loading %d matches from %s (batch_size=%d)", len(match_dirs), args.raw_dir, args.batch_size)
            total_matches = 0
            for i in range(0, len(match_dirs), args.batch_size):
                batch = match_dirs[i : i + args.batch_size]
                res = load_batch(conn, batch)
                total_matches += res.get("matches", 0)
                logger.info(
                    "Loaded batch %d/%d (%d/%d matches, %d shots, %d player rows)",
                    i // args.batch_size + 1,
                    (len(match_dirs) + args.batch_size - 1) // args.batch_size,
                    total_matches,
                    len(match_dirs),
                    res.get("shots", 0),
                    res.get("players", 0),
                )

        failures = run_dq_checks(conn)

    if failures > 0:
        logger.error("Data quality checks failed: %d hard failure(s)", failures)
        return 1
    logger.info("ETL & data quality checks completed successfully!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
