# Przewodnik Power BI Desktop — `lech-poznan-analytics` (KM5 cz. 2)

Konkretna instrukcja krok po kroku: co zaimportować z PostgreSQL, jak ustawić czysty model gwiazdy, jakie miary DAX wkleić (bez błędu „średniej ze średnich”) oraz jak ułożyć 3 strony MVP (+ opcjonalną 4. stronę).

> **Ważne:** wszystkie liczby możesz na bieżąco porównywać z działającym lokalnie dashboardem referencyjnym Streamlit (`http://localhost:8502`).

---

## 1. Połączenie z PostgreSQL (`127.0.0.1:5433`)
1. Upewnij się, że kontener działa: `docker ps --filter name=lech-analytics-postgres` (jeśli nie: `docker compose up -d`).
2. W Power BI Desktop: **Get Data → Database → PostgreSQL database**.
   - **Server:** `127.0.0.1:5433` *(uwaga: port **`5433`**, nie `5432`, bo `5432` zajmuje lokalna usługa Windows `postgres`)*
   - **Database:** `lech_analytics`
   - **Data Connectivity mode:** `Import` (468 meczów to bardzo lekki zbiór — Import będzie błyskawiczny)
3. Poświadczenia (**Database** tab):
   - **User name:** `lech_user`
   - **Password:** `lech_password` *(lub wartość z Twojego `.env`)*
   - Jeśli Power BI ostrzeże o braku szyfrowania SSL dla lokalnego Dockera → kliknij **OK / Continue** (Encryption: off / allow unencrypted locally).

---

## 2. Które tabele i widoki zaimportować?

Nie importuj wszystkiego naraz (nie mieszaj widoków sezonowych z meczowymi w tym samym modelu!). Dla czystego modelu MVP zaznacz dokładnie **7 obiektów**:

| Grupa | Obiekt w PostgreSQL | Ziarno (1 wiersz =) | Do czego służy |
|---|---|---|---|
| **Wymiar** | `dim_teams` | 1 klub | główny slicer/filtr drużyny (21 klubów) |
| **Wymiar** | `dim_players` | 1 zawodnik | filtr zawodnika (853 graczy) |
| **Wymiar** | `dim_matches` | 1 mecz | kalendarz, sezon, kolejka, stadion, sędzia (468 meczów) |
| **Fakt** | `vw_team_match_analytics` | 1 drużyna × 1 mecz | KPI, `xPts`, rolling 5, dom/wyjazd, formacje, siła rywala, dni odpoczynku (936 wierszy) |
| **Fakt** | `vw_shots_map` | 1 strzał | mapa strzałów `105×68` m i konwersja xG (13 306 wierszy) |
| **Fakt (agregat)** | `vw_player_season_per90` | 1 sezon × 1 klub × 1 gracz | profil `per 90`, `position_group`, lider `G+A` (szybki start!) |
| **Fakt (agregat)** | `vw_team_ga_dependency` | 1 sezon × 1 klub | wykres zależności od lidera `G+A` (36 wierszy) |

*(Opcjonalnie, jeśli chcesz filtrować statystyki zawodników `per 90` dynamicznie po „Dom vs Wyjazd” albo „przeciw Top 6”: zamiast/obok `vw_player_season_per90` podepnij `fact_player_match_stats`.)*

---

## 3. Model danych i relacje (**Model view**)

Trzymaj wyłącznie relacje **`1 : *`**, kierunek filtrowania **`Single`** (unikaj *Many-to-Many* i *Both*!).

```text
dim_teams[team_id]    1 ──► * vw_team_match_analytics[team_id]
dim_teams[team_id]    1 ──► * vw_shots_map[team_id]
dim_teams[team_id]    1 ──► * vw_player_season_per90[team_id]
dim_teams[team_id]    1 ──► * vw_team_ga_dependency[team_id]

dim_players[player_id] 1 ──► * vw_shots_map[player_id]
dim_players[player_id] 1 ──► * vw_player_season_per90[player_id]

dim_matches[match_id] 1 ──► * vw_team_match_analytics[match_id]
dim_matches[match_id] 1 ──► * vw_shots_map[match_id]
```

**Dodatkowa mała tabela `dim_season`** (w Power BI: **Modeling → New table**) — pozwala jednym slicerem filtrować jednocześnie `dim_matches`, `vw_player_season_per90` i `vw_team_ga_dependency`:

```dax
dim_season =
DISTINCT (
    UNION (
        SELECTCOLUMNS ( dim_matches, "season", dim_matches[season] ),
        SELECTCOLUMNS ( vw_player_season_per90, "season", vw_player_season_per90[season] )
    )
)
```
Połącz `dim_season[season]` `1 : *` (`Single`) do: `dim_matches[season]`, `vw_player_season_per90[season]`, `vw_team_ga_dependency[season]`.

**Czego NIE robić:**
- Nie łącz `vw_team_match_analytics[opponent_team_id]` aktywną relacją do `dim_teams` (zostaw to jako kolumnę tekstową `opponent_name` albo dodaj nieaktywną relację).
- Nie rób `SUM`/`AVERAGE` z gotowych kolumn ilorazowych (`xg_p90`, `ppg`, `pts_minus_xpts`) — licz je miarami DAX poniżej!

