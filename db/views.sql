-- Lech Poznan Analytics - Analytical SQL Views (PostgreSQL 16)
-- Covers analytical questions A-J + bonus half/network/heatmap views.
-- Designed for direct consumption by Power BI Desktop (127.0.0.1:5433)
-- and optional lightweight Streamlit preview apps.
--
-- Key conventions:
--   * NULL never means 0 (all rates use NULLIF on denominators).
--   * xPts uses exact bivariate Poisson distribution (0..12 goal grid, normalized).
--   * Yellow/red cards in views are sourced from fact_events (since /stats had 83 blank yellow_cards).
--   * Pass network edges exclude self-loops (from_player_id <> to_player_id).

BEGIN;

-- =========================================================================
-- Helper functions
-- =========================================================================

CREATE OR REPLACE FUNCTION fn_position_group(pos_id SMALLINT, is_starter BOOLEAN)
RETURNS TEXT
LANGUAGE SQL
IMMUTABLE
AS $$
    SELECT CASE
        WHEN pos_id IS NULL THEN NULL
        WHEN is_starter IS FALSE THEN
            CASE pos_id
                WHEN 0 THEN 'GK'
                WHEN 1 THEN 'DEF'
                WHEN 2 THEN 'MID'
                WHEN 3 THEN 'FWD'
                ELSE 'OTHER'
            END
        WHEN pos_id = 11 THEN 'GK'
        WHEN pos_id BETWEEN 30 AND 59 THEN 'DEF'
        WHEN pos_id BETWEEN 60 AND 99 THEN 'MID'
        WHEN pos_id BETWEEN 100 AND 119 THEN 'FWD'
        ELSE 'OTHER'
    END;
$$;

CREATE OR REPLACE FUNCTION fn_poisson_xpts(xg_for NUMERIC, xg_against NUMERIC)
RETURNS TABLE (
    p_win   NUMERIC(6,4),
    p_draw  NUMERIC(6,4),
    p_loss  NUMERIC(6,4),
    xpts    NUMERIC(6,4)
)
LANGUAGE SQL
IMMUTABLE
AS $$
    WITH factorials (k, fact) AS (
        VALUES
            (0, 1.0::double precision),
            (1, 1.0::double precision),
            (2, 2.0::double precision),
            (3, 6.0::double precision),
            (4, 24.0::double precision),
            (5, 120.0::double precision),
            (6, 720.0::double precision),
            (7, 5040.0::double precision),
            (8, 40320.0::double precision),
            (9, 362880.0::double precision),
            (10, 3628800.0::double precision),
            (11, 39916800.0::double precision),
            (12, 479001600.0::double precision)
    ),
    probs AS (
        SELECT
            f1.k AS gf,
            f2.k AS ga,
            (EXP(-xg_for::double precision) * POWER(xg_for::double precision, f1.k) / f1.fact)
            * (EXP(-xg_against::double precision) * POWER(xg_against::double precision, f2.k) / f2.fact) AS p
        FROM factorials f1
        CROSS JOIN factorials f2
        WHERE xg_for IS NOT NULL AND xg_against IS NOT NULL
    ),
    agg AS (
        SELECT
            COALESCE(SUM(p) FILTER (WHERE gf > ga), 0.0) AS pw,
            COALESCE(SUM(p) FILTER (WHERE gf = ga), 0.0) AS pd,
            COALESCE(SUM(p) FILTER (WHERE gf < ga), 0.0) AS pl,
            COALESCE(SUM(p), 0.0) AS ptot
        FROM probs
    )
    SELECT
        ROUND((pw / NULLIF(ptot, 0))::numeric, 4),
        ROUND((pd / NULLIF(ptot, 0))::numeric, 4),
        ROUND((pl / NULLIF(ptot, 0))::numeric, 4),
        ROUND(((3.0 * pw + pd) / NULLIF(ptot, 0))::numeric, 4)
    FROM agg
    WHERE xg_for IS NOT NULL AND xg_against IS NOT NULL;
$$;

-- =========================================================================
-- 1. Team match analytics (Questions A, B, E, F, G, H, J)
-- =========================================================================

DROP VIEW IF EXISTS vw_opponent_tier_summary CASCADE;
DROP VIEW IF EXISTS vw_opponent_calendar_summary CASCADE;
DROP VIEW IF EXISTS vw_team_match_analytics CASCADE;

