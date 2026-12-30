"""Interactive Streamlit + Plotly preview dashboard for lech-poznan-analytics.

Reads directly from PostgreSQL analytical views (db/views.sql) on 127.0.0.1:5433
(or overridden via POSTGRES_* env vars).

Run:
    streamlit run src/app.py
"""

from __future__ import annotations

import os
from urllib.parse import quote_plus

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv(override=True)

LECH_BLUE = "#003B8E"
LECH_LIGHT = "#3B82F6"
MUTED_GRAY = "#94A3B8"
DANGER_RED = "#DC2626"
SUCCESS_GREEN = "#16A34A"
AMBER = "#D97706"
DEFAULT_TEAM = "Lech Poznań"


def get_database_url() -> str:
    host = os.environ.get("POSTGRES_HOST", "127.0.0.1")
    port = os.environ.get("POSTGRES_PORT", "5433")
    db = os.environ.get("POSTGRES_DB", "lech_analytics")
    user = quote_plus(os.environ.get("POSTGRES_USER", "lech_user"))
    pw = quote_plus(os.environ.get("POSTGRES_PASSWORD", "lech_password"))
    return f"postgresql+psycopg2://{user}:{pw}@{host}:{port}/{db}"


@st.cache_resource
def get_engine():
    return create_engine(get_database_url(), pool_pre_ping=True)


@st.cache_data(ttl=300)
def query_df(sql: str, params: dict | None = None) -> pd.DataFrame:
    with get_engine().connect() as conn:
        return pd.read_sql(text(sql), conn, params=params or {})


def add_pitch_shapes(fig: go.Figure, *, half_pitch: bool = False) -> go.Figure:
    """Draw a standard 105x68 m football pitch using Plotly shapes."""
    x_min = 52.5 if half_pitch else 0.0
    line_cfg = dict(color="#475569", width=1.6)
    shapes = [
        # Outer boundary
        dict(type="rect", x0=x_min, y0=0, x1=105, y1=68, line=line_cfg, fillcolor="#F1F5F9", layer="below"),
        # Right penalty area (16.5 m) & 6-yard box (5.5 m)
        dict(type="rect", x0=88.5, y0=13.84, x1=105, y1=54.16, line=line_cfg, layer="below"),
        dict(type="rect", x0=99.5, y0=24.84, x1=105, y1=43.16, line=line_cfg, layer="below"),
        # Goal frame
        dict(type="rect", x0=105, y0=30.34, x1=106.5, y1=37.66, line=dict(color="#1E293B", width=2), layer="below"),
        # Right penalty spot
        dict(type="circle", x0=93.6, y0=33.6, x1=94.4, y1=34.4, fillcolor="#475569", line=line_cfg, layer="below"),
    ]
    if not half_pitch:
        shapes.extend([
            # Left penalty area & 6-yard box
            dict(type="rect", x0=0, y0=13.84, x1=16.5, y1=54.16, line=line_cfg, layer="below"),
            dict(type="rect", x0=0, y0=24.84, x1=5.5, y1=43.16, line=line_cfg, layer="below"),
            dict(type="rect", x0=-1.5, y0=30.34, x1=0, y1=37.66, line=dict(color="#1E293B", width=2), layer="below"),
            # Halfway line & center circle
            dict(type="line", x0=52.5, y0=0, x1=52.5, y1=68, line=line_cfg, layer="below"),
            dict(type="circle", x0=43.35, y0=24.85, x1=61.65, y1=43.15, line=line_cfg, layer="below"),
            dict(type="circle", x0=52.1, y0=33.6, x1=52.9, y1=34.4, fillcolor="#475569", line=line_cfg, layer="below"),
            dict(type="circle", x0=10.6, y0=33.6, x1=11.4, y1=34.4, fillcolor="#475569", line=line_cfg, layer="below"),
        ])

    fig.update_layout(
        shapes=shapes,
        xaxis=dict(range=[x_min - 2.0, 107.5], showgrid=False, zeroline=False, showticklabels=False, title=""),
        yaxis=dict(range=[-1.5, 69.5], showgrid=False, zeroline=False, showticklabels=False, title="", scaleanchor="x", scaleratio=1),
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=10, r=10, t=40, b=10),
    )
    return fig


