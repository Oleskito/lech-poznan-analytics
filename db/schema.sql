-- Lech Poznan Analytics - Full Star Schema (PostgreSQL 16)
-- Based on PitchAPI SDK v0.1.8 models and profiling of real Ekstraklasa payloads.
--
-- Critical PitchAPI invariants:
--   1. NULL NEVER means 0 (empty denominator or unavailable model / endpoint).
--      No nullable metric column has DEFAULT 0.
--   2. passing.passes already includes passing.crosses; never sum them.
--   3. creation.chances_created == passing.key_passes; stored once as key_passes.
--   4. SUM(player.sca) = team.sca - team.sca_foul_drawn.
--   5. Shot IDs (s_*) are unique only within a match -> composite PK (match_id, shot_id).
--   6. API typo: stats.json uses "BallPossesion" (single 's'); mapped cleanly to possession_pct_std.
--   7. advanced_network edges contain real self-loops (from_player_id == to_player_id);
--      no CHECK blocks them — filter in SQL views when computing graph metrics.

BEGIN;

-- =========================================================================
-- Dimensions
-- =========================================================================

CREATE TABLE IF NOT EXISTS dim_teams (
    team_id     TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    image_url   TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (btrim(team_id) <> ''),
    CHECK (btrim(name) <> '')
);

CREATE TABLE IF NOT EXISTS dim_players (
    player_id       TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    position_id     SMALLINT,
    image_url       TEXT,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (btrim(player_id) <> ''),
    CHECK (btrim(name) <> '')
);

CREATE TABLE IF NOT EXISTS dim_matches (
    match_id            TEXT PRIMARY KEY,
    league_id           TEXT NOT NULL,
    league_name         TEXT NOT NULL,
    season              TEXT NOT NULL,
    round_name          TEXT,
    round_number        SMALLINT,
    match_date          DATE NOT NULL,
    kickoff_utc         TIMESTAMPTZ,
    status              TEXT NOT NULL,
    home_team_id        TEXT NOT NULL REFERENCES dim_teams (team_id),
    away_team_id        TEXT NOT NULL REFERENCES dim_teams (team_id),
    score_home          SMALLINT,
    score_away          SMALLINT,
    has_playoff         BOOLEAN NOT NULL DEFAULT FALSE,
    referee             TEXT,
    stadium             TEXT,
    home_formation      TEXT,
    away_formation      TEXT,
    home_coach          TEXT,
    away_coach          TEXT,
    lineup_confirmed    BOOLEAN,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (btrim(match_id) <> ''),
    CHECK (season ~ '^[0-9]{4}/[0-9]{4}$'),
    CHECK (home_team_id <> away_team_id),
    CHECK (score_home IS NULL OR score_home >= 0),
    CHECK (score_away IS NULL OR score_away >= 0),
    CHECK (round_number IS NULL OR round_number > 0)
);

CREATE INDEX IF NOT EXISTS idx_dim_matches_season_date
    ON dim_matches (season, match_date);
CREATE INDEX IF NOT EXISTS idx_dim_matches_home_team
    ON dim_matches (home_team_id);
CREATE INDEX IF NOT EXISTS idx_dim_matches_away_team
    ON dim_matches (away_team_id);

-- =========================================================================
-- Fact: Team-level full-match stats (2 rows per finished match)
-- Combines /stats (period='All'), derived opponent xGA, and /advanced
-- =========================================================================

