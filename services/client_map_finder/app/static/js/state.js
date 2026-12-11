// Central reactive state store with localStorage persistence.

const VISITED_KEY = 'cmf_visited_communities_v1';
const WISHLIST_KEY = 'cmf_wishlist_v1';
const COMPARE_KEY = 'cmf_compare_v1';
const SEARCH_HISTORY_KEY = 'cmf_search_history_v1';
export const MAX_COMPARE_ITEMS = 4;

function readJsonStorage(key, fallback) {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw);
    return parsed ?? fallback;
  } catch {
    return fallback;
  }
}

function writeJsonStorage(key, value) {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Ignore storage quota errors in restricted webviews.
  }
}

export const CHENGDU_CENTER = { lat: 30.679943, lng: 104.067923 };
export const DEFAULT_ZOOM = 12;

export const state = {
  initData: null,
  bizType: 'rental',
  zoom: DEFAULT_ZOOM,
  center: { ...CHENGDU_CENTER },
  bounds: null,
  listOpen: false,
  mobileSnap: 'collapsed',

  // Active spatial scopes
  selectedDistrict: null, // { id, name }
  selectedBizcircle: null, // { name, district_id }
  selectedCommunity: null, // community_key string
  selectedCommunityName: null, // community display name for immediate header feedback
  circle: null, // { title, lat, lng, radius_m }
  polygon: null, // [{ lat, lng }, ...]
  drawMode: 'idle', // 'idle' | 'drawing' | 'active'
  subway: {
    open: false,
    lineId: null,
    lineName: null,
    stationId: null,
    stationName: null,
    maxDistanceM: 1500,
  },

  // Filters & sorting
  filters: {
    price_min: null,
    price_max: null,
    area_min: null,
    area_max: null,
    bedrooms: [],
    rent_mode: null,
    is_trusteeship: null,
    orientation: null,
    floor_band: null,
    exclude_floor_bands: [],
    fitment: null,
    has_elevator: null,
    toilet_type: null,
    exclude_fake_plan: false,
    has_balcony: false,
    has_garden: false,
    has_terrace: false,
    has_study: false,
    has_walk_in_closet: false,
    has_open_kitchen: false,
    is_duplex: false,
    has_smart_toilet: false,
    has_wet_dry_separation: false,
    has_bright_bathroom: false,
    has_bright_kitchen: false,
    has_washing_machine: false,
    has_fridge: false,
    has_floor_to_ceiling_window: false,
  },
  sort: 'value_asc',
  page: 1,
  pageSize: 20,

  // Data caches
  bubblesLevel: 'district',
  bubbles: [],
  listings: [],
  listingsTotal: 0,
  listingsInventory: false,
  listingsPartial: false,
  hasMore: false,
  loadingListings: false,
  communityProfile: null,
  hoveredCommunityKey: null,
  activeDetailCode: null,
  collectionView: null, // { short_id, title, subtitle, pinned_codes, pinned_listings }

  // Persistent client memory
  visitedCommunities: new Set(readJsonStorage(VISITED_KEY, [])),
  wishlist: readJsonStorage(WISHLIST_KEY, []), // array of { public_code, community_name, price_num, biz_type, layout_text, area_sqm, cover_thumb_url }
  compareList: (() => {
    const raw = readJsonStorage(COMPARE_KEY, []);
    return Array.isArray(raw) ? raw.slice(0, MAX_COMPARE_ITEMS) : [];
  })(),
  searchHistory: readJsonStorage(SEARCH_HISTORY_KEY, []),
};

export function createEmptyFilters() {
  return {
    price_min: null,
    price_max: null,
    area_min: null,
    area_max: null,
    bedrooms: [],
    rent_mode: null,
    is_trusteeship: null,
    orientation: null,
    floor_band: null,
    exclude_floor_bands: [],
    fitment: null,
    has_elevator: null,
    toilet_type: null,
    exclude_fake_plan: false,
    has_balcony: false,
    has_garden: false,
    has_terrace: false,
    has_study: false,
    has_walk_in_closet: false,
    has_open_kitchen: false,
    is_duplex: false,
    has_smart_toilet: false,
    has_wet_dry_separation: false,
    has_bright_bathroom: false,
    has_bright_kitchen: false,
    has_washing_machine: false,
    has_fridge: false,
    has_floor_to_ceiling_window: false,
  };
}

export function resetAllFilters() {
  state.filters = createEmptyFilters();
}