---

## 4. Tabela miar DAX (`_Measures`)

Utwórz pustą tabelę **Enter Data → `_Measures`** i wklej poniższe miary (utrzymaj porządek w folderach *Display folder*):

### A. Wyniki, xG i xPts (`vw_team_match_analytics`)
```dax
Matches =
COUNTROWS ( vw_team_match_analytics )

Total Points =
SUM ( vw_team_match_analytics[points] )

Total xPts =
SUM ( vw_team_match_analytics[xpts] )

Pts vs xPts =
[Total Points] - [Total xPts]

PPG =
DIVIDE ( [Total Points], [Matches] )

xPts per Match =
DIVIDE ( [Total xPts], [Matches] )

Total GF =
SUM ( vw_team_match_analytics[goals_for] )

Total GA =
SUM ( vw_team_match_analytics[goals_against] )

Total xG =
SUM ( vw_team_match_analytics[xg] )

Total xGA =
SUM ( vw_team_match_analytics[xga] )

xG per Match =
DIVIDE ( [Total xG], [Matches] )

xGA per Match =
DIVIDE ( [Total xGA], [Matches] )

xG Diff per Match =
[xG per Match] - [xGA per Match]

GF minus xG =
[Total GF] - [Total xG]

xGA minus GA =
[Total xGA] - [Total GA]

Avg Possession % =
AVERAGE ( vw_team_match_analytics[possession_pct_std] )

Avg Field Tilt % =
AVERAGE ( vw_team_match_analytics[field_tilt] )

Avg PPDA =
AVERAGE ( vw_team_match_analytics[ppda] )
```

### B. Benchmark ligowy (ignoruje filtr wybranej drużyny!)
```dax
League Avg xG per Match =
CALCULATE (
    [xG per Match],
    REMOVEFILTERS ( dim_teams )
)

League Avg xGA per Match =
CALCULATE (
    [xGA per Match],
    REMOVEFILTERS ( dim_teams )
)

League Avg PPG =
CALCULATE (
    [PPG],
    REMOVEFILTERS ( dim_teams )
)

League Avg Possession % =
CALCULATE (
    [Avg Possession %],
    REMOVEFILTERS ( dim_teams )
)

xG vs League Avg =
[xG per Match] - [League Avg xG per Match]

xGA vs League Avg =
[xGA per Match] - [League Avg xGA per Match]
```

### C. Zawodnicy `per 90` (`vw_player_season_per90`)
*(Użyj `DIVIDE` i `SUM` — dzięki temu miary są 100% poprawne także po filtrze pozycji/drużyny/progu minut!)*
```dax
Player Minutes =
SUM ( vw_player_season_per90[minutes] )

Player G+A =
SUM ( vw_player_season_per90[ga_total] )

Player xG p90 =
DIVIDE ( SUM ( vw_player_season_per90[xg] ), [Player Minutes] ) * 90

Player npxG p90 =
DIVIDE ( SUM ( vw_player_season_per90[npxg] ), [Player Minutes] ) * 90

Player xAG p90 =
DIVIDE ( SUM ( vw_player_season_per90[xag] ), [Player Minutes] ) * 90

Player xT p90 =
DIVIDE ( SUM ( vw_player_season_per90[xt_total] ), [Player Minutes] ) * 90

Player VAEP p90 =
DIVIDE ( SUM ( vw_player_season_per90[vaep_total] ), [Player Minutes] ) * 90

Player Prog Passes p90 =
DIVIDE ( SUM ( vw_player_season_per90[progressive_passes] ), [Player Minutes] ) * 90

Player Prog Carries p90 =
DIVIDE ( SUM ( vw_player_season_per90[progressive_carries] ), [Player Minutes] ) * 90

Player SCA p90 =
DIVIDE ( SUM ( vw_player_season_per90[sca] ), [Player Minutes] ) * 90

Player Line-Breaking Passes p90 =
DIVIDE ( SUM ( vw_player_season_per90[line_breaking_passes] ), [Player Minutes] ) * 90
```

### D. Strzały (`vw_shots_map`)
```dax
Shots (excl. OG) =
CALCULATE (
    COUNTROWS ( vw_shots_map ),
    vw_shots_map[is_own_goal] = FALSE ()
)

Shot Goals =
CALCULATE (
    [Shots (excl. OG)],
    vw_shots_map[is_goal] = TRUE ()
)

Shot Conversion % =
DIVIDE ( [Shot Goals], [Shots (excl. OG)] )

Avg xG per Shot =
CALCULATE (
    AVERAGE ( vw_shots_map[xg] ),
    vw_shots_map[is_own_goal] = FALSE ()
)
```

### E. Kolor wyróżnienia Lecha (formatowanie warunkowe!)
```dax
Team Highlight Color =
IF ( SELECTEDVALUE ( dim_teams[name] ) = "Lech Poznań", "#003B8E", "#94A3B8" )
```