CREATE TABLE IF NOT EXISTS fact_team_match_stats (
    match_id                    TEXT NOT NULL REFERENCES dim_matches (match_id) ON DELETE CASCADE,
    team_id                     TEXT NOT NULL REFERENCES dim_teams (team_id),
    opponent_team_id            TEXT NOT NULL REFERENCES dim_teams (team_id),
    is_home                     BOOLEAN NOT NULL,
    formation                   TEXT,

    -- Match outcome (NULL if unfinished)
    goals_for                   SMALLINT,
    goals_against               SMALLINT,
    points                      SMALLINT,

    -- Standard match stats (from /stats, period='All')
    possession_pct_std          NUMERIC(5,2),   -- API key: BallPossesion
    xg                          NUMERIC(6,3),
    xg_non_penalty              NUMERIC(6,3),
    xg_on_target                NUMERIC(6,3),
    xg_open_play                NUMERIC(6,3),
    xg_set_play                 NUMERIC(6,3),
    xga                         NUMERIC(6,3),   -- derived from opponent.xg
    xga_non_penalty             NUMERIC(6,3),   -- derived from opponent.xg_non_penalty

    shots_total                 SMALLINT,
    shots_on_target             SMALLINT,
    shots_off_target            SMALLINT,
    shots_blocked               SMALLINT,
    shots_inside_box            SMALLINT,
    shots_outside_box           SMALLINT,
    shots_woodwork              SMALLINT,
    big_chances                 SMALLINT,
    big_chances_missed          SMALLINT,

    passes_std                  SMALLINT,
    accurate_passes_std         SMALLINT,
    accurate_passes_pct_std     NUMERIC(5,2),
    own_half_passes             SMALLINT,
    opposition_half_passes      SMALLINT,
    accurate_crosses            SMALLINT,
    accurate_crosses_pct        NUMERIC(5,2),
    long_balls_accurate         SMALLINT,
    long_balls_accurate_pct     NUMERIC(5,2),
    touches_opp_box             SMALLINT,
    player_throws               SMALLINT,
    corners                     SMALLINT,
    offsides                    SMALLINT,

    fouls                       SMALLINT,
    yellow_cards                SMALLINT,
    red_cards                   SMALLINT,

    duels_won_std               SMALLINT,
    ground_duels_won            SMALLINT,
    ground_duels_won_pct        NUMERIC(5,2),
    aerials_won_std             SMALLINT,
    aerials_won_pct             NUMERIC(5,2),
    dribbles_succeeded          SMALLINT,
    dribbles_succeeded_pct      NUMERIC(5,2),

    tackles_std                 SMALLINT,
    interceptions_std           SMALLINT,
    clearances_std              SMALLINT,
    shot_blocks                 SMALLINT,
    keeper_saves                SMALLINT,

    -- Advanced analytics (from /advanced; all NULL when ANALYTICS_UNAVAILABLE)
    has_advanced_analytics      BOOLEAN NOT NULL DEFAULT FALSE,
    actions                     INTEGER,
    xt_total                    NUMERIC(8,4),
    vaep_total                  NUMERIC(8,4),
    vaep_offensive              NUMERIC(8,4),
    vaep_defensive              NUMERIC(8,4),
    pv_total                    NUMERIC(8,4),
    pv_offensive                NUMERIC(8,4),
    pv_defensive                NUMERIC(8,4),

    -- Passing (adv_passes already includes crosses)
    adv_passes                  INTEGER,
    adv_pass_accuracy           NUMERIC(5,2),
    progressive_passes          INTEGER,
    progressive_pass_distance   NUMERIC(8,2),
    passes_into_box             INTEGER,
    key_passes                  INTEGER,        -- == creation.chances_created
    adv_assists                 INTEGER,
    through_balls               INTEGER,
    crosses                     INTEGER,
    switches                    INTEGER,

    -- Carrying
    carries                     INTEGER,
    carry_distance              NUMERIC(9,2),
    progressive_carries         INTEGER,
    progressive_carry_distance  NUMERIC(8,2),
    carries_into_final_third    INTEGER,
    carries_into_box            INTEGER,
    take_ons                    INTEGER,
    take_ons_won                INTEGER,
    miscontrols                 INTEGER,
    dispossessed                INTEGER,

    -- Creation (chances_created omitted; identical to key_passes)
    sca                         INTEGER,
    gca                         INTEGER,
    second_assists              INTEGER,
    sca_pass_live               INTEGER,
    sca_pass_dead               INTEGER,
    sca_take_on                 INTEGER,
    sca_shot                    INTEGER,
    sca_foul_drawn              INTEGER,
    sca_defensive               INTEGER,
    xag                         NUMERIC(6,4),

    -- Defending & pressing
    tackles                     INTEGER,
    interceptions               INTEGER,
    blocks                      INTEGER,
    clearances                  INTEGER,
    duels_won                   INTEGER,
    aerials                     INTEGER,
    aerials_won                 INTEGER,
    ppda                        NUMERIC(7,3),
    opponent_passes             INTEGER,
    defensive_actions           INTEGER,
    challenges                  INTEGER,
    avg_defensive_action_x      NUMERIC(6,2),
    high_turnovers              INTEGER,
    counterpress_regains_5s     INTEGER,
    ball_recovery_time          NUMERIC(7,2),

    -- Territory & tempo
    possession_pct_adv          NUMERIC(5,2),
    field_tilt                  NUMERIC(5,2),
    final_third_entries         INTEGER,
    box_entries                 INTEGER,
    avg_action_x                NUMERIC(6,2),
    passes_per_sequence         NUMERIC(6,2),
    sequence_time               NUMERIC(7,2),
    direct_speed                NUMERIC(6,2),
    buildup_attacks             INTEGER,
    direct_attacks              INTEGER,

    PRIMARY KEY (match_id, team_id),
    CHECK (team_id <> opponent_team_id),
    CHECK (points IS NULL OR points IN (0, 1, 3)),
    CHECK (goals_for IS NULL OR goals_for >= 0),
    CHECK (goals_against IS NULL OR goals_against >= 0),
    CHECK (possession_pct_std IS NULL OR possession_pct_std BETWEEN 0 AND 100),
    CHECK (possession_pct_adv IS NULL OR possession_pct_adv BETWEEN 0 AND 100),
    CHECK (field_tilt IS NULL OR field_tilt BETWEEN 0 AND 100),
    CHECK (adv_pass_accuracy IS NULL OR adv_pass_accuracy BETWEEN 0 AND 100),
    CHECK (accurate_passes_pct_std IS NULL OR accurate_passes_pct_std BETWEEN 0 AND 100),
    CHECK (accurate_crosses_pct IS NULL OR accurate_crosses_pct BETWEEN 0 AND 100),
    CHECK (long_balls_accurate_pct IS NULL OR long_balls_accurate_pct BETWEEN 0 AND 100),
    CHECK (ground_duels_won_pct IS NULL OR ground_duels_won_pct BETWEEN 0 AND 100),
    CHECK (aerials_won_pct IS NULL OR aerials_won_pct BETWEEN 0 AND 100),
    CHECK (dribbles_succeeded_pct IS NULL OR dribbles_succeeded_pct BETWEEN 0 AND 100),
    CHECK (xg IS NULL OR xg >= 0),
    CHECK (xga IS NULL OR xga >= 0),
    CHECK (adv_passes IS NULL OR crosses IS NULL OR adv_passes >= crosses),
    CHECK (ppda IS NULL OR ppda >= 0)
);

