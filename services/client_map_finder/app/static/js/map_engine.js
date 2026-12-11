import {
  createBd09Crs,
  createBd09TileLayer,
  parseBorderPolygons,
  simplifyPolygonPoints,
} from './bd09.js';
import {
  CHENGDU_CENTER,
  DEFAULT_ZOOM,
  escapeHtml,
  formatPrice,
  markCommunityVisited,
  state,
  showToast,
} from './state.js';

let map = null;
let baseTileLayer = null;
let consecutiveTileErrors = 0;
const TILE_ERROR_THRESHOLD = 4;
let hoverBorderLayer = null;
let bubbleLayer = null;
let subwayMaskLayer = null;
let subwayMaskRenderer = null;
let subwayLineLayer = null;
let landmarkLayer = null;
let polygonLayer = null;

const communityBubbleElements = new Map();
const communityMarkers = [];
const COMPACT_BUBBLE_WIDTH = 48;
let communityLayoutFrame = 0;
let communityOverflowPopup = null;
let programMoveGuard = false;
let callbacks = {
  onViewportChange: () => {},
  onDistrictSelect: () => {},
  onBizcircleSelect: () => {},
  onCommunitySelect: () => {},
  onSubwayStationSelect: () => {},
  onPolygonComplete: () => {},
};

const LINE_COLORS = {
  '1': '#1d4ed8',
  '2': '#ea580c',
  '3': '#db2777',
  '4': '#16a34a',
  '5': '#9333ea',
  '6': '#92400e',
  '7': '#0284c7',
  '8': '#65a30d',
  '9': '#d97706',
  '10': '#4f46e5',
  '13': '#b45309',
  '17': '#0d9488',
  '18': '#0f766e',
  '19': '#0369a1',
  '27': '#7c3aed',
  '30': '#be185d',
};

export function getSubwayLineColor(lineName) {
  const m = String(lineName || '').match(/(\d+)/);
  if (m && LINE_COLORS[m[1]]) return LINE_COLORS[m[1]];
  return '#2563eb';
}

export function initMapEngine(cb) {
  callbacks = { ...callbacks, ...(cb || {}) };
  const L = window.L;
  if (!L) throw new Error('Leaflet library failed to load');

  map = L.map('map', {
    crs: createBd09Crs(L),
    center: [CHENGDU_CENTER.lat, CHENGDU_CENTER.lng],
    zoom: DEFAULT_ZOOM,
    minZoom: 11,
    maxZoom: 18,
    zoomControl: false,
    trackResize: false,
  });

  L.control.scale({ imperial: false, position: 'bottomleft' }).addTo(map);

  const maskPane = map.createPane('subwayMaskPane');
  maskPane.style.zIndex = '350';
  maskPane.style.pointerEvents = 'none';
  subwayMaskRenderer = L.svg({ pane: 'subwayMaskPane' });

  hoverBorderLayer = L.layerGroup().addTo(map);
  subwayMaskLayer = L.layerGroup().addTo(map);
  subwayLineLayer = L.layerGroup().addTo(map);
  landmarkLayer = L.layerGroup().addTo(map);
  polygonLayer = L.layerGroup().addTo(map);
  bubbleLayer = L.layerGroup().addTo(map);

  map.on('moveend zoomend', () => {
    state.zoom = map.getZoom();
    const c = map.getCenter();
    state.center = { lat: c.lat, lng: c.lng };
    state.bounds = readMapBounds();
    scheduleCommunityLayout();
    if (programMoveGuard) return;
    callbacks.onViewportChange({ zoom: state.zoom, center: state.center, bounds: state.bounds });
  });

  state.zoom = map.getZoom();
  state.bounds = readMapBounds();

  // Map right-bottom controls
  document.getElementById('zoom-in-btn')?.addEventListener('click', () => map.zoomIn());
  document.getElementById('zoom-out-btn')?.addEventListener('click', () => map.zoomOut());
  document.getElementById('reset-center-btn')?.addEventListener('click', () => {
    resetToChengduCenter();
  });

  setupFreehandCanvas();
  if ('ResizeObserver' in window) {
    const observer = new ResizeObserver(invalidateMapSize);
    observer.observe(map.getContainer());
  } else {
    window.addEventListener('resize', invalidateMapSize);
  }
  return map;
}