CREATE VIEW vw_team_match_analytics AS
WITH event_cards AS (
    SELECT
        match_id,
        team_id,
        COUNT(*) FILTER (WHERE event_type = 'yellowcard') AS yellow_cards_events,
        COUNT(*) FILTER (WHERE event_type = 'redcard') AS red_cards_events
    FROM fact_events
    WHERE team_id IS NOT NULL
    GROUP BY match_id, team_id
),
base AS (
    SELECT
        m.match_id,
        m.season,
        m.round_number,
        m.match_date,
        m.kickoff_utc,
        t.team_id,
        tm.name AS team_name,
        (tm.name = 'Lech Poznań') AS is_lech_poznan,
        t.opponent_team_id,
        opp.name AS opponent_name,
        t.is_home,
        CASE WHEN t.is_home THEN 'Home' ELSE 'Away' END AS venue,
        t.formation,
        CASE
            WHEN t.goals_for > t.goals_against THEN 'W'
            WHEN t.goals_for = t.goals_against THEN 'D'
            WHEN t.goals_for < t.goals_against THEN 'L'
            ELSE NULL
        END AS result,
        t.goals_for,
        t.goals_against,
        (t.goals_for - t.goals_against) AS goal_diff,
        t.points,
        t.xg,
        t.xg_non_penalty,
        t.xg_on_target,
        t.xg_open_play,
        t.xg_set_play,
        t.xga,
        t.xga_non_penalty,
        (t.xg - t.xga) AS xg_diff,
        (t.goals_for - t.xg) AS goals_minus_xg,
        (t.xga - t.goals_against) AS xga_minus_ga,
        px.p_win,
        px.p_draw,
        px.p_loss,
        px.xpts,
        (t.points - px.xpts) AS points_minus_xpts,
        t.possession_pct_std,
        t.shots_total,
        t.shots_on_target,
        t.shots_inside_box,
        t.big_chances,
        t.big_chances_missed,
        t.corners,
        t.fouls,
        COALESCE(ec.yellow_cards_events, 0) AS yellow_cards_events,
        COALESCE(ec.red_cards_events, 0) AS red_cards_events,
        t.yellow_cards AS yellow_cards_std,
        t.red_cards AS red_cards_std,
        t.accurate_passes_std,
        t.accurate_passes_pct_std,
        t.touches_opp_box,
        t.has_advanced_analytics,
        t.xt_total,
        t.vaep_total,
        t.vaep_offensive,
        t.vaep_defensive,
        t.pv_total,
        t.adv_passes,
        t.adv_pass_accuracy,
        t.progressive_passes,
        t.passes_into_box,
        t.key_passes,
        t.crosses,
        t.carries,
        t.progressive_carries,
        t.carries_into_final_third,
        t.carries_into_box,
        t.take_ons,
        t.take_ons_won,
        t.sca,
        t.gca,
        t.sca_foul_drawn,
        t.xag,
        t.ppda,
        t.high_turnovers,
        t.counterpress_regains_5s,
        t.ball_recovery_time,
        t.avg_defensive_action_x,
        t.possession_pct_adv,
        t.field_tilt,
        t.final_third_entries,
        t.box_entries,
        t.avg_action_x,
        t.passes_per_sequence,
        t.sequence_time,
        t.direct_speed,
        (m.match_date - LAG(m.match_date) OVER (
            PARTITION BY m.season, t.team_id ORDER BY m.match_date, m.match_id
        ))::int AS days_since_prev_match
    FROM fact_team_match_stats t
    JOIN dim_matches m ON m.match_id = t.match_id
    JOIN dim_teams tm ON tm.team_id = t.team_id
    JOIN dim_teams opp ON opp.team_id = t.opponent_team_id
    LEFT JOIN event_cards ec ON ec.match_id = t.match_id AND ec.team_id = t.team_id
    LEFT JOIN LATERAL fn_poisson_xpts(t.xg, t.xga) px ON TRUE
),
opp_season AS (
    SELECT
        season,
        team_id,
        ROUND(AVG(points)::numeric, 3) AS season_ppg,
        ROUND(AVG(xg)::numeric, 3) AS season_xg_pg,
        ROUND(AVG(xga)::numeric, 3) AS season_xga_pg,
        NTILE(3) OVER (PARTITION BY season ORDER BY AVG(points) DESC, AVG(xg - xga) DESC) AS strength_tercile
    FROM base
    GROUP BY season, team_id
)
SELECT
    b.*,
    CASE
        WHEN b.days_since_prev_match IS NULL THEN 'Season opener'
        WHEN b.days_since_prev_match <= 4 THEN 'Short rest (<=4d)'
        WHEN b.days_since_prev_match <= 7 THEN 'Normal (5-7d)'
        ELSE 'Long rest (8+d)'
    END AS rest_bucket,
    os.season_ppg AS opp_season_ppg,
    os.season_xg_pg AS opp_season_xg_pg,
    os.season_xga_pg AS opp_season_xga_pg,
    CASE os.strength_tercile
        WHEN 1 THEN 'Top 6'
        WHEN 2 THEN 'Mid 6'
        WHEN 3 THEN 'Bottom 6'
    END AS opp_strength_tier,
    -- Rolling 5-match form (Question B)
    COUNT(*) OVER w5 AS rolling_5_matches,
    ROUND(AVG(b.points) OVER w5, 3) AS rolling_5_ppg,
    SUM(b.points) OVER w5 AS rolling_5_pts,
    ROUND(AVG(b.xpts) OVER w5, 3) AS rolling_5_xpts_pg,
    SUM(b.xpts) OVER w5 AS rolling_5_xpts,
    ROUND(AVG(b.xg) OVER w5, 3) AS rolling_5_xg,
    ROUND(AVG(b.xga) OVER w5, 3) AS rolling_5_xga,
    ROUND(AVG(b.xg_diff) OVER w5, 3) AS rolling_5_xg_diff,
    ROUND(AVG(b.goals_for) OVER w5, 3) AS rolling_5_gf,
    ROUND(AVG(b.goals_against) OVER w5, 3) AS rolling_5_ga,
    ROUND(AVG(b.possession_pct_std) OVER w5, 2) AS rolling_5_possession,
    ROUND(AVG(b.ppda) OVER w5, 3) AS rolling_5_ppda,
    ROUND(AVG(b.field_tilt) OVER w5, 2) AS rolling_5_field_tilt