CREATE INDEX IF NOT EXISTS idx_fact_team_match_team
    ON fact_team_match_stats (team_id, match_id);
CREATE INDEX IF NOT EXISTS idx_fact_team_match_opp
    ON fact_team_match_stats (opponent_team_id);

COMMENT ON COLUMN fact_team_match_stats.adv_passes IS
    'Already includes crosses; never sum adv_passes + crosses.';
COMMENT ON COLUMN fact_team_match_stats.key_passes IS
    'Identical to PitchAPI creation.chances_created; stored once to prevent double counting.';
COMMENT ON COLUMN fact_team_match_stats.sca IS
    'Includes sca_foul_drawn; SUM(player.sca) = team.sca - team.sca_foul_drawn.';
COMMENT ON COLUMN fact_team_match_stats.xga IS
    'Derived by ETL from the opponent row''s expected_goals in the same match.';

-- =========================================================================
-- Fact: Team-level per-half stats (from /stats, periods FirstHalf/SecondHalf)
-- =========================================================================

CREATE TABLE IF NOT EXISTS fact_team_match_half_stats (
    match_id                    TEXT NOT NULL REFERENCES dim_matches (match_id) ON DELETE CASCADE,
    team_id                     TEXT NOT NULL REFERENCES dim_teams (team_id),
    period                      TEXT NOT NULL,

    possession_pct              NUMERIC(5,2),
    xg                          NUMERIC(6,3),
    xg_non_penalty              NUMERIC(6,3),
    xg_on_target                NUMERIC(6,3),
    xg_open_play                NUMERIC(6,3),
    xg_set_play                 NUMERIC(6,3),
    shots_total                 SMALLINT,
    shots_on_target             SMALLINT,
    shots_off_target            SMALLINT,
    shots_blocked               SMALLINT,
    shots_inside_box            SMALLINT,
    shots_outside_box           SMALLINT,
    shots_woodwork              SMALLINT,
    big_chances                 SMALLINT,
    big_chances_missed          SMALLINT,
    passes                      SMALLINT,
    accurate_passes             SMALLINT,
    accurate_passes_pct         NUMERIC(5,2),
    own_half_passes             SMALLINT,
    opposition_half_passes      SMALLINT,
    accurate_crosses            SMALLINT,
    accurate_crosses_pct        NUMERIC(5,2),
    long_balls_accurate         SMALLINT,
    long_balls_accurate_pct     NUMERIC(5,2),
    touches_opp_box             SMALLINT,
    player_throws               SMALLINT,
    corners                     SMALLINT,
    offsides                    SMALLINT,
    fouls                       SMALLINT,
    yellow_cards                SMALLINT,
    red_cards                   SMALLINT,
    duels_won                   SMALLINT,
    ground_duels_won            SMALLINT,
    ground_duels_won_pct        NUMERIC(5,2),
    aerials_won                 SMALLINT,
    aerials_won_pct             NUMERIC(5,2),
    dribbles_succeeded          SMALLINT,
    dribbles_succeeded_pct      NUMERIC(5,2),
    tackles                     SMALLINT,
    interceptions               SMALLINT,
    clearances                  SMALLINT,
    shot_blocks                 SMALLINT,
    keeper_saves                SMALLINT,

    PRIMARY KEY (match_id, team_id, period),
    CHECK (period IN ('FirstHalf', 'SecondHalf')),
    CHECK (possession_pct IS NULL OR possession_pct BETWEEN 0 AND 100),
    CHECK (xg IS NULL OR xg >= 0)
);

