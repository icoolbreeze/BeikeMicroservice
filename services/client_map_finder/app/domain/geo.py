"""Spatial math, BD-09 polygon/radius filters, zoom levels, and work-window guards."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime, time
from zoneinfo import ZoneInfo

from app.domain.models import CommunitySubwayEdge, GeoSubwayStation

EARTH_RADIUS_M = 6_371_000.0
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in meters between two BD-09/WGS-84 points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_M * c


def clean_border_text(raw: str | None) -> str | None:
    """Clean and format semicolon-delimited `lng,lat` polygon borders.

    Drops corrupted/non-numeric vertices (e.g., artifacts from upstream
    string redactors) and rounds coordinates to 6 decimal places (~0.11m),
    which prevents 11-digit decimal strings from triggering mobile regexes.
    """
    if not raw or not isinstance(raw, str):
        return None
    rings_out: list[str] = []
    for ring_raw in raw.split("|"):
        pts: list[str] = []
        for token in ring_raw.split(";"):
            token = token.strip()
            if not token or "," not in token:
                continue
            parts = token.split(",", 1)
            try:
                lng = float(parts[0].strip())
                lat = float(parts[1].strip())
            except ValueError:
                continue
            if not (-180.0 <= lng <= 180.0 and -90.0 <= lat <= 90.0):
                continue
            pts.append(f"{lng:.6f},{lat:.6f}")
        if len(pts) >= 3:
            rings_out.append(";".join(pts))
    return "|".join(rings_out) if rings_out else None


def parse_border_polygons(border_text: str | None) -> list[list[tuple[float, float]]]:
    """Parse `lng,lat;...` border text into rings of `(lat, lng)` tuples."""
    if not border_text:
        return []
    polygons: list[list[tuple[float, float]]] = []
    for ring_raw in border_text.split("|"):
        ring: list[tuple[float, float]] = []
        for token in ring_raw.split(";"):
            token = token.strip()
            if not token or "," not in token:
                continue
            lng_str, lat_str = token.split(",", 1)
            try:
                lng = float(lng_str.strip())
                lat = float(lat_str.strip())
            except ValueError:
                continue
            ring.append((lat, lng))
        if len(ring) >= 3:
            polygons.append(ring)
    return polygons


def _point_on_segment(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float, eps: float = 1e-9
) -> bool:
    cross = (px - x1) * (y2 - y1) - (py - y1) * (x2 - x1)
    if abs(cross) > eps:
        return False
    return (
        min(x1, x2) - eps <= px <= max(x1, x2) + eps
        and min(y1, y2) - eps <= py <= max(y1, y2) + eps
    )


def point_in_polygon(
    lat: float, lng: float, polygon: Sequence[tuple[float, float]]
) -> bool:
    """Ray-casting point-in-polygon check; polygon items are `(lat, lng)`."""
    n = len(polygon)
    if n < 3:
        return False
    min_lat = min(p[0] for p in polygon)
    max_lat = max(p[0] for p in polygon)
    min_lng = min(p[1] for p in polygon)
    max_lng = max(p[1] for p in polygon)
    if lat < min_lat - 1e-9 or lat > max_lat + 1e-9 or lng < min_lng - 1e-9 or lng > max_lng + 1e-9:
        return False

    inside = False
    for i in range(n):
        lat1, lng1 = polygon[i]
        lat2, lng2 = polygon[(i + 1) % n]
        if _point_on_segment(lng, lat, lng1, lat1, lng2, lat2):
            return True
        intersects = (lat1 > lat) != (lat2 > lat)
        if intersects:
            x_intersect = lng1 + (lat - lat1) * (lng2 - lng1) / (lat2 - lat1)
            if lng <= x_intersect:
                inside = not inside
    return inside


def point_in_any_polygon(
    lat: float, lng: float, polygons: Sequence[Sequence[tuple[float, float]]]
) -> bool:
    return any(point_in_polygon(lat, lng, ring) for ring in polygons)


def zoom_to_group_level(zoom: int) -> str:
    """Map Leaflet/Baidu zoom level to bubble aggregation granularity.

    Z11-13 -> district, Z14-15 -> bizcircle, Z16+ -> community.
    """
    if zoom <= 13:
        return "district"
    if zoom <= 15:
        return "bizcircle"
    return "community"


def compute_subway_edges_for_community(
    community_key: str,
    lat: float,
    lng: float,
    stations: Sequence[GeoSubwayStation],
    line_names: Mapping[str, str],
    line_orders: Mapping[str, int] | None = None,
    *,
    max_distance_m: int = 1500,
    limit: int = 3,
) -> list[CommunitySubwayEdge]:
    """Select the nearest distinct subway stations within ``max_distance_m``.

    Transfer stations appearing on multiple lines are collapsed to a single
    physical station slot (keeping the lowest line sort order) so a single
    interchange does not crowd out neighboring stations in the top-3 budget.
    """
    orders = line_orders or {}
    # Deduplicate physical station by (name, rounded lat/lng)
    best_by_physical: dict[tuple[str, float, float], tuple[int, int, GeoSubwayStation]] = {}
    for st in stations:
        dist = int(round(haversine_meters(lat, lng, st.lat, st.lng)))
        if dist > max_distance_m:
            continue
        phys_key = (st.name.strip(), round(st.lat, 4), round(st.lng, 4))
        order_val = orders.get(st.line_id, 9999)
        cand = (dist, order_val, st)
        prev = best_by_physical.get(phys_key)
        if prev is None or (cand[0], cand[1], cand[2].station_id) < (
            prev[0],
            prev[1],
            prev[2].station_id,
        ):
            best_by_physical[phys_key] = cand

    ranked = sorted(
        best_by_physical.values(),
        key=lambda item: (item[0], item[1], item[2].station_id),
    )[:limit]
    edges: list[CommunitySubwayEdge] = []
    for dist, _, st in ranked:
        walk_minutes = max(1, int(round(dist / 75.0)))
        edges.append(
            CommunitySubwayEdge(
                community_key=community_key,
                station_id=st.station_id,
                line_id=st.line_id,
                line_name=line_names.get(st.line_id, st.line_id),
                station_name=st.name,
                distance_m=dist,
                walk_minutes=walk_minutes,
            )
        )
    return edges


def parse_hhmm(value: str) -> time:
    hh, mm = value.strip().split(":", 1)
    return time(int(hh), int(mm))


def is_within_shanghai_window(
    moment: datetime,
    start_hhmm: str = "09:00",
    end_hhmm: str = "21:00",
) -> bool:
    """Return True when unrestricted (empty/equal bounds) or ``moment`` in [start, end) Asia/Shanghai."""
    s_raw = str(start_hhmm or "").strip()
    e_raw = str(end_hhmm or "").strip()
    if not s_raw or not e_raw:
        return True
    if moment.tzinfo is None:
        local_dt = moment.replace(tzinfo=SHANGHAI_TZ)
    else:
        local_dt = moment.astimezone(SHANGHAI_TZ)
    local_t = local_dt.time()
    start_t = parse_hhmm(s_raw)
    end_t = parse_hhmm(e_raw)
    if start_t == end_t:
        return True
    if start_t < end_t:
        return start_t <= local_t < end_t
    return local_t >= start_t or local_t < end_t
