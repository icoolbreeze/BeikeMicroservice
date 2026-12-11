"""Read-only Playwright verification for keyless BD-09 map tiles with Leaflet.

Never caches map tiles or listing images on disk. Writes only:
  - `docs/client-map-phase1-tile-check.json`
  - `C:/Users/shipi/AI-work/crm-map-research-20261205/bd09_tile_verify.png`
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

SERVICE_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = SERVICE_ROOT.parent.parent
REPORT_PATH = REPO_ROOT / "docs" / "client-map-phase1-tile-check.json"
SCREENSHOT_PATH = Path(r"C:\Users\shipi\AI-work\crm-map-research-20261205\bd09_tile_verify.png")

LANDMARKS = [
    {"name": "天府广场", "lat": 30.663429, "lng": 104.072422},
    {"name": "春熙路", "lat": 30.659246, "lng": 104.085604},
    {"name": "牛市口站", "lat": 30.643670, "lng": 104.114378},
    {"name": "万象城", "lat": 30.655076, "lng": 104.124096},
]

_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="referrer" content="no-referrer" />
  <title>BD-09 Keyless Tile Verify</title>
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css" />
  <script src="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js"></script>
  <style>
    html, body, #map { width: 100%; height: 100%; margin: 0; padding: 0; background: #f4f5f7; }
    .lm-wrap {
      position: relative;
      width: 0;
      height: 0;
    }
    .lm-badge {
      position: absolute;
      left: 0;
      bottom: 10px;
      transform: translateX(-50%);
      background: #1d4ed8;
      color: #fff;
      padding: 4px 10px;
      border-radius: 6px;
      font: 600 13px/1.2 "Microsoft YaHei", sans-serif;
      white-space: nowrap;
      width: max-content;
      border: 2px solid #fff;
      box-shadow: 0 2px 6px rgba(0,0,0,0.35);
    }
    .lm-dot {
      position: absolute;
      left: 0;
      top: 0;
      width: 12px;
      height: 12px;
      border-radius: 50%;
      background: #ef4444;
      border: 2px solid #fff;
      box-shadow: 0 1px 4px rgba(0,0,0,0.45);
      transform: translate(-50%, -50%);
    }
  </style>
</head>
<body>
  <div id="map"></div>
  <script>
    (function () {
      var MCBAND = [12890594.86, 8362377.87, 5591021.0, 3481989.83, 1678043.12, 0.0];
      var LLBAND = [75.0, 60.0, 45.0, 30.0, 15.0, 0.0];
      var LL2MC = [
        [-0.0015702102444, 111320.7020616939, 1704480524535203.0, -10338987376042340.0, 26112667856603880.0, -35149669176653700.0, 26595700718403920.0, -10725012454188240.0, 1800819912950474.0, 82.5],
        [0.0008277824516172526, 111320.7020463578, 647795574.6671607, -4082003173.641316, 10774905663.51142, -15171875531.51559, 12053065338.62167, -5124939663.577472, 913311935.9512032, 67.5],
        [0.00337398766765, 111320.7020202162, 4481351.045890365, -23393751.19931662, 79682215.47186455, -115964993.2797253, 97236711.15602145, -43661946.33752821, 8477230.501135234, 52.5],
        [0.00220636496208, 111320.7020209128, 51751.86112841131, 3796837.749470245, 992013.7397791013, -1221952.21711287, 1340652.697009075, -620943.6990984312, 144416.9293806241, 37.5],
        [-0.0003441963504368392, 111320.7020576856, 278.2353980772752, 2485758.690035394, 6070.750963243378, 54821.18345352118, 9540.606633304236, -2710.55326746645, 1405.483844121726, 22.5],
        [-0.0003218135878613132, 111320.7020701615, 0.00369383431289, 823725.6402795718, 0.46104986909093, 2351.343141331292, 1.58060784298199, 8.77738589078284, 0.37238884252424, 7.45]
      ];
      var MC2LL = [
        [1.410526172116255e-8, 0.00000898305509648872, -1.9939833816331, 200.9824383106796, -187.2403703815547, 91.6087516669843, -23.38765649603339, 2.57121317296198, -0.03801003308653, 17337981.2],
        [-7.435856389565537e-9, 0.000008983055097726239, -0.78625201886289, 96.32687599759846, -1.85204757529826, -59.36935905485877, 47.40033549296737, -16.50741931063887, 2.28786674699375, 10260144.86],
        [-3.030883460898826e-8, 0.00000898305509983578, 0.30071316287616, 59.74293618442277, 7.357984074871, -25.38371002664745, 13.45380521110908, -3.29883767235584, 0.32710905363475, 6856817.37],
        [-1.981981304930552e-8, 0.000008983055099779535, 0.03278182852591, 40.31678527705744, 0.65659298677277, -4.44255534477492, 0.85341911805263, 0.12923347998204, -0.04625736007561, 4482777.06],
        [3.09191371068437e-9, 0.000008983055096812155, 0.00006995724062, 23.10934304144901, -0.00023663490511, -0.6321817810242, -0.00663494467273, 0.03430082397953, -0.00466043876332, 2555164.4],
        [2.890871144776878e-9, 0.000008983055095805407, -3.068298e-8, 7.47137025468032, -0.00000353937994, -0.02145144861037, -0.00001234426596, 0.00010322952773, -0.00000323890364, 826088.5]
      ];

      function evalPoly(table, x, y, factor) {
        var cX = table[0] + table[1] * Math.abs(x);
        var cC = Math.abs(y) / table[9];
        var cY = table[2] + table[3]*cC + table[4]*cC*cC + table[5]*Math.pow(cC,3) + table[6]*Math.pow(cC,4) + table[7]*Math.pow(cC,5) + table[8]*Math.pow(cC,6);
        return [x >= 0 ? cX : -cX, y >= 0 ? cY : -cY];
      }

      var bd09Projection = {
        project: function (latlng) {
          var lng = ((latlng.lng + 180) % 360) - 180;
          var lat = Math.max(-74, Math.min(74, latlng.lat));
          var cF = LL2MC[0];
          for (var i = 0; i < LLBAND.length; i++) {
            if (Math.abs(lat) >= LLBAND[i]) { cF = LL2MC[i]; break; }
          }
          var pt = evalPoly(cF, lng, lat);
          return L.point(pt[0], pt[1]);
        },
        unproject: function (point) {
          var x = Math.abs(point.x);
          var y = Math.abs(point.y);
          var cF = MC2LL[0];
          for (var i = 0; i < MCBAND.length; i++) {
            if (y >= MCBAND[i]) { cF = MC2LL[i]; break; }
          }
          var ll = evalPoly(cF, point.x, point.y);
          return L.latLng(ll[1], ll[0]);
        },
        bounds: L.bounds([-20037508.34, -20037508.34], [20037508.34, 20037508.34])
      };

      var CRS_BD09 = L.extend({}, L.CRS, {
        code: 'BD-09',
        projection: bd09Projection,
        transformation: new L.Transformation(1, 0, -1, 0),
        scale: function (zoom) { return Math.pow(2, zoom - 18); },
        zoom: function (scale) { return Math.log(scale) / Math.LN2 + 18; },
        distance: function (a, b) { return L.CRS.Earth.distance(a, b); },
        infinite: true
      });

      var Bd09TileLayer = L.TileLayer.extend({
        getTileUrl: function (coords) {
          var x = coords.x;
          var y = -coords.y - 1;
          var z = this._getZoomForUrl();
          var hostIdx = Math.abs(x + y) % 4;
          return 'https://maponline' + hostIdx + '.bdimg.com/tile/?qt=vtile&x=' + x + '&y=' + y + '&z=' + z + '&styles=pl&scaler=1&udt=20261204';
        },
        createTile: function (coords, done) {
          var tile = document.createElement('img');
          tile.setAttribute('referrerpolicy', 'no-referrer');
          tile.alt = '';
          tile.setAttribute('role', 'presentation');
          L.DomEvent.on(tile, 'load', L.bind(this._tileOnLoad, this, done, tile));
          L.DomEvent.on(tile, 'error', L.bind(this._tileOnError, this, done, tile));
          tile.src = this.getTileUrl(coords);
          return tile;
        }
      });

      var map = L.map('map', {
        crs: CRS_BD09,
        center: [30.656, 104.098],
        zoom: 14,
        minZoom: 11,
        maxZoom: 18,
        attributionControl: false
      });

      var tileLayer = new Bd09TileLayer('', { minZoom: 11, maxZoom: 18, tileSize: 256 }).addTo(map);
      window.__tileLoadedDone = false;
      tileLayer.on('load', function () { window.__tileLoadedDone = true; });

      var landmarks = __LANDMARKS_JSON__;
      window.__markerPositions = [];
      landmarks.forEach(function (lm) {
        L.marker([lm.lat, lm.lng], {
          icon: L.divIcon({
            className: '',
            iconSize: [0, 0],
            iconAnchor: [0, 0],
            html: '<div class="lm-wrap"><div class="lm-dot"></div><div class="lm-badge">' + lm.name + '</div></div>'
          })
        }).addTo(map);
        var px = map.latLngToContainerPoint([lm.lat, lm.lng]);
        window.__markerPositions.push({ name: lm.name, lat: lm.lat, lng: lm.lng, x: Math.round(px.x), y: Math.round(px.y) });
      });
    })();
  </script>
</body>
</html>
""".replace("__LANDMARKS_JSON__", json.dumps(LANDMARKS, ensure_ascii=False))


