# Słownik danych — `lech-poznan-analytics` (`db/schema.sql`)

Szybki przegląd wszystkich tabel modelu gwiazdy (PostgreSQL 16). Oczywiste pola są zgrupowane krótko, a pola powtarzające się między tabelami opisano tylko raz.

## Złote zasady i pułapki PitchAPI (zapamiętaj te 7 rzeczy)
1. **`NULL` ≠ `0`:** brak modelu lub pusty mianownik zapisujemy jako `NULL`, nigdy `DEFAULT 0`. Flaga `has_advanced_analytics` odróżnia brak oceny (`ANALYTICS_UNAVAILABLE`) od prawdziwego zera.
2. **Nie sumuj `adv_passes` + `crosses`:** `adv_passes` już zawiera dośrodkowania (`crosses`).
3. **`key_passes` == `creation.chances_created`:** to ta sama liczba pod dwiema nazwami — w tabelach `advanced` przechowujemy ją raz jako `key_passes`.
4. **Różnica SCA:** `SUM(player.sca) = team.sca - team.sca_foul_drawn` (zawodnikom nie przypisuje się `foul_drawn`).
5. **`xag` ≠ `xa`:** `xa` pochodzi ze standardowych statystyk `/players`, a `xag` z `/advanced/players` to xG strzałów wykreowanych podaniami zawodnika. `xg_buildup <= xg_chain` (buildup odejmuje akcję kończącą).
6. **Klucz strzału (`s_*`):** unikalny tylko w obrębie jednego meczu → `fact_shots` ma złożony klucz `(match_id, shot_id)`.
7. **Drobnostki wykryte na realnych danych Ekstraklasy:**
   - W `/stats` klucz posiadania ma literówkę **`BallPossesion`** (jedno `s`) → mapujemy na `possession_pct_std`; puste ciągi `""` (np. przy `yellow_cards`) mapujemy na `NULL`, nigdy `0`.
   - W `/advanced/network` występują realne **pętle własne (`from_player_id = to_player_id`, 410 w całym zbiorze)** — w bazie je zachowujemy, a w analizie grafowej filtrujemy `from <> to`.
   - W `/players` pojawia się pusty klucz `""` (`boolean`) — ETL go ignoruje.

---

## Wymiary

### `dim_teams`
`team_id` (PK), `name`, `image_url`, `updated_at` — słownik klubów Ekstraklasy i ich herbów.

### `dim_players`
`player_id` (PK), `name`, `position_id`, `image_url`, `updated_at` — słownik zawodników występujących w obu sezonach.

### `dim_matches`
Metadane każdego meczu (`match_id` PK): liga, `season` (`YYYY/YYYY`), kolejka (`round_name` / `round_number`), `match_date`, `kickoff_utc`, `status`, gospodarz/gość (`home_team_id`, `away_team_id`), wynik (`score_home`, `score_away`), `has_playoff`, `referee` (bywa `NULL`), `stadium` oraz informacje taktyczne ze składów (`home_formation`, `away_formation`, `home_coach`, `away_coach`, `lineup_confirmed`).

---

## Fakty

