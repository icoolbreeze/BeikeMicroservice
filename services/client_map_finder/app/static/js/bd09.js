// Verified zero-offset BD-09 projection, L.CRS, and keyless tile layer (no AK, no-referrer, 0 disk cache).

const MCBAND = [12890594.86, 8362377.87, 5591021.0, 3481989.83, 1678043.12, 0.0];
const LLBAND = [75.0, 60.0, 45.0, 30.0, 15.0, 0.0];

const LL2MC = [
  [-0.0015702102444, 111320.7020616939, 1704480524535203.0, -10338987376042340.0, 26112667856603880.0, -35149669176653700.0, 26595700718403920.0, -10725012454188240.0, 1800819912950474.0, 82.5],
  [0.0008277824516172526, 111320.7020463578, 647795574.6671607, -4082003173.641316, 10774905663.51142, -15171875531.51559, 12053065338.62167, -5124939663.577472, 913311935.9512032, 67.5],
  [0.00337398766765, 111320.7020202162, 4481351.045890365, -23393751.19931662, 79682215.47186455, -115964993.2797253, 97236711.15602145, -43661946.33752821, 8477230.501135234, 52.5],
  [0.00220636496208, 111320.7020209128, 51751.86112841131, 3796837.749470245, 992013.7397791013, -1221952.21711287, 1340652.697009075, -620943.6990984312, 144416.9293806241, 37.5],
  [-0.0003441963504368392, 111320.7020576856, 278.2353980772752, 2485758.690035394, 6070.750963243378, 54821.18345352118, 9540.606633304236, -2710.55326746645, 1405.483844121726, 22.5],
  [-0.0003218135878613132, 111320.7020701615, 0.00369383431289, 823725.6402795718, 0.46104986909093, 2351.343141331292, 1.58060784298199, 8.77738589078284, 0.37238884252424, 7.45],
];

const MC2LL = [
  [1.410526172116255e-8, 0.00000898305509648872, -1.9939833816331, 200.9824383106796, -187.2403703815547, 91.6087516669843, -23.38765649603339, 2.57121317296198, -0.03801003308653, 17337981.2],
  [-7.435856389565537e-9, 0.000008983055097726239, -0.78625201886289, 96.32687599759846, -1.85204757529826, -59.36935905485877, 47.40033549296737, -16.50741931063887, 2.28786674699375, 10260144.86],
  [-3.030883460898826e-8, 0.00000898305509983578, 0.30071316287616, 59.74293618442277, 7.357984074871, -25.38371002664745, 13.45380521110908, -3.29883767235584, 0.32710905363475, 6856817.37],
  [-1.981981304930552e-8, 0.000008983055099779535, 0.03278182852591, 40.31678527705744, 0.65659298677277, -4.44255534477492, 0.85341911805263, 0.12923347998204, -0.04625736007561, 4482777.06],
  [3.09191371068437e-9, 0.000008983055096812155, 0.00006995724062, 23.10934304144901, -0.00023663490511, -0.6321817810242, -0.00663494467273, 0.03430082397953, -0.00466043876332, 2555164.4],
  [2.890871144776878e-9, 0.000008983055095805407, -3.068298e-8, 7.47137025468032, -0.00000353937994, -0.02145144861037, -0.00001234426596, 0.00010322952773, -0.00000323890364, 826088.5],
];

function evalPoly(table, x, y) {
  const cX = table[0] + table[1] * Math.abs(x);
  const cC = Math.abs(y) / table[9];
  const cY =
    table[2] +
    table[3] * cC +
    table[4] * cC * cC +
    table[5] * Math.pow(cC, 3) +
    table[6] * Math.pow(cC, 4) +
    table[7] * Math.pow(cC, 5) +
    table[8] * Math.pow(cC, 6);
  return [x >= 0 ? cX : -cX, y >= 0 ? cY : -cY];
}

export function createBd09Crs(L) {
  const bd09Projection = {
    project(latlng) {
      const lng = ((latlng.lng + 180) % 360) - 180;
      const lat = Math.max(-74, Math.min(74, latlng.lat));
      let cF = LL2MC[0];
      for (let i = 0; i < LLBAND.length; i += 1) {
        if (Math.abs(lat) >= LLBAND[i]) {
          cF = LL2MC[i];
          break;
        }
      }
      const pt = evalPoly(cF, lng, lat);
      return L.point(pt[0], pt[1]);
    },
    unproject(point) {
      const y = Math.abs(point.y);
      let cF = MC2LL[0];
      for (let i = 0; i < MCBAND.length; i += 1) {
        if (y >= MCBAND[i]) {
          cF = MC2LL[i];
          break;
        }
      }
      const ll = evalPoly(cF, point.x, point.y);
      return L.latLng(ll[1], ll[0]);
    },
    bounds: L.bounds([-20037508.34, -20037508.34], [20037508.34, 20037508.34]),
  };

  return L.extend({}, L.CRS, {
    code: 'BD-09',
    projection: bd09Projection,
    transformation: new L.Transformation(1, 0, -1, 0),
    scale(zoom) {
      return Math.pow(2, zoom - 18);
    },
    zoom(scale) {
      return Math.log(scale) / Math.LN2 + 18;
    },
    distance(a, b) {
      return L.CRS.Earth.distance(a, b);
    },
    infinite: true,
  });
}