CREATE INDEX IF NOT EXISTS idx_fact_team_half_team
    ON fact_team_match_half_stats (team_id, match_id);

-- =========================================================================
-- Fact: Player stats per match (from /players + /lineups + LEFT JOIN /advanced/players)
-- =========================================================================

CREATE TABLE IF NOT EXISTS fact_player_match_stats (
    match_id                    TEXT NOT NULL REFERENCES dim_matches (match_id) ON DELETE CASCADE,
    player_id                   TEXT NOT NULL REFERENCES dim_players (player_id),
    team_id                     TEXT NOT NULL REFERENCES dim_teams (team_id),

    -- Lineup context
    is_starter                  BOOLEAN,
    is_captain                  BOOLEAN,
    shirt_number                TEXT,
    position_id                 SMALLINT,
    lineup_pitch_x              NUMERIC(5,4),
    lineup_pitch_y              NUMERIC(5,4),

    -- Standard box score (from /players; merged across groups by stable key)
    minutes_played              SMALLINT,
    goals                       SMALLINT,
    assists                     SMALLINT,
    own_goals                   SMALLINT,
    xg                          NUMERIC(6,3),
    xg_non_penalty              NUMERIC(6,3),
    xa                          NUMERIC(6,3),
    xg_and_xa                   NUMERIC(6,3),
    xgot_variant                NUMERIC(6,3),
    shots_total                 SMALLINT,
    shots_on_target             SMALLINT,
    shots_off_target            SMALLINT,
    shots_blocked               SMALLINT,
    shots_woodwork              SMALLINT,
    shot_accuracy_made          SMALLINT,
    shot_accuracy_total         SMALLINT,
    big_chances_created         SMALLINT,
    big_chances_missed          SMALLINT,
    chances_created_std         SMALLINT,
    penalties_won               SMALLINT,
    missed_penalties            SMALLINT,
    conceded_penalties          SMALLINT,
    errors_led_to_goal          SMALLINT,
    errors_led_to_shot          SMALLINT,
    fantasy_assists             SMALLINT,

    -- Passing & ball progression (standard /players)
    accurate_passes_std         SMALLINT,
    passes_attempted_std        SMALLINT,
    passes_into_final_third_std SMALLINT,
    line_breaking_passes_std    SMALLINT,
    accurate_crosses_std        SMALLINT,
    crosses_attempted_std       SMALLINT,
    crosses_std                 SMALLINT,
    long_balls_accurate_std     SMALLINT,
    long_balls_attempted_std    SMALLINT,
    corners_std                 SMALLINT,
    player_throws_std           SMALLINT,
    touches                     SMALLINT,
    touches_opp_box             SMALLINT,
    offsides                    SMALLINT,
    dispossessed_std            SMALLINT,

    -- Duels & defending (standard /players)
    dribbles_succeeded_std      SMALLINT,
    dribbles_attempted_std      SMALLINT,
    duels_won_std               SMALLINT,
    duels_lost_std              SMALLINT,
    ground_duels_won_std        SMALLINT,
    ground_duels_total_std      SMALLINT,
    aerials_won_std             SMALLINT,
    aerials_total_std           SMALLINT,
    fouls                       SMALLINT,
    was_fouled                  SMALLINT,
    tackles_std                 SMALLINT,
    last_man_tackles            SMALLINT,
    interceptions_std           SMALLINT,
    clearances_std              SMALLINT,
    headed_clearances           SMALLINT,
    clearances_off_line         SMALLINT,
    shot_blocks_std             SMALLINT,
    defensive_actions_std       SMALLINT,
    recoveries_std              SMALLINT,
    dribbled_past               SMALLINT,

    -- Goalkeeper (standard /players)
    xgot_faced                  NUMERIC(6,3),
    goals_prevented             NUMERIC(6,3),
    goals_conceded              SMALLINT,
    saves                       SMALLINT,
    saves_inside_box            SMALLINT,
    saved_penalties             SMALLINT,
    keeper_diving_saves         SMALLINT,
    keeper_high_claims          SMALLINT,
    keeper_sweeper_std          SMALLINT,
    punches                     SMALLINT,

    -- Advanced analytics (from /advanced/players; NULL if unavailable / unused sub)
    has_advanced_analytics      BOOLEAN NOT NULL DEFAULT FALSE,
    actions                     INTEGER,
    xt_total                    NUMERIC(8,4),
    vaep_total                  NUMERIC(8,4),
    vaep_offensive              NUMERIC(8,4),
    vaep_defensive              NUMERIC(8,4),
    pv_total                    NUMERIC(8,4),
    pv_offensive                NUMERIC(8,4),
    pv_defensive                NUMERIC(8,4),

    -- Passing (adv_passes already includes crosses)
    adv_passes                  INTEGER,
    adv_pass_accuracy           NUMERIC(5,2),
    progressive_passes          INTEGER,
    progressive_pass_distance   NUMERIC(8,2),
    passes_into_box             INTEGER,
    key_passes                  INTEGER,        -- == creation.chances_created
    adv_assists                 INTEGER,
    through_balls               INTEGER,
    crosses                     INTEGER,
    switches                    INTEGER,

    -- Carrying
    carries                     INTEGER,
    carry_distance              NUMERIC(9,2),
    progressive_carries         INTEGER,
    progressive_carry_distance  NUMERIC(8,2),
    carries_into_final_third    INTEGER,
    carries_into_box            INTEGER,
    take_ons                    INTEGER,
    take_ons_won                INTEGER,
    miscontrols                 INTEGER,
    dispossessed                INTEGER,

    -- Creation (player sca_breakdown excludes foul_drawn)
    sca                         INTEGER,
    gca                         INTEGER,
    second_assists              INTEGER,
    sca_pass_live               INTEGER,
    sca_pass_dead               INTEGER,
    sca_take_on                 INTEGER,
    sca_shot                    INTEGER,
    sca_defensive               INTEGER,
    xag                         NUMERIC(6,4),
    xg_chain                    NUMERIC(6,4),
    xg_buildup                  NUMERIC(6,4),

    -- Defending
    tackles                     INTEGER,
    interceptions               INTEGER,
    blocks                      INTEGER,
    clearances                  INTEGER,
    duels_won                   INTEGER,
    aerials                     INTEGER,
    aerials_won                 INTEGER,

    -- Goalkeeping (advanced, starting keepers only)
    gk_claims                   INTEGER,
    gk_claims_won               INTEGER,
    gk_claim_rate               NUMERIC(5,2),
    gk_sweeper_actions          INTEGER,
    gk_distributions            INTEGER,
    gk_launches                 INTEGER,
    gk_launch_pct               NUMERIC(5,2),
    gk_avg_pass_length          NUMERIC(6,2),
    gk_distribution_accuracy    NUMERIC(5,2),

    PRIMARY KEY (match_id, player_id),
    CHECK (minutes_played IS NULL OR minutes_played BETWEEN 0 AND 150),
    CHECK (lineup_pitch_x IS NULL OR lineup_pitch_x BETWEEN 0 AND 1),
    CHECK (lineup_pitch_y IS NULL OR lineup_pitch_y BETWEEN 0 AND 1),
    CHECK (adv_pass_accuracy IS NULL OR adv_pass_accuracy BETWEEN 0 AND 100),
    CHECK (gk_claim_rate IS NULL OR gk_claim_rate BETWEEN 0 AND 100),
    CHECK (gk_launch_pct IS NULL OR gk_launch_pct BETWEEN 0 AND 100),
    CHECK (gk_distribution_accuracy IS NULL OR gk_distribution_accuracy BETWEEN 0 AND 100),
    CHECK (adv_passes IS NULL OR crosses IS NULL OR adv_passes >= crosses),
    CHECK (xg_chain IS NULL OR xg_buildup IS NULL OR xg_buildup <= xg_chain + 0.001)
);

