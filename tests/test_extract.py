"""Unit tests for src/extract.py (no network calls required)."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from pitchapi.errors import NotFoundError, RateLimitError, ServerError
from pitchapi.models.advanced import PassNetworkEdge
from pitchapi.models.common import AdvancedPlayerRef

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import extract  # noqa: E402


def test_to_json_compatible_preserves_from_alias() -> None:
    edge = PassNetworkEdge(
        from_=AdvancedPlayerRef(id="p_1", name="Player One", shirt_number=10),
        to=AdvancedPlayerRef(id="p_2", name="Player Two", shirt_number=9),
        passes=7,
    )
    d = extract.to_json_compatible(edge)
    assert "from" in d
    assert "from_" not in d
    assert d["from"]["id"] == "p_1"
    assert d["to"]["id"] == "p_2"
    assert d["passes"] == 7


def test_season_slug() -> None:
    assert extract.season_slug("2025/2026") == "2025_2026"
    assert extract.season_slug(" 2026/2027 ") == "2026_2027"


@pytest.mark.parametrize(
    ("match", "expected"),
    [
        ({"status": "finished", "score_home": 1, "score_away": 4}, True),
        ({"status": "FINISHED", "score_home": 0, "score_away": 0}, True),
        ({"status": "finished", "score_home": None, "score_away": 0}, False),
        ({"status": "not_started", "score_home": None, "score_away": None}, False),
        ({"status": "postponed", "score_home": None, "score_away": None}, False),
        ({}, False),
    ],
)
def test_is_finished_match(match: dict, expected: bool) -> None:
    assert extract.is_finished_match(match) is expected


def test_filter_matches_team_limit_and_unfinished() -> None:
    fixtures = [
        {
            "id": "m_1",
            "status": "finished",
            "score_home": 1,
            "score_away": 4,
            "home_team": {"name": "Lech Poznań"},
            "away_team": {"name": "Cracovia"},
        },
        {
            "id": "m_2",
            "status": "finished",
            "score_home": 2,
            "score_away": 1,
            "home_team": {"name": "Górnik Zabrze"},
            "away_team": {"name": "Lechia Gdańsk"},
        },
        {
            "id": "m_3",
            "status": "not_started",
            "score_home": None,
            "score_away": None,
            "home_team": {"name": "Lech Poznań"},
            "away_team": {"name": "Legia Warszawa"},
        },
        {
            "id": "m_4",
            "status": "finished",
            "score_home": 3,
            "score_away": 4,
            "home_team": {"name": "Lechia Gdańsk"},
            "away_team": {"name": "Lech Poznań"},
        },
    ]
    selected, skipped = extract.filter_matches(fixtures, team_query="Lech Poznań")
    assert [m["id"] for m in selected] == ["m_1", "m_4"]
    assert skipped == 1

    limited, _ = extract.filter_matches(fixtures, team_query="Lech Poznań", limit=1)
    assert [m["id"] for m in limited] == ["m_1"]

    by_id, _ = extract.filter_matches(fixtures, match_ids={"m_2"})
    assert [m["id"] for m in by_id] == ["m_2"]


def test_write_json_atomic_utf8_no_bom_and_no_tmp(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "sample.json"
    payload = {"team": "Lech Poznań", "city": "Łódź", "value": None}
    extract.write_json_atomic(target, payload)

    raw_bytes = target.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf")
    assert not target.with_suffix(".json.tmp").exists()
    assert extract.read_json(target) == payload


def test_call_with_rate_limit_backoff_retries_429_and_5xx() -> None:
    fn = MagicMock(
        side_effect=[
            RateLimitError("slow down", retry_after=2, status_code=429),
            ServerError("boom", status_code=503),
            {"ok": True},
        ]
    )
    with patch.object(extract.time, "sleep") as sleep_mock:
        res = extract.call_with_rate_limit_backoff(fn, label="test", max_attempts=4, base_delay=1.0)
    assert res == {"ok": True}
    assert fn.call_count == 3
    assert sleep_mock.call_args_list[0].args[0] == 2.0
    assert sleep_mock.call_args_list[1].args[0] == 2.0


def test_call_with_rate_limit_backoff_raises_after_max_attempts() -> None:
    fn = MagicMock(side_effect=RateLimitError("limit", retry_after=1, status_code=429))
    with patch.object(extract.time, "sleep"):
        with pytest.raises(RateLimitError):
            extract.call_with_rate_limit_backoff(fn, label="test", max_attempts=2)
    assert fn.call_count == 2


def test_extract_match_endpoints_cache_and_unavailable_sentinel(tmp_path: Path) -> None:
    match = {
        "id": "m_test",
        "date": "2026-01-01",
        "home_team": {"name": "Lech Poznań"},
        "away_team": {"name": "Cracovia"},
        "score_home": 2,
        "score_away": 1,
    }
    stats: Counter[str] = Counter()

    fake_match_fetcher = MagicMock(return_value={"id": "m_test"})
    fake_adv_fetcher = MagicMock(
        side_effect=NotFoundError(
            "no analytics", code="ANALYTICS_UNAVAILABLE", status_code=404
        )
    )
    fake_halves_fetcher = MagicMock(
        side_effect=NotFoundError(
            "no halves", code="HALVES_UNAVAILABLE", status_code=404
        )
    )

    with patch.dict(
        extract.ENDPOINT_FETCHERS,
        {
            "match": fake_match_fetcher,
            "advanced": fake_adv_fetcher,
            "players_halves": fake_halves_fetcher,
        },
        clear=False,
    ):
        client = MagicMock()
        extract.extract_match_endpoints(
            client, "2025/2026", match, ("match", "advanced", "players_halves"),
            tmp_path, stats=stats,
        )
        assert stats["fetched"] == 1
        assert stats["unavailable"] == 2
        assert stats["errors"] == 0

        adv_path = tmp_path / "matches" / "2025_2026" / "m_test" / "advanced.json"
        assert extract.is_unavailable_sentinel(json.loads(adv_path.read_text(encoding="utf-8")))

        # Second run should hit cache and skip unavailable sentinels without API calls
        extract.extract_match_endpoints(
            client, "2025/2026", match, ("match", "advanced", "players_halves"),
            tmp_path, stats=stats,
        )
        assert fake_match_fetcher.call_count == 1
        assert fake_adv_fetcher.call_count == 1
        assert fake_halves_fetcher.call_count == 1
        assert stats["cached"] == 1
        assert stats["skipped_unavailable"] == 2

        # retry_unavailable=True should re-call unavailable endpoints only
        extract.extract_match_endpoints(
            client, "2025/2026", match, ("match", "advanced", "players_halves"),
            tmp_path, retry_unavailable=True, stats=stats,
        )
        assert fake_match_fetcher.call_count == 1
        assert fake_adv_fetcher.call_count == 2
        assert fake_halves_fetcher.call_count == 2


def test_extract_match_endpoints_refetches_corrupted_cache(tmp_path: Path) -> None:
    match_dir = tmp_path / "matches" / "2025_2026" / "m_corrupt"
    match_dir.mkdir(parents=True)
    (match_dir / "match.json").write_text("{broken json", encoding="utf-8")

    match = {
        "id": "m_corrupt",
        "date": "2026-01-01",
        "home_team": {"name": "A"},
        "away_team": {"name": "B"},
        "score_home": 1,
        "score_away": 0,
    }
    stats: Counter[str] = Counter()
    fake_fetcher = MagicMock(return_value={"id": "m_corrupt", "ok": True})
    with patch.dict(extract.ENDPOINT_FETCHERS, {"match": fake_fetcher}, clear=False):
        extract.extract_match_endpoints(
            MagicMock(), "2025/2026", match, ("match",), tmp_path, stats=stats
        )
    assert fake_fetcher.call_count == 1
    assert stats["fetched"] == 1
    assert extract.read_json(match_dir / "match.json") == {"id": "m_corrupt", "ok": True}