### `fact_team_match_stats` (PK: `match_id, team_id`)
Jeden wiersz na drużynę w meczu (2 wiersze na mecz). Zawiera wynik (`goals_for`, `goals_against`, `points`), `is_home`, `opponent_team_id` i `formation`.
- **Standard (`/stats`, `period='All'`):** `possession_pct_std`, `xg`, `xg_non_penalty`, `xg_on_target`, `xg_open_play`, `xg_set_play`, strzały (`shots_*`, `big_chances*`), podania/połowy/wrzuty/stałe fragmenty (`passes_std`, `accurate_passes*`, `own_half_passes`, `opposition_half_passes`, `accurate_crosses*`, `long_balls_accurate*`, `touches_opp_box`, `player_throws`, `corners`, `offsides`), dyscyplina (`fouls`, `yellow_cards`, `red_cards`), pojedynki i dryblingi (`duels_won_std`, `ground_duels_won*`, `aerials_won*`, `dribbles_succeeded*`) oraz obrona (`tackles_std`, `interceptions_std`, `clearances_std`, `shot_blocks`, `keeper_saves`). Pola z sufiksem `_pct` są w skali `0–100`.
- **Pola wyliczone przez ETL:** `xga` i `xga_non_penalty` — nie istnieją w API wprost; pochodzą z wiersza przeciwnika w tym samym meczu.
- **Advanced (`/advanced`, wszystko `NULL` gdy brak oceny):**
  - `has_advanced_analytics`, `actions` — dostępność modelu i łączna liczba akcji.
  - Modele wartości posiadania: `xt_total` (Expected Threat), `vaep_*` (total/offensive/defensive), `pv_*` (possession value).
  - Podania i progresja: `adv_passes`, `adv_pass_accuracy`, `progressive_passes`, `progressive_pass_distance` (w metrach), `passes_into_box`, `key_passes`, `adv_assists`, `through_balls`, `crosses`, `switches`.
  - Prowadzenia i pojedynki 1v1: `carries`, `carry_distance`, `progressive_carries`, `progressive_carry_distance`, `carries_into_final_third`, `carries_into_box`, `take_ons`, `take_ons_won`, `miscontrols`, `dispossessed`.
  - Kreacja: `sca` / `gca` (akcje prowadzące do strzału / gola), `second_assists`, rozbicie `sca_*` (`pass_live`, `pass_dead`, `take_on`, `shot`, `foul_drawn`, `defensive`), `xag`.
  - Pressing i obrona: standardowe liczniki + `ppda` (im niższe, tym wyższy pressing), `opponent_passes`, `defensive_actions`, `challenges`, `avg_defensive_action_x` (m), `high_turnovers`, `counterpress_regains_5s`, `ball_recovery_time` (s).
  - Terytorium i tempo: `possession_pct_adv`, `field_tilt` (% podań w tercji ataku), `final_third_entries`, `box_entries`, `avg_action_x` (m), `passes_per_sequence`, `sequence_time` (s), `direct_speed` (m/s), `buildup_attacks`, `direct_attacks`.

### `fact_team_match_half_stats` (PK: `match_id, team_id, period`)
Ten sam komplet pól standardowych (`/stats`) co w `fact_team_match_stats`, ale w rozbiciu na `FirstHalf` i `SecondHalf`.

### `fact_player_match_stats` (PK: `match_id, player_id`)
Jeden wiersz na zawodnika w meczu (również rezerwowi z `/players`).
- **Kontekst składu (`/lineups`):** `is_starter`, `is_captain`, `shirt_number`, `position_id`, `lineup_pitch_x` / `lineup_pitch_y` (znormalizowane `0–1`, pozycja startowa na schemacie).
- **Standard (`/players`):** pełny box-score — minuty, gole/asysty/samobóje, `xg`/`xg_non_penalty`/`xa`/`xg_and_xa`/`xgot_variant`, strzały (`shots_*`, `shot_accuracy_*`), kreacja/błędy (`big_chances_*`, `chances_created_std`, `fantasy_assists`, `penalties_won`, `missed_penalties`, `conceded_penalties`, `errors_led_to_goal`, `errors_led_to_shot`), podania i kontakty (pary `made/attempted`, w tym `line_breaking_passes_std`), pojedynki/obrona (w tym `last_man_tackles`, `clearances_off_line`, `headed_clearances`, `dribbled_past`, `recoveries_std`) oraz statystyki bramkarskie (`xgot_faced`, `goals_prevented`, `goals_conceded`, `saves*`, `saved_penalties`, `keeper_diving_saves`, `keeper_high_claims`, `keeper_sweeper_std`, `punches`).
- **Advanced (`/advanced/players`):** te same bloki `possession_value`, `passing`, `carrying`, `creation` (bez `sca_foul_drawn`, dodatkowo z `xg_chain` i `xg_buildup`) i `defending` co w tabeli drużynowej.
- **Bramkarz (advanced, tylko podstawowi GK):** `gk_claims`, `gk_claims_won`, `gk_claim_rate`, `gk_sweeper_actions`, `gk_distributions`, `gk_launches`, `gk_launch_pct`, `gk_avg_pass_length` (m), `gk_distribution_accuracy`.

### `fact_player_half_stats` (PK: `match_id, player_id, period`)
Ten sam komplet pól standardowych co w `fact_player_match_stats`, ale w rozbiciu na `FirstHalf` i `SecondHalf` (`/players/halves`).