FROM base b
JOIN opp_season os ON os.season = b.season AND os.team_id = b.opponent_team_id
WINDOW w5 AS (
    PARTITION BY b.season, b.team_id
    ORDER BY b.match_date, b.match_id
    ROWS BETWEEN 4 PRECEDING AND CURRENT ROW
);

-- =========================================================================
-- 2. Team season summary + league benchmark + xG/xGA quadrant (Questions A, G, H)
-- =========================================================================

DROP VIEW IF EXISTS vw_team_season_summary CASCADE;

CREATE VIEW vw_team_season_summary AS
WITH team_agg AS (
    SELECT
        season,
        team_id,
        team_name,
        is_lech_poznan,
        COUNT(*) AS matches,
        COUNT(*) FILTER (WHERE result = 'W') AS wins,
        COUNT(*) FILTER (WHERE result = 'D') AS draws,
        COUNT(*) FILTER (WHERE result = 'L') AS losses,
        SUM(points) AS points,
        ROUND(AVG(points)::numeric, 3) AS ppg,
        ROUND(SUM(xpts)::numeric, 2) AS xpts,
        ROUND(AVG(xpts)::numeric, 3) AS xpts_per_game,
        ROUND((SUM(points) - SUM(xpts))::numeric, 2) AS pts_minus_xpts,
        SUM(goals_for) AS gf,
        SUM(goals_against) AS ga,
        SUM(goal_diff) AS gd,
        ROUND(AVG(goals_for)::numeric, 3) AS gf_per_game,
        ROUND(AVG(goals_against)::numeric, 3) AS ga_per_game,
        ROUND(SUM(xg)::numeric, 2) AS xg,
        ROUND(SUM(xga)::numeric, 2) AS xga,
        ROUND(SUM(xg_diff)::numeric, 2) AS xg_diff,
        ROUND(AVG(xg)::numeric, 3) AS xg_per_game,
        ROUND(AVG(xga)::numeric, 3) AS xga_per_game,
        ROUND((SUM(goals_for) - SUM(xg))::numeric, 2) AS gf_minus_xg,
        ROUND((SUM(xga) - SUM(goals_against))::numeric, 2) AS xga_minus_ga,
        ROUND(AVG(possession_pct_std)::numeric, 2) AS possession_avg,
        ROUND(AVG(field_tilt)::numeric, 2) AS field_tilt_avg,
        ROUND(AVG(ppda)::numeric, 3) AS ppda_avg,
        ROUND(AVG(shots_total)::numeric, 2) AS shots_per_game,
        ROUND(AVG(shots_on_target)::numeric, 2) AS shots_on_target_per_game,
        ROUND(AVG(xt_total)::numeric, 4) AS xt_per_game,
        ROUND(AVG(vaep_total)::numeric, 4) AS vaep_per_game,
        ROUND(AVG(progressive_passes)::numeric, 2) AS prog_passes_per_game,
        ROUND(AVG(progressive_carries)::numeric, 2) AS prog_carries_per_game,
        ROUND(AVG(sca)::numeric, 2) AS sca_per_game,
        ROUND(AVG(gca)::numeric, 2) AS gca_per_game,
        ROUND(AVG(xag)::numeric, 3) AS xag_per_game,
        SUM(yellow_cards_events) AS yellow_cards,
        SUM(red_cards_events) AS red_cards
    FROM vw_team_match_analytics
    GROUP BY season, team_id, team_name, is_lech_poznan
),
league_avg AS (
    SELECT
        season,
        ROUND(AVG(ppg)::numeric, 3) AS league_avg_ppg,
        ROUND(AVG(xg_per_game)::numeric, 3) AS league_avg_xg_per_game,
        ROUND(AVG(xga_per_game)::numeric, 3) AS league_avg_xga_per_game,
        ROUND(AVG(possession_avg)::numeric, 2) AS league_avg_possession,
        ROUND(AVG(field_tilt_avg)::numeric, 2) AS league_avg_field_tilt,
        ROUND(AVG(ppda_avg)::numeric, 3) AS league_avg_ppda,
        ROUND(AVG(xt_per_game)::numeric, 4) AS league_avg_xt_per_game,
        ROUND(AVG(vaep_per_game)::numeric, 4) AS league_avg_vaep_per_game
    FROM team_agg
    GROUP BY season
)
SELECT
    t.*,
    RANK() OVER (PARTITION BY t.season ORDER BY t.points DESC, t.gd DESC, t.gf DESC) AS league_rank_pts,
    RANK() OVER (PARTITION BY t.season ORDER BY t.xpts DESC, t.xg_diff DESC) AS league_rank_xpts,
    l.league_avg_ppg,
    l.league_avg_xg_per_game,
    l.league_avg_xga_per_game,
    l.league_avg_possession,
    l.league_avg_field_tilt,
    l.league_avg_ppda,
    l.league_avg_xt_per_game,
    l.league_avg_vaep_per_game,
    ROUND((t.xg_per_game - l.league_avg_xg_per_game)::numeric, 3) AS xg_vs_league_avg,
    ROUND((t.xga_per_game - l.league_avg_xga_per_game)::numeric, 3) AS xga_vs_league_avg,
    ROUND((t.ppg - l.league_avg_ppg)::numeric, 3) AS ppg_vs_league_avg,
    CASE
        WHEN t.xg_per_game >= l.league_avg_xg_per_game AND t.xga_per_game <= l.league_avg_xga_per_game THEN 'Dominant'
        WHEN t.xg_per_game >= l.league_avg_xg_per_game AND t.xga_per_game > l.league_avg_xga_per_game THEN 'Attack-heavy'
        WHEN t.xg_per_game < l.league_avg_xg_per_game AND t.xga_per_game <= l.league_avg_xga_per_game THEN 'Defensive'
        ELSE 'Struggling'
    END AS xg_xga_quadrant
