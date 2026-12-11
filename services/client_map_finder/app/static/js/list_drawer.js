import { highlightCommunityBubble, invalidateMapSize } from './map_engine.js';
import {
  escapeHtml,
  formatPrice,
  isCompared,
  isWishlisted,
  state,
  toggleCompareItem,
  toggleWishlistItem,
} from './state.js';

let listCallbacks = {
  onSortChange: () => {},
  onCloseList: () => {},
  onLoadMore: () => {},
  onClearCommunity: () => {},
  onClearScope: () => {},
  onOpenDetail: () => {},
  onWishlistChange: () => {},
  onCompareChange: () => {},
  onEmptyReset: () => {},
  onExitCollection: () => {},
  onLiveRetry: () => {},
  onOpenWishlist: () => {},
};

export function initListDrawer(cb) {
  listCallbacks = { ...listCallbacks, ...(cb || {}) };

  const closeList = () => listCallbacks.onCloseList();
  document.getElementById('pc-list-close-btn')?.addEventListener('click', closeList);
  document.getElementById('mobile-list-close-btn')?.addEventListener('click', closeList);

  document.getElementById('sort-select')?.addEventListener('change', (e) => {
    state.sort = e.target.value;
    listCallbacks.onSortChange(state.sort);
  });

  const scrollBox = document.getElementById('listings-scroll');
  scrollBox?.addEventListener('scroll', () => {
    if (!state.hasMore || state.loadingListings) return;
    if (scrollBox.scrollTop + scrollBox.clientHeight >= scrollBox.scrollHeight - 140) {
      listCallbacks.onLoadMore();
    }
  });

  document.getElementById('load-more-btn')?.addEventListener('click', () => {
    if (state.hasMore && !state.loadingListings) {
      listCallbacks.onLoadMore();
    }
  });

  setupMobileSnapDrawer();
  syncSortLabels();
}

export function openListingsDrawer(snap = 'half') {
  const drawer = document.getElementById('list-drawer');
  const workspace = document.getElementById('workspace');
  if (!drawer || !workspace) return;
  state.listOpen = true;
  drawer.classList.remove('is-hidden');
  drawer.dataset.open = 'true';
  workspace.dataset.listOpen = 'true';
  if (window.innerWidth < 900) {
    setMobileDrawerSnap(snap === 'full' ? 'full' : 'half');
  } else {
    state.mobileSnap = 'full';
    drawer.dataset.snap = 'full';
    workspace.dataset.mobileSnap = 'full';
    const tray = document.getElementById('compare-tray');
    if (tray) tray.dataset.drawerSnap = 'full';
  }
  invalidateMapSize();
}

export function closeListingsDrawer() {
  const drawer = document.getElementById('list-drawer');
  const workspace = document.getElementById('workspace');
  if (!drawer || !workspace) return;
  state.listOpen = false;
  state.mobileSnap = 'collapsed';
  drawer.classList.add('is-hidden');
  drawer.dataset.open = 'false';
  drawer.dataset.snap = 'collapsed';
  workspace.dataset.listOpen = 'false';
  workspace.dataset.mobileSnap = 'collapsed';
  const tray = document.getElementById('compare-tray');
  if (tray) tray.dataset.drawerSnap = 'collapsed';
  invalidateMapSize();
}

export function setMobileDrawerSnap(snap) {
  const drawer = document.getElementById('list-drawer');
  const workspace = document.getElementById('workspace');
  if (!drawer || !workspace) return;
  if (snap === 'collapsed') {
    closeListingsDrawer();
    return;
  }
  const valid = snap === 'full' ? 'full' : 'half';
  state.mobileSnap = valid;
  drawer.dataset.snap = valid;
  workspace.dataset.mobileSnap = valid;
  document.getElementById('drawer-handle')?.setAttribute('aria-expanded', 'true');
  const tray = document.getElementById('compare-tray');
  if (tray) tray.dataset.drawerSnap = valid;
  updatePeekHint();
  invalidateMapSize();
}

function getActiveCommunityLabel() {
  return state.communityProfile?.community_name || state.selectedCommunityName || '';
}

