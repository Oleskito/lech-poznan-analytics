"""Extract Ekstraklasa data from PitchAPI into a local JSON cache.

Usage examples:
    # Smoke test on 2 finished Lech Poznan matches from 2025/2026:
    python src/extract.py --seasons 2025/2026 --team "Lech" --limit 2

    # Full league extraction for both MVP seasons:
    python src/extract.py

    # Refresh fixtures list for ongoing season and retry previously unavailable analytics:
    python src/extract.py --refresh-fixtures --retry-unavailable
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from dotenv import load_dotenv
from pitchapi import PitchAPI
from pitchapi.errors import (
    APIConnectionError,
    AuthError,
    InvalidParameterError,
    NotFoundError,
    PitchAPIError,
    PlanUpgradeRequiredError,
    RateLimitError,
    ServerError,
)
from pitchapi.models.league import LeagueSummary

DEFAULT_SEASONS = ("2025/2026", "2026/2027")
RAW_DIR = Path("data/raw")
UNAVAILABLE_CODES = frozenset({"ANALYTICS_UNAVAILABLE", "HALVES_UNAVAILABLE"})

# Endpoint registry: name -> callable taking (client, match_id)
ENDPOINT_FETCHERS: dict[str, Callable[[PitchAPI, str], Any]] = {
    "match": lambda c, mid: c.matches.get(mid),
    "stats": lambda c, mid: c.matches.stats(mid),
    "shots": lambda c, mid: c.matches.shots(mid),
    "lineups": lambda c, mid: c.matches.lineups(mid),
    "players": lambda c, mid: c.matches.players(mid),
    "events": lambda c, mid: c.matches.events(mid),
    "players_halves": lambda c, mid: c.matches.players_halves(mid),
    "advanced": lambda c, mid: c.matches.advanced(mid),
    "advanced_players": lambda c, mid: c.matches.advanced_players(mid),
    "advanced_network": lambda c, mid: c.matches.advanced_network(mid),
    "heatmaps": lambda c, mid: c.matches.heatmaps(mid, frame="acting_ltr"),
    # Optional (empty on tested Ekstraklasa matches); opt in via --endpoints momentum
    "momentum": lambda c, mid: c.matches.momentum(mid),
}
DEFAULT_ENDPOINTS = (
    "match",
    "stats",
    "shots",
    "lineups",
    "players",
    "events",
    "players_halves",
    "advanced",
    "advanced_players",
    "advanced_network",
    "heatmaps",
)

logger = logging.getLogger("extract")


def to_json_compatible(obj: Any) -> Any:
    """Recursively convert SDK dataclasses into JSON-serializable structures.

    Respects ``field(metadata={"json": ...})`` so aliased API keys such as
    ``PassNetworkEdge.from_`` are saved back under their canonical ``"from"`` key.
    """
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        result: dict[str, Any] = {}
        for f in dataclasses.fields(obj):
            json_key = f.metadata.get("json", f.name)
            result[json_key] = to_json_compatible(getattr(obj, f.name))
        return result
    if isinstance(obj, dict):
        return {k: to_json_compatible(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_json_compatible(item) for item in obj]
    return obj


def write_json_atomic(path: Path, payload: Any) -> None:
    """Write UTF-8 (no BOM) JSON atomically via a temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False, default=str)
        f.write("\n")
    tmp_path.replace(path)