export function applyTileConfig(tileConfig = null) {
  const L = window.L;
  if (!map || !L) return;
  if (baseTileLayer) {
    map.removeLayer(baseTileLayer);
    baseTileLayer = null;
  }
  consecutiveTileErrors = 0;
  setTileDegradedBanner(false);

  baseTileLayer = createBd09TileLayer(L, tileConfig);
  baseTileLayer.on('tileerror', () => {
    consecutiveTileErrors += 1;
    if (consecutiveTileErrors >= TILE_ERROR_THRESHOLD) {
      setTileDegradedBanner(true);
    }
  });
  baseTileLayer.on('tileload', () => {
    consecutiveTileErrors = 0;
    setTileDegradedBanner(false);
  });
  baseTileLayer.addTo(map);
}

function setTileDegradedBanner(visible) {
  const banner = document.getElementById('tile-degraded-banner');
  if (!banner) return;
  banner.classList.toggle('is-hidden', !visible);
}

export function getMapInstance() {
  return map;
}

let resizeFrame = 0;

export function invalidateMapSize() {
  if (!map || resizeFrame) return;
  resizeFrame = window.requestAnimationFrame(() => {
    resizeFrame = 0;
    if (!map.getContainer().clientHeight) return;
    const previousGuard = programMoveGuard;
    programMoveGuard = true;
    try {
      map.invalidateSize({ animate: false });
      state.bounds = readMapBounds();
      scheduleCommunityLayout();
    } finally {
      programMoveGuard = previousGuard;
    }
  });
}

export function readMapBounds() {
  if (!map) return null;
  const b = map.getBounds();
  return {
    min_lat: Number(b.getSouth().toFixed(6)),
    max_lat: Number(b.getNorth().toFixed(6)),
    min_lng: Number(b.getWest().toFixed(6)),
    max_lng: Number(b.getEast().toFixed(6)),
  };
}

export function setMapView(lat, lng, zoom, { silent = false, animate = true } = {}) {
  if (!map) return;
  if (silent) {
    programMoveGuard = true;
    map.setView([lat, lng], zoom, { animate: false });
    programMoveGuard = false;
    state.zoom = map.getZoom();
    const c = map.getCenter();
    state.center = { lat: c.lat, lng: c.lng };
    state.bounds = readMapBounds();
    return;
  }
  map.setView([lat, lng], zoom, { animate });
}

export function resetToChengduCenter() {
  state.selectedDistrict = null;
  state.selectedBizcircle = null;
  state.selectedCommunity = null;
  const searchInput = document.getElementById('search-input');
  const searchClear = document.getElementById('search-clear');
  if (searchInput) searchInput.value = '';
  if (searchClear) searchClear.classList.add('is-hidden');
  setMapView(CHENGDU_CENTER.lat, CHENGDU_CENTER.lng, DEFAULT_ZOOM);
}

export function clearHoverBorder() {
  hoverBorderLayer?.clearLayers();
}

function showBorderPolygon(borderText) {
  const L = window.L;
  clearHoverBorder();
  const rings = parseBorderPolygons(borderText);
  if (!rings.length) return;
  L.polygon(rings, {
    color: '#2563eb',
    weight: 2,
    opacity: 0.85,
    fillColor: '#3b82f6',
    fillOpacity: 0.14,
    interactive: false,
  }).addTo(hoverBorderLayer);
}

function findDistrictBorder(districtId, name) {
  const districts = state.initData?.districts || [];
  const hit =
    districts.find((d) => d.district_id === districtId) ||
    districts.find((d) => d.name === name);
  return hit?.border_text || null;
}

function findBizcircleBorder(districtId, name) {
  const bcs = state.initData?.bizcircles || [];
  const hit =
    bcs.find((b) => (!districtId || b.district_id === districtId) && b.name === name) ||
    bcs.find((b) => b.name === name);
  return hit?.border_text || null;
}