function updatePeekHint() {
  const hint = document.getElementById('drawer-peek-hint');
  if (!hint) return;
  const cName = getActiveCommunityLabel();
  const prefix = cName ? `${cName} · ` : '';
  const total = state.listingsTotal.toLocaleString('zh-CN');
  const status = state.liveStatusError?.code;
  const bizLabel = state.bizType === 'sale' ? '二手房' : '租房';
  hint.textContent = state.loadingListings
    ? `${prefix}正在加载房源...`
    : status === 'OUTSIDE_CRM_WINDOW'
      ? '实时找房休眠中'
      : status
        ? '实时找房暂不可用'
        : `${prefix}${total} 套${bizLabel}`;
}

function setupMobileSnapDrawer() {
  const handle = document.getElementById('drawer-handle');
  if (!handle) return;
  let start = null;
  let swiped = false;

  handle.addEventListener('pointerdown', (event) => {
    if (!event.isPrimary || event.button !== 0) return;
    start = { y: event.clientY, id: event.pointerId };
    swiped = false;
    handle.setPointerCapture(event.pointerId);
  });
  handle.addEventListener('pointerup', (event) => {
    if (start?.id !== event.pointerId) return;
    const delta = start.y - event.clientY;
    start = null;
    if (Math.abs(delta) < 32) return;
    swiped = true;
    if (delta > 0) {
      setMobileDrawerSnap('full');
    } else if (state.mobileSnap === 'full') {
      setMobileDrawerSnap('half');
    } else {
      listCallbacks.onCloseList();
    }
  });
  handle.addEventListener('pointercancel', () => {
    start = null;
    swiped = false;
  });
  handle.addEventListener('click', (event) => {
    if (swiped && event.detail > 0) {
      swiped = false;
      return;
    }
    setMobileDrawerSnap(state.mobileSnap === 'full' ? 'half' : 'full');
  });
}

export function syncSortLabels() {
  const sel = document.getElementById('sort-select');
  if (!sel) return;
  const isSale = state.bizType === 'sale';
  const labels = {
    value_asc: '性价比优先',
    price_asc: isSale ? '总价从低到高' : '租金从低到高',
    price_desc: isSale ? '总价从高到低' : '租金从高到低',
    area_desc: '面积从大到小',
    latest: '最新上架',
  };
  for (const opt of sel.options) {
    if (labels[opt.value]) opt.textContent = labels[opt.value];
  }
  sel.value = state.sort;
}

export function renderListingsLoading() {
  const container = document.getElementById('listings-container');
  const summary = document.getElementById('results-summary');
  const cName = getActiveCommunityLabel();
  if (summary) {
    summary.textContent = cName ? `${cName} · 正在加载房源...` : '正在加载房源...';
  }
  updatePeekHint();
  if (!container) return;
  container.innerHTML = Array.from({ length: 5 })
    .map(
      () => `
      <div class="skeleton-card">
        <div class="skel-box" style="width:118px;height:94px;flex-shrink:0"></div>
        <div style="flex:1;display:flex;flex-direction:column;gap:8px;justify-content:center">
          <div class="skel-box" style="height:16px;width:72%"></div>
          <div class="skel-box" style="height:12px;width:55%"></div>
          <div class="skel-box" style="height:14px;width:40%"></div>
        </div>
      </div>`
    )
    .join('');
  document.getElementById('load-more-wrap')?.classList.add('is-hidden');
}