FROM team_agg t
JOIN league_avg l ON l.season = t.season;

-- =========================================================================
-- 3. Home vs Away split (Question F)
-- =========================================================================

DROP VIEW IF EXISTS vw_team_home_away CASCADE;

CREATE VIEW vw_team_home_away AS
SELECT
    season,
    team_id,
    team_name,
    is_lech_poznan,
    is_home,
    venue,
    COUNT(*) AS matches,
    COUNT(*) FILTER (WHERE result = 'W') AS wins,
    COUNT(*) FILTER (WHERE result = 'D') AS draws,
    COUNT(*) FILTER (WHERE result = 'L') AS losses,
    SUM(points) AS points,
    ROUND(AVG(points)::numeric, 3) AS ppg,
    ROUND(SUM(xpts)::numeric, 2) AS xpts,
    ROUND(AVG(xpts)::numeric, 3) AS xpts_per_game,
    ROUND(AVG(goals_for)::numeric, 3) AS gf_per_game,
    ROUND(AVG(goals_against)::numeric, 3) AS ga_per_game,
    ROUND(AVG(xg)::numeric, 3) AS xg_per_game,
    ROUND(AVG(xga)::numeric, 3) AS xga_per_game,
    ROUND(AVG(xg_diff)::numeric, 3) AS xg_diff_per_game,
    ROUND(AVG(possession_pct_std)::numeric, 2) AS possession_avg,
    ROUND(AVG(field_tilt)::numeric, 2) AS field_tilt_avg,
    ROUND(AVG(ppda)::numeric, 3) AS ppda_avg,
    ROUND(AVG(shots_total)::numeric, 2) AS shots_per_game
FROM vw_team_match_analytics
GROUP BY season, team_id, team_name, is_lech_poznan, is_home, venue;

-- =========================================================================
-- 4. Formations & possession profile (Question E)
-- =========================================================================

DROP VIEW IF EXISTS vw_team_formations CASCADE;

CREATE VIEW vw_team_formations AS
SELECT
    season,
    team_id,
    team_name,
    is_lech_poznan,
    COALESCE(formation, 'Unknown') AS formation,
    COUNT(*) AS matches,
    ROUND(AVG(points)::numeric, 3) AS ppg,
    ROUND(AVG(xpts)::numeric, 3) AS xpts_per_game,
    ROUND(AVG(goals_for)::numeric, 3) AS gf_per_game,
    ROUND(AVG(goals_against)::numeric, 3) AS ga_per_game,
    ROUND(AVG(xg)::numeric, 3) AS xg_per_game,
    ROUND(AVG(xga)::numeric, 3) AS xga_per_game,
    ROUND(AVG(possession_pct_std)::numeric, 2) AS possession_avg,
    ROUND(AVG(field_tilt)::numeric, 2) AS field_tilt_avg,
    ROUND(AVG(ppda)::numeric, 3) AS ppda_avg,
    ROUND(AVG(shots_total)::numeric, 2) AS shots_per_game
FROM vw_team_match_analytics
GROUP BY season, team_id, team_name, is_lech_poznan, COALESCE(formation, 'Unknown');

-- =========================================================================
-- 5. Player season profile per 90 (Questions C & I)
-- =========================================================================

DROP VIEW IF EXISTS vw_team_ga_dependency CASCADE;
DROP VIEW IF EXISTS vw_player_season_per90 CASCADE;