CREATE INDEX IF NOT EXISTS idx_fact_player_match_player
    ON fact_player_match_stats (player_id);
CREATE INDEX IF NOT EXISTS idx_fact_player_match_team
    ON fact_player_match_stats (team_id, match_id);

COMMENT ON COLUMN fact_player_match_stats.xag IS
    'xG of shots created by this player''s passes (not xA from standard stats).';
COMMENT ON COLUMN fact_player_match_stats.sca IS
    'Excludes foul_drawn; player sum per team is lower than team.sca by team.sca_foul_drawn.';

-- =========================================================================
-- Fact: Player per-half stats (from /players/halves)
-- =========================================================================

CREATE TABLE IF NOT EXISTS fact_player_half_stats (
    match_id                    TEXT NOT NULL REFERENCES dim_matches (match_id) ON DELETE CASCADE,
    player_id                   TEXT NOT NULL REFERENCES dim_players (player_id),
    team_id                     TEXT NOT NULL REFERENCES dim_teams (team_id),
    period                      TEXT NOT NULL,

    minutes_played              SMALLINT,
    goals                       SMALLINT,
    assists                     SMALLINT,
    own_goals                   SMALLINT,
    xg                          NUMERIC(6,3),
    xg_non_penalty              NUMERIC(6,3),
    xa                          NUMERIC(6,3),
    xg_and_xa                   NUMERIC(6,3),
    xgot_variant                NUMERIC(6,3),
    shots_total                 SMALLINT,
    shots_on_target             SMALLINT,
    shots_off_target            SMALLINT,
    shots_blocked               SMALLINT,
    shots_woodwork              SMALLINT,
    shot_accuracy_made          SMALLINT,
    shot_accuracy_total         SMALLINT,
    big_chances_created         SMALLINT,
    big_chances_missed          SMALLINT,
    chances_created             SMALLINT,
    penalties_won               SMALLINT,
    missed_penalties            SMALLINT,
    conceded_penalties          SMALLINT,
    errors_led_to_goal          SMALLINT,
    errors_led_to_shot          SMALLINT,
    fantasy_assists             SMALLINT,
    accurate_passes             SMALLINT,
    passes_attempted            SMALLINT,
    passes_into_final_third     SMALLINT,
    line_breaking_passes        SMALLINT,
    accurate_crosses            SMALLINT,
    crosses_attempted           SMALLINT,
    crosses                     SMALLINT,
    long_balls_accurate         SMALLINT,
    long_balls_attempted        SMALLINT,
    corners                     SMALLINT,
    player_throws               SMALLINT,
    touches                     SMALLINT,
    touches_opp_box             SMALLINT,
    offsides                    SMALLINT,
    dispossessed                SMALLINT,
    dribbles_succeeded          SMALLINT,
    dribbles_attempted          SMALLINT,
    duels_won                   SMALLINT,
    duels_lost                  SMALLINT,
    ground_duels_won            SMALLINT,
    ground_duels_total          SMALLINT,
    aerials_won                 SMALLINT,
    aerials_total               SMALLINT,
    fouls                       SMALLINT,
    was_fouled                  SMALLINT,
    tackles                     SMALLINT,
    last_man_tackles            SMALLINT,
    interceptions               SMALLINT,
    clearances                  SMALLINT,
    headed_clearances           SMALLINT,
    clearances_off_line         SMALLINT,
    shot_blocks                 SMALLINT,
    defensive_actions           SMALLINT,
    recoveries                  SMALLINT,
    dribbled_past               SMALLINT,
    xgot_faced                  NUMERIC(6,3),
    goals_prevented             NUMERIC(6,3),
    goals_conceded              SMALLINT,
    saves                       SMALLINT,
    saves_inside_box            SMALLINT,
    saved_penalties             SMALLINT,
    keeper_diving_saves         SMALLINT,
    keeper_high_claims          SMALLINT,
    keeper_sweeper              SMALLINT,
    punches                     SMALLINT,

    PRIMARY KEY (match_id, player_id, period),
    CHECK (period IN ('FirstHalf', 'SecondHalf'))
);