export function renderListingsState({ append = false, newItemsCount = 0 } = {}) {
  syncSortLabels();
  const summary = document.getElementById('results-summary');
  const container = document.getElementById('listings-container');
  const loadMoreWrap = document.getElementById('load-more-wrap');
  const loadMoreBtn = document.getElementById('load-more-btn');

  if (summary) {
    if (state.liveStatusError?.code === 'OUTSIDE_CRM_WINDOW') {
      summary.textContent = '实时找房休眠中';
    } else if (state.liveStatusError) {
      summary.textContent = '实时房源暂时无法连接';
    } else {
      const bizLabel = state.bizType === 'sale' ? '二手房' : '租房';
      const count = state.listingsTotal.toLocaleString('zh-CN');
      const cName = getActiveCommunityLabel();
      const scope = state.listingsInventory
        ? '实时在架'
        : state.listingsPartial ? '已核验' : '共';
      summary.textContent = cName
        ? `${cName} · ${scope} ${count} 套${bizLabel}`
        : `${scope} ${count} 套${bizLabel}`;
    }
  }
  updatePeekHint();
  renderScopeCrumbs();
  renderCollectionBanner();
  renderCommunityProfileCard();

  if (!container) return;
  if (!append) container.innerHTML = '';

  const col = state.collectionView;
  const pinnedListings = Array.isArray(col?.pinned_listings) ? col.pinned_listings : [];
  const pinnedCodes = new Set(pinnedListings.map((p) => p.public_code));
  const pinnedLabel = col?.kind === 'agent_custom' ? '顾问主推' : '精选置顶';

  if (!append && state.liveStatusError && pinnedListings.length === 0) {
    const errCode = state.liveStatusError.code;
    const isSleep = errCode === 'OUTSIDE_CRM_WINDOW';
    const title = isSleep
      ? '🌙 实时找房夜间休眠中'
      : errCode === 'CRM_AUTH_REQUIRED'
        ? '实时通道正在校准凭证'
        : errCode === 'CRM_UPSTREAM_RATE_LIMITED'
          ? '实时查询人数较多，请稍候重试'
          : '实时房源服务暂不可用';
    const desc = isSleep
      ? state.liveStatusError.message ||
        '当前处于实时找房休眠时段；您仍可打开右上角「心愿单」查看已归档房源详情。'
      : state.liveStatusError.message || '网络波动或上游响应超时，请点击下方按钮重试。';
    container.innerHTML = `
      <div class="sleep-state-card ${isSleep ? 'is-sleep' : ''}" id="live-status-state-card">
        <div class="empty-state-title">${escapeHtml(title)}</div>
        <div class="empty-state-desc">${escapeHtml(desc)}</div>
        <div class="empty-actions">
          ${
            isSleep
              ? '<button type="button" class="primary-btn" id="sleep-open-wishlist-btn">打开心愿单</button>'
              : ''
          }
          <button type="button" class="${isSleep ? 'secondary-btn' : 'primary-btn'}" id="live-retry-btn">重新加载</button>
        </div>
      </div>
    `;
    container.querySelector('#sleep-open-wishlist-btn')?.addEventListener('click', () => {
      listCallbacks.onOpenWishlist();
    });
    container.querySelector('#live-retry-btn')?.addEventListener('click', () => {
      listCallbacks.onLiveRetry();
    });
    loadMoreWrap?.classList.add('is-hidden');
    return;
  }

  if (state.listings.length === 0 && pinnedListings.length === 0 && !state.hasMore) {
    container.innerHTML = `
      <div class="empty-state">
        <div class="empty-state-title">暂无符合条件的${state.bizType === 'sale' ? '二手房' : '租房'}</div>
        <div class="empty-state-desc">可以尝试放宽筛选条件、移动地图范围${
          state.bizType === 'sale' ? '，或切回「租房」查看在架实勘好房' : ''
        }</div>
        <div class="empty-actions">
          <button type="button" class="primary-btn" id="empty-reset-btn">重置筛选与范围</button>
          ${
            state.bizType === 'sale'
              ? '<button type="button" class="secondary-btn" id="empty-switch-rental-btn">切回租房</button>'
              : ''
          }
        </div>
      </div>
    `;
    container.querySelector('#empty-reset-btn')?.addEventListener('click', () => {
      listCallbacks.onEmptyReset();
    });
    container.querySelector('#empty-switch-rental-btn')?.addEventListener('click', () => {
      document.querySelector('.biz-btn[data-biz="rental"]')?.click();
    });
    loadMoreWrap?.classList.add('is-hidden');
    return;
  }

  const fragment = document.createDocumentFragment();
  if (!append && pinnedListings.length > 0) {
    const pinnedSec = document.createElement('div');
    pinnedSec.className = 'pinned-listings-section';
    const secHead = document.createElement('div');
    secHead.className = 'pinned-section-head';
    secHead.textContent = `${pinnedLabel}（${pinnedListings.length} 套）`;
    pinnedSec.appendChild(secHead);
    for (const pItem of pinnedListings) {
      pinnedSec.appendChild(createListingCardEl(pItem, { pinnedLabel }));
    }
    const divider = document.createElement('div');
    divider.className = 'pinned-section-divider';
    divider.textContent =
      state.listings.length > 0 ? '以下为同条件匹配房源' : '当前筛选条件下暂无更多其他房源';
    pinnedSec.appendChild(divider);
    fragment.appendChild(pinnedSec);
  }

  const startIdx = append ? Math.max(0, state.listings.length - newItemsCount) : 0;
  for (let i = startIdx; i < state.listings.length; i += 1) {
    const it = state.listings[i];
    if (pinnedCodes.has(it.public_code)) continue;
    fragment.appendChild(createListingCardEl(it));
  }
  container.appendChild(fragment);

  if (loadMoreWrap && loadMoreBtn) {
    loadMoreWrap.classList.toggle('is-hidden', !state.hasMore);
    loadMoreBtn.disabled = state.loadingListings;
    loadMoreBtn.textContent = state.loadingListings
      ? '加载中...'
      : state.listingsInventory
        ? `加载更多（已显示 ${state.listings.length} 套）`
        : `加载更多（已显示 ${state.listings.length} / ${state.listingsTotal}）`;
  }
}