export function markCommunityVisited(communityKey) {
  if (!communityKey) return;
  state.visitedCommunities.add(communityKey);
  writeJsonStorage(VISITED_KEY, Array.from(state.visitedCommunities));
}

export function isWishlisted(publicCode) {
  return state.wishlist.some((item) => item.public_code === publicCode);
}

export function toggleWishlistItem(listingSummary) {
  if (!listingSummary?.public_code) return false;
  const idx = state.wishlist.findIndex((w) => w.public_code === listingSummary.public_code);
  let added = false;
  if (idx >= 0) {
    state.wishlist.splice(idx, 1);
  } else {
    state.wishlist.unshift({
      public_code: listingSummary.public_code,
      biz_type: listingSummary.biz_type,
      community_name: listingSummary.community_name,
      price_num: listingSummary.price_num,
      layout_text: listingSummary.layout_text,
      area_sqm: listingSummary.area_sqm,
      cover_thumb_url: listingSummary.cover_thumb_url,
    });
    added = true;
  }
  writeJsonStorage(WISHLIST_KEY, state.wishlist);
  return added;
}

export function removeWishlistItems(codes) {
  const codeSet = new Set(Array.isArray(codes) ? codes : []);
  if (!codeSet.size) return;
  state.wishlist = state.wishlist.filter((w) => !codeSet.has(w.public_code));
  writeJsonStorage(WISHLIST_KEY, state.wishlist);
}

export function clearWishlist() {
  state.wishlist = [];
  writeJsonStorage(WISHLIST_KEY, []);
}

function toCompactSummary(summary) {
  return {
    public_code: summary.public_code,
    biz_type: summary.biz_type,
    community_name: summary.community_name,
    price_num: summary.price_num,
    layout_text: summary.layout_text,
    area_sqm: summary.area_sqm,
    cover_thumb_url: summary.cover_thumb_url,
  };
}

export function isCompared(publicCode) {
  return state.compareList.some((item) => item.public_code === publicCode);
}

export function toggleCompareItem(summary) {
  if (!summary?.public_code) return false;
  const idx = state.compareList.findIndex((c) => c.public_code === summary.public_code);
  if (idx >= 0) {
    state.compareList.splice(idx, 1);
    writeJsonStorage(COMPARE_KEY, state.compareList);
    return false;
  }
  if (state.compareList.length >= MAX_COMPARE_ITEMS) {
    showToast(`最多同时对比 ${MAX_COMPARE_ITEMS} 套房源`);
    return false;
  }
  state.compareList.push(toCompactSummary(summary));
  writeJsonStorage(COMPARE_KEY, state.compareList);
  return true;
}

export function removeCompareItem(publicCode) {
  const idx = state.compareList.findIndex((c) => c.public_code === publicCode);
  if (idx < 0) return false;
  state.compareList.splice(idx, 1);
  writeJsonStorage(COMPARE_KEY, state.compareList);
  return true;
}

export function clearCompareList() {
  state.compareList = [];
  writeJsonStorage(COMPARE_KEY, []);
}

export function setCompareItems(items) {
  const list = Array.isArray(items) ? items : [];
  const seen = new Set();
  const next = [];
  for (const item of list) {
    if (!item?.public_code || seen.has(item.public_code)) continue;
    seen.add(item.public_code);
    next.push(toCompactSummary(item));
    if (next.length >= MAX_COMPARE_ITEMS) break;
  }
  if (list.length > MAX_COMPARE_ITEMS) {
    showToast(`最多同时对比 ${MAX_COMPARE_ITEMS} 套房源`);
  }
  state.compareList = next;
  writeJsonStorage(COMPARE_KEY, state.compareList);
  return state.compareList;
}

export async function copyTextToClipboard(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fallback below
  }
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  ta.remove();
  return ok;
}

export function pushSearchHistory(item) {
  if (!item?.title) return;
  const filtered = state.searchHistory.filter((h) => h.title !== item.title);
  filtered.unshift({
    title: item.title,
    subtitle: item.subtitle || '',
    item_type: item.item_type || 'poi',
    item_id: item.item_id || item.title,
    lat: item.lat ?? null,
    lng: item.lng ?? null,
    district_id: item.district_id ?? null,
    district_name: item.district_name ?? null,
    biz_circle: item.biz_circle ?? null,
  });
  state.searchHistory = filtered.slice(0, 8);
  writeJsonStorage(SEARCH_HISTORY_KEY, state.searchHistory);
}

export function clearSearchHistory() {
  state.searchHistory = [];
  writeJsonStorage(SEARCH_HISTORY_KEY, []);
}