def render_overview_tab(season: str, team_name: str) -> None:
    df = query_df(
        "SELECT * FROM vw_team_season_summary WHERE season = :season ORDER BY league_rank_pts, team_name",
        {"season": season},
    )
    if df.empty:
        st.warning("Brak danych dla wybranego sezonu.")
        return

    row = df[df["team_name"] == team_name].iloc[0]
    c1, c2, c3, c4, c5, c6 = st.columns(6)
    c1.metric("Miejsce (pkt / xPts)", f"#{int(row['league_rank_pts'])} / #{int(row['league_rank_xpts'])}")
    c2.metric("Punkty vs xPts", f"{int(row['points'])}", f"{row['pts_minus_xpts']:+.2f} vs xPts")
    c3.metric("Gole vs xG", f"{int(row['gf'])}", f"{row['gf_minus_xg']:+.2f} vs xG")
    c4.metric("Stracone vs xGA", f"{int(row['ga'])}", f"{row['xga_minus_ga']:+.2f} (plus = mniej straconych)")
    c5.metric("Posiadanie / Field Tilt", f"{row['possession_avg']:.1f}%", f"FT {row['field_tilt_avg']:.1f}%")
    c6.metric("Kwadrant xG/xGA", str(row["xg_xga_quadrant"]), f"PPDA {row['ppda_avg']:.2f}")

    left, right = st.columns([1.15, 1.0])
    with left:
        st.subheader("Kwadrant xG vs xGA na mecz (pytania G, H)")
        avg_xg = float(df["league_avg_xg_per_game"].iloc[0])
        avg_xga = float(df["league_avg_xga_per_game"].iloc[0])
        df_plot = df.copy()
        df_plot["highlight"] = df_plot["team_name"].apply(
            lambda t: team_name if t == team_name else "Pozostałe kluby"
        )
        fig = px.scatter(
            df_plot,
            x="xg_per_game",
            y="xga_per_game",
            text="team_name",
            color="highlight",
            size="points",
            color_discrete_map={team_name: LECH_BLUE, "Pozostałe kluby": MUTED_GRAY},
            hover_data=["points", "xpts", "ppg", "xg_xga_quadrant", "possession_avg", "ppda_avg"],
            labels={"xg_per_game": "xG / mecz (więcej = lepiej →)", "xga_per_game": "xGA / mecz (mniej = lepiej ↑)"},
        )
        fig.add_vline(x=avg_xg, line_dash="dash", line_color="#64748B", annotation_text=f"Śr. xG {avg_xg:.2f}")
        fig.add_hline(y=avg_xga, line_dash="dash", line_color="#64748B", annotation_text=f"Śr. xGA {avg_xga:.2f}")
        fig.update_yaxes(autorange="reversed")
        fig.update_traces(textposition="top center", textfont=dict(size=10))
        fig.update_layout(height=470, legend_title_text="", margin=dict(l=10, r=10, t=20, b=10))
        st.plotly_chart(fig, use_container_width=True)

    with right:
        st.subheader(f"{team_name} vs średnia Ekstraklasy")
        comp = pd.DataFrame({
            "Metryka": ["xG / mecz", "xGA / mecz", "Pkt / mecz", "Posiadanie %", "Field Tilt %", "PPDA (niżej = wyżej)"],
            team_name: [
                float(row["xg_per_game"]), float(row["xga_per_game"]), float(row["ppg"]),
                float(row["possession_avg"]), float(row["field_tilt_avg"]), float(row["ppda_avg"]),
            ],
            "Śr. ligi": [
                float(row["league_avg_xg_per_game"]), float(row["league_avg_xga_per_game"]),
                float(row["league_avg_ppg"]), float(row["league_avg_possession"]),
                float(row["league_avg_field_tilt"]), float(row["league_avg_ppda"]),
            ],
        })
        st.dataframe(comp, hide_index=True, use_container_width=True)

        st.subheader("Gole vs xG (różnica)")
        fig_bar = px.bar(
            df.sort_values("gf_minus_xg"),
            x="gf_minus_xg",
            y="team_name",
            orientation="h",
            color=df.sort_values("gf_minus_xg")["team_name"].eq(team_name).map({True: team_name, False: "Liga"}),
            color_discrete_map={team_name: LECH_BLUE, "Liga": MUTED_GRAY},
            labels={"gf_minus_xg": "Gole − xG", "team_name": ""},
        )
        fig_bar.update_layout(height=280, showlegend=False, margin=dict(l=10, r=10, t=10, b=10))
        st.plotly_chart(fig_bar, use_container_width=True)

    st.subheader(f"Tabela ligowa — {season} (punkty vs xPts, pytanie A)")
    cols = [
        "league_rank_pts", "league_rank_xpts", "team_name", "matches", "wins", "draws", "losses",
        "points", "xpts", "pts_minus_xpts", "gf", "ga", "xg", "xga", "xg_diff",
        "xg_xga_quadrant", "possession_avg", "ppda_avg", "field_tilt_avg",
    ]
    st.dataframe(
        df[cols].rename(columns={
            "league_rank_pts": "#", "league_rank_xpts": "#xPts", "team_name": "Drużyna",
            "matches": "M", "wins": "W", "draws": "R", "losses": "P",
            "points": "Pkt", "xpts": "xPts", "pts_minus_xpts": "Pkt−xPts",
            "gf": "GZ", "ga": "GS", "xg": "xG", "xga": "xGA", "xg_diff": "xGD",
            "xg_xga_quadrant": "Kwadrant", "possession_avg": "Pos.%",
            "ppda_avg": "PPDA", "field_tilt_avg": "FT%",
        }),
        hide_index=True,
        use_container_width=True,
    )