def read_json(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def is_unavailable_sentinel(payload: Any) -> bool:
    return isinstance(payload, dict) and payload.get("_unavailable") is True


def season_slug(season: str) -> str:
    return season.replace("/", "_").strip()


def is_finished_match(match: dict[str, Any]) -> bool:
    """Return True only when a match has finished and has both scores."""
    status = (match.get("status") or "").lower()
    return (
        status == "finished"
        and match.get("score_home") is not None
        and match.get("score_away") is not None
    )


def call_with_rate_limit_backoff(
    func: Callable[[], Any],
    *,
    label: str,
    max_attempts: int = 5,
    base_delay: float = 2.0,
) -> Any:
    """Execute an SDK call with outer backoff on 429 and transient errors.

    The PitchAPI SDK already retries internally; this outer loop handles
    sustained 429 rate limits or transient 5xx/network hiccups during full
    league dumps.
    """
    for attempt in range(1, max_attempts + 1):
        try:
            return func()
        except RateLimitError as exc:
            if attempt >= max_attempts:
                raise
            wait = float(exc.retry_after) if exc.retry_after is not None else base_delay * (2 ** (attempt - 1))
            wait = max(wait, 1.0)
            logger.warning(
                "Rate limit (429) on %s (attempt %d/%d); sleeping %.1fs",
                label,
                attempt,
                max_attempts,
                wait,
            )
            time.sleep(wait)
        except (ServerError, APIConnectionError) as exc:
            if attempt >= max_attempts:
                raise
            wait = min(base_delay * (2 ** (attempt - 1)), 30.0)
            logger.warning(
                "Transient error on %s (%s, attempt %d/%d); sleeping %.1fs",
                label,
                exc,
                attempt,
                max_attempts,
                wait,
            )
            time.sleep(wait)


def find_ekstraklasa(client: PitchAPI, raw_dir: Path) -> LeagueSummary:
    """Fetch leagues list and locate Ekstraklasa."""
    leagues_resp = call_with_rate_limit_backoff(
        client.leagues.list,
        label="leagues.list",
    )
    leagues_payload = to_json_compatible(leagues_resp)
    write_json_atomic(raw_dir / "leagues" / "leagues_list.json", leagues_payload)

    for league in leagues_resp.leagues:
        if "ekstraklasa" in league.name.lower():
            return league
    raise RuntimeError("Could not find Ekstraklasa in PitchAPI /v1/leagues response")


def fetch_season_fixtures(
    client: PitchAPI,
    league: LeagueSummary,
    season: str,
    raw_dir: Path,
    *,
    refresh: bool = False,
    delay: float = 0.0,
) -> list[dict[str, Any]]:
    """Return cached or freshly fetched fixtures for a season (status='all')."""
    slug = season_slug(season)
    out_path = raw_dir / "leagues" / f"ekstraklasa_{slug}_matches.json"

    if out_path.exists() and not refresh:
        cached = read_json(out_path)
        matches = cached.get("matches", [])
        logger.info("Using cached fixtures for %s (%d matches): %s", season, len(matches), out_path)
        return matches

    if league.seasons and season not in league.seasons:
        logger.warning(
            "Season %s is not listed in Ekstraklasa.seasons (%s); attempting anyway",
            season,
            league.seasons,
        )

    logger.info("Fetching fixtures for %s (league=%s, status='all')", season, league.id)
    resp = call_with_rate_limit_backoff(
        lambda: client.leagues.matches(league.id, season=season, status="all"),
        label=f"leagues.matches({league.id}, {season})",
    )
    if delay > 0:
        time.sleep(delay)

    payload = to_json_compatible(resp)
    write_json_atomic(out_path, payload)
    matches = payload.get("matches", [])
    logger.info("Saved %d fixtures for %s to %s", len(matches), season, out_path)
    return matches


def filter_matches(
    matches: list[dict[str, Any]],
    *,
    team_query: Optional[str] = None,
    match_ids: Optional[set[str]] = None,
    limit: Optional[int] = None,
) -> tuple[list[dict[str, Any]], int]:
    """Keep finished matches matching optional filters; return (selected, skipped_unfinished)."""
    skipped_unfinished = 0
    selected: list[dict[str, Any]] = []
    team_q = team_query.lower().strip() if team_query else None

    for m in matches:
        mid = m.get("id")
        if match_ids and mid not in match_ids:
            continue
        if team_q:
            home_name = (m.get("home_team", {}).get("name") or "").lower()
            away_name = (m.get("away_team", {}).get("name") or "").lower()
            if team_q not in home_name and team_q not in away_name:
                continue
        if not is_finished_match(m):
            skipped_unfinished += 1
            continue
        selected.append(m)
        if limit is not None and len(selected) >= limit:
            break

    return selected, skipped_unfinished


def extract_match_endpoints(
    client: PitchAPI,
    season: str,
    match: dict[str, Any],
    endpoints: Iterable[str],
    raw_dir: Path,
    *,
    retry_unavailable: bool = False,
    delay: float = 0.0,
    stats: Counter[str],
) -> None:
    """Fetch and cache all requested endpoints for one finished match."""
    match_id = match["id"]
    home = match.get("home_team", {}).get("name", "?")
    away = match.get("away_team", {}).get("name", "?")
    date_str = match.get("date", "?")
    match_dir = raw_dir / "matches" / season_slug(season) / match_id

    logger.info("Match %s (%s) %s %s-%s %s", match_id, date_str, home, match["score_home"], match["score_away"], away)

    for endpoint in endpoints:
        out_path = match_dir / f"{endpoint}.json"
        if out_path.exists():
            try:
                existing = read_json(out_path)
            except json.JSONDecodeError:
                logger.warning("  [%s] corrupted cache file; re-fetching", endpoint)
            else:
                if is_unavailable_sentinel(existing):
                    if not retry_unavailable:
                        stats["skipped_unavailable"] += 1
                        logger.debug("  [%s] cached as unavailable (%s)", endpoint, existing.get("code"))
                        continue
                else:
                    stats["cached"] += 1
                    continue

        fetcher = ENDPOINT_FETCHERS[endpoint]
        label = f"{match_id}/{endpoint}"
        try:
            resp = call_with_rate_limit_backoff(lambda: fetcher(client, match_id), label=label)
        except NotFoundError as exc:
            if exc.code in UNAVAILABLE_CODES:
                sentinel = {
                    "_unavailable": True,
                    "match_id": match_id,
                    "endpoint": endpoint,
                    "code": exc.code,
                    "status_code": exc.status_code,
                    "message": exc.message,
                }
                write_json_atomic(out_path, sentinel)
                stats["unavailable"] += 1
                logger.info("  [%s] unavailable (%s): %s", endpoint, exc.code, exc.message)
            else:
                stats["not_found"] += 1
                logger.warning("  [%s] 404 %s: %s", endpoint, exc.code, exc.message)
        except (InvalidParameterError, PlanUpgradeRequiredError, AuthError) as exc:
            stats["errors"] += 1
            logger.error("  [%s] non-retryable API error: %s", endpoint, exc)
            if isinstance(exc, (AuthError, PlanUpgradeRequiredError)):
                raise
        except PitchAPIError as exc:
            stats["errors"] += 1
            logger.error("  [%s] failed after retries: %s", endpoint, exc)
        else:
            payload = to_json_compatible(resp)
            write_json_atomic(out_path, payload)
            stats["fetched"] += 1
            logger.info("  [%s] saved", endpoint)

        if delay > 0:
            time.sleep(delay)


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract Ekstraklasa match data from PitchAPI into local JSON cache."
    )
    parser.add_argument(
        "--seasons",
        nargs="+",
        default=list(DEFAULT_SEASONS),
        help="Seasons to fetch (default: 2025/2026 2026/2027).",
    )
    parser.add_argument(
        "--endpoints",
        nargs="+",
        choices=list(ENDPOINT_FETCHERS.keys()),
        default=list(DEFAULT_ENDPOINTS),
        help="Match endpoints to extract (default: all configured endpoints).",
    )
    parser.add_argument(
        "--team",
        type=str,
        default=None,
        help="Optional case-insensitive team name substring filter (e.g. 'Lech').",
    )
    parser.add_argument(
        "--match-ids",
        nargs="+",
        default=None,
        help="Optional explicit list of match IDs to extract.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional cap on number of finished matches per season.",
    )
    parser.add_argument(
        "--raw-dir",
        type=Path,
        default=RAW_DIR,
        help="Root directory for cached JSON files (default: data/raw).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.15,
        help="Polite sleep in seconds between API calls (default: 0.15).",
    )
    parser.add_argument(
        "--refresh-fixtures",
        action="store_true",
        help="Re-fetch season fixture lists even if cached.",
    )
    parser.add_argument(
        "--retry-unavailable",
        action="store_true",
        help="Re-request endpoints previously cached as ANALYTICS_UNAVAILABLE / HALVES_UNAVAILABLE.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List matching fixtures without calling per-match endpoints.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    load_dotenv(override=True)
    if not os.environ.get("PITCHAPI_API_KEY"):
        logger.error("PITCHAPI_API_KEY is missing. Set it in .env (UTF-8 without BOM).")
        return 1

    match_ids_filter = set(args.match_ids) if args.match_ids else None
    stats: Counter[str] = Counter()

    with PitchAPI(max_retries=3, timeout=30.0) as client:
        league = find_ekstraklasa(client, args.raw_dir)
        logger.info(
            "Found %s (id=%s, country=%s, is_free=%s, seasons=%s)",
            league.name,
            league.id,
            league.country_code,
            league.is_free,
            league.seasons,
        )

        for season in args.seasons:
            try:
                fixtures = fetch_season_fixtures(
                    client,
                    league,
                    season,
                    args.raw_dir,
                    refresh=args.refresh_fixtures,
                    delay=args.delay,
                )
            except (PlanUpgradeRequiredError, InvalidParameterError, NotFoundError) as exc:
                logger.error("Could not fetch fixtures for season %s: %s", season, exc)
                stats["errors"] += 1
                continue

            status_counts = Counter((m.get("status") or "unknown") for m in fixtures)
            logger.info("Season %s status breakdown: %s", season, dict(status_counts))

            selected, skipped_unfinished = filter_matches(
                fixtures,
                team_query=args.team,
                match_ids=match_ids_filter,
                limit=args.limit,
            )
            stats["skipped_unfinished"] += skipped_unfinished
            stats["matches_selected"] += len(selected)

            logger.info(
                "Season %s: %d finished matches selected (%d unfinished/without score skipped)",
                season,
                len(selected),
                skipped_unfinished,
            )

            if args.dry_run:
                for m in selected:
                    logger.info(
                        "  [DRY RUN] %s (%s) %s %s-%s %s",
                        m["id"],
                        m.get("date"),
                        m.get("home_team", {}).get("name"),
                        m.get("score_home"),
                        m.get("score_away"),
                        m.get("away_team", {}).get("name"),
                    )
                continue

            for idx, m in enumerate(selected, start=1):
                extract_match_endpoints(
                    client,
                    season,
                    m,
                    args.endpoints,
                    args.raw_dir,
                    retry_unavailable=args.retry_unavailable,
                    delay=args.delay,
                    stats=stats,
                )
                if idx % 25 == 0 or idx == len(selected):
                    logger.info(
                        "Progress %s: %d/%d matches done (fetched=%d, cached=%d, unavailable=%d, errors=%d)",
                        season,
                        idx,
                        len(selected),
                        stats["fetched"],
                        stats["cached"],
                        stats["unavailable"] + stats["skipped_unavailable"],
                        stats["errors"],
                    )

    logger.info("Extraction summary: %s", dict(stats))
    return 1 if stats["errors"] > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