export function syncCardActionStates() {
  document.querySelectorAll('.listing-card[data-public-code]').forEach((card) => {
    const code = card.dataset.publicCode;
    if (!code) return;
    const saved = isWishlisted(code);
    const favBtn = card.querySelector('.card-fav-btn');
    if (favBtn) {
      favBtn.classList.toggle('is-saved', saved);
      favBtn.textContent = saved ? '♥' : '♡';
      favBtn.title = saved ? '取消收藏' : '加入心愿单';
    }
    const compared = isCompared(code);
    const cmpBtn = card.querySelector('.card-compare-btn');
    if (cmpBtn) {
      cmpBtn.classList.toggle('is-compared', compared);
      cmpBtn.textContent = compared ? '✓ 已对比' : '+ 对比';
      cmpBtn.title = compared ? '移出对比' : '加入对比';
    }
  });
}

function createListingCardEl(item, { pinnedLabel = null } = {}) {
  const card = document.createElement('article');
  card.className = `listing-card${pinnedLabel ? ' is-pinned' : ''}`;
  card.dataset.publicCode = item.public_code;
  card.tabIndex = 0;
  card.setAttribute('aria-label', '查看' + (item.community_name || '房源') + '详情');
  if (item.community_key) card.dataset.communityKey = item.community_key;

  const saved = isWishlisted(item.public_code);
  const compared = isCompared(item.public_code);
  const priceText = formatPrice(item.price_num, item.biz_type);
  const unitText =
    item.unit_price != null
      ? item.biz_type === 'sale'
        ? `${Math.round(item.unit_price).toLocaleString('zh-CN')}元/㎡`
        : `${Math.round(item.unit_price)}元/㎡·月`
      : '';

  const pct = item.price_vs_community_pct;
  const pctBadge =
    pct != null && pct <= -3
      ? `<span class="card-badge-bl">低于均价 ${Math.abs(pct).toFixed(0)}%</span>`
      : '';

  const tlBadge = item.is_trusteeship
    ? '<span class="card-badge-tl is-trust">省心租</span>'
    : item.rent_mode
      ? `<span class="card-badge-tl">${escapeHtml(item.rent_mode)}</span>`
      : '';

  const metaParts = [
    item.layout_text,
    item.area_sqm ? `${item.area_sqm}㎡` : null,
    item.orientation,
    item.floor_band,
  ].filter(Boolean);

  const subwayText = item.nearest_subway_station
    ? `距 ${item.nearest_subway_line || '地铁'} ${item.nearest_subway_station}约 ${item.nearest_subway_distance_m ?? '--'}m`
    : item.biz_circle || item.district_name || '';

  const hlTags = (item.vision_highlights || [])
    .slice(0, 3)
    .map((h) => `<span class="v-tag">${escapeHtml(h)}</span>`)
    .join('');

  const noticeTag =
    item.vision_notices && item.vision_notices.length > 0 && (item.vision_highlights || []).length < 2
      ? `<span class="v-tag is-notice">${escapeHtml(item.vision_notices[0])}</span>`
      : '';

  const thumbUrl = item.cover_thumb_url || '';
  const thumbHtml = thumbUrl
    ? `<img src="${escapeHtml(thumbUrl)}" alt="${escapeHtml(item.community_name)}" referrerpolicy="no-referrer" loading="lazy" />`
    : `<div class="thumb-placeholder"><span>暂无实勘封面</span></div>`;

  card.innerHTML = `
    <div class="card-thumb-wrap">
      ${thumbHtml}
      ${pinnedLabel ? `<span class="card-badge-pinned">${escapeHtml(pinnedLabel)}</span>` : tlBadge}
      ${pctBadge}
    </div>
    <div class="card-body">
      <div>
        <div class="card-title-row">
          <div class="card-title">${escapeHtml(item.community_name)}</div>
          <div class="card-actions">
            <button type="button" class="card-compare-btn ${compared ? 'is-compared' : ''}" data-compare-code="${escapeHtml(item.public_code)}" title="${
              compared ? '移出对比' : '加入对比'
            }">${compared ? '✓ 已对比' : '+ 对比'}</button>
            <button type="button" class="card-fav-btn ${saved ? 'is-saved' : ''}" title="${
              saved ? '取消收藏' : '加入心愿单'
            }" aria-label="收藏房源">${saved ? '♥' : '♡'}</button>
          </div>
        </div>
        <div class="card-meta">${escapeHtml(metaParts.join(' · ') || '户型待完善')}</div>
        ${subwayText ? `<div class="card-subway">${escapeHtml(subwayText)}</div>` : ''}
      </div>
      ${hlTags || noticeTag ? `<div class="card-tags">${hlTags}${noticeTag}</div>` : ''}
      <div class="card-price-row">
        <span class="card-price">${escapeHtml(priceText)}</span>
        <span class="card-unit-price">${escapeHtml(unitText)}</span>
      </div>
    </div>
  `;

  const img = card.querySelector('img');
  if (img) {
    img.addEventListener('error', () => {
      const wrap = img.parentElement;
      if (wrap) {
        img.remove();
        const ph = document.createElement('div');
        ph.className = 'thumb-placeholder';
        ph.innerHTML = '<span>实勘图加载中</span>';
        wrap.prepend(ph);
      }
    });
  }

  const cmpBtn = card.querySelector('.card-compare-btn');
  cmpBtn?.addEventListener('click', (e) => {
    e.stopPropagation();
    toggleCompareItem(item);
    const nowCmp = isCompared(item.public_code);
    cmpBtn.classList.toggle('is-compared', nowCmp);
    cmpBtn.textContent = nowCmp ? '✓ 已对比' : '+ 对比';
    cmpBtn.title = nowCmp ? '移出对比' : '加入对比';
    listCallbacks.onCompareChange();
  });

  const favBtn = card.querySelector('.card-fav-btn');
  favBtn?.addEventListener('click', (e) => {
    e.stopPropagation();
    const added = toggleWishlistItem(item);
    favBtn.classList.toggle('is-saved', added);
    favBtn.textContent = added ? '♥' : '♡';
    listCallbacks.onWishlistChange();
  });

  card.addEventListener('mouseenter', () => {
    if (item.community_key) highlightCommunityBubble(item.community_key, true);
  });
  card.addEventListener('mouseleave', () => {
    if (item.community_key) highlightCommunityBubble(item.community_key, false);
  });

  card.addEventListener('keydown', (event) => {
    if (event.target === card && (event.key === 'Enter' || event.key === ' ')) {
      event.preventDefault();
      listCallbacks.onOpenDetail(item.public_code);
    }
  });
  card.addEventListener('click', () => {
    listCallbacks.onOpenDetail(item.public_code);
  });

  return card;
}

