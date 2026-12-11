"""Unit and API tests for crm_connector client_map_admin (/archive#client-map, 8020 only)."""

from __future__ import annotations

import ast
import json
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.application import client_map_admin as cma
from app.infrastructure.rental_archive_store import _SCHEMA as RENTAL_SCHEMA
from app.infrastructure.sale_archive_store import _SCHEMA as SALE_SCHEMA
from app.infrastructure.settings import Settings
from app.main import create_app

_GEO_MASTER_SCHEMA = """
CREATE TABLE geo_districts (
    district_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    center_lat REAL,
    center_lng REAL,
    border_text TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE geo_bizcircles (
    bizcircle_id TEXT PRIMARY KEY,
    district_id TEXT,
    name TEXT NOT NULL,
    center_lat REAL,
    center_lng REAL,
    border_text TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE geo_subway_lines (
    line_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE geo_subway_stations (
    station_id TEXT PRIMARY KEY,
    line_id TEXT NOT NULL,
    name TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE geo_communities (
    community_key TEXT PRIMARY KEY,
    resblock_id TEXT,
    name TEXT NOT NULL,
    alias TEXT,
    district_id TEXT,
    district_name TEXT,
    biz_circle TEXT,
    lat REAL,
    lng REAL,
    source TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE community_profiles (
    community_key TEXT PRIMARY KEY,
    updated_at TEXT NOT NULL
);
CREATE TABLE community_subway_edges (
    community_key TEXT NOT NULL,
    station_id TEXT NOT NULL,
    line_id TEXT NOT NULL,
    line_name TEXT NOT NULL,
    station_name TEXT NOT NULL,
    distance_m INTEGER NOT NULL,
    walk_minutes INTEGER NOT NULL,
    PRIMARY KEY (community_key, station_id)
);
CREATE TABLE geo_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_INTERNAL_CODE_MAP_SCHEMA = """
CREATE TABLE public_code_map (
    public_code TEXT PRIMARY KEY,
    biz_type TEXT NOT NULL,
    raw_listing_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(biz_type, raw_listing_id)
);
"""

_SHARE_RUNTIME_SCHEMA = """
CREATE TABLE share_collections (
    short_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT,
    subtitle TEXT,
    default_biz TEXT NOT NULL DEFAULT 'rental',
    config_json TEXT NOT NULL,
    pinned_codes_json TEXT NOT NULL DEFAULT '[]',
    view_count INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT
);
CREATE TABLE poi_geo_cache (
    query_norm TEXT PRIMARY KEY,
    raw_query TEXT NOT NULL,
    is_negative INTEGER NOT NULL DEFAULT 0,
    results_json TEXT NOT NULL,
    hit_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    expires_at TEXT
);
"""

_PUBLIC_INDEX_SCHEMA = """
CREATE TABLE public_listings (
    public_code TEXT PRIMARY KEY,
    biz_type TEXT NOT NULL,
    del_type INTEGER,
    community_name TEXT NOT NULL,
    district_name TEXT,
    biz_circle TEXT,
    lat REAL,
    lng REAL,
    layout_text TEXT,
    area_sqm REAL,
    price_num REAL NOT NULL,
    vision_highlights_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE index_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _seed_sample_dbs(tmp_path: Path):
    now = datetime.now(UTC).isoformat()
    geo_db = tmp_path / "geo_master.sqlite3"
    icm_db = tmp_path / "internal_code_map.sqlite3"
    share_db = tmp_path / "share_collections.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    rental_db = tmp_path / "rental_archive.sqlite3"
    sale_db = tmp_path / "sale_archive.sqlite3"

    with sqlite3.connect(geo_db) as gm:
        gm.executescript(_GEO_MASTER_SCHEMA)
        gm.execute(
            "INSERT INTO geo_districts VALUES ('510104', '锦江', 30.6318, 104.1118, NULL, ?)",
            (now,),
        )
        gm.execute(
            "INSERT INTO geo_bizcircles VALUES ('BC1', '510104', '牛市口', 30.643, 104.114, NULL, ?)",
            (now,),
        )
        gm.execute("INSERT INTO geo_subway_lines VALUES ('L2', '2号线', 2, ?)", (now,))
        gm.execute(
            "INSERT INTO geo_subway_stations VALUES ('L2:S1', 'L2', '牛市口', 30.6437, 104.1144, 1, ?)",
            (now,),
        )
        gm.execute(
            "INSERT INTO geo_communities VALUES ('C100', 'C100', '翡翠城', NULL, '510104', '锦江', '牛市口', 30.644, 104.113, 'test', ?)",
            (now,),
        )
        gm.executemany(
            "INSERT INTO geo_meta VALUES (?, ?)",
            [
                ("static_seeded_at", now),
                ("community_synced_at", now),
            ],
        )

    with sqlite3.connect(icm_db) as icm:
        icm.executescript(_INTERNAL_CODE_MAP_SCHEMA)
        icm.executemany(
            "INSERT INTO public_code_map VALUES (?, ?, ?, ?)",
            [
                ("CD-R-AAAA2222", "rental", "105100111222", now),
                ("CD-R-BBBB3333", "rental", "TG9900112233", now),
                ("CD-S-CCCC4444", "sale", "106100333444", now),
            ],
        )

    with sqlite3.connect(share_db) as sh:
        sh.executescript(_SHARE_RUNTIME_SCHEMA)
        sh.execute(
            "INSERT INTO poi_geo_cache VALUES ('春熙路', '春熙路', 0, '[]', 7, ?, NULL)",
            (now,),
        )

    with sqlite3.connect(idx_db) as idx:
        idx.executescript(_PUBLIC_INDEX_SCHEMA)
        idx.executemany(
            "INSERT INTO public_listings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "CD-R-AAAA2222",
                    "rental",
                    2,
                    "翡翠城",
                    "锦江",
                    "牛市口",
                    30.644,
                    104.113,
                    "2室1厅1卫",
                    78.5,
                    3200.0,
                    json.dumps(["带阳台", "明卫"], ensure_ascii=False),
                ),
                (
                    "CD-R-BBBB3333",
                    "rental",
                    5,
                    "翡翠城",
                    "锦江",
                    "牛市口",
                    30.644,
                    104.113,
                    "1室1厅1卫",
                    48.0,
                    2400.0,
                    json.dumps(["落地窗"], ensure_ascii=False),
                ),
                (
                    "CD-S-CCCC4444",
                    "sale",
                    1,
                    "翡翠城",
                    "锦江",
                    "牛市口",
                    30.644,
                    104.113,
                    "3室2厅2卫",
                    112.0,
                    245.0,
                    json.dumps(["带花园"], ensure_ascii=False),
                ),
            ],
        )
        idx.executemany(
            "INSERT INTO index_meta VALUES (?, ?)",
            [
                ("built_at", now),
                ("rental_count", "2"),
                ("sale_count", "1"),
                ("total_count", "3"),
                ("filtered_fake_plan_count", "1"),
                ("geo_located_count", "3"),
                ("geo_coverage_pct", "100.0"),
            ],
        )

    with sqlite3.connect(rental_db) as ra:
        ra.executescript(RENTAL_SCHEMA)
        ra.execute(
            "INSERT INTO listing_current(listing_id, district_id, del_type, community, payload_json, content_hash, detail_status, first_seen_at, last_seen_at, is_active) "
            "VALUES (?, ?, ?, ?, ?, ?, 'complete', ?, ?, ?)",
            (
                "105100111222",
                "510104",
                2,
                "翡翠城",
                json.dumps({"list": {"biz_circle": "牛市口", "monthly_rent_yuan": 3200.0}}),
                "h1",
                now,
                now,
                1,
            ),
        )
        ra.execute(
            "INSERT INTO listing_current(listing_id, district_id, del_type, community, payload_json, content_hash, detail_status, first_seen_at, last_seen_at, is_active) "
            "VALUES (?, ?, ?, ?, ?, ?, 'complete', ?, ?, ?)",
            (
                "TG9900112233",
                "510104",
                5,
                "翡翠城",
                json.dumps({"list": {"biz_circle": "牛市口", "monthly_rent_yuan": 2400.0}}),
                "h2",
                now,
                now,
                1,
            ),
        )

    with sqlite3.connect(sale_db) as sa:
        sa.executescript(SALE_SCHEMA)
        sa.execute(
            "INSERT INTO listing_current(listing_id, district_id, del_type, community, payload_json, content_hash, detail_status, first_seen_at, last_seen_at, is_active) "
            "VALUES (?, ?, ?, ?, ?, ?, 'complete', ?, ?, ?)",
            (
                "106100333444",
                "510104",
                1,
                "翡翠城",
                json.dumps({"list": {"biz_circle": "牛市口", "total_price_yuan": 2450000}}),
                "h3",
                now,
                now,
                0,
            ),
        )

    return geo_db, icm_db, share_db, idx_db, rental_db, sale_db


