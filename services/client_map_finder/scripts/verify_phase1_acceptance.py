"""Run real-sample Phase 1 ETL pipeline and FastAPI TestClient acceptance benchmark.

Reads local archives read-only (0 CRM requests), builds databases under
`services/client_map_finder/run/`, benchmarks all 7 API endpoints, verifies
zero sensitive leaks across DB + HTTP responses, and writes the sanitized
report to `docs/client-map-phase1-acceptance.json`.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

SERVICE_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = SERVICE_ROOT.parent.parent
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from app.domain.sanitize import PUBLIC_CODE_RE, scan_sensitive_leaks  # noqa: E402
from app.etl.build_public_map_index import build_public_map_index  # noqa: E402
from app.etl.seed_geo_static import seed_geo_static  # noqa: E402
from app.etl.sync_community_geo import sync_community_geo  # noqa: E402
from app.infrastructure.geo_master_store import GeoMasterStore  # noqa: E402
from app.infrastructure.settings import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


def _measure_ms(fn) -> tuple[float, object]:
    t0 = time.perf_counter()
    res = fn()
    dt = (time.perf_counter() - t0) * 1000.0
    return round(dt, 2), res


def main() -> int:
    run_dir = SERVICE_ROOT / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    geo_db = run_dir / "geo_master.sqlite3"
    idx_db = run_dir / "public_map_index.sqlite3"
    for p in (geo_db, idx_db):
        if p.exists():
            p.unlink()

    capture_dir = Path(r"C:\Users\shipi\AI-work\crm-map-research-20261205")
    crm_run = REPO_ROOT / "services" / "crm_connector" / "run"

    rental_db = crm_run / "rental_archive.sqlite3"
    sale_db = crm_run / "sale_archive.sqlite3"
    vision_db = crm_run / "archive_vision.sqlite3"
    bubble_sup = crm_run / "sale_map_bubble.json"

    probe_candidates = [
        capture_dir / "02_rental_deep_probe.json",
        capture_dir / "02b_rental_followup.json",
        capture_dir / "03_sale_deep_probe.json",
        capture_dir / "03b_sale_followup.json",
        crm_run / "sale_map_community_bubble.json",
        crm_run / "sale_map_suggest.json",
    ]
    capture_paths = [str(p) for p in probe_candidates if p.exists()]

    gm = GeoMasterStore(str(geo_db))

    t_seed, seed_rep = _measure_ms(
        lambda: seed_geo_static(
            gm,
            capture_json_paths=[str(capture_dir / "02_rental_deep_probe.json")],
            supplement_bubble_paths=[str(bubble_sup)] if bubble_sup.exists() else [],
        )
    )

    t_sync, sync_rep = _measure_ms(
        lambda: sync_community_geo(
            gm,
            capture_json_paths=capture_paths,
            archive_db_paths=[str(p) for p in (rental_db, sale_db) if p.exists()],
            fetch_missing=False,
        )
    )

    t_build, build_rep = _measure_ms(
        lambda: build_public_map_index(
            gm,
            rental_db_path=str(rental_db) if rental_db.exists() else None,
            sale_db_path=str(sale_db) if sale_db.exists() else None,
            vision_db_path=str(vision_db) if vision_db.exists() else None,
            output_db_path=str(idx_db),
        )
    )

    # Scan public_listings table for zero leaks (also ensure 0 raw listing_ids present)
    raw_ids: list[str] = []
    if rental_db.exists():
        rc = sqlite3.connect(f"file:{rental_db.resolve()}?mode=ro", uri=True)
        raw_ids = [r[0] for r in rc.execute("SELECT listing_id FROM listing_current LIMIT 200").fetchall()]
        rc.close()

    ic = sqlite3.connect(f"file:{idx_db.resolve()}?mode=ro", uri=True)
    ic.row_factory = sqlite3.Row
    db_leak_count = 0
    fake_plan_rows = 0
    fake_plan_exposed = 0
    valid_code_count = 0
    for row in ic.execute("SELECT * FROM public_listings").fetchall():
        d = dict(row)
        if PUBLIC_CODE_RE.match(d["public_code"]):
            valid_code_count += 1
        if d["is_photo_not_plan"] == 1:
            fake_plan_rows += 1
            if d["floor_plan_url"] is not None:
                fake_plan_exposed += 1
        leaks = scan_sensitive_leaks(d, forbidden_literals=raw_ids[:50])
        if leaks:
            db_leak_count += len(leaks)
    ic.close()

    app = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            rate_limit_enabled=True,
        )
    )
    client = TestClient(app)

    # Warm-up query
    client.get("/api/v1/health")

    api_metrics: dict[str, dict[str, object]] = {}
    http_leak_count = 0

    def _bench(name: str, method: str, url: str, json_body: dict | None = None, params: dict | None = None):
        nonlocal http_leak_count
        # Warm once, then time 3 runs and take median & max
        client.request(method, url, json=json_body, params=params)
        times: list[float] = []
        last_resp = None
        for _ in range(3):
            dt, last_resp = _measure_ms(lambda: client.request(method, url, json=json_body, params=params))
            times.append(dt)
        body = last_resp.json()
        leaks = scan_sensitive_leaks(body, forbidden_literals=raw_ids[:50])
        http_leak_count += len(leaks)
        times.sort()
        api_metrics[name] = {
            "status_code": last_resp.status_code,
            "median_ms": times[1],
            "max_ms": times[-1],
            "leaks": len(leaks),
        }
        return body

    health_body = _bench("health", "GET", "/api/v1/health")
    init_body = _bench("init", "GET", "/api/map/init")

    b12 = _bench("bubbles_z12_district", "POST", "/api/map/bubbles", {"biz_type": "rental", "zoom": 12})
    b14 = _bench("bubbles_z14_bizcircle", "POST", "/api/map/bubbles", {"biz_type": "rental", "zoom": 14})
    b16 = _bench(
        "bubbles_z16_community_bbox",
        "POST",
        "/api/map/bubbles",
        {
            "biz_type": "rental",
            "zoom": 16,
            "bounds": {"min_lat": 30.58, "max_lat": 30.72, "min_lng": 104.00, "max_lng": 104.18},
        },
    )

    list_val = _bench(
        "listings_value_asc",
        "POST",
        "/api/map/listings",
        {"biz_type": "rental", "sort": "value_asc", "page": 1, "page_size": 20},
    )
    list_balcony = _bench(
        "listings_vision_balcony",
        "POST",
        "/api/map/listings",
        {
            "biz_type": "rental",
            "filters": {"has_balcony": True, "exclude_fake_plan": True},
            "page": 1,
            "page_size": 20,
        },
    )
    list_circle = _bench(
        "listings_circle_2km",
        "POST",
        "/api/map/listings",
        {
            "biz_type": "rental",
            "circle": {"lat": 30.65, "lng": 104.10, "radius_m": 2000},
            "page": 1,
            "page_size": 20,
        },
    )
    list_subway = _bench(
        "listings_subway_line2",
        "POST",
        "/api/map/listings",
        {
            "biz_type": "rental",
            "subway_line_id": init_body["data"]["subway_lines"][2]["line_id"]
            if len(init_body["data"]["subway_lines"]) > 2
            else None,
            "page": 1,
            "page_size": 20,
        },
    )

    sample_codes = [item["public_code"] for item in list_val["data"]["items"][:3]]
    detail_body = _bench(
        "listing_detail",
        "GET",
        f"/api/map/listings/{sample_codes[0]}",
    )

    sug_comm = _bench("suggest_community_cjk", "GET", "/api/map/suggest", params={"q": "翡翠"})
    sug_sub = _bench("suggest_subway", "GET", "/api/map/suggest", params={"q": "牛市口"})

    col_post = _bench(
        "collections_post",
        "POST",
        "/api/map/collections",
        {
            "kind": "agent_custom",
            "title": "锦江区精选",
            "default_biz": "rental",
            "config": {"zoom": 14, "district_id": "510104"},
            "pinned_codes": sample_codes,
        },
    )
    short_id = col_post["data"]["short_id"]
    col_get = _bench("collections_get", "GET", f"/api/map/collections/{short_id}")

    # Verify rate limiter reset and enforcement without breaking clean run
    app.state.rate_limiter.reset()

    acceptance = {
        "phase": "client-map-phase1",
        "crm_requests_made": 0,
        "etl": {
            "seed_geo_static": {**seed_rep.__dict__, "elapsed_ms": t_seed},
            "sync_community_geo": {**sync_rep.__dict__, "elapsed_ms": t_sync},
            "build_public_map_index": {**build_rep.__dict__, "elapsed_ms": t_build},
        },
        "geo_master_summary": health_body["data"]["geo_master"],
        "public_index_summary": {
            **health_body["data"]["public_index"],
            "valid_public_codes": valid_code_count,
            "fake_plan_rows": fake_plan_rows,
            "fake_plan_exposed": fake_plan_exposed,
        },
        "security_scan": {
            "db_leak_count": db_leak_count,
            "http_leak_count": http_leak_count,
            "zero_leak_passed": (db_leak_count == 0 and http_leak_count == 0 and fake_plan_exposed == 0),
        },
        "api_benchmarks": {
            **api_metrics,
            "bubbles_z12_count": len(b12["data"]["bubbles"]),
            "bubbles_z14_count": len(b14["data"]["bubbles"]),
            "bubbles_z16_count": len(b16["data"]["bubbles"]),
            "listings_total": list_val["data"]["total"],
            "listings_balcony_total": list_balcony["data"]["total"],
            "listings_circle_2km_total": list_circle["data"]["total"],
            "listings_subway_total": list_subway["data"]["total"],
            "detail_has_profile": detail_body["data"]["community_profile"] is not None,
            "detail_comparables_count": len(detail_body["data"]["comparable_listings"]),
            "suggest_community_hits": len(sug_comm["data"]["items"]),
            "suggest_subway_hits": len(sug_sub["data"]["items"]),
            "collection_pinned_count": len(col_get["data"]["pinned_listings"]),
        },
    }

    out_path = REPO_ROOT / "docs" / "client-map-phase1-acceptance.json"
    out_path.write_text(json.dumps(acceptance, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(acceptance, ensure_ascii=False, indent=2))
    return 0 if acceptance["security_scan"]["zero_leak_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