CREATE INDEX IF NOT EXISTS idx_fact_player_half_player
    ON fact_player_half_stats (player_id, match_id);

-- =========================================================================
-- Fact: Shots (105x68 m pitch; composite PK because s_* is match-scoped)
-- =========================================================================

CREATE TABLE IF NOT EXISTS fact_shots (
    match_id            TEXT NOT NULL REFERENCES dim_matches (match_id) ON DELETE CASCADE,
    shot_id             TEXT NOT NULL,
    period              TEXT NOT NULL,
    team_id             TEXT NOT NULL REFERENCES dim_teams (team_id),
    player_id           TEXT NOT NULL REFERENCES dim_players (player_id),
    keeper_id           TEXT REFERENCES dim_players (player_id),
    minute              SMALLINT NOT NULL,
    minute_added        SMALLINT,
    x                   NUMERIC(6,2) NOT NULL,
    y                   NUMERIC(6,2) NOT NULL,
    xg                  NUMERIC(6,4),
    xgot                NUMERIC(6,4),
    event_type          TEXT NOT NULL,
    shot_type           TEXT NOT NULL,
    situation           TEXT NOT NULL,
    is_on_target        BOOLEAN NOT NULL,
    is_inside_box       BOOLEAN NOT NULL,
    is_blocked          BOOLEAN NOT NULL DEFAULT FALSE,
    is_own_goal         BOOLEAN NOT NULL DEFAULT FALSE,
    is_saved_off_line   BOOLEAN NOT NULL DEFAULT FALSE,
    blocked_x           NUMERIC(6,2),
    blocked_y           NUMERIC(6,2),
    goal_crossed_y      NUMERIC(6,2),
    goal_crossed_z      NUMERIC(6,2),

    PRIMARY KEY (match_id, shot_id),
    CHECK (minute >= 0),
    CHECK (minute_added IS NULL OR minute_added >= 0),
    CHECK (x BETWEEN 0 AND 105),
    CHECK (y BETWEEN 0 AND 68),
    CHECK (blocked_x IS NULL OR blocked_x BETWEEN 0 AND 105),
    CHECK (blocked_y IS NULL OR blocked_y BETWEEN 0 AND 68),
    CHECK (xg IS NULL OR xg BETWEEN 0 AND 1),
    CHECK (xgot IS NULL OR xgot BETWEEN 0 AND 1)
);