def _build_test_client(
    tmp_path: Path,
    geo_db: Path,
    icm_db: Path,
    share_db: Path,
    idx_db: Path,
    rental_db: Path,
    sale_db: Path,
    *,
    admin_token: str = "",
    publication_file: str = "",
):
    app = create_app(
        Settings(
            upstream_profile="unconfigured",
            rental_archive_enabled=False,
            sale_archive_enabled=False,
            session_watchdog_enabled=False,
            rental_archive_db_path=str(rental_db),
            sale_archive_db_path=str(sale_db),
            client_map_geo_master_db_path=str(geo_db),
            client_map_internal_code_map_db_path=str(icm_db),
            client_map_share_db_path=str(share_db),
            client_map_public_index_db_path=str(idx_db),
            client_map_public_base_url="http://127.0.0.1:8030/",
            client_map_admin_token=admin_token,
            client_map_publication_file=publication_file,
        )
    )
    return TestClient(app)


def test_decoupling_no_client_map_finder_imports():
    for rel in (
        "app/application/client_map_admin.py",
        "app/api/archive_dashboard.py",
        "app/infrastructure/settings.py",
    ):
        src_path = Path(__file__).resolve().parents[2] / rel
        tree = ast.parse(src_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "client_map_finder" not in alias.name
            elif isinstance(node, ast.ImportFrom):
                assert "client_map_finder" not in (node.module or "")


def test_missing_client_map_dbs_never_create_empty_files(tmp_path: Path):
    missing_geo = tmp_path / "missing_geo.sqlite3"
    missing_icm = tmp_path / "missing_icm.sqlite3"
    missing_share = tmp_path / "missing_share.sqlite3"
    missing_idx = tmp_path / "missing_idx.sqlite3"
    res = cma.client_map_status(
        str(missing_geo),
        str(missing_idx),
        "http://127.0.0.1:8030/",
        internal_code_map_path=str(missing_icm),
        share_db_path=str(missing_share),
    )
    assert res["available"] is False
    assert res["geo_master"]["available"] is False
    assert res["public_index"]["available"] is False
    assert res["districts"] == []
    assert res["subway_lines"] == []
    assert cma.list_collections(str(missing_share)) == []
    assert cma.list_collections_page(str(missing_share)) == {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 20,
    }
    assert not list(tmp_path.iterdir())


def test_pure_local_qr_svg_generator_and_pure_python_fallback():
    url = "http://127.0.0.1:8030/s/ABCD2345"
    svg_default = cma.generate_qr_svg(url, force_pure_python=False)
    svg_pure = cma.generate_qr_svg(url, force_pure_python=True)
    for svg in (svg_default, svg_pure):
        assert svg.startswith("<svg ")
        assert 'xmlns="http://www.w3.org/2000/svg"' in svg
        assert "<rect " in svg and "<path " in svg
        stripped = svg.replace("http://www.w3.org/2000/svg", "")
        assert "http://" not in stripped and "https://" not in stripped and "<img" not in stripped

    mat_pure = cma._pure_python_qr_matrix(url)
    assert len(mat_pure) == 29
    assert mat_pure[len(mat_pure) - 8][8] is True


def test_client_map_api_crud_resolve_and_toggle(tmp_path: Path):
    geo_db, icm_db, share_db, idx_db, rental_db, sale_db = _seed_sample_dbs(tmp_path)
    with _build_test_client(tmp_path, geo_db, icm_db, share_db, idx_db, rental_db, sale_db) as client:
        # 1. Status endpoint
        r_st = client.get("/api/v1/archive/client-map/status")
        assert r_st.status_code == 200
        assert r_st.headers["cache-control"] == "no-store"
        st = r_st.json()
        assert st["available"] is True
        assert st["public_base_url"] == "http://127.0.0.1:8030"
        assert st["geo_master"]["districts"] == 1
        assert st["geo_master"]["poi_total_hits"] == 7
        assert st["geo_master"]["public_codes"] == 3
        assert st["public_index"]["rental_count"] == 2
        assert st["public_index"]["filtered_fake_plan_count"] == 1
        assert st["districts"][0]["district_id"] == "510104"
        assert st["subway_lines"][0]["line_id"] == "L2"

        # 2. Create custom collection with mixed raw CRM ID + public_code
        r_create = client.post(
            "/api/v1/archive/client-map/collections",
            json={
                "title": "王先生 · 锦江定制",
                "subtitle": "带阳台优先",
                "default_biz": "rental",
                "config": {"district_id": "510104", "filters": {"has_balcony": True}},
                "pinned_inputs": "105100111222, CD-R-BBBB3333",
            },
        )
        assert r_create.status_code == 201
        assert r_create.headers["cache-control"] == "no-store"
        created = r_create.json()
        sid = created["short_id"]
        assert created["kind"] == "agent_custom"
        assert created["expires_at"] is None
        assert created["pinned_codes"] == ["CD-R-AAAA2222", "CD-R-BBBB3333"]
        assert created["config"]["center"]["lat"] == pytest.approx(30.6318)
        assert created["config"]["zoom"] == 14
        assert created["share_url"] == f"http://127.0.0.1:8030/s/{sid}"
        assert created["qr_svg"].startswith("<svg ")

        # Invalid/unknown input returns 400 with missing_inputs
        r_bad = client.post(
            "/api/v1/archive/client-map/collections",
            json={"title": "坏输入", "pinned_inputs": ["NO_SUCH_ID_999"]},
        )
        assert r_bad.status_code == 400
        assert "NO_SUCH_ID_999" in r_bad.json()["detail"]["missing_inputs"]

        # > 20 pinned inputs rejected with 400
        r_too_many = client.post(
            "/api/v1/archive/client-map/collections",
            json={"title": "超限", "pinned_inputs": [f"ID_{i}" for i in range(21)]},
        )
        assert r_too_many.status_code == 400

        # 3. List (default include_qr=false) + On-demand /qr + Patch
        r_list = client.get("/api/v1/archive/client-map/collections")
        assert r_list.status_code == 200
        list_body = r_list.json()
        assert list_body["total"] == 1
        assert "qr_svg" not in list_body["items"][0]

        r_qr = client.get(f"/api/v1/archive/client-map/collections/{sid}/qr")
        assert r_qr.status_code == 200
        assert r_qr.headers["cache-control"] == "no-store"
        assert r_qr.json()["short_id"] == sid
        assert r_qr.json()["qr_svg"].startswith("<svg ")
        assert (
            client.get("/api/v1/archive/client-map/collections/NOTFOUND/qr").status_code
            == 404
        )

        r_patch = client.patch(
            f"/api/v1/archive/client-map/collections/{sid}",
            json={"title": "王先生 · 已更新", "is_active": False},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["title"] == "王先生 · 已更新"
        assert r_patch.json()["is_active"] is False

        assert (
            client.patch(
                "/api/v1/archive/client-map/collections/NOTFOUND",
                json={"is_active": False},
            ).status_code
            == 404
        )

        # 4. Resolve codes: WeChat text + /s/ link + direct codes + missing code
        paste_text = (
            f"顾问你好，我看中这几套：\n"
            f"链接 http://127.0.0.1:8030/s/{sid}\n"
            f"还有二手 CD-S-CCCC4444 和不存在的 CD-R-ZZZZ9999"
        )
        r_res = client.post(
            "/api/v1/archive/client-map/resolve-codes",
            json={"text": paste_text},
        )
        assert r_res.status_code == 200
        assert r_res.headers["cache-control"] == "no-store"
        body = r_res.json()
        assert len(body["collections"]) == 1 and body["collections"][0]["short_id"] == sid
        assert [it["raw_listing_id"] for it in body["items"]] == [
            "105100111222",
            "TG9900112233",
            "106100333444",
        ]
        # Only standard rental del_type=2 supports workbench open
        assert [it["workbench_open_supported"] for it in body["items"]] == [True, False, False]
        assert body["items"][2]["is_active"] is False
        assert body["not_found_codes"] == ["CD-R-ZZZZ9999"]

        # 5. Archive HTML exposes #client-map tab, token unlock bar, and on-demand QR button
        html = client.get("/archive").text
        assert 'id="tab-client-map"' in html
        assert "仅限 8020 本地隧道访问" in html
        assert "cmf_admin_token" in html
        assert "cm-auth-unlock-bar" in html
        assert "查看二维码" in html
        assert 'id="cm-publication-card"' not in html
        assert "publication-candidates" not in html


def test_rebuild_index_subprocess_and_409_concurrency_lock(tmp_path: Path, monkeypatch):
    geo_db, icm_db, share_db, idx_db, rental_db, sale_db = _seed_sample_dbs(tmp_path)
    fake_script = tmp_path / "build_public_map_index.py"
    fake_script.write_text("# dummy", encoding="utf-8")

    captured_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        captured_cmds.append(cmd)
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps({"rental_count": 2, "sale_count": 1, "total_count": 3}),
            stderr="",
        )

    monkeypatch.setattr(cma, "_DEFAULT_ETL_SCRIPT", fake_script)
    monkeypatch.setattr(cma.subprocess, "run", fake_run)

    with _build_test_client(tmp_path, geo_db, icm_db, share_db, idx_db, rental_db, sale_db) as client:
        r_ok = client.post("/api/v1/archive/client-map/rebuild-index")
        assert r_ok.status_code == 200
        assert r_ok.headers["cache-control"] == "no-store"
        assert r_ok.json()["ok"] is True
        assert r_ok.json()["report"]["total_count"] == 3
        cmd = captured_cmds[0]
        assert "--geo-master-db" in cmd and "--output-db" in cmd
        assert "--internal-code-map-db" in cmd and "--share-db" in cmd
        assert "--rental-db" in cmd and "--sale-db" in cmd and "--vision-db" in cmd

        # In-process concurrency lock returns 409
        assert cma._REBUILD_LOCK.acquire(blocking=False)
        try:
            r_conflict = client.post("/api/v1/archive/client-map/rebuild-index")
            assert r_conflict.status_code == 409
            assert r_conflict.json()["detail"]["code"] == "REBUILD_IN_PROGRESS"
        finally:
            cma._REBUILD_LOCK.release()

        # Cross-process OS file lock on `<idx_db>.build.lock` also returns 409
        lock_file = Path(f"{idx_db}.build.lock")
        holder_code = (
            "import os, sys, time\n"
            "lock_p = sys.argv[1]\n"
            "fd = os.open(lock_p, os.O_CREAT | os.O_RDWR, 0o644)\n"
            "if os.name == 'nt':\n"
            "    import msvcrt\n"
            "    if os.fstat(fd).st_size == 0:\n"
            "        os.write(fd, b'\\0')\n"
            "    os.lseek(fd, 0, os.SEEK_SET)\n"
            "    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)\n"
            "else:\n"
            "    import fcntl\n"
            "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "print('LOCKED', flush=True)\n"
            "sys.stdin.read()\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", holder_code, str(lock_file)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            ready = proc.stdout.readline().strip()
            assert ready == "LOCKED"
            r_os_lock = client.post("/api/v1/archive/client-map/rebuild-index")
            assert r_os_lock.status_code == 409
            assert r_os_lock.json()["detail"]["code"] == "REBUILD_IN_PROGRESS"
        finally:
            if proc.stdin:
                proc.stdin.close()
            proc.wait(timeout=5)


def test_all_7_client_map_routes_auth_adversarial(tmp_path: Path, monkeypatch):
    geo_db, icm_db, share_db, idx_db, rental_db, sale_db = _seed_sample_dbs(tmp_path)
    fake_script = tmp_path / "build_public_map_index.py"
    fake_script.write_text("# dummy", encoding="utf-8")
    monkeypatch.setattr(cma, "_DEFAULT_ETL_SCRIPT", fake_script)
    monkeypatch.setattr(
        cma.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, stdout='{"rental_count": 2, "sale_count": 1, "total_count": 3}', stderr=""
        ),
    )

    # Seed one collection for /qr and PATCH checks
    with _build_test_client(tmp_path, geo_db, icm_db, share_db, idx_db, rental_db, sale_db) as c0:
        sid = c0.post(
            "/api/v1/archive/client-map/collections",
            json={"title": "Auth种子"},
        ).json()["short_id"]

    routes = [
        ("GET", "/api/v1/archive/client-map/status", None),
        ("POST", "/api/v1/archive/client-map/rebuild-index", None),
        ("GET", "/api/v1/archive/client-map/collections", None),
        ("GET", f"/api/v1/archive/client-map/collections/{sid}/qr", None),
        ("POST", "/api/v1/archive/client-map/collections", {"title": "新建方案"}),
        ("PATCH", f"/api/v1/archive/client-map/collections/{sid}", {"title": "更新方案"}),
        ("POST", "/api/v1/archive/client-map/resolve-codes", {"text": "CD-R-AAAA2222"}),
    ]

    # Mode A: No admin token -> proxy headers & non-loopback Origin rejected with 403 across ALL 7 routes
    with _build_test_client(
        tmp_path, geo_db, icm_db, share_db, idx_db, rental_db, sale_db, admin_token=""
    ) as client_no_tok:
        for hdrs in (
            {"X-Forwarded-For": "203.0.113.9"},
            {"X-Real-IP": "198.51.100.2"},
            {"Forwarded": "for=192.0.2.1"},
            {"Origin": "https://evil.example.com"},
        ):
            for method, path, body in routes:
                r = client_no_tok.request(method, path, json=body, headers=hdrs)
                assert r.status_code == 403, f"Expected 403 on {method} {path} with {hdrs}, got {r.status_code}"

    # Mode B: Configured admin token -> missing=401, wrong=403, valid X-Admin-Token or Bearer=200/201
    secret = "cmf-super-secret-token-8020"
    with _build_test_client(
        tmp_path, geo_db, icm_db, share_db, idx_db, rental_db, sale_db, admin_token=secret
    ) as client_tok:
        for method, path, body in routes:
            r_missing = client_tok.request(method, path, json=body)
            assert r_missing.status_code == 401, f"Expected 401 missing token on {method} {path}"

            r_missing_proxied = client_tok.request(
                method, path, json=body, headers={"X-Forwarded-For": "203.0.113.9"}
            )
            assert r_missing_proxied.status_code == 401

            r_wrong = client_tok.request(
                method, path, json=body, headers={"X-Admin-Token": "wrong-token"}
            )
            assert r_wrong.status_code == 403, f"Expected 403 wrong token on {method} {path}"

            r_wrong_auth = client_tok.request(
                method, path, json=body, headers={"Authorization": "Bearer wrong-token"}
            )
            assert r_wrong_auth.status_code == 403

            r_bad_scheme = client_tok.request(
                method, path, json=body, headers={"Authorization": "Basic dXNlcjpwYXNz"}
            )
            assert r_bad_scheme.status_code == 403

            r_ok = client_tok.request(
                method, path, json=body, headers={"X-Admin-Token": secret}
            )
            expected_status = 201 if (method == "POST" and path.endswith("/collections")) else 200
            assert r_ok.status_code == expected_status, (
                f"Expected {expected_status} with valid X-Admin-Token on {method} {path}, got {r_ok.status_code}"
            )

            r_ok_bearer = client_tok.request(
                method, path, json=body, headers={"Authorization": f"Bearer {secret}"}
            )
            assert r_ok_bearer.status_code == expected_status


def test_collections_pagination_on_demand_qr_and_allowlist_leak_gate(tmp_path: Path):
    geo_db, icm_db, share_db, idx_db, rental_db, sale_db = _seed_sample_dbs(tmp_path)
    with _build_test_client(tmp_path, geo_db, icm_db, share_db, idx_db, rental_db, sale_db) as client:
        created_sids: list[str] = []
        for idx in range(25):
            r = client.post(
                "/api/v1/archive/client-map/collections",
                json={
                    "title": f"方案-{idx:02d}",
                    "config": {
                        "district_id": "510104",
                        "zoom": 14,
                        "unknown_extra_key": "must_be_stripped",
                    },
                },
            )
            assert r.status_code == 201
            body = r.json()
            assert "unknown_extra_key" not in body["config"]
            created_sids.append(body["short_id"])

        p1 = client.get("/api/v1/archive/client-map/collections?page=1&page_size=10").json()
        p2 = client.get("/api/v1/archive/client-map/collections?page=2&page_size=10").json()
        p3 = client.get("/api/v1/archive/client-map/collections?page=3&page_size=10").json()
        assert p1["total"] == 25 and p1["page"] == 1 and p1["page_size"] == 10
        assert len(p1["items"]) == 10
        assert len(p2["items"]) == 10
        assert len(p3["items"]) == 5
        assert all("qr_svg" not in it for it in p1["items"] + p2["items"] + p3["items"])

        # include_qr=true opts in to inline SVG on list
        p_with_qr = client.get(
            "/api/v1/archive/client-map/collections?page=1&page_size=2&include_qr=true"
        ).json()
        assert all(it["qr_svg"].startswith("<svg ") for it in p_with_qr["items"])

        # On-demand /qr endpoint
        qr_res = client.get(f"/api/v1/archive/client-map/collections/{created_sids[0]}/qr")
        assert qr_res.status_code == 200
        assert qr_res.json()["qr_svg"].startswith("<svg ")

        # Sensitive leak / forbidden key in admin create & update returns 400
        for bad_payload in (
            {"title": "联系 13912345678 看房"},
            {"subtitle": "外网已呈现房源"},
            {"title": "正常标题", "config": {"cookie": "abc"}},
            {"title": "正常标题", "config": {"district_name": "A级房源"}},
        ):
            r_leak = client.post("/api/v1/archive/client-map/collections", json=bad_payload)
            assert r_leak.status_code == 400
            assert r_leak.json()["detail"]["code"] == "INVALID_COLLECTION_INPUT"

        r_patch_leak = client.patch(
            f"/api/v1/archive/client-map/collections/{created_sids[0]}",
            json={"title": "电话 13800138000"},
        )
        assert r_patch_leak.status_code == 400



def test_publication_admin_authorizes_listing_visibility_without_adding_media(tmp_path):
    from app.application.publication_manifest import load_publication_manifest

    path = tmp_path / "publications.json"
    path.write_text(
        json.dumps({
            "version": 1, "default_decision": "deny",
            "listings": {
                "rental": {"CDZR00000001": {"decision": "approved", "images": {"cover": True}}},
                "sale": {"CDSJ00000001": {"decision": "approved", "images": {"cover": True}}},
            },
            "revocations": [
                {"biz_type": "sale", "raw_listing_id": " CDSJ00000001 ", "reason": "withdrawn"},
                {"biz_type": "sale", "listing_id": "CDSJ00000002"},
            ],
        }),
        encoding="utf-8",
    )
    client = _build_test_client(
        tmp_path, *_seed_sample_dbs(tmp_path),
        admin_token="synthetic-admin-token",
        publication_file=str(path),
    )
    endpoint = "/api/v1/archive/client-map/publications"
    headers = {"X-Admin-Token": "synthetic-admin-token"}
    sale = {"biz_type": "sale", "listing_ids": ["CDSJ00000001"], "approved": True}
    before = path.read_bytes()
    assert client.get(endpoint).status_code == 401
    assert client.put(endpoint, json=sale).status_code == 401
    assert path.read_bytes() == before
    listing = client.get(endpoint, headers=headers)
    assert listing.status_code == 200
    assert listing.headers["Cache-Control"] == "no-store"
    assert [item["listing_id"] for item in listing.json()["items"]] == ["CDZR00000001"]

    allowed = client.put(endpoint, headers=headers, json=sale)
    assert allowed.status_code == 200
    assert {item["listing_id"] for item in allowed.json()["items"]} == {
        "CDZR00000001", "CDSJ00000001",
    }
    policy = load_publication_manifest(path)
    cover = "https://img.ljcdn.com/property/photo.jpg"
    assert policy.is_image_approved("rental", "CDZR00000001", "cover", cover)
    assert not policy.is_image_approved("sale", "CDSJ00000001", "cover", cover)
    assert ("sale", "CDSJ00000002") in policy.revocations
    before_retry = path.read_bytes()
    assert client.put(endpoint, headers=headers, json=sale).status_code == 200
    assert path.read_bytes() == before_retry

    withdrawn = client.put(endpoint, headers=headers, json={**sale, "approved": False})
    assert withdrawn.status_code == 200
    assert [item["listing_id"] for item in withdrawn.json()["items"]] == ["CDZR00000001"]
    assert not load_publication_manifest(path).is_listing_approved("sale", "CDSJ00000001")


def test_publication_picker_reads_active_archive_rows_for_admin(tmp_path):
    client = _build_test_client(tmp_path, *_seed_sample_dbs(tmp_path), admin_token="candidate-test")
    endpoint = "/api/v1/archive/client-map/publication-candidates"
    params = {"biz_type": "rental", "q": "翡翠", "page_size": 1}
    assert client.get(endpoint, params=params).status_code == 401

    header = {"X-Admin-Token": "candidate-test"}
    first = client.get(endpoint, params=params, headers=header)
    assert first.status_code == 200
    assert first.headers["Cache-Control"] == "no-store"
    assert first.json() == {
        "page": 1, "page_size": 1, "total": 2,
        "items": [{
            "listing_id": "105100111222", "community": "翡翠城",
            "price_yuan": 3200.0, "layout": None, "area_sqm": None,
            "is_public": False,
        }],
    }
    second = client.get(endpoint, params={**params, "page": 2}, headers=header)
    assert second.json()["items"][0]["listing_id"] == "TG9900112233"
    assert client.get(endpoint, params={**params, "q": "%"}, headers=header).json()["total"] == 0
    assert client.get(endpoint, params={**params, "biz_type": "sale"}, headers=header).json()["total"] == 0


def test_publication_scope_and_withdrawal_for_automatically_visible_listing(tmp_path):
    path = tmp_path / "publications.json"
    path.write_text(json.dumps({"version": 1, "default_decision": "deny", "listings": {}}))
    client = _build_test_client(
        tmp_path, *_seed_sample_dbs(tmp_path), admin_token="scope-test",
        publication_file=str(path),
    )
    header = {"X-Admin-Token": "scope-test"}
    base = "/api/v1/archive/client-map"
    scope = {"all_active_biz_types": ["rental", "sale"]}
    assert client.put(base + "/publication-scope", json=scope).status_code == 401
    selected = client.put(base + "/publication-scope", headers=header, json=scope)
    assert selected.status_code == 200
    assert selected.json() == {"all_active_biz_types": ["rental", "sale"], "items": []}

    endpoint = base + "/publication-candidates"
    params = {"biz_type": "rental"}
    exposed = client.get(endpoint, params=params, headers=header).json()["items"]
    assert all(item["is_public"] for item in exposed)
    withdrawn_id = exposed[0]["listing_id"]
    revoked = client.put(base + "/publications", headers=header, json={
        "biz_type": "rental", "listing_ids": [withdrawn_id], "approved": False,
    })
    assert revoked.status_code == 200
    after = client.get(endpoint, params=params, headers=header).json()["items"]
    assert [(item["listing_id"], item["is_public"]) for item in after] == [
        (item["listing_id"], item["listing_id"] != withdrawn_id) for item in exposed
    ]

    from app.application.publication_manifest import load_publication_manifest

    manifest = load_publication_manifest(path)
    img_url = "https://img.ljcdn.com/property/sample.jpg"
    remaining_id = exposed[1]["listing_id"]
    for kind in ("cover", "floor_plan", "gallery"):
        assert manifest.is_image_approved("rental", remaining_id, kind, img_url, active=True)
        assert not manifest.is_image_approved("rental", remaining_id, kind, img_url, active=False)
        assert not manifest.is_image_approved("rental", withdrawn_id, kind, img_url, active=True)
    assert not manifest.is_image_approved("rental", remaining_id, "unknown", img_url, active=True)

    # Turning off rental all-active scope restores fail-closed image policy
    client.put(base + "/publication-scope", headers=header, json={"all_active_biz_types": ["sale"]})
    manifest_sale_only = load_publication_manifest(path)
    assert not manifest_sale_only.is_image_approved("rental", remaining_id, "cover", img_url, active=True)
    assert manifest_sale_only.is_image_approved("sale", "106100333444", "cover", img_url, active=True)

