"""Verify live commercial reads and an isolated archive snapshot; never deploys.

Run with the connector environment and an explicit existing credential store.
The credential store is loaded once and all refreshes stay in memory. Archive
databases are created in a TemporaryDirectory. Vision model calls are mocked.
Only aggregate counts, check names and public error codes leave this process.
"""
from __future__ import annotations
import argparse
import dataclasses
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

class VerificationFailure(RuntimeError):
    pass

class MemoryCredentials:
    def __init__(self, active):
        self.active = active
    def load_active(self):
        return self.active
    def save(self, credential):
        self.active = credential
    def invalidate(self, *args, **kwargs):
        self.active = None
    def clear_expired(self, *args, **kwargs):
        return 0

def verify(path: Path, *, adapter_only: bool = False) -> dict:
    logging.disable(logging.CRITICAL)
    from app.infrastructure.windows_dpapi_credential_store import _deserialize
    from app.infrastructure.settings import Settings
    from app.infrastructure.kecom_qr_bootstrap import KeComQrBootstrapProvider
    from app.infrastructure.kecom_session_provider import KecomSessionProvider
    from app.infrastructure.kecom_crm_client import KecomCrmClient
    from app.application.service import ConnectorService
    from app.domain.models import CommercialListingFilters, CommercialListingPage

    report = {"mode": "live_adapter+isolated_snapshot_archive+mock_vision", "checks": {}, "samples": []}
    def check(name, ok):
        report["checks"][name] = bool(ok)
        if not ok:
            raise VerificationFailure(name)
    before = path.read_bytes()
    memory = MemoryCredentials(_deserialize(before))
    cfg = Settings(qr_login_auto_start=False, session_watchdog_enabled=False,
                   rental_archive_enabled=False, sale_archive_enabled=False,
                   commercial_rental_archive_enabled=False,
                   commercial_sale_archive_enabled=False)
    bootstrap = KeComQrBootstrapProvider(cfg)
    session = KecomSessionProvider(cfg, memory, bootstrap)
    captured = []
    class RecordingSession:
        def __getattr__(self, name):
            return getattr(session, name)
        def authorized_fetch(self, request):
            response = session.authorized_fetch(request)
            time.sleep(0.65)
            captured.append((request, response))
            return response
    client = KecomCrmClient(RecordingSession())
    live_service = ConnectorService(settings=cfg, session_provider=session, crm_client=client)
    snapshots = {}
    details = {}
    unsafe = {"phone", "mobile", "telephone", "ucid", "user_name", "uploader_name",
              "holder_info", "creator_info", "upload_info", "user_info",
              "physical_floor", "floor_name", "house_name", "unit_name", "signal_floor"}
    def unsafe_keys(value):
        found = set()
        if isinstance(value, dict):
            for k, v in value.items():
                if str(k).lower() in unsafe:
                    found.add(str(k))
                found |= unsafe_keys(v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                found |= unsafe_keys(v)
        return found
    try:
        for trade, kind, expected_type in [
            ("rental", "office", 13), ("rental", "shop", 15),
            ("sale", "office", 14), ("sale", "shop", 16)
        ]:
            filters = CommercialListingFilters(trade_type=trade, property_type=kind, page_size=50)
            page = client.search_commercial_listings(filters)
            check(f"{expected_type}_live_nonempty", bool(page.items))
            list_response = captured[-1][1].body
            raw_data = list_response.get("data", {}) if isinstance(list_response, dict) else {}
            raw_rows = raw_data.get("list", [])
            check(f"{expected_type}_city_and_type", bool(raw_rows) and all(
                str(x.get("city_id")) == "510100" and int(x.get("del_type", 0)) == expected_type
                for x in raw_rows
            ))
            raw_by_id = {str(x["housedel_code"]): x for x in raw_rows}
            item = next((x for x in page.items if x.raw_listing_id in raw_by_id
                         and raw_by_id[x.raw_listing_id].get("has_img")), page.items[0])
            check(f"{expected_type}_delegate_identity", bool(item.listing_id)
                  and item.raw_listing_id in raw_by_id)
            raw = raw_by_id[item.raw_listing_id]
            check(f"{expected_type}_normalized_type", item.property_type == kind and item.trade_type == trade)
            actual_price = item.monthly_rent_yuan if trade == "rental" else item.total_price_yuan
            check(f"{expected_type}_whole_property_price",
                  actual_price is not None and abs(float(actual_price) - float(raw["total_price"])) < 0.01)
            detail = client.get_commercial_listing_detail(item.listing_id, trade_type=trade)
            check(f"{expected_type}_detail_identity", detail.listing_id == item.listing_id)
            check(f"{expected_type}_safe_detail", not unsafe_keys(dataclasses.asdict(detail)))
            snapshots[(trade, kind)] = item
            details[(trade, item.listing_id)] = detail
            report["samples"].append({
                "trade_type": trade, "property_type": kind, "del_type": expected_type,
                "upstream_total_at_probe": page.total, "readable_page_rows": len(page.items),
                "normalized_photo_count": len(detail.photos),
                "normalized_floor_plan_count": len(set(detail.floor_plan_images) | ({detail.floor_plan_image_url} if detail.floor_plan_image_url else set())),
            })
        from app.application.archive_vision import default_download_image
        report["real_image_downloads"] = {}
        for image_kind in ("floor_plan", "real_photo"):
            url = next((p.url for d in details.values() for p in d.photos if p.kind == image_kind), None)
            check(image_kind + "_reference_available", bool(url))
            blob = default_download_image(url)
            check(image_kind + "_real_cdn_download", bool(blob and blob.startswith(b"\xff\xd8")))
            report["real_image_downloads"][image_kind] = {"bytes": len(blob), "jpeg": True}
        if adapter_only:
            report["result"] = "passed"
            report["mode"] = "live_adapter_only"
            return report
        from app.infrastructure.commercial_archive_store import CommercialArchiveStore
        from app.application.commercial_archive import CommercialArchiveRunner
        from app.application.archive_vision import _batch
        from app.application.archive_photo_vision import _photo_batch
        from fastapi.testclient import TestClient
        import app.main as main_module
        class SnapshotService:
            def __getattr__(self, name):
                return getattr(live_service, name)
            def search_commercial_listings(self, filters):
                kind = filters.property_type
                if kind not in ("office", "shop"):
                    raise VerificationFailure("explicit_property_scan_required")
                item = snapshots[(filters.trade_type, kind)]
                return CommercialListingPage(items=(item,), trade_type=filters.trade_type,
                    page=filters.page, page_size=filters.page_size, total=1,
                    has_more=False, request_id="isolated-live-snapshot")
            def get_commercial_listing_detail(self, listing_id, *, trade_type, **kwargs):
                return details[(trade_type, listing_id)]
        snapshot_service = SnapshotService()
        with tempfile.TemporaryDirectory(prefix="commercial-archive-verification-") as td:
            root = Path(td)
            updates = {
                "rental_archive_db_path": str(root / "rental.sqlite3"),
                "sale_archive_db_path": str(root / "sale.sqlite3"),
                "commercial_rental_archive_db_path": str(root / "commercial_rental.sqlite3"),
                "commercial_sale_archive_db_path": str(root / "commercial_sale.sqlite3"),
                "commercial_rental_archive_enabled": True,
                "commercial_sale_archive_enabled": True,
            }
            enabled = dataclasses.replace(cfg, **updates)
            runners = {}
            moment = datetime(2026, 11, 30, 4, 0, tzinfo=UTC)
            for trade in ("rental", "sale"):
                db = getattr(enabled, f"commercial_{trade}_archive_db_path")
                store = CommercialArchiveStore(db, trade_type=trade)
                runner = CommercialArchiveRunner(enabled, snapshot_service, store, trade_type=trade,
                    sleep=lambda _: None, now=lambda: moment, uniform=lambda a, b: 0)
                for _ in range(8):
                    result = runner.run_tick()
                    if store.counts()[0] >= 2 and store.detail_counts().get("complete", 0) >= 2:
                        break
                total, active = store.counts()
                counts = store.detail_counts()
                # Accommodate the project's established detail status spelling.
                complete = sum(v for k, v in counts.items() if str(k).lower() == "complete")
                check(f"{trade}_snapshot_rows", total == 2 and active == 2)
                check(f"{trade}_snapshot_details", complete == 2)
                rows, _ = store.list_listings()
                check(f"{trade}_persisted_privacy", not any(unsafe_keys(x.payload) for x in rows))
                runners[trade] = runner
            rental = enabled.commercial_rental_archive_db_path
            sale = enabled.commercial_sale_archive_db_path
            vision = str(root / "vision.sqlite3")
            fp_metrics = _batch(None, None, vision, 30, 100,
                lambda url: b"\xff\xd8" + url.encode(),
                lambda blob: ("户型图", "readable", ["卫生间"], {}),
                commercial_rental_db=rental, commercial_sale_db=sale)
            photo_metrics = _photo_batch(None, None, vision, 16, 100, 2,
                lambda url: b"\xff\xd8" + url.encode(),
                lambda blob, room: {"property_type": "unknown", "scene": "other", "features": []},
                commercial_rental_db=rental, commercial_sale_db=sale)
            with sqlite3.connect(vision) as conn:
                floor_counts = dict(conn.execute("SELECT biz,COUNT(*) FROM listing_vision GROUP BY biz"))
                photo_counts = dict(conn.execute("SELECT biz,COUNT(*) FROM listing_photo_vision GROUP BY biz"))
            for biz in ("commercial_rental", "commercial_sale"):
                check(biz + "_floor_summary_namespace", floor_counts.get(biz) == 2)
                check(biz + "_photo_summary_namespace", photo_counts.get(biz) == 2)
            report["vision_namespaces"] = {"floor_plan": floor_counts, "photo": photo_counts}
            report["vision"] = {"floor_plan": {k:v for k,v in fp_metrics.items() if isinstance(v,(int,float,bool)) or k == "status"}, "photo": {k:v for k,v in photo_metrics.items() if isinstance(v,(int,float,bool)) or k == "status"}, "model_calls": "mocked"}
            disabled = dataclasses.replace(enabled, commercial_rental_archive_enabled=False,
                commercial_sale_archive_enabled=False)
            os.environ["CC_ARCHIVE_VISION_DB_PATH"] = vision
            old_builder = main_module.build_providers
            main_module.build_providers = lambda _: (session, client)
            try:
                web = main_module.create_app(disabled)
            finally:
                main_module.build_providers = old_builder
            for trade, runner in runners.items():
                setattr(web.state, f"crm_commercial_{trade}_archive_runner", runner)
            http = TestClient(web)
            api = {}
            for trade in ("rental", "sale"):
                for suffix in ("status", "listings"):
                    route = f"/api/v1/archive/commercial_{trade}/{suffix}"
                    response = http.get(route)
                    api[route] = response.status_code
                    check(f"{trade}_{suffix}_http", response.status_code == 200)
                response = http.get(f"/api/v1/archive/commercial_{trade}/dashboard")
                check(f"{trade}_dashboard_http", response.status_code == 200)
            response = http.get("/api/v1/archive/vision/status")
            check("vision_status_http", response.status_code == 200)
            response = http.get("/archive")
            check("archive_page_http", response.status_code == 200)
            report["api_statuses"] = api
            report["archive_counts"] = {trade: runner.store.counts() for trade, runner in runners.items()}
            http.close()
        report["result"] = "passed"
    except Exception as exc:
        exc.verification_report = report
        raise
    finally:
        report["credential_file_unchanged"] = hashlib.sha256(before).digest() == hashlib.sha256(path.read_bytes()).digest()
        closer = getattr(session, "close", None)
        if callable(closer):
            closer()
        bootstrap.close()
    return report

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--credential-store", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--adapter-only", action="store_true")
    args = parser.parse_args()
    try:
        report = verify(args.credential_store, adapter_only=args.adapter_only)
        code = 0
    except Exception as exc:
        report = getattr(exc, "verification_report", {})
        report.update({"result": "failed", "error_type": type(exc).__name__,
                  "error_code": getattr(exc, "code", None)})
        if isinstance(exc, VerificationFailure):
            report["failed_check"] = str(exc)
        code = 1
    text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return code

if __name__ == "__main__":
    raise SystemExit(main())