def render_form_tactics_tab(season: str, team_name: str) -> None:
    tm = query_df(
        """
        SELECT * FROM vw_team_match_analytics
        WHERE season = :season AND team_name = :team
        ORDER BY match_date, match_id
        """,
        {"season": season, "team": team_name},
    )
    if tm.empty:
        st.warning("Brak meczów dla wybranego filtra.")
        return

    tm["label"] = tm["round_number"].astype(str) + ". " + tm["opponent_name"].str.slice(0, 10)

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Forma krocząca z 5 meczów — xG vs xGA (pytanie B)")
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=tm["match_date"], y=tm["rolling_5_xg"], mode="lines+markers", name="Rolling 5 xG", line=dict(color=LECH_BLUE, width=2.6)))
        fig.add_trace(go.Scatter(x=tm["match_date"], y=tm["rolling_5_xga"], mode="lines+markers", name="Rolling 5 xGA", line=dict(color=DANGER_RED, width=2.6)))
        fig.add_trace(go.Bar(x=tm["match_date"], y=tm["goals_for"], name="Gole strzelone", marker_color="rgba(0,59,142,0.18)"))
        fig.update_layout(height=360, legend=dict(orientation="h", y=1.12), margin=dict(l=10, r=10, t=20, b=10))
        st.plotly_chart(fig, use_container_width=True)

    with c2:
        st.subheader("Punkty vs xPts — średnia krocząca z 5 meczów")
        fig2 = go.Figure()
        fig2.add_trace(go.Scatter(x=tm["match_date"], y=tm["rolling_5_ppg"], mode="lines+markers", name="Rolling 5 pkt/m", line=dict(color=SUCCESS_GREEN, width=2.6)))
        fig2.add_trace(go.Scatter(x=tm["match_date"], y=tm["rolling_5_xpts_pg"], mode="lines+markers", name="Rolling 5 xPts/m", line=dict(color=AMBER, width=2.6, dash="dash")))
        fig2.update_layout(height=360, legend=dict(orientation="h", y=1.12), yaxis_range=[0, 3.1], margin=dict(l=10, r=10, t=20, b=10))
        st.plotly_chart(fig2, use_container_width=True)

    ha = query_df(
        "SELECT * FROM vw_team_home_away WHERE season = :season AND team_name = :team ORDER BY is_home DESC",
        {"season": season, "team": team_name},
    )
    forms = query_df(
        "SELECT * FROM vw_team_formations WHERE season = :season AND team_name = :team ORDER BY matches DESC, ppg DESC",
        {"season": season, "team": team_name},
    )
    tiers = query_df(
        "SELECT * FROM vw_opponent_tier_summary WHERE season = :season AND team_name = :team ORDER BY opp_strength_tier",
        {"season": season, "team": team_name},
    )
    rest = query_df(
        "SELECT * FROM vw_opponent_calendar_summary WHERE season = :season AND team_name = :team",
        {"season": season, "team": team_name},
    )
    halves = query_df(
        "SELECT * FROM vw_team_half_comparison WHERE season = :season AND team_name = :team ORDER BY period",
        {"season": season, "team": team_name},
    )

    a, b, c = st.columns(3)
    with a:
        st.subheader("Dom vs Wyjazd (pytanie F)")
        ha_melt = ha.melt(id_vars="venue", value_vars=["ppg", "xpts_per_game", "xg_per_game", "xga_per_game"])
        fig_ha = px.bar(
            ha_melt, x="variable", y="value", color="venue", barmode="group",
            color_discrete_map={"Home": LECH_BLUE, "Away": "#64748B"},
            labels={"variable": "", "value": "Średnia / mecz", "venue": ""},
        )
        fig_ha.update_layout(height=300, margin=dict(l=10, r=10, t=10, b=10))
        st.plotly_chart(fig_ha, use_container_width=True)

    with b:
        st.subheader("Formacje i posiadanie (pytanie E)")
        st.dataframe(
            forms[["formation", "matches", "ppg", "xpts_per_game", "xg_per_game", "xga_per_game", "possession_avg"]],
            hide_index=True, use_container_width=True,
        )

    with c:
        st.subheader("1. vs 2. połowa (bonus)")
        st.dataframe(
            halves[["period", "halves", "gf_per_half", "xg_per_half", "shots_per_half", "sot_per_half", "possession_avg"]],
            hide_index=True, use_container_width=True,
        )

    d, e = st.columns(2)
    with d:
        st.subheader("Efekt siły rywala (pytanie J)")
        st.dataframe(
            tiers[["opp_strength_tier", "matches", "ppg", "xpts_per_game", "xg_per_game", "xga_per_game", "possession_avg"]],
            hide_index=True, use_container_width=True,
        )
    with e:
        st.subheader("Efekt kalendarza / odpoczynku (pytanie J)")
        st.dataframe(
            rest[["rest_bucket", "matches", "ppg", "xpts_per_game", "xg_per_game", "xga_per_game", "ppda_avg"]],
            hide_index=True, use_container_width=True,
        )

    st.subheader(f"Log meczowy — {team_name} ({season})")
    st.dataframe(
        tm[[
            "round_number", "match_date", "venue", "opponent_name", "result",
            "goals_for", "goals_against", "points", "xpts", "xg", "xga",
            "possession_pct_std", "field_tilt", "ppda", "formation",
            "days_since_prev_match", "opp_strength_tier",
        ]],
        hide_index=True, use_container_width=True,
    )