function renderScopeCrumbs() {
  const wrap = document.getElementById('scope-crumbs');
  if (!wrap) return;
  const chips = [];

  if (state.selectedDistrict) {
    chips.push({ key: 'district', label: `区域: ${state.selectedDistrict.name}` });
  }
  if (state.selectedBizcircle) {
    chips.push({ key: 'bizcircle', label: `商圈: ${state.selectedBizcircle.name}` });
  }
  if (state.circle) {
    const r = state.circle.radius_m >= 1000 ? `${state.circle.radius_m / 1000}km` : `${state.circle.radius_m}m`;
    chips.push({ key: 'circle', label: `${state.circle.title || '地标'} ${r}` });
  }
  if (state.subway.lineId) {
    const st = state.subway.stationName ? `·${state.subway.stationName}` : '';
    chips.push({ key: 'subway', label: `${state.subway.lineName || '地铁'}${st}` });
  }
  if (state.polygon && state.polygon.length >= 3) {
    chips.push({ key: 'polygon', label: '自由画圈区域' });
  }

  wrap.innerHTML = '';
  for (const c of chips) {
    const el = document.createElement('span');
    el.className = 'scope-chip';
    el.innerHTML = `${escapeHtml(c.label)} <button type="button" aria-label="清除范围">✕</button>`;
    el.querySelector('button')?.addEventListener('click', () => {
      listCallbacks.onClearScope(c.key);
    });
    wrap.appendChild(el);
  }
}