export function renderBubbles({ level, bubbles, hasFilterOrScope }) {
  const L = window.L;
  if (!map || !bubbleLayer) return;
  bubbleLayer.clearLayers();
  communityMarkers.length = 0;
  communityBubbleElements.clear();
  communityOverflowPopup?.remove();
  communityOverflowPopup = null;
  clearHoverBorder();

  let itemsToRender = Array.isArray(bubbles) ? [...bubbles] : [];

  // At Z11-13 with no active filters/spatial constraints and non-empty city data,
  // render all 24 Chengdu districts (active ones in vivid blue, empty ones in subtle muted style).
  if (level === 'district' && !hasFilterOrScope && itemsToRender.length > 0) {
    const byId = new Map(itemsToRender.map((b) => [b.id, b]));
    for (const d of state.initData?.districts || []) {
      if (!byId.has(d.district_id) && d.center_lat != null && d.center_lng != null) {
        itemsToRender.push({
          id: d.district_id,
          name: d.name,
          level: 'district',
          count: 0,
          avg_price: null,
          lat: d.center_lat,
          lng: d.center_lng,
          district_id: d.district_id,
          district_name: d.name,
          isEmptyMuted: true,
        });
      }
    }
  }

  for (const b of itemsToRender) {
    if (b.lat == null || b.lng == null) continue;

    if (level === 'district' || level === 'bizcircle') {
      const isMuted = Boolean(b.isEmptyMuted || b.count === 0);
      const avgLabel =
        state.bizType === 'sale'
          ? b.unit_price != null
            ? `均${(b.unit_price / 10000).toFixed(1)}万/平`
            : b.avg_price != null
              ? `均${Math.round(b.avg_price)}万`
              : ''
          : b.avg_price != null
            ? `均¥${Math.round(b.avg_price)}`
            : '';
      const countLabel = b.count > 0 ? `${b.count}套` : '暂无';

      const icon = L.divIcon({
        className: 'cmf-bubble-icon',
        iconSize: [0, 0],
        iconAnchor: [0, 0],
        html: `<div class="bubble-circle ${isMuted ? 'is-muted' : ''}" data-level="${level}" data-bubble-id="${escapeHtml(b.id)}">
          <span class="bubble-name">${escapeHtml(b.name)}</span>
          <span class="bubble-count">${countLabel}</span>
          ${avgLabel ? `<span class="bubble-price">${avgLabel}</span>` : ''}
        </div>`,
      });
      const marker = L.marker([b.lat, b.lng], { icon }).addTo(bubbleLayer);
      marker.on('mouseover', () => {
        const border =
          level === 'district'
            ? findDistrictBorder(b.district_id || b.id, b.name)
            : findBizcircleBorder(b.district_id, b.name);
        if (border) showBorderPolygon(border);
      });
      marker.on('mouseout', () => clearHoverBorder());
      marker.on('click', () => {
        clearHoverBorder();
        if (level === 'district') {
          callbacks.onDistrictSelect(b);
        } else {
          callbacks.onBizcircleSelect(b);
        }
      });
      continue;
    }

    // Community pill bubble (Z16+ or polygon community view)
    const isVisited = state.visitedCommunities.has(b.id);
    const isSelected = state.selectedCommunity === b.id;
    const priceShort =
      state.bizType === 'sale'
        ? b.unit_price != null
          ? `${(b.unit_price / 10000).toFixed(1)}万/平`
          : b.avg_price != null
            ? `${Math.round(b.avg_price)}万`
            : ''
        : b.avg_price != null
          ? `¥${Math.round(b.avg_price)}`
          : '';

    const el = document.createElement('div');
    el.className = 'bubble-pill';
    if (isVisited) el.classList.add('is-visited');
    if (isSelected) el.classList.add('is-selected');
    el.dataset.communityKey = b.id;
    const label = document.createElement('span');
    label.className = 'bubble-pill-label';
    label.textContent = `${b.name} · ${b.count}套${priceShort ? ` · ${priceShort}` : ''}`;
    const compact = document.createElement('span');
    compact.className = 'bubble-pill-count';
    compact.textContent = `${b.count}套`;
    el.append(label, compact);

    const anchor = document.createElement('span');
    anchor.className = 'bubble-pill-anchor';
    const icon = L.divIcon({
      className: 'cmf-bubble-icon community-bubble-icon',
      iconSize: [0, 0],
      iconAnchor: [0, 0],
      html: anchor.outerHTML + el.outerHTML,
    });
    const marker = L.marker([b.lat, b.lng], {
      icon, title: label.textContent, zIndexOffset: isSelected ? 500 : 0,
    }).addTo(bubbleLayer);
    const markerElement = marker.getElement();
    const pill = markerElement.querySelector('.bubble-pill');
    markerElement.setAttribute('aria-label', label.textContent);
    communityBubbleElements.set(b.id, pill);
    communityMarkers.push({ marker, markerElement, pill, bubble: b });
    marker.on('click', () => selectMapCommunity(b));
  }
  scheduleCommunityLayout();
}

