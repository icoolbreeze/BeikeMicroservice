"""Unit tests for spatial math, R-Tree BBox, Haversine, polygon ray-casting, subway edges, and zoom levels."""

from __future__ import annotations

from pathlib import Path

from app.domain.geo import (
    clean_border_text,
    compute_subway_edges_for_community,
    haversine_meters,
    parse_border_polygons,
    point_in_polygon,
    zoom_to_group_level,
)
from app.domain.models import (
    GeoCommunity,
    GeoDistrict,
    GeoSubwayLine,
    GeoSubwayStation,
    LatLng,
    MapBounds,
)
from app.etl.build_public_map_index import build_public_map_index
from app.etl.sync_community_geo import recompute_all_subway_edges
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.public_index_store import PublicIndexStore
from tests.fixtures_helper import create_synthetic_publication_manifest, create_synthetic_rental_db


def test_haversine_and_zoom_levels():
    # Tianfu Square to Chunxi Road ~1.3km
    dist = haversine_meters(30.663429, 104.072422, 30.659246, 104.085604)
    assert 1100 <= dist <= 1600

    for z in (11, 12, 13):
        assert zoom_to_group_level(z) == "district"
    for z in (14, 15):
        assert zoom_to_group_level(z) == "bizcircle"
    for z in (16, 17, 18, 19):
        assert zoom_to_group_level(z) == "community"


def test_polygon_ray_casting_and_border_cleaner():
    dirty_border = "104.000000,30.600000;104.已脱敏手机号,30.650000;104.100000,30.600000;104.100000,30.700000;104.000000,30.700000"
    cleaned = clean_border_text(dirty_border)
    assert cleaned is not None
    assert "已脱敏" not in cleaned
    rings = parse_border_polygons(cleaned)
    assert len(rings) == 1
    assert len(rings[0]) == 4
    assert point_in_polygon(30.65, 104.05, rings[0]) is True
    assert point_in_polygon(30.75, 104.05, rings[0]) is False

    # Concave L-shape polygon
    l_poly = [
        (30.60, 104.00),
        (30.60, 104.10),
        (30.65, 104.10),
        (30.65, 104.05),
        (30.70, 104.05),
        (30.70, 104.00),
    ]
    assert point_in_polygon(30.62, 104.02, l_poly) is True
    assert point_in_polygon(30.68, 104.08, l_poly) is False  # inside cutout


def test_subway_edges_dedup_transfer_stations_and_limit():
    stations = [
        # Transfer station on Line 1 & Line 2 (~300m away)
        GeoSubwayStation("L1:S1", "L1", "换乘站A", 30.6634, 104.0724, seq=1),
        GeoSubwayStation("L2:S1", "L2", "换乘站A", 30.6634, 104.0724, seq=5),
        # 3 more stations within 1500m, plus 1 far station (> 2000m)
        GeoSubwayStation("L1:S2", "L1", "站B", 30.6670, 104.0724, seq=2),
        GeoSubwayStation("L2:S3", "L2", "站C", 30.6592, 104.0800, seq=6),
        GeoSubwayStation("L3:S4", "L3", "站D", 30.6540, 104.0820, seq=3),
        GeoSubwayStation("L3:S5", "L3", "远站E", 30.7200, 104.1500, seq=9),
    ]
    edges = compute_subway_edges_for_community(
        "C1",
        30.6610,
        104.0724,
        stations,
        {"L1": "1号线", "L2": "2号线", "L3": "3号线"},
        {"L1": 1, "L2": 2, "L3": 3},
        max_distance_m=1500,
        limit=3,
    )
    assert len(edges) == 3
    names = [e.station_name for e in edges]
    assert len(set(names)) == 3  # Transfer station was NOT duplicated
    assert "远站E" not in names
    assert all(e.distance_m <= 1500 and e.walk_minutes >= 1 for e in edges)


