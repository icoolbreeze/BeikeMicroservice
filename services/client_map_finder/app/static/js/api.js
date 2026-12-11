// Client API wrappers with AbortController per request lane and debounce utility.

const controllers = new Map();

function nextSignal(channel) {
  const prev = controllers.get(channel);
  if (prev) prev.abort();
  const ctrl = new AbortController();
  controllers.set(channel, ctrl);
  return ctrl.signal;
}

async function requestJson(url, options = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
  let body = null;
  try {
    body = await res.json();
  } catch {
    body = null;
  }
  if (!res.ok) {
    const rawDetail = body?.detail;
    const errCode =
      (rawDetail && typeof rawDetail === 'object' ? rawDetail.code : null) ||
      body?.code ||
      null;
    const msg =
      (rawDetail && typeof rawDetail === 'object' ? rawDetail.message : null) ||
      (typeof rawDetail === 'string' ? rawDetail : null) ||
      body?.message ||
      `HTTP ${res.status}`;
    const err = new Error(msg);
    err.status = res.status;
    err.code = errCode;
    err.payload = body;
    throw err;
  }
  return body?.data ?? body;
}

export function debounce(fn, delayMs = 300) {
  let timer = null;
  return (...args) => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      fn(...args);
    }, delayMs);
  };
}

export async function fetchHealth() {
  return requestJson('/api/v1/health');
}

export async function fetchMapInit(includeBizBorders = true) {
  const qs = includeBizBorders ? '?include_biz_borders=true' : '';
  return requestJson(`/api/map/init${qs}`);
}

export async function fetchBubbles(payload) {
  const signal = nextSignal('bubbles');
  return requestJson('/api/map/bubbles', {
    method: 'POST',
    body: JSON.stringify(payload),
    signal,
  });
}

export function abortListings() {
  const prev = controllers.get('listings');
  if (prev) {
    prev.abort();
    controllers.delete('listings');
  }
}

export async function fetchListings(payload, { abortPrevious = true } = {}) {
  // Always route through the single `listings` AbortController lane so any new filter,
  // viewport change, or page load cancels stale in-flight pagination requests.
  const signal = nextSignal('listings');
  void abortPrevious;
  return requestJson('/api/map/listings', {
    method: 'POST',
    body: JSON.stringify(payload),
    signal,
  });
}

export async function fetchListingDetail(publicCode, { abortPrevious = true } = {}) {
  const signal = abortPrevious ? nextSignal('detail') : undefined;
  return requestJson(`/api/map/listings/${encodeURIComponent(publicCode)}`, signal ? { signal } : {});
}

export async function fetchSuggest(q, bizType, limit = 10) {
  const signal = nextSignal('suggest');
  const params = new URLSearchParams({ q, limit: String(limit) });
  if (bizType) params.set('biz_type', bizType);
  return requestJson(`/api/map/suggest?${params.toString()}`, { signal });
}

export async function createCollection(payload) {
  return requestJson('/api/map/collections', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function fetchCollection(shortId) {
  return requestJson(`/api/map/collections/${encodeURIComponent(shortId)}`);
}