### `fact_shots` (PK: `match_id, shot_id`)
Każdy strzał na boisku `105×68` m: `period`, `team_id`, `player_id`, `keeper_id` (często `NULL`), `minute`, `minute_added`, `x`/`y` (m), `xg`, `xgot`, `event_type` (np. `Goal`, `AttemptSaved`, `Miss`, `Post`), `shot_type` (`RightFoot`/`LeftFoot`/`Header`/`OtherBodyParts`), `situation` (`RegularPlay`, `FromCorner`, `SetPiece`, `FastBreak`, `FreeKick`, `ThrowInSetPiece`, `IndividualPlay`, `Penalty`), flagi `is_on_target`/`is_inside_box`/`is_blocked`/`is_own_goal`/`is_saved_off_line`, współrzędne bloku (`blocked_x`, `blocked_y`) i przecięcia linii bramkowej (`goal_crossed_y`, `goal_crossed_z`).

### `fact_events` (PK: `match_id, event_seq`)
Zdarzenia meczowe z `/events` (`goal`, `yellowcard`, `redcard`, `substitution` — `event_seq` to kolejność w JSON-ie, bo API nie zwraca `event_id`). Pola: `period`, `minute`, `minute_added`, `team_id`, `player_id`, `sub_in_player_id` (tylko dla zmian), `score_home`/`score_away` (dla goli), `is_own_goal`, `is_penalty`.

### `fact_pass_network_nodes` (PK: `match_id, team_id, player_id, window_kind`)
Średnia pozycja podań (`avg_x`, `avg_y` w m na `105×68`), `passes`, `passes_received`, centralność sieci (`degree`, `strength`, `betweenness`, `clustering`), `team_centralization` oraz okno pomiaru (`window_kind`, `window_until_sec` — `first_substitution` dla 934/936 drużyn, `full_match` dla 2).

### `fact_pass_network_edges` (PK: `match_id, team_id, from_player_id, to_player_id, window_kind`)
Skierowane krawędzie `from_player_id -> to_player_id` z liczbą podań `passes`. Uwaga: zawiera realne pętle własne (`from = to`).

### `fact_team_heatmaps` & `fact_player_heatmaps`
Rzadka siatka `16×12` (`cell_x` `0..15`, `cell_y` `0..11`, puste komórki nie są zapisywane) z liczbą `actions`. Domyślna orientacja `frame='acting_ltr'` oznacza, że `cell_x = 0` to zawsze własna bramka, a `cell_x = 15` bramka rywala (co pozwala porównywać mecze domowe i wyjazdowe). `side` to `home` lub `away`.

---

## Znane anomalie źródłowe (Data caveats z 468 meczów Ekstraklasy)
- **7 rekordów `Unknown (<id>)` w `dim_players`:** występują wyłącznie w `fact_events` (`0` wierszy w `fact_player_match_stats` i `fact_shots`). 6 to bezimienne żółte kartki (sztab/ławka), a `p_3g5SiT` to wspólne ID po stronie PitchAPI dla 5 goli/samobójów i 2 kartek w 90' bez nazwiska.
- **83 puste `yellow_cards` (`""`) w `/stats`:** mapowane na `NULL` (nigdy `0`). W 4 z tych przypadków w `/events` było faktycznie 1–2 żółte kartki — dlatego w widokach analitycznych kartki bierzemy z `fact_events`.
- **7 uzupełnionych `minutes_played`:** w `/players` brakowało minut dla 7 aktywnych rezerwowych (17–94 min), ale były obecne w `/advanced/players` → `src/etl.py` wykonuje bezpieczny backfill (`COALESCE`).
- **`stats.xg` vs `SUM(shots.xg)`:** średnia różnica bezwzględna `0.0322`, maks. `0.5800` (`m_1VgAIj`, Cracovia `1.43` vs `2.01`) — wynik nieaddytywnego łączenia szybkich dobitek w tej samej akcji w oficjalnym modelu `xG`.
- **Pozostałe drobne rozbieżności po stronie API:**
  - `SUM(player.sca)` vs `team.sca - team.sca_foul_drawn`: 3 różnice na 936 wierszy (`m_4dDi0b`, `m_47AlxF`, `m_2r3lXN`),
  - liczba goli w `/events` vs wynik: 4 mecze (`fact_shots` z `event_type='Goal'` oraz `player.goals + opponent own_goals` zgadzają się w **100%**),
  - `stats.shots_total` vs `COUNT(fact_shots)`: 5 meczów (`±1` strzał),
  - `adv_actions` vs suma komórek `heatmaps`: 8 drużyn (`±1..16` akcji),
  - `fact_pass_network_edges`: 410 pętli własnych (`from_player_id = to_player_id`, odfiltrowane w `vw_pass_network_clean`).