function selectMapCommunity(bubble) {
  markCommunityVisited(bubble.id);
  callbacks.onCommunitySelect(bubble);
}

function scheduleCommunityLayout() {
  if (communityLayoutFrame) return;
  communityLayoutFrame = window.requestAnimationFrame(() => {
    communityLayoutFrame = 0;
    layoutCommunityBubbles();
  });
}

function findCommunityLabelPosition(point, width, height, size, occupied) {
  const gap = 5;
  const halfWidth = width / 2;
  const halfHeight = height / 2;
  if (width + 2 * gap > size.x || height + 2 * gap > size.y) return null;

  const row = height + gap;
  for (const dy of [0, -row, row, -2 * row, 2 * row, -3 * row, 3 * row]) {
    const y = Math.max(halfHeight + gap, Math.min(size.y - halfHeight - gap, point.y + dy));
    for (const dx of [0, -28, 28, -56, 56]) {
      const x = Math.max(halfWidth + gap, Math.min(size.x - halfWidth - gap, point.x + dx));
      const box = {
        left: x - halfWidth, right: x + halfWidth,
        top: y - halfHeight, bottom: y + halfHeight,
      };
      const overlaps = occupied.some((other) =>
        box.left < other.right + gap && box.right > other.left - gap
        && box.top < other.bottom + gap && box.bottom > other.top - gap
      );
      if (!overlaps) return { x, y, box };
    }
  }
  return null;
}

function layoutCommunityBubbles() {
  const button = document.getElementById('community-overflow-btn');
  const size = map.getSize();
  const priority = (bubble) =>
    bubble.id === state.selectedCommunity ? 2 : state.visitedCommunities.has(bubble.id) ? 1 : 0;
  const labels = [...communityMarkers].sort((a, b) =>
    priority(b.bubble) - priority(a.bubble) || b.bubble.count - a.bubble.count
  );
  // Read layout before changing any markers to keep map moves responsive.
  const measurements = labels.map(({ marker, pill }) => ({
    point: map.latLngToContainerPoint(marker.getLatLng()),
    width: pill.querySelector('.bubble-pill-label').offsetWidth + 24,
    height: pill.offsetHeight,
  }));
  const occupied = [];
  const overflow = [];
  for (const [index, { markerElement, pill, bubble }] of labels.entries()) {
    const { point, width, height } = measurements[index];
    const inView = point.x >= 0 && point.x <= size.x && point.y >= 0 && point.y <= size.y;
    let position = inView ? findCommunityLabelPosition(point, width, height, size, occupied) : null;
    const compact = inView && !position;
    if (compact) position = findCommunityLabelPosition(point, COMPACT_BUBBLE_WIDTH, height, size, occupied);

    markerElement.style.visibility = position ? '' : 'hidden';
    markerElement.inert = !position;
    if (!position) {
      if (inView) overflow.push(bubble);
      continue;
    }
    occupied.push(position.box);
    markerElement.classList.toggle('is-offset', Math.hypot(position.x - point.x, position.y - point.y) >= 16);
    pill.classList.toggle('is-compact', compact);
    pill.style.setProperty('--bubble-x', `${position.x - point.x}px`);
    pill.style.setProperty('--bubble-y', `${position.y - point.y}px`);
  }
  if (!button) return;
  button.classList.toggle('is-hidden', !overflow.length);
  button.textContent = `查看重叠的 ${overflow.length} 个小区`;
  button.onclick = overflow.length ? () => {
    const choices = document.createElement('div');
    choices.className = 'community-overflow-choices';
    for (const bubble of overflow) {
      const choice = document.createElement('button');
      choice.type = 'button';
      choice.textContent = `${bubble.name} · ${bubble.count}套`;
      choice.addEventListener('click', () => {
        communityOverflowPopup?.remove();
        selectMapCommunity(bubble);
      });
      choices.appendChild(choice);
    }
    communityOverflowPopup = window.L.popup().setLatLng(map.getCenter()).setContent(choices).openOn(map);
  } : null;
}