const DEFAULT_TILE_URL_TEMPLATE =
  'https://maponline{s}.bdimg.com/tile/?qt=vtile&x={x}&y={y}&z={z}&styles=pl&scaler=1&udt=20261204';
const DEFAULT_TILE_SUBDOMAINS = '0123';

export function createBd09TileLayer(L, tileConfig = null) {
  const template = tileConfig?.url_template || DEFAULT_TILE_URL_TEMPLATE;
  const subdomains = String(tileConfig?.subdomains || DEFAULT_TILE_SUBDOMAINS);

  const Bd09TileLayer = L.TileLayer.extend({
    getTileUrl(coords) {
      const x = coords.x;
      const y = -coords.y - 1;
      const z = this._getZoomForUrl();
      const sdPool = subdomains.length > 0 ? subdomains : '0';
      const sub = sdPool[Math.abs(x + y) % sdPool.length];
      return template
        .replaceAll('{s}', sub)
        .replaceAll('{x}', String(x))
        .replaceAll('{y}', String(y))
        .replaceAll('{z}', String(z));
    },
    createTile(coords, done) {
      const tile = document.createElement('img');
      tile.setAttribute('referrerpolicy', 'no-referrer');
      tile.alt = '';
      tile.setAttribute('role', 'presentation');
      L.DomEvent.on(tile, 'load', L.bind(this._tileOnLoad, this, done, tile));
      L.DomEvent.on(tile, 'error', L.bind(this._tileOnError, this, done, tile));
      tile.src = this.getTileUrl(coords);
      return tile;
    },
  });
  const attribution = document.createElement('span');
  attribution.textContent = tileConfig?.attribution ?? '© 百度地图';
  return new Bd09TileLayer('', {
    minZoom: 11, maxZoom: 18, tileSize: 256, attribution: attribution.innerHTML,
  });
}

export function parseBorderPolygons(borderText) {
  if (!borderText || typeof borderText !== 'string') return [];
  const rings = [];
  for (const ringRaw of borderText.split('|')) {
    const pts = [];
    for (const token of ringRaw.split(';')) {
      const trimmed = token.trim();
      if (!trimmed || !trimmed.includes(',')) continue;
      const [lngStr, latStr] = trimmed.split(',', 2);
      const lng = Number.parseFloat(lngStr);
      const lat = Number.parseFloat(latStr);
      if (Number.isFinite(lat) && Number.isFinite(lng)) {
        pts.push([lat, lng]);
      }
    }
    if (pts.length >= 3) rings.push(pts);
  }
  return rings;
}

function perpendicularDistance(pt, lineStart, lineEnd) {
  const x = pt.lng;
  const y = pt.lat;
  const x1 = lineStart.lng;
  const y1 = lineStart.lat;
  const x2 = lineEnd.lng;
  const y2 = lineEnd.lat;
  const dx = x2 - x1;
  const dy = y2 - y1;
  if (dx === 0 && dy === 0) {
    return Math.hypot(x - x1, y - y1);
  }
  const num = Math.abs(dy * x - dx * y + x2 * y1 - y2 * x1);
  return num / Math.hypot(dx, dy);
}

function rdpRecursive(pts, eps) {
  if (pts.length <= 2) return pts;
  let maxDist = 0;
  let index = 0;
  const end = pts.length - 1;
  for (let i = 1; i < end; i += 1) {
    const d = perpendicularDistance(pts[i], pts[0], pts[end]);
    if (d > maxDist) {
      maxDist = d;
      index = i;
    }
  }
  if (maxDist > eps) {
    const left = rdpRecursive(pts.slice(0, index + 1), eps);
    const right = rdpRecursive(pts.slice(index), eps);
    return left.slice(0, -1).concat(right);
  }
  return [pts[0], pts[end]];
}

export function simplifyPolygonPoints(latLngs, maxVertices = 80) {
  if (!Array.isArray(latLngs) || latLngs.length <= 3) return latLngs || [];
  let eps = 0.00018;
  let out = rdpRecursive(latLngs, eps);
  while (out.length > maxVertices && eps < 0.02) {
    eps *= 1.6;
    out = rdpRecursive(latLngs, eps);
  }
  if (out.length > maxVertices) {
    const step = Math.ceil(out.length / maxVertices);
    out = out.filter((_, idx) => idx % step === 0);
  }
  if (out.length < 3 && latLngs.length >= 3) {
    const stride = Math.max(1, Math.floor(latLngs.length / 6));
    out = latLngs.filter((_, idx) => idx % stride === 0).slice(0, maxVertices);
  }
  return out.slice(0, maxVertices).map((p) => ({
    lat: Number(p.lat.toFixed(6)),
    lng: Number(p.lng.toFixed(6)),
  }));
}