CREATE VIEW vw_player_season_per90 AS
WITH player_pos AS (
    SELECT
        m.season,
        pm.team_id,
        pm.player_id,
        MODE() WITHIN GROUP (ORDER BY fn_position_group(pm.position_id, pm.is_starter)) AS position_group
    FROM fact_player_match_stats pm
    JOIN dim_matches m ON m.match_id = pm.match_id
    WHERE pm.position_id IS NOT NULL
    GROUP BY m.season, pm.team_id, pm.player_id
),
player_cards AS (
    SELECT
        m.season,
        e.team_id,
        e.player_id,
        COUNT(*) FILTER (WHERE e.event_type = 'yellowcard') AS yellow_cards,
        COUNT(*) FILTER (WHERE e.event_type = 'redcard') AS red_cards
    FROM fact_events e
    JOIN dim_matches m ON m.match_id = e.match_id
    WHERE e.player_id IS NOT NULL AND e.team_id IS NOT NULL
    GROUP BY m.season, e.team_id, e.player_id
),
team_goals AS (
    SELECT
        m.season,
        t.team_id,
        SUM(t.goals_for) AS team_goals_for
    FROM fact_team_match_stats t
    JOIN dim_matches m ON m.match_id = t.match_id
    GROUP BY m.season, t.team_id
),
agg AS (
    SELECT
        m.season,
        pm.team_id,
        tm.name AS team_name,
        (tm.name = 'Lech Poznań') AS is_lech_poznan,
        pm.player_id,
        p.name AS player_name,
        pp.position_group,
        COUNT(*) AS squad_matches,
        COUNT(*) FILTER (WHERE COALESCE(pm.minutes_played, 0) > 0) AS appearances,
        COUNT(*) FILTER (WHERE pm.is_starter) AS starts,
        COUNT(*) FILTER (WHERE pm.has_advanced_analytics) AS advanced_matches,
        COALESCE(SUM(pm.minutes_played), 0) AS minutes,
        COALESCE(SUM(pm.goals), 0) AS goals,
        COALESCE(SUM(pm.assists), 0) AS assists,
        COALESCE(SUM(pm.goals), 0) + COALESCE(SUM(pm.assists), 0) AS ga_total,
        COALESCE(SUM(pm.own_goals), 0) AS own_goals,
        SUM(pm.xg) AS xg,
        SUM(pm.xg_non_penalty) AS npxg,
        SUM(pm.xa) AS xa,
        SUM(pm.xag) AS xag,
        SUM(pm.xg_chain) AS xg_chain,
        SUM(pm.xg_buildup) AS xg_buildup,
        SUM(pm.xt_total) AS xt_total,
        SUM(pm.vaep_total) AS vaep_total,
        SUM(pm.vaep_offensive) AS vaep_offensive,
        SUM(pm.vaep_defensive) AS vaep_defensive,
        SUM(pm.pv_total) AS pv_total,
        SUM(pm.shots_total) AS shots_total,
        SUM(pm.shots_on_target) AS shots_on_target,
        SUM(pm.adv_passes) AS adv_passes,
        SUM(pm.crosses) AS crosses,
        SUM(pm.progressive_passes) AS progressive_passes,
        SUM(pm.line_breaking_passes_std) AS line_breaking_passes,
        SUM(pm.passes_into_box) AS passes_into_box,
        SUM(pm.key_passes) AS key_passes,
        SUM(pm.carries) AS carries,
        SUM(pm.progressive_carries) AS progressive_carries,
        SUM(pm.carries_into_box) AS carries_into_box,
        SUM(pm.take_ons) AS take_ons,
        SUM(pm.take_ons_won) AS take_ons_won,
        SUM(pm.sca) AS sca,
        SUM(pm.gca) AS gca,
        SUM(pm.tackles) AS tackles,
        SUM(pm.interceptions) AS interceptions,
        SUM(pm.clearances) AS clearances,
        SUM(pm.aerials_won) AS aerials_won,
        SUM(pm.saves) AS saves,
        SUM(pm.goals_prevented) AS goals_prevented,
        COALESCE(pc.yellow_cards, 0) AS yellow_cards,
        COALESCE(pc.red_cards, 0) AS red_cards,
        tg.team_goals_for
    FROM fact_player_match_stats pm
    JOIN dim_matches m ON m.match_id = pm.match_id
    JOIN dim_teams tm ON tm.team_id = pm.team_id
    JOIN dim_players p ON p.player_id = pm.player_id
    LEFT JOIN player_pos pp
      ON pp.season = m.season AND pp.team_id = pm.team_id AND pp.player_id = pm.player_id
    LEFT JOIN player_cards pc
      ON pc.season = m.season AND pc.team_id = pm.team_id AND pc.player_id = pm.player_id
    JOIN team_goals tg ON tg.season = m.season AND tg.team_id = pm.team_id
    GROUP BY
        m.season, pm.team_id, tm.name, pm.player_id, p.name,
        pp.position_group, pc.yellow_cards, pc.red_cards, tg.team_goals_for
)
SELECT
    a.*,
    (a.minutes >= 450) AS meets_min_450,
    (a.minutes >= 900) AS meets_min_900,
    ROUND((a.ga_total * 100.0 / NULLIF(a.team_goals_for, 0))::numeric, 2) AS ga_share_of_team_goals_pct,
    ROUND((a.goals * 90.0 / NULLIF(a.minutes, 0))::numeric, 3) AS goals_p90,
    ROUND((a.assists * 90.0 / NULLIF(a.minutes, 0))::numeric, 3) AS assists_p90,
    ROUND((a.ga_total * 90.0 / NULLIF(a.minutes, 0))::numeric, 3) AS ga_p90,
    ROUND((a.xg * 90.0 / NULLIF(a.minutes, 0))::numeric, 3) AS xg_p90,
    ROUND((a.npxg * 90.0 / NULLIF(a.minutes, 0))::numeric, 3) AS npxg_p90,
    ROUND((a.xa * 90.0 / NULLIF(a.minutes, 0))::numeric, 3) AS xa_p90,
    ROUND((a.xag * 90.0 / NULLIF(a.minutes, 0))::numeric, 3) AS xag_p90,
    ROUND((a.xg_chain * 90.0 / NULLIF(a.minutes, 0))::numeric, 3) AS xg_chain_p90,
    ROUND((a.xg_buildup * 90.0 / NULLIF(a.minutes, 0))::numeric, 3) AS xg_buildup_p90,
    ROUND((a.xt_total * 90.0 / NULLIF(a.minutes, 0))::numeric, 4) AS xt_p90,
    ROUND((a.vaep_total * 90.0 / NULLIF(a.minutes, 0))::numeric, 4) AS vaep_p90,
    ROUND((a.vaep_offensive * 90.0 / NULLIF(a.minutes, 0))::numeric, 4) AS vaep_off_p90,
    ROUND((a.vaep_defensive * 90.0 / NULLIF(a.minutes, 0))::numeric, 4) AS vaep_def_p90,
    ROUND((a.pv_total * 90.0 / NULLIF(a.minutes, 0))::numeric, 4) AS pv_p90,
    ROUND((a.progressive_passes * 90.0 / NULLIF(a.minutes, 0))::numeric, 2) AS prog_passes_p90,
    ROUND((a.line_breaking_passes * 90.0 / NULLIF(a.minutes, 0))::numeric, 2) AS line_breaking_passes_p90,
    ROUND((a.progressive_carries * 90.0 / NULLIF(a.minutes, 0))::numeric, 2) AS prog_carries_p90,
    ROUND((a.passes_into_box * 90.0 / NULLIF(a.minutes, 0))::numeric, 2) AS passes_into_box_p90,
    ROUND((a.key_passes * 90.0 / NULLIF(a.minutes, 0))::numeric, 2) AS key_passes_p90,
    ROUND((a.sca * 90.0 / NULLIF(a.minutes, 0))::numeric, 2) AS sca_p90,
    ROUND((a.gca * 90.0 / NULLIF(a.minutes, 0))::numeric, 2) AS gca_p90,
    ROUND((a.shots_total * 90.0 / NULLIF(a.minutes, 0))::numeric, 2) AS shots_p90,
    ROUND((a.take_ons_won * 90.0 / NULLIF(a.minutes, 0))::numeric, 2) AS take_ons_won_p90,
    ROUND((a.tackles * 90.0 / NULLIF(a.minutes, 0))::numeric, 2) AS tackles_p90,
    ROUND((a.interceptions * 90.0 / NULLIF(a.minutes, 0))::numeric, 2) AS interceptions_p90
