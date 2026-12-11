"""Unit tests for work-window enforcement, POI 7-day negative cache, and sliding-window rate limiter."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.application.map_service import MapFinderService
from app.domain.models import GeoCommunity
from app.etl.sync_community_geo import sync_community_geo
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.public_index_store import PublicIndexStore, write_public_map_index_atomic
from app.infrastructure.rate_limiter import SlidingWindowRateLimiter
from app.infrastructure.settings import Settings
from app.main import create_app

SHANGHAI = ZoneInfo("Asia/Shanghai")


def test_sync_community_geo_blocks_outside_window(tmp_path: Path):
    gm = GeoMasterStore(str(tmp_path / "geo.sqlite3"))
    gm.ensure_schema()
    gm.upsert_communities([GeoCommunity("C1", "C1", "缺坐标小区")])

    calls = []
    sleeps = []

    def fake_fetcher(comm: GeoCommunity):
        calls.append(comm.community_key)
        return (30.65, 104.10)

    # 22:30 Asia/Shanghai -> strictly outside 09:00-21:00
    night = datetime(2026, 12, 5, 22, 30, tzinfo=SHANGHAI)
    rep_night = sync_community_geo(
        gm,
        fetch_missing=True,
        remote_fetcher=fake_fetcher,
        now=lambda: night,
        sleep=sleeps.append,
        skip_subway_edges=True,
    )
    assert rep_night.remote_synced == 0
    assert rep_night.remote_skipped_reason == "outside_window"
    assert calls == []
    assert sleeps == []

    # 10:00 Asia/Shanghai -> inside window; add a 2nd missing community to verify 8-25s jitter
    gm.upsert_communities([GeoCommunity("C2", "C2", "缺坐标小区2")])
    morning = datetime(2026, 12, 5, 10, 0, tzinfo=SHANGHAI)
    rep_day = sync_community_geo(
        gm,
        fetch_missing=True,
        remote_fetcher=fake_fetcher,
        now=lambda: morning,
        sleep=sleeps.append,
        uniform=lambda a, b: 12.5,
        skip_subway_edges=True,
    )
    assert rep_day.remote_synced == 2
    assert calls == ["C1", "C2"]
    assert sleeps == [12.5]  # jitter between calls


def test_suggest_poi_positive_and_7day_negative_cache(tmp_path: Path):
    geo_db = tmp_path / "geo.sqlite3"
    idx_db = tmp_path / "idx.sqlite3"
    gm = GeoMasterStore(str(geo_db))
    gm.ensure_schema()
    write_public_map_index_atomic(
        idx_db,
        listings=[],
        community_rows=[],
        price_stats=[],
        fts_rows=[],
        meta={"built_at": "2026-12-05T00:00:00Z"},
    )
    pi = PublicIndexStore(str(idx_db))

    cur_clock = [datetime(2026, 12, 5, 22, 0, tzinfo=SHANGHAI)]  # outside window
    fallback_calls = []

    def fake_fallback(q: str, biz_type: str | None):
        fallback_calls.append(q)
        if q == "天府广场":
            return [{"title": "天府广场", "lat": 30.6634, "lng": 104.0724}]
        return []

    svc = MapFinderService(
        settings=Settings(geo_master_db_path=str(geo_db), public_index_db_path=str(idx_db)),
        geo_master=gm,
        public_index=pi,
        now=lambda: cur_clock[0],
        suggest_fallback=fake_fallback,
    )

    # 1. Nighttime (22:00) -> customer suggest is unrestricted, calls fallback once & caches permanently
    r_hit1 = svc.suggest(query="天府广场")
    assert r_hit1["source"] == "fallback_cached"
    assert len(r_hit1["items"]) == 1
    assert fallback_calls == ["天府广场"]

    # 2. Subsequent query serves from permanent positive cache with 0 fallback calls
    cur_clock[0] = datetime(2026, 12, 5, 23, 0, tzinfo=SHANGHAI)
    r_hit2 = svc.suggest(query="天府广场")
    assert r_hit2["source"] == "poi_cache"
    assert len(r_hit2["items"]) == 1
    assert fallback_calls == ["天府广场"]

    # 4. Empty fallback result -> 7-day negative cache
    cur_clock[0] = datetime(2026, 12, 5, 14, 5, tzinfo=SHANGHAI)
    r_neg1 = svc.suggest(query="不存在的地标XYZ")
    assert r_neg1["source"] == "fallback_negative_cached"
    assert fallback_calls == ["天府广场", "不存在的地标XYZ"]

    # Within 7 days -> negative_cache, 0 fallback calls
    cur_clock[0] = datetime(2026, 12, 10, 14, 5, tzinfo=SHANGHAI)
    r_neg2 = svc.suggest(query="不存在的地标XYZ")
    assert r_neg2["source"] == "negative_cache"
    assert fallback_calls == ["天府广场", "不存在的地标XYZ"]

    # After 7 days -> TTL expired, allows retry
    cur_clock[0] = datetime(2026, 12, 13, 14, 5, tzinfo=SHANGHAI)
    svc.suggest(query="不存在的地标XYZ")
    assert fallback_calls == ["天府广场", "不存在的地标XYZ", "不存在的地标XYZ"]


def test_rate_limiter_sliding_window_and_http_429(tmp_path: Path):
    now_sec = [1000.0]
    limiter = SlidingWindowRateLimiter(
        limits_per_min={"bubbles": 3}, enabled=True, clock=lambda: now_sec[0]
    )
    assert limiter.check("1.2.3.4", "bubbles")[0] is True
    assert limiter.check("1.2.3.4", "bubbles")[0] is True
    assert limiter.check("1.2.3.4", "bubbles")[0] is True
    allowed, limit, retry = limiter.check("1.2.3.4", "bubbles")
    assert allowed is False and limit == 3 and retry >= 1
    # Different IP not affected
    assert limiter.check("5.6.7.8", "bubbles")[0] is True
    # Advance past 60s window
    now_sec[0] += 61.0
    assert limiter.check("1.2.3.4", "bubbles")[0] is True

    # Full HTTP middleware test (collections POST default 15 -> configure to 2)
    geo_db = tmp_path / "geo2.sqlite3"
    idx_db = tmp_path / "idx2.sqlite3"
    GeoMasterStore(str(geo_db)).ensure_schema()
    write_public_map_index_atomic(
        idx_db, listings=[], community_rows=[], price_stats=[], fts_rows=[], meta={}
    )
    app = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            rate_limit_enabled=True,
            rate_limit_bubbles_per_min=2,
            rate_limit_collections_post_per_min=1,
        )
    )
    client = TestClient(app)
    for _ in range(2):
        assert client.post("/api/map/bubbles", json={"biz_type": "rental", "zoom": 12}).status_code == 200
    r429 = client.post("/api/map/bubbles", json={"biz_type": "rental", "zoom": 12})
    assert r429.status_code == 429
    assert "retry-after" in r429.headers