---

## 5. Szkic stron raportu (paleta: `#003B8E` Lech, `#94A3B8` liga, `#16A34A` plus, `#DC2626` minus)

### Strona 1 — **Lech Overview & League Benchmark** *(MVP: pytania A, G, H)*
- **Slicery na górze:** `dim_season[season]` (np. `2025/2026` / `2026/2027`).
- **Karty KPI** (filtr strony/wizuala: `dim_teams[name] = "Lech Poznań"`): `Total Points`, `Total xPts`, `Pts vs xPts`, `Total GF` / `GF minus xG`, `Avg Possession %`, `Avg PPDA`.
- **Scatter (Kwadrant `xG vs xGA`):** oś X = `xG per Match`, oś Y = `xGA per Match` (**odwrócona oś Y** — im wyżej, tym lepsza obrona!), *Values* = `dim_teams[name]`, *Constant lines* = `[League Avg xG per Match]` i `[League Avg xGA per Match]`, kolor = `[Team Highlight Color]`.
- **Tabela ligowa:** `dim_teams[name]`, `Matches`, `Total Points`, `Total xPts`, `Pts vs xPts` (formatowanie warunkowe zielony/czerwony), `Total GF`, `Total GA`, `Total xG`, `Total xGA`, `Avg Possession %`, `Avg PPDA`.

### Strona 2 — **Form, Venue & Tactics** *(MVP: pytania B, E, F, J)*
- **Filtr:** `dim_teams[name]` (domyślnie `Lech Poznań`) + `dim_season[season]`.
- **Line chart (Forma krocząca z 5 meczów):** oś X = `vw_team_match_analytics[match_date]`, wartości = `rolling_5_xg` vs `rolling_5_xga` (drugi wykres obok: `rolling_5_ppg` vs `rolling_5_xpts_pg`).
- **Clustered bar (Dom vs Wyjazd):** `venue` na osi, wartości = `PPG`, `xPts per Match`, `xG per Match`, `xGA per Match`.
- **Tabela Formacji:** `formation`, `Matches`, `PPG`, `xG per Match`, `xGA per Match`, `Avg Possession %`.
- **2 małe tabele (Kalendarz i Siła rywala):** `rest_bucket` oraz `opp_strength_tier` × `Matches`, `PPG`, `xG per Match`, `xGA per Match`.

### Strona 3 — **Players per 90 & Shot Map** *(MVP: pytania C, D, I)*
- **Slicery:** `position_group` (`GK`/`DEF`/`MID`/`FWD`), `meets_min_450` / `meets_min_900` (`TRUE`).
- **Scatter `per 90`:** oś X = `[Player xT p90]`, oś Y = `[Player VAEP p90]`, *Size* = `[Player Minutes]`, *Details* = `dim_players[name]` (obok drugi scatter lub tabela z `Prog Passes p90`, `Prog Carries p90`, `SCA p90`, `xAG p90`, `yellow_cards`, `red_cards`).
- **Bar chart (Zależność od lidera `G+A`):** `vw_team_ga_dependency[team_name]` × `leader_ga_vs_team_goals_pct` (w tooltipie `leader_name`, `leader_goals`, `leader_assists`, `scorers_count`).
- **Mapa strzałów (prosta natywna opcja):** Scatter `x` (`52.5..105`) vs `y` (`0..68`), *Size* = `xg`, *Legend* = `event_type`, w tle obrazek połowy boiska `105×68` m (*Plot area background → Fit*).

### Strona 4 *(v1.5 — opcjonalna)* — **Lech vs Opponent / League**
- Slicer z wyborem dowolnego rywala + porównanie KPI obok siebie (Lech vs Wybrany klub vs Średnia Ekstraklasy) oraz tabela `vw_team_half_comparison` (1. vs 2. połowa) i `vw_heatmap_summary` (Matrix `cell_y × cell_x` z formatowaniem warunkowym koloru `action_share_pct`).

---

## 6. Checklista weryfikacji liczb (zanim zrobisz zrzuty do KM6!)
Porównaj swoje Power BI z naszym podglądem `http://localhost:8502` (stan obecny bazy):
- **`2025/2026`, Lech Poznań:** `34` mecze | `60` pkt | `61.52` xPts | `62` GZ / `64.47` xG | `45` GS / `40.83` xGA | lider `G+A`: **Mikael Ishak** (`21`).
- **`2026/2027`, Lech Poznań:** `18` meczów | `40` pkt | `31.57` xPts | `42` GZ / `34.76` xG | `20` GS / `22.94` xGA | lider `G+A`: **Pablo Rodríguez** (`14`).
- **Liczba strzałów (wszystkie kluby, bez samobójów):** zgadza się z `vw_shots_map`.
- **Uwaga na `Data caveats`:** przy publikacji wyników dopisz krótką notkę z [data_dictionary.md](data_dictionary.md) (m.in. `NULL ≠ 0`, `yellow_cards` brane z `fact_events`, różnica `stats.xg` vs `SUM(shots.xg)`).