CREATE INDEX IF NOT EXISTS idx_fact_shots_team
    ON fact_shots (team_id, match_id);
CREATE INDEX IF NOT EXISTS idx_fact_shots_player
    ON fact_shots (player_id);

-- =========================================================================
-- Fact: Match events (goals, cards, substitutions from /events)
-- =========================================================================

CREATE TABLE IF NOT EXISTS fact_events (
    match_id            TEXT NOT NULL REFERENCES dim_matches (match_id) ON DELETE CASCADE,
    event_seq           SMALLINT NOT NULL,
    period              TEXT NOT NULL,
    minute              SMALLINT NOT NULL,
    minute_added        SMALLINT NOT NULL DEFAULT 0,
    event_type          TEXT NOT NULL,
    team_id             TEXT REFERENCES dim_teams (team_id),
    player_id           TEXT REFERENCES dim_players (player_id),
    sub_in_player_id    TEXT REFERENCES dim_players (player_id),
    score_home          SMALLINT,
    score_away          SMALLINT,
    is_own_goal         BOOLEAN NOT NULL DEFAULT FALSE,
    is_penalty          BOOLEAN NOT NULL DEFAULT FALSE,

    PRIMARY KEY (match_id, event_seq),
    CHECK (event_seq > 0),
    CHECK (minute >= 0),
    CHECK (minute_added >= 0)
);