def _start_ephemeral_server(html: str):
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _launch_browser(pw):
    for kwargs in (
        {"headless": True},
        {"headless": True, "channel": "chrome"},
        {"headless": True, "channel": "msedge"},
    ):
        try:
            return pw.chromium.launch(**kwargs)
        except Exception:
            continue
    raise RuntimeError("No Playwright Chromium/Chrome/Edge browser executable available")


def main() -> int:
    server, port = _start_ephemeral_server(_HTML)
    tile_requests: list[dict[str, object]] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            context = browser.new_context(viewport={"width": 1280, "height": 800})
            page = context.new_page()

            page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if msg.type == "error"
                else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            def _on_response(resp):
                u = resp.url
                if "bdimg.com/tile/" in u:
                    parsed = urlparse(u)
                    qs = parse_qs(parsed.query)
                    req_headers = resp.request.headers
                    try:
                        body_bytes = resp.body()
                        size_bytes = len(body_bytes)
                    except Exception:
                        size_bytes = 0
                    tile_requests.append(
                        {
                            "host": parsed.netloc,
                            "z": qs.get("z", [""])[0],
                            "x": qs.get("x", [""])[0],
                            "y": qs.get("y", [""])[0],
                            "has_ak_param": "ak" in qs,
                            "referer_sent": req_headers.get("referer"),
                            "status": resp.status,
                            "content_type": resp.headers.get("content-type"),
                            "size_bytes": size_bytes,
                        }
                    )

            page.on("response", _on_response)
            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle", timeout=30000)
            page.wait_for_function("() => window.__tileLoadedDone === true", timeout=15000)
            page.wait_for_timeout(500)

            marker_positions = page.evaluate("() => window.__markerPositions")
            tile_dom_check = page.evaluate(
                """() => {
                    const imgs = Array.from(document.querySelectorAll('img.leaflet-tile'));
                    return {
                        total_dom_tiles: imgs.length,
                        loaded_dom_tiles: imgs.filter(i => i.complete && i.naturalWidth === 256 && i.naturalHeight === 256).length,
                        all_no_referrer: imgs.every(i => i.getAttribute('referrerpolicy') === 'no-referrer'),
                        any_ak_in_src: imgs.some(i => i.src.includes('ak=')),
                    };
                }"""
            )

            SCREENSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SCREENSHOT_PATH))
            browser.close()
    finally:
        server.shutdown()

    total_tiles = len(tile_requests)
    http_200_tiles = sum(1 for t in tile_requests if t["status"] == 200)
    sizes = [int(t["size_bytes"]) for t in tile_requests if int(t["size_bytes"]) > 0]
    ak_count = sum(1 for t in tile_requests if t["has_ak_param"])
    referer_count = sum(1 for t in tile_requests if t["referer_sent"])

    report = {
        "tile_source_template": "https://maponline{0..3}.bdimg.com/tile/?qt=vtile&x={x}&y={y}&z={z}&styles=pl&scaler=1&udt=20261204",
        "coord_system": "BD-09",
        "keyless_verified": (ak_count == 0 and not tile_dom_check["any_ak_in_src"]),
        "referrer_policy_no_referrer": bool(tile_dom_check["all_no_referrer"] and referer_count == 0),
        "tiles_cached_to_disk": False,
        "tiles_requested": total_tiles,
        "tiles_http_200": http_200_tiles,
        "http_200_success_rate_pct": round(
            (http_200_tiles / total_tiles * 100.0) if total_tiles else 0.0, 2
        ),
        "tile_size_bytes": {
            "min": min(sizes) if sizes else 0,
            "max": max(sizes) if sizes else 0,
            "avg": round(sum(sizes) / len(sizes), 1) if sizes else 0.0,
        },
        "dom_tile_check": tile_dom_check,
        "console_error_count": len(console_errors),
        "page_error_count": len(page_errors),
        "console_errors": console_errors,
        "page_errors": page_errors,
        "landmarks_rendered": marker_positions,
        "all_landmarks_in_viewport": all(
            0 < m["x"] < 1280 and 0 < m["y"] < 800 for m in marker_positions
        ),
        "passed": (
            total_tiles > 0
            and http_200_tiles == total_tiles
            and ak_count == 0
            and referer_count == 0
            and len(console_errors) == 0
            and len(page_errors) == 0
            and tile_dom_check["loaded_dom_tiles"] > 0
            and all(0 < m["x"] < 1280 and 0 < m["y"] < 800 for m in marker_positions)
        ),
    }

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