FROM agg a;

-- =========================================================================
-- 6. G+A leader dependency (Question I)
-- =========================================================================

CREATE VIEW vw_team_ga_dependency AS
WITH ranked AS (
    SELECT
        season,
        team_id,
        team_name,
        is_lech_poznan,
        player_name,
        goals,
        assists,
        ga_total,
        team_goals_for,
        ROW_NUMBER() OVER (PARTITION BY season, team_id ORDER BY ga_total DESC, goals DESC, minutes DESC) AS rn_ga,
        SUM(goals) OVER (PARTITION BY season, team_id) AS team_player_goals,
        SUM(ga_total) OVER (PARTITION BY season, team_id) AS team_total_ga,
        COUNT(*) FILTER (WHERE goals > 0) OVER (PARTITION BY season, team_id) AS scorers_count
    FROM vw_player_season_per90
)
SELECT
    season,
    team_id,
    team_name,
    is_lech_poznan,
    MAX(team_goals_for) AS team_goals_for,
    MAX(team_total_ga) AS team_total_ga,
    MAX(scorers_count) AS scorers_count,
    MAX(player_name) FILTER (WHERE rn_ga = 1) AS leader_name,
    MAX(goals) FILTER (WHERE rn_ga = 1) AS leader_goals,
    MAX(assists) FILTER (WHERE rn_ga = 1) AS leader_assists,
    MAX(ga_total) FILTER (WHERE rn_ga = 1) AS leader_ga,
    COALESCE(SUM(ga_total) FILTER (WHERE rn_ga <= 2), 0) AS top2_ga,
    ROUND((MAX(ga_total) FILTER (WHERE rn_ga = 1) * 100.0 / NULLIF(MAX(team_goals_for), 0))::numeric, 2) AS leader_ga_vs_team_goals_pct,
    ROUND((MAX(goals) FILTER (WHERE rn_ga = 1) * 100.0 / NULLIF(MAX(team_goals_for), 0))::numeric, 2) AS leader_goal_share_pct,
    ROUND((MAX(ga_total) FILTER (WHERE rn_ga = 1) * 100.0 / NULLIF(MAX(team_total_ga), 0))::numeric, 2) AS leader_share_of_team_ga_pct,
    ROUND((COALESCE(SUM(ga_total) FILTER (WHERE rn_ga <= 2), 0) * 100.0 / NULLIF(MAX(team_total_ga), 0))::numeric, 2) AS top2_share_of_team_ga_pct