CREATE INDEX IF NOT EXISTS idx_fact_events_team_type
    ON fact_events (team_id, event_type);
CREATE INDEX IF NOT EXISTS idx_fact_events_player
    ON fact_events (player_id);

-- =========================================================================
-- Fact: Pass networks (from /advanced/network)
-- =========================================================================

CREATE TABLE IF NOT EXISTS fact_pass_network_nodes (
    match_id            TEXT NOT NULL REFERENCES dim_matches (match_id) ON DELETE CASCADE,
    team_id             TEXT NOT NULL REFERENCES dim_teams (team_id),
    player_id           TEXT NOT NULL REFERENCES dim_players (player_id),
    window_kind         TEXT NOT NULL,
    window_until_sec    NUMERIC(7,2),
    team_centralization NUMERIC(6,4),
    avg_x               NUMERIC(6,2),
    avg_y               NUMERIC(6,2),
    passes              INTEGER NOT NULL,
    passes_received     INTEGER NOT NULL,
    degree              INTEGER,
    strength            INTEGER,
    betweenness         NUMERIC(7,4),
    clustering          NUMERIC(7,4),

    PRIMARY KEY (match_id, team_id, player_id, window_kind),
    CHECK (passes >= 0),
    CHECK (passes_received >= 0),
    CHECK (avg_x IS NULL OR avg_x BETWEEN 0 AND 105),
    CHECK (avg_y IS NULL OR avg_y BETWEEN 0 AND 68)
);

CREATE TABLE IF NOT EXISTS fact_pass_network_edges (
    match_id            TEXT NOT NULL REFERENCES dim_matches (match_id) ON DELETE CASCADE,
    team_id             TEXT NOT NULL REFERENCES dim_teams (team_id),
    from_player_id      TEXT NOT NULL REFERENCES dim_players (player_id),
    to_player_id        TEXT NOT NULL REFERENCES dim_players (player_id),
    window_kind         TEXT NOT NULL,
    passes              INTEGER NOT NULL,

    PRIMARY KEY (match_id, team_id, from_player_id, to_player_id, window_kind),
    CHECK (passes > 0)
);

CREATE INDEX IF NOT EXISTS idx_pass_net_edges_team_match
    ON fact_pass_network_edges (team_id, match_id);

-- =========================================================================
-- Fact: Sparse 16x12 heatmaps (frame='acting_ltr' so players are comparable)
-- =========================================================================

CREATE TABLE IF NOT EXISTS fact_team_heatmaps (
    match_id            TEXT NOT NULL REFERENCES dim_matches (match_id) ON DELETE CASCADE,
    team_id             TEXT NOT NULL REFERENCES dim_teams (team_id),
    frame               TEXT NOT NULL,
    side                TEXT NOT NULL,
    cell_x              SMALLINT NOT NULL,
    cell_y              SMALLINT NOT NULL,
    actions             SMALLINT NOT NULL,

    PRIMARY KEY (match_id, team_id, cell_x, cell_y),
    CHECK (cell_x BETWEEN 0 AND 15),
    CHECK (cell_y BETWEEN 0 AND 11),
    CHECK (actions > 0),
    CHECK (side IN ('home', 'away'))
);

CREATE TABLE IF NOT EXISTS fact_player_heatmaps (
    match_id            TEXT NOT NULL REFERENCES dim_matches (match_id) ON DELETE CASCADE,
    player_id           TEXT NOT NULL REFERENCES dim_players (player_id),
    team_id             TEXT REFERENCES dim_teams (team_id),
    frame               TEXT NOT NULL,
    side                TEXT NOT NULL,
    cell_x              SMALLINT NOT NULL,
    cell_y              SMALLINT NOT NULL,
    actions             SMALLINT NOT NULL,

    PRIMARY KEY (match_id, player_id, cell_x, cell_y),
    CHECK (cell_x BETWEEN 0 AND 15),
    CHECK (cell_y BETWEEN 0 AND 11),
    CHECK (actions > 0),
    CHECK (side IN ('home', 'away'))
);

CREATE INDEX IF NOT EXISTS idx_fact_player_heatmaps_team
    ON fact_player_heatmaps (team_id, match_id);

COMMIT;
