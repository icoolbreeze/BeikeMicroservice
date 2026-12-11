"""Seed static Chengdu geo skeleton (24 districts, bizcircles, 17 subway lines & stations).

Supports:
  --from-capture-json <path>   Extract captured map/initdata (0 CRM requests)
  --from-initdata-json <path>  Read standalone map/initdata JSON (0 CRM requests)
  --from-crm-url <url>         Optional HTTP GET from a configured URL
  --supplement-bubble-json <p> Optional district bubble JSON to fill clean borders
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from app.domain.geo import clean_border_text
from app.domain.models import (
    GeoBizcircle,
    GeoDistrict,
    GeoSubwayLine,
    GeoSubwayStation,
)
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.settings import Settings


@dataclass(frozen=True)
class SeedStaticReport:
    districts_seeded: int
    bizcircles_seeded: int
    subway_lines_seeded: int
    subway_stations_seeded: int
    source: str


def _as_float(val: Any) -> float | None:
    if val in (None, ""):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def extract_initdata_from_payload(payload: Any) -> dict[str, Any]:
    """Locate the `map/initdata` `data` object from either raw initdata or a probe capture JSON."""
    if not isinstance(payload, dict):
        raise ValueError("initdata payload must be a JSON object")

    # Direct `{data: {filters: ..., subway: ...}}` or `{filters: ..., subway: ...}`
    if "filters" in payload and "subway" in payload:
        return payload
    if isinstance(payload.get("data"), dict) and "filters" in payload["data"]:
        return payload["data"]

    # Probe capture format: `all_xhr_records` / `extra_xhr_records`
    for key in ("all_xhr_records", "extra_xhr_records"):
        records = payload.get(key)
        if not isinstance(records, list):
            continue
        for rec in records:
            if not isinstance(rec, dict):
                continue
            path = str(rec.get("path") or rec.get("url") or "")
            if "initdata" not in path:
                continue
            rj = rec.get("response_json")
            if isinstance(rj, dict) and isinstance(rj.get("data"), dict):
                dd = rj["data"]
                if "filters" in dd and "subway" in dd:
                    return dd
    raise ValueError("No map/initdata payload found in input JSON")


def parse_initdata_entities(
    initdata: dict[str, Any],
    *,
    now: datetime | None = None,
) -> tuple[
    list[GeoDistrict],
    list[GeoBizcircle],
    list[GeoSubwayLine],
    list[GeoSubwayStation],
]:
    stamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat()

    districts: list[GeoDistrict] = []
    bizcircles_by_id: dict[str, GeoBizcircle] = {}

    region_opts = (
        (initdata.get("filters") or {}).get("region") or {}
    ).get("options") or []
    for opt in region_opts:
        if not isinstance(opt, dict) or not opt.get("id"):
            continue
        did = str(opt["id"]).strip()
        dname = str(opt.get("name") or "").strip()
        if not did or not dname:
            continue
        districts.append(
            GeoDistrict(
                district_id=did,
                name=dname,
                center_lat=_as_float(opt.get("pointLat")),
                center_lng=_as_float(opt.get("pointLng")),
                border_text=clean_border_text(opt.get("border")),
                updated_at=stamp,
            )
        )
        for biz in opt.get("options") or []:
            if not isinstance(biz, dict) or not biz.get("id"):
                continue
            bname = str(biz.get("name") or "").strip()
            if not bname or bname == "不限":
                continue
            bid = str(biz["id"]).strip()
            if bid not in bizcircles_by_id:
                bizcircles_by_id[bid] = GeoBizcircle(
                    bizcircle_id=bid,
                    district_id=did,
                    name=bname,
                    center_lat=_as_float(biz.get("pointLat")),
                    center_lng=_as_float(biz.get("pointLng")),
                    border_text=clean_border_text(biz.get("border")),
                    updated_at=stamp,
                )

    subway_lines: list[GeoSubwayLine] = []
    subway_stations: list[GeoSubwayStation] = []
    sub_opts = (initdata.get("subway") or {}).get("options") or []
    for line_idx, line in enumerate(sub_opts, start=1):
        if not isinstance(line, dict) or not line.get("id"):
            continue
        lid = str(line["id"]).strip()
        lname = str(line.get("name") or "").strip()
        if not lid or not lname:
            continue
        subway_lines.append(
            GeoSubwayLine(
                line_id=lid,
                name=lname,
                sort_order=line_idx,
                updated_at=stamp,
            )
        )
        seq = 0
        for st in line.get("options") or []:
            if not isinstance(st, dict) or not st.get("id"):
                continue
            sname = str(st.get("name") or "").strip()
            if not sname or sname == "不限":
                continue
            lat = _as_float(st.get("pointLat"))
            lng = _as_float(st.get("pointLng"))
            if lat is None or lng is None:
                continue
            seq += 1
            raw_sid = str(st["id"]).strip()
            # Composite key keeps transfer stations present on every line
            station_id = f"{lid}:{raw_sid}"
            subway_stations.append(
                GeoSubwayStation(
                    station_id=station_id,
                    line_id=lid,
                    name=sname,
                    lat=lat,
                    lng=lng,
                    seq=seq,
                    updated_at=stamp,
                )
            )

    return districts, list(bizcircles_by_id.values()), subway_lines, subway_stations


def parse_supplement_district_bubbles(
    payload: Any, *, now: datetime | None = None
) -> list[GeoDistrict]:
    """Extract clean district borders from `sale_map_bubble.json` or `bubbleSearch` responses."""
    stamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
    if not isinstance(payload, dict):
        return []
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    raw_list = data.get("list") or data.get("bubbleList") or {}
    items = raw_list.values() if isinstance(raw_list, dict) else (raw_list if isinstance(raw_list, list) else [])
    out: list[GeoDistrict] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        border = clean_border_text(item.get("border"))
        if not border:
            continue
        out.append(
            GeoDistrict(
                district_id=str(item["id"]).strip(),
                name=str(item.get("name") or "").strip(),
                center_lat=_as_float(item.get("latitude")),
                center_lng=_as_float(item.get("longitude")),
                border_text=border,
                updated_at=stamp,
            )
        )
    return out


def seed_geo_static(
    store: GeoMasterStore,
    *,
    capture_json_paths: list[str] | None = None,
    initdata_json_path: str | None = None,
    crm_url: str | None = None,
    supplement_bubble_paths: list[str] | None = None,
    now: datetime | None = None,
) -> SeedStaticReport:
    initdata: dict[str, Any] | None = None
    source = ""

    if initdata_json_path:
        p = Path(initdata_json_path)
        initdata = extract_initdata_from_payload(json.loads(p.read_text(encoding="utf-8")))
        source = f"initdata_json:{p.name}"
    elif capture_json_paths:
        for path_str in capture_json_paths:
            p = Path(path_str)
            try:
                initdata = extract_initdata_from_payload(
                    json.loads(p.read_text(encoding="utf-8"))
                )
                source = f"capture_json:{p.name}"
                break
            except ValueError:
                continue
        if initdata is None:
            raise ValueError("No map/initdata found in supplied capture JSON files")
    elif crm_url:
        resp = httpx.get(crm_url, timeout=15.0)
        resp.raise_for_status()
        initdata = extract_initdata_from_payload(resp.json())
        source = "crm_url"
    else:
        raise ValueError("Must specify --from-capture-json, --from-initdata-json, or --from-crm-url")

    districts, bizcircles, lines, stations = parse_initdata_entities(initdata, now=now)
    store.ensure_schema()
    d_cnt = store.upsert_districts(districts, now=now)
    b_cnt = store.upsert_bizcircles(bizcircles, now=now)
    l_cnt = store.upsert_subway_lines(lines, now=now)
    s_cnt = store.upsert_subway_stations(stations, now=now)

    for sup_path in supplement_bubble_paths or []:
        sp = Path(sup_path)
        if sp.exists():
            sup_districts = parse_supplement_district_bubbles(
                json.loads(sp.read_text(encoding="utf-8")), now=now
            )
            if sup_districts:
                store.upsert_districts(sup_districts, now=now)

    stamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
    store.set_meta("static_seeded_at", stamp)
    store.set_meta("static_seed_source", source)
    store.set_meta("city_id", str(initdata.get("cityId") or "510100"))
    store.set_meta("city_name", str(initdata.get("cityName") or "成都市"))

    return SeedStaticReport(
        districts_seeded=d_cnt,
        bizcircles_seeded=b_cnt,
        subway_lines_seeded=l_cnt,
        subway_stations_seeded=s_cnt,
        source=source,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed static Chengdu geo skeleton into geo_master.sqlite3")
    parser.add_argument("--db-path", default=None, help="Override CMF_GEO_MASTER_DB_PATH")
    parser.add_argument("--from-capture-json", action="append", default=[], help="Captured deep probe JSON path")
    parser.add_argument("--from-initdata-json", default=None, help="Standalone map/initdata JSON path")
    parser.add_argument("--from-crm-url", default=None, help="HTTP URL returning map/initdata JSON")
    parser.add_argument("--supplement-bubble-json", action="append", default=[], help="Clean district bubble JSON path")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    store = GeoMasterStore(args.db_path or settings.geo_master_db_path)
    report = seed_geo_static(
        store,
        capture_json_paths=args.from_capture_json,
        initdata_json_path=args.from_initdata_json,
        crm_url=args.from_crm_url,
        supplement_bubble_paths=args.supplement_bubble_json,
    )
    print(
        json.dumps(
            {
                "districts_seeded": report.districts_seeded,
                "bizcircles_seeded": report.bizcircles_seeded,
                "subway_lines_seeded": report.subway_lines_seeded,
                "subway_stations_seeded": report.subway_stations_seeded,
                "source": report.source,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