export function highlightCommunityBubble(communityKey, active) {
  const el = communityBubbleElements.get(communityKey);
  if (el) {
    el.classList.toggle('is-hovered', Boolean(active));
  }
}

export function syncSelectedCommunityBubble() {
  for (const { marker, pill, bubble } of communityMarkers) {
    const isSelected = state.selectedCommunity === bubble.id;
    const isVisited = state.visitedCommunities.has(bubble.id);
    pill.classList.toggle('is-selected', isSelected);
    pill.classList.toggle('is-visited', isVisited);
    marker.setZIndexOffset(isSelected ? 500 : 0);
  }
  scheduleCommunityLayout();
}

export function renderLandmarkCircle(circle) {
  const L = window.L;
  if (!map || !landmarkLayer) return;
  landmarkLayer.clearLayers();
  if (!circle) return;

  L.circle([circle.lat, circle.lng], {
    radius: circle.radius_m,
    color: '#e11d48',
    weight: 2,
    dashArray: '6, 6',
    fillColor: '#f43f5e',
    fillOpacity: 0.08,
    interactive: false,
  }).addTo(landmarkLayer);

  const icon = L.divIcon({
    className: 'cmf-bubble-icon',
    iconSize: [0, 0],
    iconAnchor: [0, 0],
    html: `<div class="landmark-pin">
      <div class="landmark-pin-label">${circle.title || '定位点'} (${circle.radius_m >= 1000 ? `${circle.radius_m / 1000}km` : `${circle.radius_m}m`})</div>
      <div class="landmark-pin-dot"></div>
    </div>`,
  });
  L.marker([circle.lat, circle.lng], { icon, interactive: false, zIndexOffset: 700 }).addTo(landmarkLayer);
}

export function renderSubwayOverlay() {
  const L = window.L;
  if (!map || !subwayMaskLayer || !subwayLineLayer) return;
  subwayMaskLayer.clearLayers();
  subwayLineLayer.clearLayers();

  const { lineId, stationId, maxDistanceM } = state.subway;
  if (!lineId) return;

  const lineObj = (state.initData?.subway_lines || []).find((l) => l.line_id === lineId);
  if (!lineObj || !Array.isArray(lineObj.stations) || lineObj.stations.length === 0) return;

  // White semi-transparent mask highlighting subway corridor
  L.rectangle(
    [
      [25.0, 98.0],
      [36.0, 110.0],
    ],
    {
      pane: 'subwayMaskPane',
      renderer: subwayMaskRenderer,
      stroke: false,
      fillColor: '#ffffff',
      fillOpacity: 0.72,
      interactive: false,
    }
  ).addTo(subwayMaskLayer);

  const color = getSubwayLineColor(lineObj.name);
  const sortedStations = [...lineObj.stations].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0));
  const latLngs = sortedStations.map((s) => [s.lat, s.lng]);

  L.polyline(latLngs, {
    color,
    weight: 5,
    opacity: 0.9,
    interactive: false,
  }).addTo(subwayLineLayer);

  for (let idx = 0; idx < sortedStations.length; idx += 1) {
    const st = sortedStations[idx];
    const isActive = st.station_id === stationId;
    const posClass = idx % 2 === 0 ? 'is-top' : 'is-bottom';
    const icon = L.divIcon({
      className: 'cmf-bubble-icon',
      iconSize: [0, 0],
      iconAnchor: [0, 0],
      html: `<div class="subway-station-wrap" style="--line-color:${color}">
        <div class="subway-station-dot ${isActive ? 'is-active' : ''}"></div>
        <div class="subway-station-pill ${posClass} ${isActive ? 'is-active' : ''}" data-station-id="${st.station_id}">${st.name}</div>
      </div>`,
    });
    const marker = L.marker([st.lat, st.lng], {
      icon,
      zIndexOffset: isActive ? 800 : 400,
    }).addTo(subwayLineLayer);

    marker.on('click', () => {
      callbacks.onSubwayStationSelect(st, lineObj);
    });

    if (isActive) {
      L.circle([st.lat, st.lng], {
        radius: maxDistanceM || 1500,
        color,
        weight: 2,
        dashArray: '6, 6',
        fillColor: color,
        fillOpacity: 0.08,
        interactive: false,
      }).addTo(subwayLineLayer);
    }
  }
}