def test_rtree_bbox_circle_polygon_and_subway_filtering(tmp_path: Path):
    geo_db = tmp_path / "geo.sqlite3"
    idx_db = tmp_path / "idx.sqlite3"
    rental_db = tmp_path / "rental.sqlite3"

    gm = GeoMasterStore(str(geo_db))
    gm.ensure_schema()
    gm.upsert_districts([GeoDistrict("510104", "锦江区", 30.65, 104.10)])
    gm.upsert_subway_lines([GeoSubwayLine("L1", "1号线", 1), GeoSubwayLine("L2", "2号线", 2)])
    gm.upsert_subway_stations(
        [
            GeoSubwayStation("L1:ST1", "L1", "天府广场站", 30.6634, 104.0724, 1),
            GeoSubwayStation("L2:ST1", "L2", "天府广场站", 30.6634, 104.0724, 1),
            GeoSubwayStation("L2:ST2", "L2", "牛市口站", 30.6437, 104.1144, 2),
        ]
    )
    gm.upsert_communities(
        [
            GeoCommunity("C_NEAR_TF", "C_NEAR_TF", "广场小区", None, "510104", "锦江区", "盐市口", 30.6620, 104.0740, "test"),
            GeoCommunity("C_NEAR_NS", "C_NEAR_NS", "牛市小区", None, "510104", "锦江区", "牛市口", 30.6440, 104.1140, "test"),
            GeoCommunity("C_FAR", "C_FAR", "远郊小区", None, "510104", "锦江区", "三圣乡", 30.5700, 104.1700, "test"),
        ]
    )
    recompute_all_subway_edges(gm)

    create_synthetic_rental_db(
        rental_db,
        [
            {
                "listing_id": "R1",
                "community": "广场小区",
                "payload": {
                    "list": {
                        "resblock_id": "C_NEAR_TF",
                        "community": "广场小区",
                        "biz_circle": "盐市口",
                        "monthly_rent_yuan": 3500,
                        "area_sqm": 80,
                        "bedroom_amount": 2,
                    }
                },
            },
            {
                "listing_id": "R2",
                "community": "牛市小区",
                "payload": {
                    "list": {
                        "resblock_id": "C_NEAR_NS",
                        "community": "牛市小区",
                        "biz_circle": "牛市口",
                        "monthly_rent_yuan": 2600,
                        "area_sqm": 70,
                        "bedroom_amount": 2,
                    }
                },
            },
            {
                "listing_id": "R3",
                "community": "远郊小区",
                "payload": {
                    "list": {
                        "resblock_id": "C_FAR",
                        "community": "远郊小区",
                        "biz_circle": "三圣乡",
                        "monthly_rent_yuan": 1800,
                        "area_sqm": 60,
                        "bedroom_amount": 1,
                    }
                },
            },
        ],
    )

    pub_file = create_synthetic_publication_manifest(
        tmp_path / "publication_manifest.json",
        rental_ids=["R1", "R2", "R3"],
    )
    build_public_map_index(
        gm,
        rental_db_path=str(rental_db),
        sale_db_path=None,
        vision_db_path=None,
        publication_file_path=pub_file,
        output_db_path=str(idx_db),
    )

    store = PublicIndexStore(str(idx_db))
    # R-Tree BBox covering center only
    keys = store.rtree_community_keys_in_bounds(MapBounds(30.64, 30.67, 104.07, 104.12))
    assert set(keys) == {"C_NEAR_TF", "C_NEAR_NS"}

    # Circle 800m around Tianfu Square
    total, items = store.query_listings(
        biz_type="rental",
        circle=(30.6634, 104.0724, 800.0),
    )
    assert total == 1
    assert items[0]["community_key"] == "C_NEAR_TF"

    # Polygon around 牛市口
    poly = [
        LatLng(30.640, 104.110),
        LatLng(30.640, 104.120),
        LatLng(30.650, 104.120),
        LatLng(30.650, 104.110),
    ]
    total_p, items_p = store.query_listings(biz_type="rental", polygon=poly)
    assert total_p == 1
    assert items_p[0]["community_key"] == "C_NEAR_NS"

    # Transfer station line query: Line 2 should match BOTH C_NEAR_TF (transfer at 天府广场站) and C_NEAR_NS
    line2_comms = gm.find_community_keys_near_subway(line_id="L2", max_distance_m=1500)
    assert line2_comms == {"C_NEAR_TF", "C_NEAR_NS"}
