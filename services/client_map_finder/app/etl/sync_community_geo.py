"""Cold-start / incremental community BD-09 coordinate syncer & subway-edge calculator.

Enforces Asia/Shanghai 09:00-21:00 window and 8-25s jitter for any live HTTP sync,
and supports zero-CRM offline import from captured probe/bubble JSON files plus
local Haversine computation of `community_subway_edges` (top 3 within 1500m).
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from app.domain.geo import compute_subway_edges_for_community, is_within_shanghai_window
from app.domain.models import GeoCommunity
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.settings import Settings


@dataclass(frozen=True)
class SyncCommunityReport:
    imported_from_captures: int
    discovered_from_archives: int
    remote_synced: int
    remote_skipped_reason: str | None
    subway_edges_written: int
    total_communities: int
    communities_with_coords: int


def _as_float(val: Any) -> float | None:
    if val in (None, ""):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not (-180.0 <= f <= 180.0):
        return None
    return f


def extract_communities_from_json(
    payload: Any, *, source: str = "capture_json", now: datetime | None = None
) -> list[GeoCommunity]:
    """Extract real community BD-09 coordinates from probe captures, bubble JSON, or suggest JSON."""
    stamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
    by_key: dict[str, GeoCommunity] = {}

    def _add(
        cid: Any,
        name: Any,
        lat: Any,
        lng: Any,
        *,
        alias: str | None = None,
        district_name: str | None = None,
        biz_circle: str | None = None,
    ) -> None:
        key = str(cid or "").strip()
        cname = str(name or "").strip()
        lat_f = _as_float(lat)
        lng_f = _as_float(lng)
        if not key or not cname or lat_f is None or lng_f is None:
            return
        if not (28.0 <= lat_f <= 33.0 and 101.0 <= lng_f <= 107.0):
            return
        by_key[key] = GeoCommunity(
            community_key=key,
            resblock_id=key,
            name=cname,
            alias=alias.strip() if isinstance(alias, str) and alias.strip() else None,
            district_id=None,
            district_name=district_name.strip() if isinstance(district_name, str) and district_name.strip() else None,
            biz_circle=biz_circle.strip() if isinstance(biz_circle, str) and biz_circle.strip() else None,
            lat=lat_f,
            lng=lng_f,
            source=source,
            updated_at=stamp,
        )

    if not isinstance(payload, dict):
        return []

    # Standalone bubble JSON (`sale_map_community_bubble.json`) or suggest JSON (`sale_map_suggest.json`)
    if isinstance(payload.get("data"), dict):
        d = payload["data"]
        if isinstance(d.get("list"), dict):
            for item in d["list"].values():
                if isinstance(item, dict) and len(str(item.get("id") or "")) >= 10:
                    _add(
                        item.get("id"),
                        item.get("name"),
                        item.get("latitude"),
                        item.get("longitude"),
                    )
        elif isinstance(d.get("bubbleList"), list):
            for item in d["bubbleList"]:
                if isinstance(item, dict) and len(str(item.get("id") or "")) >= 12:
                    _add(
                        item.get("id"),
                        item.get("name"),
                        item.get("latitude"),
                        item.get("longitude"),
                    )
    elif isinstance(payload.get("data"), list):
        for item in payload["data"]:
            if isinstance(item, dict) and item.get("type") in ("community", "resblock", None):
                _add(
                    item.get("id"),
                    item.get("text") or item.get("name"),
                    item.get("latitude"),
                    item.get("longitude"),
                    alias=item.get("alias"),
                    district_name=item.get("districtName"),
                    biz_circle=item.get("bizcircleName"),
                )

    # Probe captures (`all_xhr_records` / `extra_xhr_records`)
    for rec_key in ("all_xhr_records", "extra_xhr_records"):
        recs = payload.get(rec_key)
        if not isinstance(recs, list):
            continue
        for rec in recs:
            if not isinstance(rec, dict):
                continue
            path = str(rec.get("path") or rec.get("url") or "")
            rj = rec.get("response_json")
            if not isinstance(rj, dict):
                continue
            data = rj.get("data")
            if "bubblelist" in path and isinstance(data, dict):
                for item in data.get("bubbleList") or []:
                    if not isinstance(item, dict):
                        continue
                    bid = str(item.get("id") or "")
                    etype = str(item.get("entityType") or "")
                    if etype in ("resblock", "community") or len(bid) >= 12:
                        _add(bid, item.get("name"), item.get("latitude"), item.get("longitude"))
            elif "bubbleSearch" in path and isinstance(data, dict):
                q = rec.get("query") or {}
                if q.get("group_type") == "community" and isinstance(data.get("list"), dict):
                    for item in data["list"].values():
                        if isinstance(item, dict):
                            _add(
                                item.get("id"),
                                item.get("name"),
                                item.get("latitude"),
                                item.get("longitude"),
                            )
            elif ("map/sug" in path or "map/suggest" in path):
                items = (
                    data.get("list")
                    if isinstance(data, dict)
                    else (data if isinstance(data, list) else [])
                )
                for item in items or []:
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") in ("community", "resblock", None):
                        _add(
                            item.get("id"),
                            item.get("name") or item.get("text"),
                            item.get("latitude"),
                            item.get("longitude"),
                            alias=item.get("alias"),
                            district_name=item.get("districtName"),
                            biz_circle=item.get("bizcircleName"),
                        )
            elif "houselist" in path and isinstance(data, dict):
                rc = data.get("resblockCard")
                if isinstance(rc, dict) and rc.get("resblockId"):
                    _add(
                        rc.get("resblockId"),
                        rc.get("resblockName") or rc.get("name"),
                        rc.get("latitude"),
                        rc.get("longitude"),
                        district_name=rc.get("districtName"),
                        biz_circle=rc.get("bizcircleName"),
                    )

    return list(by_key.values())


def discover_communities_from_archive(
    db_path: str | Path, *, now: datetime | None = None
) -> list[GeoCommunity]:
    """Read archive SQLite read-only to register communities needing geo enrichment."""
    p = Path(db_path)
    if not p.exists():
        return []
    stamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
    conn = sqlite3.connect(f"file:{p.resolve()}?mode=ro", uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    by_key: dict[str, GeoCommunity] = {}
    try:
        rows = conn.execute(
            "SELECT district_id, community, payload_json FROM listing_current WHERE is_active = 1"
        ).fetchall()
        for r in rows:
            try:
                payload = json.loads(r["payload_json"])
            except Exception:
                continue
            lst = payload.get("list") if isinstance(payload.get("list"), dict) else payload
            det = payload.get("detail") if isinstance(payload.get("detail"), dict) else {}
            head = det.get("head") if isinstance(det.get("head"), dict) else {}
            prop = (
                (det.get("house_info") or {}).get("property_info")
                if isinstance(det.get("house_info"), dict)
                else {}
            ) or {}
            resblock_id = str(
                lst.get("resblock_id")
                or lst.get("community_id")
                or head.get("resblock_id")
                or ""
            ).strip()
            cname = str(
                r["community"]
                or lst.get("community")
                or lst.get("resblock_name")
                or head.get("resblock_name")
                or ""
            ).strip()
            if not cname:
                continue
            did = str(r["district_id"] or "").strip() or None
            ckey = resblock_id or f"name:{did or ''}:{cname}"
            if ckey not in by_key:
                by_key[ckey] = GeoCommunity(
                    community_key=ckey,
                    resblock_id=resblock_id or None,
                    name=cname,
                    district_id=did,
                    district_name=prop.get("district") or head.get("district_name"),
                    biz_circle=lst.get("biz_circle") or prop.get("biz_circle") or head.get("biz_circle"),
                    lat=None,
                    lng=None,
                    source="archive_discovered",
                    updated_at=stamp,
                )
    finally:
        conn.close()
    return list(by_key.values())


def recompute_all_subway_edges(
    store: GeoMasterStore, *, max_distance_m: int = 1500, limit: int = 3
) -> int:
    """Offline pure-math Haversine computation for all communities with coordinates."""
    lines = store.list_subway_lines()
    stations = store.list_subway_stations()
    if not stations:
        return 0
    line_names = {l.line_id: l.name for l in lines}
    line_orders = {l.line_id: l.sort_order for l in lines}
    communities = store.list_communities(only_with_coords=True)
    edges_by_community: dict[str, list] = {}
    for comm in communities:
        if comm.lat is None or comm.lng is None:
            continue
        edges_by_community[comm.community_key] = compute_subway_edges_for_community(
            comm.community_key,
            comm.lat,
            comm.lng,
            stations,
            line_names,
            line_orders,
            max_distance_m=max_distance_m,
            limit=limit,
        )
    return store.replace_community_subway_edges(edges_by_community)


def sync_community_geo(
    store: GeoMasterStore,
    *,
    capture_json_paths: list[str] | None = None,
    archive_db_paths: list[str] | None = None,
    fetch_missing: bool = False,
    crm_connector_base_url: str | None = None,
    remote_fetcher: Callable[[GeoCommunity], tuple[float, float] | None] | None = None,
    dry_run: bool = False,
    limit: int = 50,
    window_start: str = "09:00",
    window_end: str = "21:00",
    jitter_min_sec: float = 8.0,
    jitter_max_sec: float = 25.0,
    now: Callable[[], datetime] | None = None,
    sleep: Callable[[float], None] | None = None,
    uniform: Callable[[float, float], float] | None = None,
    skip_subway_edges: bool = False,
) -> SyncCommunityReport:
    store.ensure_schema()
    now_fn = now or (lambda: datetime.now(UTC))
    sleep_fn = sleep or time.sleep
    uniform_fn = uniform or random.uniform
    moment = now_fn()

    imported = 0
    for path_str in capture_json_paths or []:
        p = Path(path_str)
        if not p.exists():
            continue
        items = extract_communities_from_json(
            json.loads(p.read_text(encoding="utf-8")),
            source=f"capture:{p.name}",
            now=moment,
        )
        imported += store.upsert_communities(items, now=moment)

    discovered = 0
    for db_path in archive_db_paths or []:
        items = discover_communities_from_archive(db_path, now=moment)
        discovered += store.upsert_communities(items, now=moment)

    remote_synced = 0
    skipped_reason: str | None = None

    if fetch_missing:
        if dry_run:
            skipped_reason = "dry_run"
        elif not is_within_shanghai_window(moment, window_start, window_end):
            skipped_reason = "outside_window"
        elif remote_fetcher is None and not crm_connector_base_url:
            skipped_reason = "no_crm_url_configured"
        else:
            missing = store.list_communities_missing_coords(limit=limit)
            for idx, comm in enumerate(missing):
                cur_time = now_fn()
                if not is_within_shanghai_window(cur_time, window_start, window_end):
                    skipped_reason = "outside_window"
                    break
                if idx > 0:
                    delay = uniform_fn(jitter_min_sec, jitter_max_sec)
                    if delay > 0:
                        sleep_fn(delay)

                coords: tuple[float, float] | None = None
                if remote_fetcher is not None:
                    coords = remote_fetcher(comm)
                elif crm_connector_base_url:
                    resp = httpx.get(
                        f"{crm_connector_base_url}/api/v1/rental/map/suggest",
                        params={"query": comm.name, "city_id": "510100"},
                        timeout=15.0,
                    )
                    if resp.status_code == 200:
                        body = resp.json()
                        for cand in (body.get("items") or body.get("data") or []):
                            lat_f = _as_float(cand.get("latitude") or cand.get("lat"))
                            lng_f = _as_float(cand.get("longitude") or cand.get("lng"))
                            if lat_f is not None and lng_f is not None:
                                coords = (lat_f, lng_f)
                                break
                if coords is not None:
                    store.upsert_communities(
                        [
                            GeoCommunity(
                                community_key=comm.community_key,
                                resblock_id=comm.resblock_id,
                                name=comm.name,
                                alias=comm.alias,
                                district_id=comm.district_id,
                                district_name=comm.district_name,
                                biz_circle=comm.biz_circle,
                                lat=coords[0],
                                lng=coords[1],
                                source="crm_sync",
                                updated_at=cur_time.astimezone(UTC).isoformat(),
                            )
                        ],
                        overwrite_coords=True,
                        now=cur_time,
                    )
                    remote_synced += 1

    edges_written = 0 if skip_subway_edges else recompute_all_subway_edges(store)
    stats = store.stats()
    store.set_meta("community_synced_at", moment.astimezone(UTC).isoformat())

    return SyncCommunityReport(
        imported_from_captures=imported,
        discovered_from_archives=discovered,
        remote_synced=remote_synced,
        remote_skipped_reason=skipped_reason,
        subway_edges_written=edges_written,
        total_communities=stats["communities"],
        communities_with_coords=stats["communities_with_coords"],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync community BD-09 coords and precompute subway edges")
    parser.add_argument("--db-path", default=None, help="Override CMF_GEO_MASTER_DB_PATH")
    parser.add_argument("--from-capture-json", action="append", default=[], help="Capture/bubble JSON path")
    parser.add_argument("--from-archive-db", action="append", default=[], help="Archive sqlite3 path to register communities")
    parser.add_argument("--fetch-missing", action="store_true", help="Fetch missing coords within 09:00-21:00 Asia/Shanghai")
    parser.add_argument("--dry-run", action="store_true", help="Never make external HTTP calls")
    parser.add_argument("--limit", type=int, default=50, help="Max missing communities to fetch")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    store = GeoMasterStore(args.db_path or settings.geo_master_db_path)
    report = sync_community_geo(
        store,
        capture_json_paths=args.from_capture_json,
        archive_db_paths=args.from_archive_db,
        fetch_missing=args.fetch_missing,
        crm_connector_base_url=settings.crm_connector_base_url or None,
        dry_run=args.dry_run,
        limit=args.limit,
        window_start=settings.sync_window_start,
        window_end=settings.sync_window_end,
        jitter_min_sec=settings.sync_jitter_min_sec,
        jitter_max_sec=settings.sync_jitter_max_sec,
    )
    print(json.dumps(report.__dict__, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
