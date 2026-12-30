# Lech Poznań Analytics — Ekstraklasa End-to-End Pipeline

End-to-end football analytics pipeline benchmarking **Lech Poznań** against the full Polish **Ekstraklasa** across two seasons (**2025/2026** full season: 306 matches; **2026/2027** ongoing: 162 finished / 144 upcoming matches).

Built with the official **PitchAPI** Python SDK, local idempotent JSON caching, bulk PostgreSQL 16 ETL, star-schema data modeling, analytical SQL views (including bivariate Poisson `xPts`, rolling 5-match form, and `per 90` profiles), **69 automated `pytest` checks**, an interactive **Streamlit + Plotly** preview dashboard, and a **Power BI Desktop** modeling & DAX guide.

---

## Architecture

```mermaid
flowchart LR
    API["PitchAPI v1 (Official SDK)"] -->|"src/extract.py (cache, retry 429, 404 sentinels)"| RAW["Local JSON Cache (data/raw/, 5,148 files)"]
    RAW -->|"src/etl.py (bulk upsert + DQ checks)"| PG["PostgreSQL 16 Star Schema (Docker, 127.0.0.1:5433)"]
    PG -->|"db/views.sql (Poisson xPts, rolling 5, per 90)"| VIEWS["12 Analytical SQL Views (vw_*)"]
    VIEWS --> ST["Streamlit + Plotly App (src/app.py)"]
    VIEWS --> PBI["Power BI Desktop (docs/powerbi_guide.md)"]
```

### Scale of the Loaded Dataset
- **468** finished matches (**21** clubs, **853** players) — **728,000+ rows** across 13 tables:
  - `fact_team_match_stats`: **936** | `fact_team_match_half_stats`: **1,872**
  - `fact_player_match_stats`: **20,234** | `fact_player_half_stats`: **24,358**
  - `fact_shots`: **13,306** | `fact_events`: **7,481**
  - `fact_pass_network_nodes`: **10,271** | `fact_pass_network_edges`: **64,043**
  - `fact_team_heatmaps`: **158,128** | `fact_player_heatmaps`: **417,206**
- **12 analytical SQL views** + **2 immutable SQL helper functions** (`fn_poisson_xpts`, `fn_position_group`).
- **69 passing tests** (`pytest`: 53 unit/smoke tests + 16 live PostgreSQL & view integration tests).

---

## Analytical Questions Covered (A–J)

| ID | Question | SQL View(s) |
|---|---|---|
| **A** | Actual points & goals vs `xG` / Poisson `xPts` | `vw_team_match_analytics`, `vw_team_season_summary` |
| **B** | Rolling 5-match form (`xG`, `xGA`, `PPG`, `xPts/m`) | `vw_team_match_analytics` |
| **C** | Player `per 90` profiles (`xT`, `VAEP`, prog. passes/carries, line-breaking passes, `SCA`, `xAG`, `xG Chain/Buildup`) | `vw_player_season_per90` |
| **D** | Shot maps on a `105×68 m` pitch with distance to goal | `vw_shots_map` |
| **E** | Formations & possession/pressing style | `vw_team_formations` |
| **F** | Home vs Away performance splits | `vw_team_home_away` |
| **G** | Lech Poznań vs Ekstraklasa league averages | `vw_team_season_summary` |
| **H** | `xG vs xGA` performance quadrant | `vw_team_season_summary` |
| **I** | G+A leader dependency & scorer breadth | `vw_team_ga_dependency` |
| **J** | Opponent strength tier (`Top 6`/`Mid 6`/`Bottom 6`) & calendar rest days | `vw_opponent_tier_summary`, `vw_opponent_calendar_summary` |
| **Bonus** | First vs Second half splits, pass networks (self-loops removed), `16×12` heatmaps (`acting_ltr`) | `vw_team_half_comparison`, `vw_pass_network_clean`, `vw_heatmap_summary` |

---

## Key Findings (Snapshot: 468 Matches)