FROM ranked
GROUP BY season, team_id, team_name, is_lech_poznan;

-- =========================================================================
-- 7. Opponent tier & calendar rest summaries (Question J)
-- =========================================================================

CREATE VIEW vw_opponent_tier_summary AS
SELECT
    season,
    team_id,
    team_name,
    is_lech_poznan,
    opp_strength_tier,
    COUNT(*) AS matches,
    ROUND(AVG(points)::numeric, 3) AS ppg,
    ROUND(AVG(xpts)::numeric, 3) AS xpts_per_game,
    ROUND(AVG(goals_for)::numeric, 3) AS gf_per_game,
    ROUND(AVG(goals_against)::numeric, 3) AS ga_per_game,
    ROUND(AVG(xg)::numeric, 3) AS xg_per_game,
    ROUND(AVG(xga)::numeric, 3) AS xga_per_game,
    ROUND(AVG(xg_diff)::numeric, 3) AS xg_diff_per_game,
    ROUND(AVG(possession_pct_std)::numeric, 2) AS possession_avg
FROM vw_team_match_analytics
GROUP BY season, team_id, team_name, is_lech_poznan, opp_strength_tier;

CREATE VIEW vw_opponent_calendar_summary AS
SELECT
    season,
    team_id,
    team_name,
    is_lech_poznan,
    rest_bucket,
    COUNT(*) AS matches,
    ROUND(AVG(points)::numeric, 3) AS ppg,
    ROUND(AVG(xpts)::numeric, 3) AS xpts_per_game,
    ROUND(AVG(goals_for)::numeric, 3) AS gf_per_game,
    ROUND(AVG(goals_against)::numeric, 3) AS ga_per_game,
    ROUND(AVG(xg)::numeric, 3) AS xg_per_game,
    ROUND(AVG(xga)::numeric, 3) AS xga_per_game,
    ROUND(AVG(ppda)::numeric, 3) AS ppda_avg
FROM vw_team_match_analytics
GROUP BY season, team_id, team_name, is_lech_poznan, rest_bucket;

-- =========================================================================
-- 8. Shot map view on 105x68 m pitch (Question D)
-- =========================================================================

DROP VIEW IF EXISTS vw_shots_map CASCADE;

CREATE VIEW vw_shots_map AS
SELECT
    s.match_id,
    s.shot_id,
    m.season,
    m.round_number,
    m.match_date,
    s.team_id,
    tm.name AS team_name,
    (tm.name = 'Lech Poznań') AS is_lech_poznan,
    opp.name AS opponent_name,
    (s.team_id = m.home_team_id) AS is_home,
    s.player_id,
    p.name AS player_name,
    s.keeper_id,
    kp.name AS keeper_name,
    s.period,
    s.minute,
    s.minute_added,
    s.x,
    s.y,
    ROUND(SQRT(POWER(105.0 - s.x::double precision, 2) + POWER(34.0 - s.y::double precision, 2))::numeric, 2) AS distance_to_goal_m,
    s.xg,
    s.xgot,
    s.event_type,
    (s.event_type = 'Goal') AS is_goal,
    s.is_on_target,
    s.is_inside_box,
    s.is_blocked,
    s.is_own_goal,
    s.is_saved_off_line,
    s.shot_type,
    s.situation,
    s.blocked_x,
    s.blocked_y,
    s.goal_crossed_y,
    s.goal_crossed_z
FROM fact_shots s
JOIN dim_matches m ON m.match_id = s.match_id
JOIN dim_teams tm ON tm.team_id = s.team_id
JOIN dim_teams opp ON opp.team_id = CASE WHEN s.team_id = m.home_team_id THEN m.away_team_id ELSE m.home_team_id END
JOIN dim_players p ON p.player_id = s.player_id
LEFT JOIN dim_players kp ON kp.player_id = s.keeper_id;