export function fitSubwayLineBounds(lineId) {
  const L = window.L;
  if (!map || !lineId) return;
  const lineObj = (state.initData?.subway_lines || []).find((l) => l.line_id === lineId);
  if (!lineObj?.stations?.length) return;
  const sorted = [...lineObj.stations].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0));
  const bounds = L.latLngBounds(sorted.map((s) => [s.lat, s.lng]));
  const fitZoom = map.getBoundsZoom(bounds, false, L.point(48, 48));
  programMoveGuard = true;
  if (fitZoom < 13) {
    // Center on mid-line urban core at Z13 so adjacent downtown station pills stay non-overlapping
    const mid = sorted[Math.floor(sorted.length / 2)];
    map.setView([mid.lat, mid.lng], 13, { animate: false });
  } else {
    map.fitBounds(bounds, { padding: [48, 48], maxZoom: 14, animate: false });
  }
  programMoveGuard = false;
  state.zoom = map.getZoom();
  const c = map.getCenter();
  state.center = { lat: c.lat, lng: c.lng };
  state.bounds = readMapBounds();
}

export function renderDrawnPolygon({ communityCount = 0, listingCount = 0 } = {}) {
  const L = window.L;
  if (!map || !polygonLayer) return;
  polygonLayer.clearLayers();

  const pts = state.polygon;
  if (!pts || pts.length < 3) return;

  const latLngs = pts.map((p) => [p.lat, p.lng]);
  const poly = L.polygon(latLngs, {
    color: '#2563eb',
    weight: 2.5,
    fillColor: '#3b82f6',
    fillOpacity: 0.14,
    interactive: false,
  }).addTo(polygonLayer);

  const center = poly.getBounds().getCenter();
  const icon = L.divIcon({
    className: 'cmf-bubble-icon',
    iconSize: [0, 0],
    iconAnchor: [0, 0],
    html: `<div class="polygon-summary-pill">圈内 ${communityCount} 个小区 · ${listingCount} 套房</div>`,
  });
  L.marker(center, { icon, interactive: false, zIndexOffset: 2000 }).addTo(polygonLayer);
}

export function enterFreehandDrawMode() {
  if (!map) return;
  state.drawMode = 'drawing';
  map.dragging.disable();
  map.touchZoom.disable();
  map.doubleClickZoom.disable();
  const canvas = document.getElementById('draw-canvas');
  const mapEl = document.getElementById('map');
  if (canvas && mapEl) {
    canvas.width = mapEl.clientWidth;
    canvas.height = mapEl.clientHeight;
    const ctx = canvas.getContext('2d');
    ctx?.clearRect(0, 0, canvas.width, canvas.height);
    canvas.classList.remove('is-hidden');
  }
}

