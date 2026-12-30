import dataclasses
import json
from pathlib import Path
from dotenv import load_dotenv
from pitchapi import PitchAPI

load_dotenv(override=True)

with PitchAPI() as client:
    leagues_resp = client.leagues.list()
    # Podgląd pól obiektu LeaguesList (najpewniej zawiera .leagues)
    print("Pola LeaguesList:", list(vars(leagues_resp).keys()))

    leagues = getattr(leagues_resp, "leagues", None) or next(
        v for v in vars(leagues_resp).values() if isinstance(v, list)
    )
    ekstraklasa = next(
        l for l in leagues if "ekstraklasa" in l.name.lower()
    )
    print(f"Znaleziono: {ekstraklasa.name} -> ID: {ekstraklasa.id}")

    matches_resp = client.leagues.matches(
        ekstraklasa.id, season="2025/2026", status="all"
    )
    print("Pola odpowiedzi matches:", list(vars(matches_resp).keys()))

    matches = getattr(matches_resp, "matches", None) or next(
        v for v in vars(matches_resp).values() if isinstance(v, list)
    )
    print(f"Liczba meczów w 2025/2026: {len(matches)}")

    out_path = Path("data/raw/sample_matches_25_26.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(
            [dataclasses.asdict(m) for m in matches[:3]],
            f,
            indent=2,
            default=str,
            ensure_ascii=False,
        )
    print(f"Zapisano próbkę do {out_path}")