-- =========================================================================
-- 9. Bonus: FirstHalf vs SecondHalf comparison
-- =========================================================================

DROP VIEW IF EXISTS vw_team_half_comparison CASCADE;

CREATE VIEW vw_team_half_comparison AS
WITH half_goals AS (
    SELECT
        match_id,
        period,
        CASE WHEN is_own_goal THEN opponent_team_id ELSE scoring_team_id END AS credited_team_id,
        COUNT(*) AS goals
    FROM (
        SELECT
            s.match_id,
            s.period,
            s.team_id AS scoring_team_id,
            CASE WHEN s.team_id = m.home_team_id THEN m.away_team_id ELSE m.home_team_id END AS opponent_team_id,
            s.is_own_goal
        FROM fact_shots s
        JOIN dim_matches m ON m.match_id = s.match_id
        WHERE s.event_type = 'Goal'
    ) g
    GROUP BY match_id, period, CASE WHEN is_own_goal THEN opponent_team_id ELSE scoring_team_id END
)
SELECT
    m.season,
    h.team_id,
    tm.name AS team_name,
    (tm.name = 'Lech Poznań') AS is_lech_poznan,
    h.period,
    COUNT(*) AS halves,
    ROUND(AVG(COALESCE(hg.goals, 0))::numeric, 3) AS gf_per_half,
    ROUND(AVG(h.xg)::numeric, 3) AS xg_per_half,
    ROUND(AVG(h.shots_total)::numeric, 2) AS shots_per_half,
    ROUND(AVG(h.shots_on_target)::numeric, 2) AS sot_per_half,
    ROUND(AVG(h.big_chances)::numeric, 2) AS big_chances_per_half,
    ROUND(AVG(h.possession_pct)::numeric, 2) AS possession_avg,
    ROUND(AVG(h.corners)::numeric, 2) AS corners_per_half,
    ROUND(AVG(h.fouls)::numeric, 2) AS fouls_per_half
FROM fact_team_match_half_stats h
JOIN dim_matches m ON m.match_id = h.match_id
JOIN dim_teams tm ON tm.team_id = h.team_id
LEFT JOIN half_goals hg
  ON hg.match_id = h.match_id AND hg.period = h.period AND hg.credited_team_id = h.team_id
GROUP BY m.season, h.team_id, tm.name, h.period;

-- =========================================================================
-- 10. Bonus: Clean pass network edges (self-loops removed)
-- =========================================================================

DROP VIEW IF EXISTS vw_pass_network_clean CASCADE;

CREATE VIEW vw_pass_network_clean AS
SELECT
    e.match_id,
    m.season,
    m.match_date,
    e.team_id,
    tm.name AS team_name,
    (tm.name = 'Lech Poznań') AS is_lech_poznan,
    e.window_kind,
    nf.window_until_sec,
    nf.team_centralization,
    e.from_player_id,
    pf.name AS from_player_name,
    nf.avg_x AS from_x,
    nf.avg_y AS from_y,
    e.to_player_id,
    pt.name AS to_player_name,
    nt.avg_x AS to_x,
    nt.avg_y AS to_y,
    e.passes
FROM fact_pass_network_edges e
JOIN dim_matches m ON m.match_id = e.match_id
JOIN dim_teams tm ON tm.team_id = e.team_id
JOIN dim_players pf ON pf.player_id = e.from_player_id
JOIN dim_players pt ON pt.player_id = e.to_player_id
LEFT JOIN fact_pass_network_nodes nf
  ON nf.match_id = e.match_id AND nf.team_id = e.team_id
 AND nf.player_id = e.from_player_id AND nf.window_kind = e.window_kind
LEFT JOIN fact_pass_network_nodes nt
  ON nt.match_id = e.match_id AND nt.team_id = e.team_id
 AND nt.player_id = e.to_player_id AND nt.window_kind = e.window_kind
WHERE e.from_player_id <> e.to_player_id;

-- =========================================================================
-- 11. Bonus: Team season heatmap grid (16x12, acting_ltr)
-- =========================================================================

DROP VIEW IF EXISTS vw_heatmap_summary CASCADE;

CREATE VIEW vw_heatmap_summary AS
WITH grid_agg AS (
    SELECT
        m.season,
        h.team_id,
        tm.name AS team_name,
        (tm.name = 'Lech Poznań') AS is_lech_poznan,
        h.frame,
        h.cell_x,
        h.cell_y,
        SUM(h.actions) AS total_actions
    FROM fact_team_heatmaps h
    JOIN dim_matches m ON m.match_id = h.match_id
    JOIN dim_teams tm ON tm.team_id = h.team_id
    GROUP BY m.season, h.team_id, tm.name, h.frame, h.cell_x, h.cell_y
)
SELECT
    *,
    ROUND((total_actions * 100.0 / NULLIF(SUM(total_actions) OVER (PARTITION BY season, team_id), 0))::numeric, 3) AS action_share_pct
FROM grid_agg;

COMMIT;