export function exitFreehandDrawMode({ clearPolygon = true } = {}) {
  const canvas = document.getElementById('draw-canvas');
  if (canvas) {
    const ctx = canvas.getContext('2d');
    ctx?.clearRect(0, 0, canvas.width, canvas.height);
    canvas.classList.add('is-hidden');
  }
  if (map) {
    map.dragging.enable();
    map.touchZoom.enable();
    map.doubleClickZoom.enable();
  }
  if (clearPolygon) {
    state.polygon = null;
    state.drawMode = 'idle';
    polygonLayer?.clearLayers();
  }
}

function setupFreehandCanvas() {
  const canvas = document.getElementById('draw-canvas');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  let drawing = false;
  let activeSource = null; // 'pointer' | 'touch'
  let screenPts = [];

  function getRelativePoint(clientX, clientY) {
    const rect = canvas.getBoundingClientRect();
    return {
      x: Math.max(0, Math.min(rect.width, clientX - rect.left)),
      y: Math.max(0, Math.min(rect.height, clientY - rect.top)),
    };
  }

  function startStroke(clientX, clientY, source) {
    if (state.drawMode !== 'drawing') return;
    if (activeSource && activeSource !== source) return;
    activeSource = source;
    drawing = true;
    const p = getRelativePoint(clientX, clientY);
    screenPts = [p];
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.strokeStyle = '#2563eb';
    ctx.lineWidth = 3;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.beginPath();
    ctx.moveTo(p.x, p.y);
  }

  function moveStroke(clientX, clientY, source) {
    if (!drawing || activeSource !== source) return;
    const p = getRelativePoint(clientX, clientY);
    const prev = screenPts[screenPts.length - 1];
    if (Math.hypot(p.x - prev.x, p.y - prev.y) < 5) return;
    screenPts.push(p);
    ctx.lineTo(p.x, p.y);
    ctx.stroke();
  }

  function finishStroke(source) {
    if (!drawing || activeSource !== source) return;
    drawing = false;
    activeSource = null;

    if (screenPts.length < 3) {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      showToast('请按住拖动围成一个区域');
      return;
    }

    const xs = screenPts.map((p) => p.x);
    const ys = screenPts.map((p) => p.y);
    const span = Math.max(Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys));
    if (span < 16) {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      showToast('绘制范围过小，请画大一点');
      return;
    }

    const latLngs = screenPts.map((p) => map.containerPointToLatLng([p.x, p.y]));
    const simplified = simplifyPolygonPoints(latLngs, 80);
    if (simplified.length < 3) {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      showToast('请重新绘制闭合区域');
      return;
    }

    state.polygon = simplified;
    state.drawMode = 'active';
    exitFreehandDrawMode({ clearPolygon: false });
    callbacks.onPolygonComplete(simplified);
  }

  canvas.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    if (canvas.setPointerCapture && e.pointerId != null) {
      try {
        canvas.setPointerCapture(e.pointerId);
      } catch {
        // Synthetic events may lack active pointerId.
      }
    }
    startStroke(e.clientX, e.clientY, 'pointer');
  });

  canvas.addEventListener('pointermove', (e) => {
    if (!drawing) return;
    e.preventDefault();
    moveStroke(e.clientX, e.clientY, 'pointer');
  });

  canvas.addEventListener('pointerup', (e) => {
    e.preventDefault();
    finishStroke('pointer');
  });

  canvas.addEventListener('pointercancel', () => {
    drawing = false;
    activeSource = null;
  });

  // Fallback for synthetic TouchEvents
  canvas.addEventListener(
    'touchstart',
    (e) => {
      if (e.touches.length !== 1) return;
      e.preventDefault();
      startStroke(e.touches[0].clientX, e.touches[0].clientY, 'touch');
    },
    { passive: false }
  );

  canvas.addEventListener(
    'touchmove',
    (e) => {
      if (!drawing || e.touches.length !== 1) return;
      e.preventDefault();
      moveStroke(e.touches[0].clientX, e.touches[0].clientY, 'touch');
    },
    { passive: false }
  );

  canvas.addEventListener('touchend', (e) => {
    e.preventDefault();
    finishStroke('touch');
  });
}