- **Sustainable title win vs hot streak:**
  - **2025/2026:** Lech Poznań finished **#1 in both actual points (`60`) and Poisson `xPts` (`61.52`, `−1.52`)** — `62` GF vs `64.47` xG, `45` GA vs `40.83` xGA (`Dominant` quadrant, `57.6%` possession, `9.96` PPDA, `58.4%` field tilt).
  - **2026/2027 (after 18 rounds):** Lech leads the table (`40` pts, **#1**) while ranking **#2 on `xPts` (`31.57`, `+8.43` overperformance)**. The gap is sharpest **away from home**: `2.22` PPG vs `1.48` `xPts/match` (`1.58` xG vs `1.46` xGA).
- **Formation performance:** In `2025/2026`, `4-2-3-1` (`8` matches) produced **`2.50` PPG / `2.21` xG per match** vs `1.37` PPG / `1.90` xG in `4-4-2` (`19` matches). In `2026/2027`, Lech shifted primary usage to `4-2-3-1` (`10` matches, `2.10` PPG), while `4-4-2` bounced back to `2.50` PPG (`6` matches).
- **Standout `per 90` profiles (`2025/2026`, `≥ 900` min):**
  - **Ali Gholizadeh** (`MID`): `0.620` VAEP/90, `0.269` xT/90, `7.12` prog. passes/90, `3.01` prog. carries/90.
  - **Luis Palma** (`FWD`): `0.535` VAEP/90, `0.248` xT/90, `16` G+A.
  - **Joel Pereira** (`DEF`): `0.258` xT/90 and `8.12` prog. passes/90 from fullback.
- **G+A dependency:** Top contributors accounted for ~one-third of team goals in both campaigns — **Mikael Ishak** (`2025/2026`: `16G + 5A = 21`, `33.9%` of team goals, `18` different scorers) and **Pablo Rodríguez** (`2026/2027`: `6G + 8A = 14`, `33.3%`, `13` scorers).
- **League-wide `xPts` variance (`2025/2026`):** **Jagiellonia Białystok** overperformed most (`+11.70`: `56` pts vs `44.30` xPts), while **Cracovia** (`−8.70`: `42` vs `50.70`) and **Lechia Gdańsk** (`−8.45`: `43` vs `51.45`) suffered the largest negative swings.

---

## Quickstart (Windows PowerShell)

### 1. Environment & Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Add your real PITCHAPI_API_KEY to .env (UTF-8 without BOM)
```

### 2. Start PostgreSQL 16 (Docker)
Default host port is **`5433`** (`127.0.0.1:5433 -> 5432`) to avoid colliding with any local Windows PostgreSQL service on `5432`.
```powershell
docker compose up -d
```
`db/schema.sql` runs automatically on first volume initialization.

### 3. Extract Data (PitchAPI → Local JSON Cache)
```powershell
# Smoke test on 2 finished Lech Poznań matches
python src/extract.py --seasons 2025/2026 --team "Lech Poznań" --limit 2

# Full Ekstraklasa extraction (11 endpoints per match, skips cached files)
python src/extract.py --refresh-fixtures
```

### 4. Run ETL & Apply Analytical Views
```powershell
python src/etl.py
docker cp db/views.sql lech-analytics-postgres:/tmp/views.sql
docker exec lech-analytics-postgres psql -U lech_user -d lech_analytics -v ON_ERROR_STOP=1 -f /tmp/views.sql
```

### 5. Launch Interactive Dashboard (Streamlit + Plotly)
```powershell
streamlit run src/app.py --server.port 8502
```
Open `http://localhost:8502` — 4 tabs covering all A–J questions, shot maps, `16×12` heatmaps, and pass networks.

*(For Power BI Desktop, follow [docs/powerbi_guide.md](docs/powerbi_guide.md) — connects to `127.0.0.1:5433`, database `lech_analytics`, Import mode.)*

---

## Testing

```powershell
# Full suite (unit, smoke, live PostgreSQL integration & SQL view tests)
pytest -v

# Standalone ETL data-quality checks against PostgreSQL
python src/etl.py --dq-only
```
Current status: **69/69 tests passing**.

---

## Data Caveats & Engineering Decisions

Documented from profiling all **468** finished Ekstraklasa matches (full field reference in [docs/data_dictionary.md](docs/data_dictionary.md)):

- **`NULL` never means `0`:** Missing denominators, empty strings (`""`), or unavailable models are stored strictly as `NULL` (never `DEFAULT 0`). `has_advanced_analytics` flags distinguish unavailable endpoints from genuine zeros.
- **No double counting of overlapping metrics:** `passing.passes` already includes `passing.crosses`; `creation.chances_created` equals `passing.key_passes` (stored once as `key_passes`).
- **SCA attribution gap:** Player `sca_breakdown` omits `foul_drawn`, so `SUM(player.sca) = team.sca - team.sca_foul_drawn` (3 minor upstream mismatches out of 936 team-match rows: `m_4dDi0b`, `m_47AlxF`, `m_2r3lXN`).
- **Composite primary key for shots:** Shot IDs (`s_*`) are scoped per match, so `fact_shots` uses `(match_id, shot_id)`.
- **`stats.xg` vs `SUM(shots.xg)`:** Mean abs. diff is `0.0322` (max `0.5800` on `m_1VgAIj`), reflecting non-additive chaining of rapid rebound shots in official team `xG`.
- **Blank `yellow_cards` & event-sourced cards:** `/stats` returns `""` for `yellow_cards` on `83` team-match rows (`4` of which actually had `1–2` bookings in `/events`). Views source yellow/red cards directly from `fact_events`.
- **API typo & quirks:** `/stats` spells possession as `"BallPossesion"` (single `s`); `players.json` contains a blank key `""` (ignored); `advanced_network` edges include `410` real self-loops (preserved in raw table, filtered out in `vw_pass_network_clean`).
- **Missing player minutes backfill:** `7` active substitutes (`17–94` min) had `minutes_played = null` in `/players` while carrying exact minutes in `/advanced/players` — `src/etl.py` backfills only when standard minutes are `NULL`.
- **Unattributed `/events` records:** `7` `Unknown (<id>)` entries exist in `dim_players` strictly from unattributed `/events` rows (6 bench/staff yellow cards and PitchAPI's shared `p_3g5SiT` placeholder); `0` appear in `fact_player_match_stats` or `fact_shots`.
- **Goal reconciliation:** `fact_shots (event_type = 'Goal')` and `player.goals + opponent own_goals` match `dim_matches` scores **100%** across all 468 matches (`4` minor upstream omissions in `/events`).
- **Ongoing `2026/2027` season:** `momentum` endpoint returned 0 points on tested Ekstraklasa fixtures (opt-in via `--endpoints momentum`). Re-run `extract.py --refresh-fixtures` and `etl.py` as new matchdays finish.

---

## Repository Structure

```text
lech-poznan-analytics/
├── .streamlit/config.toml       # Lech Poznań theme (#003B8E)
├── db/
│   ├── schema.sql               # Star schema (3 dims + 10 facts, FK, CHECK, composite PK)
│   └── views.sql                # 2 SQL helper functions + 12 analytical views (vw_*)
├── docs/
│   ├── data_dictionary.md       # Concise schema reference & verified data caveats
│   └── powerbi_guide.md         # Power BI modeling, relationships, DAX & page layout
├── src/
│   ├── test_api.py              # Initial PitchAPI connection smoke test
│   ├── extract.py               # Cached, retry-aware extractor (11 endpoints)
│   ├── etl.py                   # Idempotent bulk ETL + run_dq_checks()
│   └── app.py                   # Interactive Streamlit + Plotly dashboard
├── tests/
│   ├── test_extract.py          # Unit tests for caching, filters, retries, aliases
│   ├── test_etl_unit.py         # Unit tests for parsing, null != 0, minutes backfill
│   ├── test_db_integration.py   # Live PostgreSQL schema & cross-table reconciliation
│   ├── test_views.py            # SQL views, Poisson xPts & position mapping tests
│   └── test_app_smoke.py        # Smoke tests for dashboard helpers & pitch geometry
├── docker-compose.yml           # PostgreSQL 16-alpine (127.0.0.1:5433)
├── requirements.txt             # Pinned Python dependencies
└── README.md
```

---

## Screenshots & Roadmap

- [x] API exploration, local JSON cache (`data/raw/`), and profiling across 468 matches
- [x] Dockerized PostgreSQL 16 star schema & idempotent ETL with DQ checks
- [x] Analytical SQL views (`A–J` + bonus halves/network/heatmaps) & 69 `pytest` tests
- [x] Interactive Streamlit + Plotly preview dashboard
- [ ] Power BI Desktop report (`.pbix`) & screenshots (follow [docs/powerbi_guide.md](docs/powerbi_guide.md))
- [ ] Refresh ongoing `2026/2027` season as remaining 144 fixtures complete

*Dashboard screenshots (Streamlit / Power BI) will be added once the `.pbix` report is finalized.*
