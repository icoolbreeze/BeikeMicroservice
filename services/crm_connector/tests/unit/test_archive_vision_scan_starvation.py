"""Behavioral regression tests for four-source scan starvation, delta refresh, fairness, and bounds."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[2]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from app.application import archive_photo_vision as apv
from app.application import archive_vision as av
from app.infrastructure.archive_vision_store import ArchiveVisionStore
from app.infrastructure.commercial_archive_store import (
    CommercialArchiveListingRow,
    CommercialArchiveStore,
)
from app.infrastructure.rental_archive_store import ArchiveListingRow, RentalArchiveStore
from app.infrastructure.sale_archive_store import SaleArchiveStore


def _now_at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 1, hour, minute, tzinfo=UTC)


def _rental_row(
    listing_id: str,
    *,
    fp_url: str | None = None,
    photo_url: str | None = None,
    version: int = 1,
) -> ArchiveListingRow:
    list_obj: dict[str, object] = {"listing_id": listing_id}
    if fp_url:
        list_obj["floor_plan_image_url"] = fp_url
    if photo_url:
        list_obj["title_image_url"] = photo_url
    payload: dict[str, object] = {"listing_id": listing_id, "list": list_obj}
    return ArchiveListingRow(
        listing_id=listing_id,
        district_id="510104",
        price_band="0,2000",
        del_type=2,
        community="测试小区",
        payload=payload,
        content_hash=f"h-{listing_id}-{fp_url}-{photo_url}-v{version}",
    )


def _commercial_row(
    listing_id: str,
    trade_type: str,
    property_type: str,
    *,
    fp_url: str | None = None,
    photo_url: str | None = None,
    version: int = 1,
) -> CommercialArchiveListingRow:
    raw_id = listing_id.rsplit(":", 1)[-1]
    list_obj: dict[str, object] = {"listing_id": listing_id}
    if fp_url:
        list_obj["floor_plan_image_url"] = fp_url
    if photo_url:
        list_obj["title_image_url"] = photo_url
    payload: dict[str, object] = {
        "listing_id": listing_id,
        "raw_listing_id": raw_id,
        "trade_type": trade_type,
        "property_type": property_type,
        "del_type": 15 if property_type == "shop" else 14,
        "list": list_obj,
    }
    return CommercialArchiveListingRow(
        listing_id=listing_id,
        raw_listing_id=raw_id,
        trade_type=trade_type,
        property_type=property_type,
        source_system="listing-de.ke.com",
        district_id="23009111",
        price_band=None,
        unit_key=f"{trade_type}:{property_type}",
        community="测试商圈",
        payload=payload,
        content_hash=f"ch-{listing_id}-{fp_url}-{photo_url}-v{version}",
        del_type=15 if property_type == "shop" else 14,
    )


def _fp_model(_blob: bytes):
    labels = ["商铺", "首层", "阳台"]
    return "户型图", "readable", labels, {"image_kind": "户型图", "readability": "readable", "labels": labels}


def _photo_model(_blob: bytes, _room: str) -> dict:
    return {
        "property_type": "shop",
        "scene": "shopfront",
        "shop_is_street_level": True,
        "features": ["门头", "玻璃门"],
    }


def _make_fp_runner(
    rental_db: str | None,
    sale_db: str | None,
    comm_rental_db: str | None,
    comm_sale_db: str | None,
    vision_db: str,
    *,
    batch_size: int = 4,
    scan_size: int = 50,
    downloads: list[str] | None = None,
):
    def down(url: str) -> bytes:
        if downloads is not None:
            downloads.append(url)
        return b"\xff\xd8" + url.encode("utf-8")

    return av.ArchiveVisionRunner(
        rental_db,
        sale_db,
        vision_db,
        batch_size=batch_size,
        scan_size=scan_size,
        min_free_gib=0.0,
        min_request_interval=0.0,
        downloader=down,
        model_caller=_fp_model,
        window_start="00:00",
        window_end="23:59",
        now=lambda: _now_at(12),
        commercial_rental_db=comm_rental_db,
        commercial_sale_db=comm_sale_db,
    )


def _make_photo_runner(
    rental_db: str | None,
    sale_db: str | None,
    comm_rental_db: str | None,
    comm_sale_db: str | None,
    vision_db: str,
    *,
    batch_size: int = 4,
    scan_size: int = 50,
    downloads: list[str] | None = None,
):
    def down(url: str) -> bytes:
        if downloads is not None:
            downloads.append(url)
        return b"\xff\xd8" + url.encode("utf-8")

    return apv.ArchivePhotoVisionRunner(
        rental_db,
        sale_db,
        vision_db,
        batch_size=batch_size,
        scan_size=scan_size,
        min_free_gib=0.0,
        min_request_interval=0.0,
        downloader=down,
        model_caller=_photo_model,
        window_start="00:00",
        window_end="23:59",
        now=lambda: _now_at(12),
        commercial_rental_db=comm_rental_db,
        commercial_sale_db=comm_sale_db,
    )


def _source_pairs_key(prefix: str, r: str | None, s: str | None, cr: str | None, cs: str | None) -> str:
    pairs = [
        (b, p)
        for b, p in (("rent", r), ("sale", s), ("commercial_rental", cr), ("commercial_sale", cs))
        if p
    ]
    return prefix + hashlib.sha256(json.dumps(pairs).encode()).hexdigest()[:16]


def test_new_source_additions_not_starved_by_large_backlog_floor_plan_and_photo(tmp_path: Path) -> None:
    r_db = str(tmp_path / "rental.sqlite3")
    s_db = str(tmp_path / "sale.sqlite3")
    cr_db = str(tmp_path / "comm_rental.sqlite3")
    cs_db = str(tmp_path / "comm_sale.sqlite3")
    v_db = str(tmp_path / "vision.sqlite3")

    r_store = RentalArchiveStore(r_db)
    s_store = SaleArchiveStore(s_db)
    cr_store = CommercialArchiveStore(cr_db, trade_type="rental")
    cs_store = CommercialArchiveStore(cs_db, trade_type="sale")

    t0 = _now_at(1, 0)
    for i in range(40):
        r_store.upsert_list_row(
            _rental_row(f"r{i:04d}", fp_url=f"https://img.ljcdn.com/r_fp_{i}.jpg", photo_url=f"https://img.ljcdn.com/r_ph_{i}.jpg"),
            run_id=1,
            now=t0,
        )
        s_store.upsert_list_row(
            _rental_row(f"s{i:04d}", fp_url=f"https://img.ljcdn.com/s_fp_{i}.jpg", photo_url=f"https://img.ljcdn.com/s_ph_{i}.jpg"),
            run_id=1,
            now=t0,
        )
    for i in (5000, 5001):
        cr_store.upsert_list_row(
            _commercial_row(
                f"rental:shop:{i}",
                "rental",
                "shop",
                fp_url=f"https://img.ljcdn.com/cr_fp_{i}.jpg",
                photo_url=f"https://img.ljcdn.com/cr_ph_{i}.jpg",
            ),
            run_id=1,
            now=t0,
        )
        cs_store.upsert_list_row(
            _commercial_row(
                f"sale:shop:{i}",
                "sale",
                "shop",
                fp_url=f"https://img.ljcdn.com/cs_fp_{i}.jpg",
                photo_url=f"https://img.ljcdn.com/cs_ph_{i}.jpg",
            ),
            run_id=1,
            now=t0,
        )

    fp_downloads: list[str] = []
    ph_downloads: list[str] = []
    fp_runner = _make_fp_runner(r_db, s_db, cr_db, cs_db, v_db, batch_size=4, scan_size=20, downloads=fp_downloads)
    ph_runner = _make_photo_runner(r_db, s_db, cr_db, cs_db, v_db, batch_size=4, scan_size=20, downloads=ph_downloads)

    # First two batches finish the initial 2 commercial rows/source while residential still has 35+ backlog.
    for _ in range(2):
        fp_runner.run_once()
        ph_runner.run(watch=False) if False else None

    # Use _photo_batch directly for single-batch stepping on photo worker (Runner.run_once isn't defined on photo runner)
    for _ in range(2):
        apv._photo_batch(
            r_db,
            s_db,
            v_db,
            4,
            20,
            5,
            lambda u: (ph_downloads.append(u) or (b"\xff\xd8" + u.encode())),
            _photo_model,
            commercial_rental_db=cr_db,
            commercial_sale_db=cs_db,
        )

    store = ArchiveVisionStore(v_db)
    fp_key = _source_pairs_key("scan-v2:", r_db, s_db, cr_db, cs_db)
    ph_key = _source_pairs_key("photo-scan-v2:", r_db, s_db, cr_db, cs_db)
    fp_state = json.loads(store.get_meta(fp_key))
    ph_state = json.loads(store.get_meta(ph_key))
    assert fp_state["sources"]["commercial_rental"]["done"] is True
    assert fp_state["sources"]["commercial_sale"]["done"] is True
    assert fp_state["sources"]["rent"]["done"] is False
    assert ph_state["sources"]["commercial_rental"]["done"] is True
    assert ph_state["sources"]["rent"]["done"] is False

    # Run one unchanged batch: commercial stays done and scans zero extra rows.
    m_idle_fp = fp_runner.run_once()
    m_idle_ph = apv._photo_batch(
        r_db,
        s_db,
        v_db,
        4,
        20,
        5,
        lambda u: (ph_downloads.append(u) or (b"\xff\xd8" + u.encode())),
        _photo_model,
        commercial_rental_db=cr_db,
        commercial_sale_db=cs_db,
    )
    assert m_idle_fp["cache_hit"] == 0 and m_idle_fp["attempted"] == 4
    assert m_idle_ph["cache_hit"] == 0 and m_idle_ph["attempted"] == 4

    # Now add new commercial rows (both < old_upper e.g. rental:office:1001 and > old_upper, plus no-image).
    t1 = _now_at(7, 0)
    cr_store.upsert_list_row(
        _commercial_row("rental:office:1001", "rental", "office", fp_url="https://img.ljcdn.com/cr_new_off_fp.jpg", photo_url="https://img.ljcdn.com/cr_new_off_ph.jpg"),
        run_id=2,
        now=t1,
    )
    cr_store.upsert_list_row(
        _commercial_row("rental:shop:6001", "rental", "shop", fp_url="https://img.ljcdn.com/cr_new_shop_fp.jpg", photo_url="https://img.ljcdn.com/cr_new_shop_ph.jpg"),
        run_id=2,
        now=t1,
    )
    cr_store.upsert_list_row(
        _commercial_row("rental:shop:6002", "rental", "shop", fp_url=None, photo_url=None),
        run_id=2,
        now=t1,
    )
    cs_store.upsert_list_row(
        _commercial_row("sale:office:1001", "sale", "office", fp_url="https://img.ljcdn.com/cs_new_off_fp.jpg", photo_url="https://img.ljcdn.com/cs_new_off_ph.jpg"),
        run_id=2,
        now=t1,
    )

    # Run 2 bounded batches (budget=4 each): both residential AND new commercial rows are processed fairly.
    fp_downloads.clear()
    ph_downloads.clear()
    for _ in range(2):
        fp_runner.run_once()
        apv._photo_batch(
            r_db,
            s_db,
            v_db,
            4,
            20,
            5,
            lambda u: (ph_downloads.append(u) or (b"\xff\xd8" + u.encode())),
            _photo_model,
            commercial_rental_db=cr_db,
            commercial_sale_db=cs_db,
        )

    assert any("r_fp_" in u for u in fp_downloads)
    assert any("cr_new_off_fp" in u for u in fp_downloads)
    assert any("cr_new_shop_fp" in u for u in fp_downloads)
    assert any("cs_new_off_fp" in u for u in fp_downloads)

    assert any("r_ph_" in u for u in ph_downloads)
    assert any("cr_new_off_ph" in u for u in ph_downloads)
    assert any("cr_new_shop_ph" in u for u in ph_downloads)
    assert any("cs_new_off_ph" in u for u in ph_downloads)

    # Residential backlog is still incomplete, yet all new commercial rows (including < old_upper and no-image) landed.
    fp_state_after = json.loads(store.get_meta(fp_key))
    assert fp_state_after["sources"]["rent"]["done"] is False
    assert store.get_listing_vision("commercial_rental", "rental:office:1001")["vision_status"] == "ready"
    assert store.get_listing_vision("commercial_rental", "rental:shop:6001")["vision_status"] == "ready"
    assert store.get_listing_vision("commercial_rental", "rental:shop:6002")["floor_plan_status"] == "absent"
    assert store.get_listing_vision("commercial_sale", "sale:office:1001")["vision_status"] == "ready"

    assert store.get_listing_photo_vision("commercial_rental", "rental:office:1001")["photo_status"] == "ready"
    assert store.get_listing_photo_vision("commercial_rental", "rental:shop:6001")["photo_status"] == "ready"
    assert store.get_listing_photo_vision("commercial_rental", "rental:shop:6002")["photo_status"] == "absent"
    assert store.get_listing_photo_vision("commercial_sale", "sale:office:1001")["photo_status"] == "ready"


def test_old_row_detail_backfill_and_image_change_processed_while_backlog_pending(tmp_path: Path) -> None:
    r_db = str(tmp_path / "rental.sqlite3")
    cr_db = str(tmp_path / "comm_rental.sqlite3")
    v_db = str(tmp_path / "vision.sqlite3")

    r_store = RentalArchiveStore(r_db)
    cr_store = CommercialArchiveStore(cr_db, trade_type="rental")
    t0 = _now_at(1, 0)
    for i in range(40):
        r_store.upsert_list_row(
            _rental_row(f"r{i:04d}", fp_url=f"https://img.ljcdn.com/r_fp_{i}.jpg", photo_url=f"https://img.ljcdn.com/r_ph_{i}.jpg"),
            run_id=1,
            now=t0,
        )

    # 100: initially no images; 101: old list images; 102: unchanged baseline
    cr_store.upsert_list_row(_commercial_row("rental:shop:100", "rental", "shop"), run_id=1, now=t0)
    cr_store.upsert_list_row(
        _commercial_row("rental:shop:101", "rental", "shop", fp_url="https://img.ljcdn.com/old_fp.jpg", photo_url="https://img.ljcdn.com/old_ph.jpg"),
        run_id=1,
        now=t0,
    )
    cr_store.upsert_list_row(
        _commercial_row("rental:shop:102", "rental", "shop", fp_url="https://img.ljcdn.com/keep_fp.jpg", photo_url="https://img.ljcdn.com/keep_ph.jpg"),
        run_id=1,
        now=t0,
    )

    fp_downloads: list[str] = []
    ph_downloads: list[str] = []
    fp_runner = _make_fp_runner(r_db, None, cr_db, None, v_db, batch_size=4, scan_size=20, downloads=fp_downloads)

    # Finish commercial_rental initial 3 rows while rent still has >30 backlog.
    for _ in range(2):
        fp_runner.run_once()
        apv._photo_batch(
            r_db,
            None,
            v_db,
            4,
            20,
            5,
            lambda u: (ph_downloads.append(u) or (b"\xff\xd8" + u.encode())),
            _photo_model,
            commercial_rental_db=cr_db,
        )

    store = ArchiveVisionStore(v_db)
    assert store.get_listing_vision("commercial_rental", "rental:shop:100")["floor_plan_status"] == "absent"
    assert store.get_listing_photo_vision("commercial_rental", "rental:shop:100")["photo_status"] == "absent"
    assert store.get_listing_vision("commercial_rental", "rental:shop:101")["source_url"] == "https://img.ljcdn.com/old_fp.jpg"

    # Mutate commercial_rental while rent is still unfinished:
    # 1) Detail backfill on 100 (absent -> has detail floor plan + photo)
    t1 = _now_at(5, 0)
    cr_store.mark_detail(
        "rental:shop:100",
        status="complete",
        detail={
            "image_list": [
                {"desc": "户型图", "src": "https://img.ljcdn.com/det_fp_100.jpg"},
                {"desc": "门头", "src": "https://img.ljcdn.com/det_ph_100.jpg"},
            ]
        },
        captured_at=t1,
    )
    # 2) List image replacement on 101
    cr_store.upsert_list_row(
        _commercial_row("rental:shop:101", "rental", "shop", fp_url="https://img.ljcdn.com/new_fp_101.jpg", photo_url="https://img.ljcdn.com/new_ph_101.jpg", version=2),
        run_id=2,
        now=t1,
    )
    # 3) Unchanged heartbeat on 102 (only last_seen_at updates, content_hash unchanged)
    cr_store.upsert_list_row(
        _commercial_row("rental:shop:102", "rental", "shop", fp_url="https://img.ljcdn.com/keep_fp.jpg", photo_url="https://img.ljcdn.com/keep_ph.jpg", version=1),
        run_id=2,
        now=t1,
    )

    fp_downloads.clear()
    ph_downloads.clear()
    for _ in range(2):
        fp_runner.run_once()
        apv._photo_batch(
            r_db,
            None,
            v_db,
            4,
            20,
            5,
            lambda u: (ph_downloads.append(u) or (b"\xff\xd8" + u.encode())),
            _photo_model,
            commercial_rental_db=cr_db,
        )

    assert "https://img.ljcdn.com/det_fp_100.jpg" in fp_downloads
    assert "https://img.ljcdn.com/new_fp_101.jpg" in fp_downloads
    assert "https://img.ljcdn.com/keep_fp.jpg" not in fp_downloads
    assert "https://img.ljcdn.com/det_ph_100.jpg" in ph_downloads
    assert "https://img.ljcdn.com/new_ph_101.jpg" in ph_downloads
    assert "https://img.ljcdn.com/keep_ph.jpg" not in ph_downloads

    lv100 = store.get_listing_vision("commercial_rental", "rental:shop:100")
    lv101 = store.get_listing_vision("commercial_rental", "rental:shop:101")
    pv100 = store.get_listing_photo_vision("commercial_rental", "rental:shop:100")
    pv101 = store.get_listing_photo_vision("commercial_rental", "rental:shop:101")
    assert lv100["vision_status"] == "ready" and lv100["source_url"] == "https://img.ljcdn.com/det_fp_100.jpg"
    assert lv101["vision_status"] == "ready" and lv101["source_url"] == "https://img.ljcdn.com/new_fp_101.jpg"
    assert pv100["photo_status"] == "ready" and pv100["analyzed_photo_count"] == 1
    assert pv101["photo_status"] == "ready" and pv101["image_set_sha256"] == av.image_set_fingerprint(["https://img.ljcdn.com/new_ph_101.jpg"])

    # Unchanged subsequent batch does NOT rescan 100/101/102.
    m_next_fp = fp_runner.run_once()
    m_next_ph = apv._photo_batch(
        r_db,
        None,
        v_db,
        4,
        20,
        5,
        lambda u: (ph_downloads.append(u) or (b"\xff\xd8" + u.encode())),
        _photo_model,
        commercial_rental_db=cr_db,
    )
    assert m_next_fp["cache_hit"] == 0
    assert m_next_ph["cache_hit"] == 0


def test_no_meaningless_rescan_no_infinite_loop_and_bounded_reads(tmp_path: Path, monkeypatch) -> None:
    r_db = str(tmp_path / "rental.sqlite3")
    cr_db = str(tmp_path / "comm_rental_bounded.sqlite3")
    v_db = str(tmp_path / "vision.sqlite3")

    r_store = RentalArchiveStore(r_db)
    cr_store = CommercialArchiveStore(cr_db, trade_type="rental")
    t0 = _now_at(1, 0)
    for i in range(60):
        r_store.upsert_list_row(
            _rental_row(f"r{i:04d}", fp_url=f"https://img.ljcdn.com/r_fp_{i}.jpg"),
            run_id=1,
            now=t0,
        )
    for i in range(20):
        cr_store.upsert_list_row(
            _commercial_row(f"rental:shop:{i:04d}", "rental", "shop", fp_url="https://img.ljcdn.com/shared_comm.jpg"),
            run_id=1,
            now=t0,
        )

    fp_runner = _make_fp_runner(r_db, None, cr_db, None, v_db, batch_size=20, scan_size=40)
    # Batch 1..2: commercial_rental finishes its 20 rows (done=True), while rent still has >30 backlog (done=False).
    for _ in range(3):
        fp_runner.run_once()
        st_json = json.loads(ArchiveVisionStore(v_db).get_meta(_source_pairs_key("scan-v2:", r_db, None, cr_db, None)))
        if st_json["sources"]["commercial_rental"]["done"]:
            break
    assert st_json["sources"]["commercial_rental"]["done"] is True
    assert st_json["sources"]["rent"]["done"] is False

    # Touch commercial_rental with unchanged heartbeats (only last_seen_at updates, content_hash unchanged).
    for i in range(10):
        cr_store.upsert_list_row(
            _commercial_row(f"rental:shop:{i:04d}", "rental", "shop", fp_url="https://img.ljcdn.com/shared_comm.jpg"),
            run_id=2,
            now=_now_at(3, i),
        )

    payload_reads_on_comm: list[int] = []
    real_connect = sqlite3.connect

    class CountingCursor:
        def __init__(self, cur, sql=""):
            self.cur = cur
            self.sql = sql

        def __getattr__(self, name):
            return getattr(self.cur, name)

        def execute(self, sql, *args):
            self.sql = sql
            self.cur.execute(sql, *args)
            return self

        def _rec(self, rows):
            if "payload_json" in self.sql.lower() and "listing_current" in self.sql.lower():
                payload_reads_on_comm.append(len(rows))
            return rows

        def fetchall(self):
            return self._rec(self.cur.fetchall())

        def fetchone(self):
            r = self.cur.fetchone()
            if r is not None:
                self._rec([r])
            return r

        def __iter__(self):
            return iter(self.fetchall())

    class CountingConn:
        def __init__(self, c):
            object.__setattr__(self, "c", c)

        def __getattr__(self, name):
            return getattr(self.c, name)

        def __setattr__(self, name, value):
            if name == "c":
                object.__setattr__(self, name, value)
            else:
                setattr(self.c, name, value)

        def __enter__(self):
            self.c.__enter__()
            return self

        def __exit__(self, *a):
            return self.c.__exit__(*a)

        def execute(self, sql, *a):
            return CountingCursor(self.c.execute(sql, *a), sql)

    def wrapped_connect(db, *a, **kw):
        c = real_connect(db, *a, **kw)
        return CountingConn(c) if "comm_rental_bounded.sqlite3" in str(db) else c

    monkeypatch.setattr(sqlite3, "connect", wrapped_connect)

    # Full backfill (watch=False) completes remaining rent backlog without infinite looping or rescanning done commercial.
    total = _make_fp_runner(r_db, None, cr_db, None, v_db, batch_size=10, scan_size=40).run(watch=False)
    assert total["pass_complete"] is True
    # Only _reconcile_page reads individual rows (<=1 per query); ZERO bulk commercial scan pages!
    assert all(n <= 1 for n in payload_reads_on_comm), f"Unexpected bulk payload read on done commercial DB: {payload_reads_on_comm}"
    assert total["cache_hit"] == 0


def test_inactive_reactivated_and_legacy_scan_state_upgrade(tmp_path: Path) -> None:
    r_db = str(tmp_path / "rental.sqlite3")
    cr_db = str(tmp_path / "comm_rental.sqlite3")
    v_db = str(tmp_path / "vision.sqlite3")

    r_store = RentalArchiveStore(r_db)
    cr_store = CommercialArchiveStore(cr_db, trade_type="rental")
    t0 = _now_at(1, 0)
    for i in range(25):
        r_store.upsert_list_row(
            _rental_row(f"r{i:04d}", fp_url=f"https://img.ljcdn.com/r_fp_{i}.jpg", photo_url=f"https://img.ljcdn.com/r_ph_{i}.jpg"),
            run_id=1,
            now=t0,
        )
    cr_store.upsert_list_row(
        _commercial_row("rental:shop:100", "rental", "shop", fp_url="https://img.ljcdn.com/c_fp_100.jpg", photo_url="https://img.ljcdn.com/c_ph_100.jpg"),
        run_id=1,
        now=t0,
    )
    cr_store.upsert_list_row(
        _commercial_row("rental:shop:101", "rental", "shop", fp_url="https://img.ljcdn.com/c_fp_101.jpg", photo_url="https://img.ljcdn.com/c_ph_101.jpg"),
        run_id=1,
        now=t0,
    )

    # Seed legacy 01:15Z vision results & cached observations + legacy scan-v2 / photo-scan-v2 state (no 'wm' key).
    store = ArchiveVisionStore(v_db)
    for url in ("https://img.ljcdn.com/c_fp_100.jpg", "https://img.ljcdn.com/c_fp_101.jpg"):
        store.upsert_observation(
            url,
            image_sha256=f"sha-{url}",
            image_kind="户型图",
            readability="readable",
            status="ok",
            labels_json=json.dumps(["商铺"]),
            derived_json=json.dumps({"image_kind": "户型图", "readability": "readable", "labels": ["商铺"], "status": "ok"}),
            model_id=av._active_model_id(),
            prompt_version=av.PROMPT_VERSION,
            schema_version=av.SCHEMA_VERSION,
            rules_version=av.RULES_VERSION,
            labeled_at="2026-12-01T01:15:00+00:00",
        )
    for url in ("https://img.ljcdn.com/c_ph_100.jpg", "https://img.ljcdn.com/c_ph_101.jpg"):
        store.upsert_photo_observation(
            url,
            image_sha256=f"sha-{url}",
            room_hint="封面",
            scene="shopfront",
            status="ok",
            raw_json=json.dumps({"property_type": "shop", "scene": "shopfront", "features": ["门头"]}),
            derived_json=json.dumps({"property_type": "shop", "scene": "shopfront", "status": "ok"}),
            model_id=apv._active_photo_model_id(),
            prompt_version=apv.PHOTO_PROMPT_VERSION,
            schema_version=apv.PHOTO_SCHEMA_VERSION,
            rules_version=apv.PHOTO_RULES_VERSION,
            labeled_at="2026-12-01T01:15:00+00:00",
        )
    store.upsert_listing_vision(
        "commercial_rental",
        "rental:shop:100",
        {"floor_plan_status": "ok", "vision_status": "ready", "labeled_at": "2026-12-01T01:15:00+00:00"},
    )
    store.upsert_listing_vision(
        "commercial_rental",
        "rental:shop:101",
        {"floor_plan_status": "ok", "vision_status": "ready", "labeled_at": "2026-12-01T01:15:00+00:00"},
    )
    store.upsert_listing_photo_vision(
        "commercial_rental",
        "rental:shop:100",
        {"photo_status": "ready", "labeled_at": "2026-12-01T01:15:00+00:00"},
    )
    store.upsert_listing_photo_vision(
        "commercial_rental",
        "rental:shop:101",
        {"photo_status": "ready", "labeled_at": "2026-12-01T01:15:00+00:00"},
    )
    legacy_fp_state = {
        "next": 0,
        "sources": {
            "rent": {"after": "r0009", "upper": "r0024", "done": False},
            "commercial_rental": {"after": "rental:shop:101", "upper": "rental:shop:101", "done": True},
        },
    }
    fp_key = _source_pairs_key("scan-v2:", r_db, None, cr_db, None)
    ph_key = _source_pairs_key("photo-scan-v2:", r_db, None, cr_db, None)
    store.set_meta(fp_key, json.dumps(legacy_fp_state))
    store.set_meta(ph_key, json.dumps(legacy_fp_state))

    # Add 07:00Z commercial rows (new + detail backfill on 101) after legacy done=True.
    t_new = _now_at(7, 0)
    cr_store.upsert_list_row(
        _commercial_row("rental:office:050", "rental", "office", fp_url="https://img.ljcdn.com/c_fp_050.jpg", photo_url="https://img.ljcdn.com/c_ph_050.jpg"),
        run_id=2,
        now=t_new,
    )
    cr_store.mark_detail(
        "rental:shop:101",
        status="complete",
        detail={
            "image_list": [
                {"desc": "户型图", "src": "https://img.ljcdn.com/c_det_fp_101.jpg"},
                {"desc": "门头", "src": "https://img.ljcdn.com/c_det_ph_101.jpg"},
            ]
        },
        captured_at=t_new,
    )

    fp_downloads: list[str] = []
    ph_downloads: list[str] = []
    fp_runner = _make_fp_runner(r_db, None, cr_db, None, v_db, batch_size=6, scan_size=30, downloads=fp_downloads)
    fp_runner.run_once()
    apv._photo_batch(
        r_db,
        None,
        v_db,
        6,
        30,
        5,
        lambda u: (ph_downloads.append(u) or (b"\xff\xd8" + u.encode())),
        _photo_model,
        commercial_rental_db=cr_db,
    )

    # Residential resumed from r0010 (not r0000!), and commercial picked up 07:00Z rows immediately!
    assert not any(f"r_fp_{i}.jpg" in u for i in range(10) for u in fp_downloads)
    assert any("r_fp_10.jpg" in u for u in fp_downloads)
    assert store.get_listing_vision("commercial_rental", "rental:office:050")["vision_status"] == "ready"
    lv101 = store.get_listing_vision("commercial_rental", "rental:shop:101")
    assert lv101["vision_status"] == "ready"
    assert lv101["image_set_sha256"] == av.image_set_fingerprint(
        ["https://img.ljcdn.com/c_fp_101.jpg", "https://img.ljcdn.com/c_det_fp_101.jpg"]
    )
    assert store.get_listing_photo_vision("commercial_rental", "rental:office:050")["photo_status"] == "ready"
    pv101 = store.get_listing_photo_vision("commercial_rental", "rental:shop:101")
    assert pv101["photo_status"] == "ready"
    assert pv101["image_set_sha256"] == av.image_set_fingerprint(
        ["https://img.ljcdn.com/c_det_ph_101.jpg"]
    )

    # Drain any remaining commercial_rental rows into done=True while rent still has backlog.
    for _ in range(2):
        fp_runner.run_once()
        apv._photo_batch(
            r_db,
            None,
            v_db,
            6,
            30,
            5,
            lambda u: (ph_downloads.append(u) or (b"\xff\xd8" + u.encode())),
            _photo_model,
            commercial_rental_db=cr_db,
        )

    # Now deactivate rental:shop:100 while rent is still unfinished and commercial_rental is done=True.
    cr_store.deactivate_unseen(scope_district_id="23009111", property_type="shop", del_type=15, run_id=99)
    # Wait: run_id=99 marks BOTH 100 and 101 inactive; reactivate 101 via upsert_list_row afterwards.
    fp_runner.run_once()
    apv._photo_batch(
        r_db,
        None,
        v_db,
        6,
        30,
        5,
        lambda u: (ph_downloads.append(u) or (b"\xff\xd8" + u.encode())),
        _photo_model,
        commercial_rental_db=cr_db,
    )
    assert store.get_listing_vision("commercial_rental", "rental:shop:100")["vision_status"] == "inactive"
    assert store.get_listing_photo_vision("commercial_rental", "rental:shop:100")["photo_status"] == "inactive"

    # Reactivate rental:shop:100 without changing its content_hash!
    cr_store.upsert_list_row(
        _commercial_row("rental:shop:100", "rental", "shop", fp_url="https://img.ljcdn.com/c_fp_100.jpg", photo_url="https://img.ljcdn.com/c_ph_100.jpg"),
        run_id=3,
        now=_now_at(8, 0),
    )
    fp_runner.run_once()
    apv._photo_batch(
        r_db,
        None,
        v_db,
        6,
        30,
        5,
        lambda u: (ph_downloads.append(u) or (b"\xff\xd8" + u.encode())),
        _photo_model,
        commercial_rental_db=cr_db,
    )
    assert store.get_listing_vision("commercial_rental", "rental:shop:100")["vision_status"] == "ready"
    assert store.get_listing_photo_vision("commercial_rental", "rental:shop:100")["photo_status"] == "ready"

    # Also verify deleting a row from done commercial source marks both floor-plan and photo vision inactive.
    with sqlite3.connect(cr_db) as conn:
        conn.execute("DELETE FROM listing_current WHERE listing_id = 'rental:office:050'")
    fp_runner.run_once()
    apv._photo_batch(
        r_db,
        None,
        v_db,
        6,
        30,
        5,
        lambda u: (ph_downloads.append(u) or (b"\xff\xd8" + u.encode())),
        _photo_model,
        commercial_rental_db=cr_db,
    )
    assert store.get_listing_vision("commercial_rental", "rental:office:050")["vision_status"] == "inactive"
    assert store.get_listing_photo_vision("commercial_rental", "rental:office:050")["photo_status"] == "inactive"


def test_delta_multi_image_resume_and_synthetic_schema_update(tmp_path: Path) -> None:
    r_db = tmp_path / "rent_syn.sqlite3"
    cr_db = tmp_path / "comm_syn.sqlite3"
    v_db = str(tmp_path / "vision_syn.sqlite3")

    with sqlite3.connect(r_db) as conn:
        conn.execute("CREATE TABLE listing_current (listing_id TEXT PRIMARY KEY, payload_json TEXT, is_active INTEGER DEFAULT 1)")
        for i in range(15):
            p = {"listing_id": f"r{i:04d}", "list": {"floor_plan_image_url": f"https://img.ljcdn.com/rfp_{i}.jpg"}}
            conn.execute("INSERT INTO listing_current VALUES (?, ?, 1)", (f"r{i:04d}", json.dumps(p)))

    with sqlite3.connect(cr_db) as conn:
        conn.execute("CREATE TABLE listing_current (listing_id TEXT PRIMARY KEY, payload_json TEXT, is_active INTEGER DEFAULT 1)")
        p0 = {"listing_id": "c0", "list": {"floor_plan_image_url": "https://img.ljcdn.com/c0_a.jpg"}}
        conn.execute("INSERT INTO listing_current VALUES ('c0', ?, 1)", (json.dumps(p0),))

    runner = _make_fp_runner(str(r_db), None, str(cr_db), None, v_db, batch_size=1, scan_size=20)
    # Batch 1 -> r0000; Batch 2 -> c0 (now commercial is done=True while rent has 14 left).
    runner.run_once()
    runner.run_once()

    store = ArchiveVisionStore(v_db)
    fp_key = _source_pairs_key("scan-v2:", str(r_db), None, str(cr_db), None)
    assert json.loads(store.get_meta(fp_key))["sources"]["commercial_rental"]["done"] is True

    # Add a 2-image unseen row in commercial_rental; with batch_size=1, it will hit budget mid-listing!
    with sqlite3.connect(cr_db) as conn:
        p1 = {
            "listing_id": "c1",
            "list": {"floor_plan_image_url": "https://img.ljcdn.com/c1_a.jpg"},
            "detail": {"prospect": {"floor_plan_url": "https://img.ljcdn.com/c1_b.jpg"}},
        }
        conn.execute("INSERT INTO listing_current VALUES ('c1', ?, 1)", (json.dumps(p1),))

    # Batch 3 -> rent r0001; Batch 4 -> commercial c1 (1st image -> stale); Batch 5 -> rent r0002; Batch 6 -> commercial c1 (2nd image -> ready!)
    for _ in range(4):
        runner.run_once()
    assert store.get_listing_vision("commercial_rental", "c1")["vision_status"] == "ready"
    assert store.get_listing_vision("commercial_rental", "c1")["image_set_sha256"] == av.image_set_fingerprint(
        ["https://img.ljcdn.com/c1_a.jpg", "https://img.ljcdn.com/c1_b.jpg"]
    )

    # Raw payload_json UPDATE on existing row c0 in minimal synthetic schema (no timestamps/snapshot table)
    with sqlite3.connect(cr_db) as conn:
        p0_new = {"listing_id": "c0", "list": {"floor_plan_image_url": "https://img.ljcdn.com/c0_updated.jpg"}}
        conn.execute("UPDATE listing_current SET payload_json=? WHERE listing_id='c0'", (json.dumps(p0_new),))

    for _ in range(3):
        runner.run_once()
    assert store.get_listing_vision("commercial_rental", "c0")["source_url"] == "https://img.ljcdn.com/c0_updated.jpg"


def test_budget_fairness_when_commercial_has_large_delta_burst(tmp_path: Path) -> None:
    r_db = str(tmp_path / "rental.sqlite3")
    cr_db = str(tmp_path / "comm_rental.sqlite3")
    v_db = str(tmp_path / "vision.sqlite3")

    r_store = RentalArchiveStore(r_db)
    cr_store = CommercialArchiveStore(cr_db, trade_type="rental")
    t0 = _now_at(1, 0)
    for i in range(40):
        r_store.upsert_list_row(_rental_row(f"r{i:04d}", fp_url=f"https://img.ljcdn.com/r_fp_{i}.jpg"), run_id=1, now=t0)
    cr_store.upsert_list_row(
        _commercial_row("rental:shop:0001", "rental", "shop", fp_url="https://img.ljcdn.com/c_init.jpg"),
        run_id=1,
        now=t0,
    )

    downloads: list[str] = []
    runner = _make_fp_runner(r_db, None, cr_db, None, v_db, batch_size=4, scan_size=50, downloads=downloads)
    runner.run_once()  # r0000, c_init, r0001, r0002 -> commercial is done=True

    # Burst of 20 new commercial rows while rent still has 37 rows.
    t1 = _now_at(6, 0)
    for i in range(100, 120):
        cr_store.upsert_list_row(
            _commercial_row(f"rental:office:{i:04d}", "rental", "office", fp_url=f"https://img.ljcdn.com/c_burst_{i}.jpg"),
            run_id=2,
            now=t1,
        )

    for _ in range(3):
        downloads.clear()
        runner.run_once()
        rent_hits = sum(1 for u in downloads if "/r_fp_" in u)
        comm_hits = sum(1 for u in downloads if "/c_burst_" in u)
        assert rent_hits == 2 and comm_hits == 2, f"Expected fair 2/2 split, got {downloads}"


def test_photo_runner_backfill_empty_source_wakeup_and_fixed_clock_detail(tmp_path: Path) -> None:
    r_db = str(tmp_path / "rental.sqlite3")
    cr_db = str(tmp_path / "comm_rental.sqlite3")
    v_db = str(tmp_path / "vision.sqlite3")

    r_store = RentalArchiveStore(r_db)
    cr_store = CommercialArchiveStore(cr_db, trade_type="rental")
    t0 = _now_at(1, 0)
    for i in range(15):
        r_store.upsert_list_row(
            _rental_row(f"r{i:04d}", fp_url=f"https://img.ljcdn.com/r_fp_{i}.jpg", photo_url=f"https://img.ljcdn.com/r_ph_{i}.jpg"),
            run_id=1,
            now=t0,
        )
    # Initialize empty commercial DB (0 rows at start)
    with cr_store._connect():
        pass

    ph_downloads: list[str] = []
    # Batch 1: empty commercial DB finishes immediately (done=True), rent processes 2 rows.
    apv._photo_batch(
        r_db,
        None,
        v_db,
        2,
        10,
        5,
        lambda u: (ph_downloads.append(u) or (b"\xff\xd8" + u.encode())),
        _photo_model,
        commercial_rental_db=cr_db,
    )
    store = ArchiveVisionStore(v_db)
    ph_key = _source_pairs_key("photo-scan-v2:", r_db, None, cr_db, None)
    assert json.loads(store.get_meta(ph_key))["sources"]["commercial_rental"]["done"] is True

    # Now commercial DB gets rows: 001 (no photo, NULL detail) and 002 (has photo + detail_at=t0).
    cr_store.upsert_list_row(_commercial_row("rental:shop:001", "rental", "shop"), run_id=2, now=t0)
    cr_store.upsert_list_row(
        _commercial_row("rental:shop:002", "rental", "shop", photo_url="https://img.ljcdn.com/c002.jpg"),
        run_id=2,
        now=t0,
    )
    cr_store.mark_detail(
        "rental:shop:002",
        status="complete",
        detail={"image_list": [{"desc": "门头", "src": "https://img.ljcdn.com/c002_det.jpg"}]},
        captured_at=t0,
    )

    # Batch 2..3: previously-empty commercial wakes up, processes 001 (absent) and 002 (ready) while rent still pending!
    for _ in range(2):
        apv._photo_batch(
            r_db,
            None,
            v_db,
            2,
            10,
            5,
            lambda u: (ph_downloads.append(u) or (b"\xff\xd8" + u.encode())),
            _photo_model,
            commercial_rental_db=cr_db,
        )
    assert store.get_listing_photo_vision("commercial_rental", "rental:shop:001")["photo_status"] == "absent"
    assert store.get_listing_photo_vision("commercial_rental", "rental:shop:002")["photo_status"] == "ready"

    # Fixed-clock detail backfill on 001 (< '002' and SAME timestamp t0!) while rent is still unfinished:
    cr_store.mark_detail(
        "rental:shop:001",
        status="complete",
        detail={"image_list": [{"desc": "门头", "src": "https://img.ljcdn.com/c001_det.jpg"}]},
        captured_at=t0,
    )
    # Also test multi-photo budget cutoff (budget=1 on a 2-photo row -> stale -> resume -> ready) via delta_detail:
    cr_store.mark_detail(
        "rental:shop:001",
        status="complete",
        detail={
            "image_list": [
                {"desc": "门头", "src": "https://img.ljcdn.com/c001_a.jpg"},
                {"desc": "客厅", "src": "https://img.ljcdn.com/c001_b.jpg"},
            ]
        },
        captured_at=t0,
    )
    # Run ArchivePhotoVisionRunner(watch=False) with budget=1 per batch until pass_complete:
    total = _make_photo_runner(r_db, None, cr_db, None, v_db, batch_size=1, scan_size=10).run(watch=False)
    assert total["pass_complete"] is True
    pv001 = store.get_listing_photo_vision("commercial_rental", "rental:shop:001")
    assert pv001["photo_status"] == "ready"
    assert pv001["photo_count"] == 2
    assert pv001["analyzed_photo_count"] == 2