function renderCollectionBanner() {
  const banner = document.getElementById('collection-banner');
  if (!banner) return;
  const col = state.collectionView;
  const pinnedCount = Array.isArray(col?.pinned_listings) ? col.pinned_listings.length : 0;
  if (!col || (pinnedCount === 0 && !col.subtitle)) {
    banner.classList.add('is-hidden');
    return;
  }
  banner.classList.remove('is-hidden');
  banner.innerHTML = `
    <div>
      <div class="collection-banner-title">📌 ${escapeHtml(col.title || '精选找房清单')}</div>
      <div class="collection-banner-sub">${escapeHtml(
        col.subtitle || `已固定 ${pinnedCount} 套推荐房源`
      )}</div>
    </div>
    <button type="button" class="cp-back-btn" id="exit-collection-btn">退出定制视图</button>
  `;
  banner.querySelector('#exit-collection-btn')?.addEventListener('click', () => {
    listCallbacks.onExitCollection();
  });
}

function renderCommunityProfileCard() {
  const card = document.getElementById('community-profile-card');
  if (!card) return;
  const p = state.communityProfile;
  if (!state.selectedCommunity || !p) {
    card.classList.add('is-hidden');
    card.innerHTML = '';
    return;
  }

  const isSale = state.bizType === 'sale';
  const activeCount = isSale ? p.sale_count : p.rental_count;
  const avgPrice = isSale ? p.sale_avg_price : p.rental_avg_price;
  const medPrice = isSale ? p.sale_median_price : p.rental_median_price;
  const avgStr = avgPrice != null ? (isSale ? `${Math.round(avgPrice)}万` : `¥${Math.round(avgPrice)}/月`) : '--';
  const medStr = medPrice != null ? (isSale ? `${Math.round(medPrice)}万` : `¥${Math.round(medPrice)}/月`) : '--';

  const subwayLine =
    Array.isArray(p.nearest_subways) && p.nearest_subways.length
      ? `${p.nearest_subways[0].line_name} ${p.nearest_subways[0].station_name} (${p.nearest_subways[0].distance_m}m)`
      : '--';

  card.classList.remove('is-hidden');
  card.innerHTML = `
    <div class="cp-top">
      <div>
        <div class="cp-name">${escapeHtml(p.community_name || '小区档案')}</div>
        <div class="cp-sub">${escapeHtml([p.district_name, p.biz_circle].filter(Boolean).join(' · ') || '成都')}</div>
      </div>
      <button type="button" class="cp-back-btn" id="cp-back-btn">关闭列表</button>
    </div>
    <div class="cp-stats-row">
      <span>在架 <strong class="cp-price-highlight">${activeCount ?? state.listingsTotal}</strong> 套</span>
      <span>均价 <strong class="cp-price-highlight">${avgStr}</strong></span>
      <span>中位 ${medStr}</span>
    </div>
    <div class="cp-grid">
      <div><div class="cp-kv-label">建成年份</div><div class="cp-kv-val">${p.build_year ? `${p.build_year}年` : '--'}</div></div>
      <div><div class="cp-kv-label">建筑类型</div><div class="cp-kv-val">${escapeHtml(p.build_type || '--')}</div></div>
      <div><div class="cp-kv-label">物业费</div><div class="cp-kv-val">${escapeHtml(p.tenement_fee || '--')}</div></div>
      <div><div class="cp-kv-label">梯户比</div><div class="cp-kv-val">${escapeHtml(p.lift_house_ratio || '--')}</div></div>
      <div><div class="cp-kv-label">绿化 / 电梯</div><div class="cp-kv-val">${p.green_rate != null ? `${p.green_rate}%` : '--'} / ${escapeHtml(p.has_lift || '--')}</div></div>
      <div><div class="cp-kv-label">最近地铁</div><div class="cp-kv-val" title="${escapeHtml(subwayLine)}">${escapeHtml(subwayLine)}</div></div>
    </div>
  `;

  card.querySelector('#cp-back-btn')?.addEventListener('click', () => {
    listCallbacks.onClearCommunity();
  });
}