def render_players_tab(season: str, team_name: str, positions: list[str], min_filter: str) -> None:
    only_team = st.toggle(f"Pokaż tylko zawodników {team_name}", value=True)
    df = query_df(
        "SELECT * FROM vw_player_season_per90 WHERE season = :season",
        {"season": season},
    )
    if min_filter == "≥ 450 min (5 meczów)":
        df = df[df["meets_min_450"]]
    elif min_filter == "≥ 900 min (10 meczów)":
        df = df[df["meets_min_900"]]
    if positions:
        df = df[df["position_group"].isin(positions)]
    if only_team:
        df = df[df["team_name"] == team_name]

    st.subheader("Profil zawodników per 90 (pytanie C)")
    axis_opts = {
        "xT / 90": "xt_p90",
        "VAEP / 90": "vaep_p90",
        "Prog. podania / 90": "prog_passes_p90",
        "Prog. prowadzenia / 90": "prog_carries_p90",
        "SCA / 90": "sca_p90",
        "xG / 90": "xg_p90",
        "xAG / 90": "xag_p90",
        "xG Chain / 90": "xg_chain_p90",
        "xG Buildup / 90": "xg_buildup_p90",
        "Podania łamiące linie / 90": "line_breaking_passes_p90",
    }
    ax1, ax2 = st.columns(2)
    x_label = ax1.selectbox("Oś X", list(axis_opts.keys()), index=0)
    y_label = ax2.selectbox("Oś Y", list(axis_opts.keys()), index=1)

    plot_df = df.dropna(subset=[axis_opts[x_label], axis_opts[y_label]]).copy()
    if not plot_df.empty:
        plot_df["highlight"] = plot_df["team_name"].apply(lambda t: team_name if t == team_name else "Pozostali")
        fig = px.scatter(
            plot_df,
            x=axis_opts[x_label],
            y=axis_opts[y_label],
            color="highlight" if not only_team else "position_group",
            size="minutes",
            hover_name="player_name",
            hover_data=["team_name", "position_group", "minutes", "goals", "assists", "xg", "xag", "vaep_total"],
            text="player_name" if len(plot_df) <= 35 else None,
            color_discrete_map={team_name: LECH_BLUE, "Pozostali": MUTED_GRAY},
            labels={axis_opts[x_label]: x_label, axis_opts[y_label]: y_label},
        )
        if len(plot_df) <= 35:
            fig.update_traces(textposition="top center", textfont=dict(size=9))
        fig.update_layout(height=450, legend_title_text="", margin=dict(l=10, r=10, t=15, b=10))
        st.plotly_chart(fig, use_container_width=True)
    else:
        st.info("Brak zawodników spełniających wybrane filtry.")

    show_cols = [
        "player_name", "team_name", "position_group", "appearances", "starts", "minutes",
        "goals", "assists", "ga_total", "xg", "xa", "xag", "yellow_cards", "red_cards",
        "xt_p90", "vaep_p90", "prog_passes_p90", "prog_carries_p90", "line_breaking_passes_p90",
        "sca_p90", "gca_p90", "key_passes_p90", "xg_chain_p90", "xg_buildup_p90",
    ]
    st.dataframe(
        df[show_cols].sort_values("minutes", ascending=False),
        hide_index=True, use_container_width=True,
    )

    st.subheader("Zależność od lidera G+A w Ekstraklasie (pytanie I)")
    dep = query_df(
        "SELECT * FROM vw_team_ga_dependency WHERE season = :season ORDER BY leader_ga_vs_team_goals_pct DESC",
        {"season": season},
    )
    fig_dep = px.bar(
        dep,
        x="leader_ga_vs_team_goals_pct",
        y="team_name",
        orientation="h",
        text="leader_name",
        color=dep["team_name"].eq(team_name).map({True: team_name, False: "Liga"}),
        color_discrete_map={team_name: LECH_BLUE, "Liga": MUTED_GRAY},
        hover_data=["leader_goals", "leader_assists", "leader_ga", "team_goals_for", "scorers_count"],
        labels={"leader_ga_vs_team_goals_pct": "G+A lidera jako % goli drużyny", "team_name": ""},
    )
    fig_dep.update_layout(height=470, showlegend=False, margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(fig_dep, use_container_width=True)


def render_pitch_tab(season: str, team_name: str) -> None:
    st.subheader(f"Mapa strzałów 105×68 m — {team_name} ({season}, pytanie D)")
    shots = query_df(
        """
        SELECT * FROM vw_shots_map
        WHERE season = :season AND team_name = :team AND NOT is_own_goal
        ORDER BY match_date, minute
        """,
        {"season": season, "team": team_name},
    )
    f1, f2, f3 = st.columns(3)
    players = ["Wszyscy"] + sorted(shots["player_name"].dropna().unique().tolist())
    situations = ["Wszystkie"] + sorted(shots["situation"].dropna().unique().tolist())
    events = ["Wszystkie"] + sorted(shots["event_type"].dropna().unique().tolist())
    sel_player = f1.selectbox("Zawodnik", players)
    sel_sit = f2.selectbox("Sytuacja", situations)
    sel_ev = f3.selectbox("Wynik strzału", events)

    s_filt = shots.copy()
    if sel_player != "Wszyscy":
        s_filt = s_filt[s_filt["player_name"] == sel_player]
    if sel_sit != "Wszystkie":
        s_filt = s_filt[s_filt["situation"] == sel_sit]
    if sel_ev != "Wszystkie":
        s_filt = s_filt[s_filt["event_type"] == sel_ev]

    left, right = st.columns([1.25, 1.0])
    with left:
        color_map = {"Goal": SUCCESS_GREEN, "AttemptSaved": LECH_BLUE, "Post": AMBER, "Miss": "#94A3B8"}
        fig_sh = go.Figure()
        for ev, grp in s_filt.groupby("event_type"):
            fig_sh.add_trace(go.Scatter(
                x=grp["x"],
                y=grp["y"],
                mode="markers",
                name=f"{ev} ({len(grp)})",
                marker=dict(
                    size=(grp["xg"].fillna(0.05) * 42 + 6).clip(6, 36),
                    color=color_map.get(ev, "#475569"),
                    opacity=0.82,
                    line=dict(color="white", width=1),
                ),
                customdata=grp[["player_name", "opponent_name", "match_date", "minute", "xg", "shot_type", "situation"]],
                hovertemplate=(
                    "<b>%{customdata[0]}</b> (%{customdata[5]})<br>"
                    "vs %{customdata[1]} — %{customdata[2]} (%{customdata[3]}') <br>"
                    "xG: %{customdata[4]:.3f} | %{customdata[6]}<extra></extra>"
                ),
            ))
        add_pitch_shapes(fig_sh, half_pitch=True)
        fig_sh.update_layout(height=470, title=f"Strzały: {len(s_filt)} | Suma xG: {s_filt['xg'].sum():.2f} | Gole: {int(s_filt['is_goal'].sum())}")
        st.plotly_chart(fig_sh, use_container_width=True)

    with right:
        st.markdown("**Heatmapa akcji 16×12 (`acting_ltr`, atak w prawo →)**")
        hm = query_df(
            """
            SELECT cell_x, cell_y, total_actions, action_share_pct
            FROM vw_heatmap_summary
            WHERE season = :season AND team_name = :team
            """,
            {"season": season, "team": team_name},
        )
        if not hm.empty:
            grid = hm.pivot(index="cell_y", columns="cell_x", values="action_share_pct").fillna(0)
            fig_hm = px.imshow(
                grid,
                origin="lower",
                aspect="auto",
                color_continuous_scale="Blues",
                labels=dict(x="Strefa X (0=własna bramka, 15=rywal)", y="Strefa Y", color="% akcji"),
            )
            fig_hm.update_layout(height=440, margin=dict(l=10, r=10, t=20, b=10))
            st.plotly_chart(fig_hm, use_container_width=True)

    st.subheader(f"Sieć podań dla wybranego meczu — {team_name} (bez pętli własnych)")
    matches = query_df(
        """
        SELECT match_id, match_date, opponent_name, venue, goals_for, goals_against
        FROM vw_team_match_analytics
        WHERE season = :season AND team_name = :team
        ORDER BY match_date DESC
        """,
        {"season": season, "team": team_name},
    )
    if not matches.empty:
        matches["label"] = (
            matches["match_date"].astype(str)
            + " (" + matches["venue"] + ") vs "
            + matches["opponent_name"]
            + " " + matches["goals_for"].astype(str) + "-" + matches["goals_against"].astype(str)
        )
        sel_label = st.selectbox("Wybierz mecz", matches["label"].tolist())
        sel_mid = matches.loc[matches["label"] == sel_label, "match_id"].iloc[0]

        edges = query_df(
            """
            SELECT * FROM vw_pass_network_clean
            WHERE match_id = :mid AND team_name = :team
            """,
            {"mid": sel_mid, "team": team_name},
        )
        nodes = query_df(
            """
            SELECT n.*, p.name AS player_name
            FROM fact_pass_network_nodes n
            JOIN dim_players p ON p.player_id = n.player_id
            JOIN dim_teams t ON t.team_id = n.team_id
            WHERE n.match_id = :mid AND t.name = :team
            """,
            {"mid": sel_mid, "team": team_name},
        )
        if not edges.empty and not nodes.empty:
            min_passes = st.slider("Minimalna liczba podań na krawędzi", 1, 15, 3)
            e_filt = edges[edges["passes"] >= min_passes]
            fig_net = go.Figure()
            max_p = max(int(e_filt["passes"].max()), 1) if not e_filt.empty else 1
            for _, e in e_filt.iterrows():
                if pd.notna(e["from_x"]) and pd.notna(e["to_x"]):
                    fig_net.add_trace(go.Scatter(
                        x=[e["from_x"], e["to_x"]],
                        y=[e["from_y"], e["to_y"]],
                        mode="lines",
                        line=dict(color="rgba(0,59,142,0.35)", width=1 + 6 * (e["passes"] / max_p)),
                        hoverinfo="text",
                        text=f"{e['from_player_name']} → {e['to_player_name']}: {int(e['passes'])} podań",
                        showlegend=False,
                    ))
            n_plot = nodes.dropna(subset=["avg_x", "avg_y"])
            fig_net.add_trace(go.Scatter(
                x=n_plot["avg_x"],
                y=n_plot["avg_y"],
                mode="markers+text",
                text=n_plot["player_name"].apply(lambda s: s.split()[-1]),
                textposition="top center",
                marker=dict(
                    size=(n_plot["passes"] / max(n_plot["passes"].max(), 1) * 28 + 10),
                    color=LECH_BLUE,
                    line=dict(color="white", width=1.5),
                ),
                customdata=n_plot[["player_name", "passes", "passes_received", "betweenness"]],
                hovertemplate=(
                    "<b>%{customdata[0]}</b><br>"
                    "Podania: %{customdata[1]} | Odebrane: %{customdata[2]}<br>"
                    "Betweenness: %{customdata[3]:.3f}<extra></extra>"
                ),
                showlegend=False,
            ))
            add_pitch_shapes(fig_net, half_pitch=False)
            wk = nodes["window_kind"].iloc[0]
            cent = nodes["team_centralization"].iloc[0]
            fig_net.update_layout(
                height=460,
                title=f"Okno: {wk} | Centralizacja: {float(cent):.3f}" if pd.notna(cent) else f"Okno: {wk}",
            )
            st.plotly_chart(fig_net, use_container_width=True)


def main() -> None:
    st.set_page_config(
        page_title="Lech Poznań Analytics — Ekstraklasa",
        page_icon="⚽",
        layout="wide",
    )
    st.title("⚽ Lech Poznań Analytics — Ekstraklasa MVP")
    st.caption("Źródło: PitchAPI → PostgreSQL 16 (widoki `vw_*`) | Szybki podgląd lokalny przed Power BI")

    try:
        seasons_df = query_df("SELECT DISTINCT season FROM dim_matches ORDER BY season DESC")
    except Exception as exc:
        st.error(f"Nie mogę połączyć się z PostgreSQL (`127.0.0.1:5433`). Sprawdź `docker compose up -d`.\n\n{exc}")
        st.stop()

    with st.sidebar:
        st.header("Filtry")
        season = st.selectbox("Sezon", seasons_df["season"].tolist(), index=0)
        teams_in_season = query_df(
            "SELECT DISTINCT team_name FROM vw_team_season_summary WHERE season = :s ORDER BY team_name",
            {"s": season},
        )["team_name"].tolist()
        default_idx = teams_in_season.index(DEFAULT_TEAM) if DEFAULT_TEAM in teams_in_season else 0
        team_name = st.selectbox("Drużyna", teams_in_season, index=default_idx)
        st.divider()
        st.markdown("**Filtry zakładki Zawodnicy**")
        positions = st.multiselect("Pozycja", ["GK", "DEF", "MID", "FWD"], default=["GK", "DEF", "MID", "FWD"])
        min_filter = st.radio(
            "Próg minut",
            ["≥ 450 min (5 meczów)", "≥ 900 min (10 meczów)", "Wszyscy"],
            index=0,
        )
        st.divider()
        if st.button("Odśwież cache"):
            st.cache_data.clear()
            st.rerun()

    t1, t2, t3, t4 = st.tabs([
        "1. Przegląd i tabela (A, G, H)",
        "2. Forma, taktyka i kalendarz (B, E, F, J)",
        "3. Zawodnicy per 90 i lider G+A (C, I)",
        "4. Boisko 105×68 m (D + bonusy)",
    ])
    with t1:
        render_overview_tab(season, team_name)
    with t2:
        render_form_tactics_tab(season, team_name)
    with t3:
        render_players_tab(season, team_name, positions, min_filter)
    with t4:
        render_pitch_tab(season, team_name)


if __name__ == "__main__":
    main()