export function buildCleanFiltersPayload() {
  const f = state.filters;
  const out = {};
  if (f.price_min != null && f.price_min !== '') out.price_min = Number(f.price_min);
  if (f.price_max != null && f.price_max !== '') out.price_max = Number(f.price_max);
  if (f.area_min != null && f.area_min !== '') out.area_min = Number(f.area_min);
  if (f.area_max != null && f.area_max !== '') out.area_max = Number(f.area_max);
  if (Array.isArray(f.bedrooms) && f.bedrooms.length > 0) out.bedrooms = [...f.bedrooms];
  if (f.rent_mode) out.rent_mode = f.rent_mode;
  if (f.is_trusteeship === true) out.is_trusteeship = true;
  if (f.orientation) out.orientation = f.orientation;
  if (f.floor_band) out.floor_band = f.floor_band;
  if (Array.isArray(f.exclude_floor_bands) && f.exclude_floor_bands.length > 0) {
    out.exclude_floor_bands = [...f.exclude_floor_bands];
  }
  if (f.fitment) out.fitment = f.fitment;
  if (f.has_elevator === true || f.has_elevator === false) out.has_elevator = f.has_elevator;
  if (f.toilet_type) out.toilet_type = f.toilet_type;
  if (f.exclude_fake_plan) out.exclude_fake_plan = true;

  const boolKeys = [
    'has_balcony',
    'has_garden',
    'has_terrace',
    'has_study',
    'has_walk_in_closet',
    'has_open_kitchen',
    'is_duplex',
    'has_smart_toilet',
    'has_wet_dry_separation',
    'has_bright_bathroom',
    'has_bright_kitchen',
    'has_washing_machine',
    'has_fridge',
    'has_floor_to_ceiling_window',
  ];
  for (const k of boolKeys) {
    if (f[k] === true) out[k] = true;
  }
  return out;
}

export function countFilterDimensions() {
  const f = state.filters;
  let visionCount = 0;
  let moreCount = 0;
  let total = 0;

  if (f.price_min != null || f.price_max != null) total += 1;
  if (f.bedrooms.length > 0) total += 1;
  if (f.rent_mode) total += 1;
  if (f.is_trusteeship === true) total += 1;
  if (f.area_min != null || f.area_max != null) total += 1;

  const visionKeys = [
    'exclude_fake_plan',
    'has_balcony',
    'has_garden',
    'has_terrace',
    'has_study',
    'has_walk_in_closet',
    'has_open_kitchen',
    'is_duplex',
    'has_smart_toilet',
    'has_wet_dry_separation',
    'has_bright_bathroom',
    'has_bright_kitchen',
    'has_washing_machine',
    'has_fridge',
    'has_floor_to_ceiling_window',
  ];
  for (const k of visionKeys) {
    if (f[k] === true) {
      visionCount += 1;
      total += 1;
    }
  }
  if (f.toilet_type === 'sitting') {
    visionCount += 1;
    total += 1;
  } else if (f.toilet_type === 'squat') {
    moreCount += 1;
    total += 1;
  }

  if (f.exclude_floor_bands.length > 0) {
    moreCount += f.exclude_floor_bands.length;
    total += f.exclude_floor_bands.length;
  }
  if (f.orientation) {
    moreCount += 1;
    total += 1;
  }
  if (f.floor_band) {
    moreCount += 1;
    total += 1;
  }
  if (f.fitment) {
    moreCount += 1;
    total += 1;
  }
  if (f.has_elevator !== null) {
    moreCount += 1;
    total += 1;
  }

  return { total, visionCount, moreCount };
}

export function hasAnySpatialRestriction() {
  return Boolean(
    state.circle ||
      (state.polygon && state.polygon.length >= 3) ||
      state.subway.lineId ||
      state.subway.stationId ||
      state.selectedDistrict ||
      state.selectedBizcircle ||
      state.selectedCommunity
  );
}

export function formatPrice(priceNum, bizType) {
  if (priceNum == null) return '--';
  const num = Number(priceNum);
  if (bizType === 'sale') {
    return `${num % 1 === 0 ? num.toFixed(0) : num.toFixed(1)}万`;
  }
  return `¥${Math.round(num).toLocaleString('zh-CN')}/月`;
}

export function escapeHtml(val) {
  if (val == null) return '';
  return String(val)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

export function showToast(msg, durationMs = 2400) {
  const container = document.getElementById('toast-container');
  if (!container) return;
  const el = document.createElement('div');
  el.className = 'toast-item';
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, durationMs);
}
