import { createCollection, fetchListingDetail } from './api.js';
import {
  buildCleanFiltersPayload,
  clearWishlist,
  copyTextToClipboard,
  escapeHtml,
  formatPrice,
  isCompared,
  isWishlisted,
  removeWishlistItems,
  setCompareItems,
  showToast,
  state,
  toggleCompareItem,
  toggleWishlistItem,
} from './state.js';

let detailCallbacks = {
  onWishlistChange: () => {},
  onCompareChange: () => {},
};
let wlBizFilter = 'all';
let wlSelectedCodes = new Set();
let wlShareResult = null;
let wlNoteDraft = '';

export function initDetailDrawer(cb) {
  detailCallbacks = { ...detailCallbacks, ...(cb || {}) };
  document.getElementById('detail-backdrop')?.addEventListener('click', closeDetailDrawer);
  document.getElementById('wishlist-backdrop')?.addEventListener('click', closeWishlistDrawer);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      closeDetailDrawer();
      closeWishlistDrawer();
    }
  });
}

export function closeDetailDrawer() {
  state.activeDetailCode = null;
  document.getElementById('detail-backdrop')?.classList.add('is-hidden');
  const drawer = document.getElementById('detail-drawer');
  if (drawer) {
    drawer.classList.add('is-hidden');
    drawer.innerHTML = '';
  }
}

export async function openDetailDrawer(publicCode) {
  const backdrop = document.getElementById('detail-backdrop');
  const drawer = document.getElementById('detail-drawer');
  if (!drawer || !backdrop) return;

  state.activeDetailCode = publicCode;
  backdrop.classList.remove('is-hidden');
  drawer.classList.remove('is-hidden');
  drawer.innerHTML = `
    <div class="detail-header">
      <div class="detail-title-wrap"><div class="detail-title">正在加载房源详情...</div></div>
      <button type="button" class="drawer-close-btn" id="detail-close-x" aria-label="关闭详情">✕</button>
    </div>
    <div class="detail-scroll">
      <div class="skel-box" style="height:240px;margin-bottom:14px"></div>
      <div class="skel-box" style="height:56px;margin-bottom:12px"></div>
      <div class="skel-box" style="height:120px"></div>
    </div>
  `;
  drawer.querySelector('#detail-close-x')?.addEventListener('click', closeDetailDrawer);

  try {
    const detail = await fetchListingDetail(publicCode);
    if (state.activeDetailCode !== publicCode) return;
    renderDetailContent(drawer, detail);
  } catch (err) {
    if (err.name === 'AbortError') return;
    const isSleep = err.code === 'OUTSIDE_CRM_WINDOW';
    const title = isSleep ? '夜间休眠时段暂不支持实时拉取' : '房源详情加载失败';
    const desc = isSleep
      ? err.message || '当前处于实时找房休眠时段，未在本地归档的房源将于开放时段恢复查看；您仍可在心愿单中浏览已收藏归档房源。'
      : err.message || '请稍后再试';
    drawer.innerHTML = `
      <div class="detail-header">
        <div class="detail-title-wrap"><div class="detail-title">${escapeHtml(title)}</div></div>
        <button type="button" class="drawer-close-btn" id="detail-close-x">✕</button>
      </div>
      <div class="detail-scroll">
        <div class="sleep-state-card ${isSleep ? 'is-sleep' : ''}">
          <div class="empty-state-title">${isSleep ? '🌙 ' : ''}${escapeHtml(title)}</div>
          <p class="empty-state-desc">${escapeHtml(desc)}</p>
          ${
            isSleep
              ? '<div class="empty-actions"><button type="button" class="primary-btn" id="detail-open-wishlist-btn">打开心愿单</button></div>'
              : '<div class="empty-actions"><button type="button" class="primary-btn" id="detail-retry-btn">重新加载</button></div>'
          }
        </div>
      </div>
    `;
    drawer.querySelector('#detail-close-x')?.addEventListener('click', closeDetailDrawer);
    drawer.querySelector('#detail-retry-btn')?.addEventListener('click', () => openDetailDrawer(publicCode));
    drawer.querySelector('#detail-open-wishlist-btn')?.addEventListener('click', () => {
      closeDetailDrawer();
      openWishlistDrawer();
    });
  }
}

export function syncDetailActionStates() {
  const drawer = document.getElementById('detail-drawer');
  if (!drawer || drawer.classList.contains('is-hidden') || !state.activeDetailCode) return;
  const cmpBtn = drawer.querySelector('#detail-compare-btn');
  if (cmpBtn) {
    const compared = isCompared(state.activeDetailCode);
    cmpBtn.classList.toggle('is-compared', compared);
    cmpBtn.textContent = compared ? '✓ 已在对比' : '+ 加入对比';
  }
  const favBtn = drawer.querySelector('#detail-fav-btn');
  if (favBtn) {
    const saved = isWishlisted(state.activeDetailCode);
    favBtn.textContent = saved ? '♥ 已收藏' : '♡ 加入心愿单';
  }
}

function buildGallerySlides(detail) {
  const slides = [];
  const seen = new Set();
  const pushSlide = (group, url, isFloorPlan = false) => {
    if (!url || seen.has(url)) return;
    seen.add(url);
    slides.push({ group: group || '实勘', url, isFloorPlan });
  };

  for (const ph of detail.photo_groups || []) {
    pushSlide(ph.group || '实勘', ph.large_url || ph.thumb_url, false);
  }
  if (detail.cover_large_url && slides.length === 0) {
    pushSlide('封面', detail.cover_large_url, false);
  }
  if (detail.floor_plan_url && !detail.vision?.is_photo_not_plan) {
    pushSlide('户型图', detail.floor_plan_url, true);
  }
  return slides;
}

function computeBenchmarkGauge(detail) {
  const bm = detail.price_benchmark || {};
  const p25 = Number(bm.p25 ?? detail.price_num);
  const p50 = Number(bm.p50 ?? detail.price_num);
  const p75 = Number(bm.p75 ?? detail.price_num);
  const price = Number(detail.price_num);
  const pct = bm.price_vs_community_pct;

  let pos = 50;
  const span = Math.max(p75 - p25, p50 * 0.2, 1);
  const lo = p25 - span * 0.35;
  const hi = p75 + span * 0.35;
  if (hi > lo) {
    pos = Math.max(5, Math.min(95, ((price - lo) / (hi - lo)) * 100));
  }

  let headline = '处于同小区同户型中位水平';
  let isGood = false;
  if (pct != null && pct <= -0.5) {
    headline = `低于同小区同户型中位价 ${Math.abs(Number(pct)).toFixed(1)}%`;
    isGood = true;
  } else if (pct != null && pct >= 0.5) {
    headline = `高于同小区同户型中位价 ${Number(pct).toFixed(1)}%`;
  }

  return { p25, p50, p75, sampleCount: bm.sample_count || 1, pos, headline, isGood };
}

function renderDetailContent(drawer, detail) {
  const slides = buildGallerySlides(detail);
  const groups = ['全部', ...Array.from(new Set(slides.map((s) => s.group)))];
  let activeGroup = '全部';
  let currentIdx = 0;

  const isSale = detail.biz_type === 'sale';
  const priceStr = formatPrice(detail.price_num, detail.biz_type);
  const unitStr =
    detail.unit_price != null
      ? isSale
        ? `单价 ${Math.round(detail.unit_price).toLocaleString('zh-CN')} 元/㎡`
        : `约 ${Math.round(detail.unit_price)} 元/㎡·月`
      : '';

  const floorText = [detail.floor_band, detail.total_floors ? `共${detail.total_floors}层` : null]
    .filter(Boolean)
    .join(' / ');

  const saved = isWishlisted(detail.public_code);
  const compared = isCompared(detail.public_code);
  const highlights = detail.vision?.highlights || [];
  const notices = detail.vision?.notices || [];
  const bm = computeBenchmarkGauge(detail);
  const prof = detail.community_profile;
  const subways = detail.nearest_subways || [];
  const comps = detail.comparable_listings || [];

  const fmtBmVal = (v) => (isSale ? `${Math.round(v)}万` : `¥${Math.round(v)}`);

  drawer.innerHTML = `
    <div class="detail-header">
      <div class="detail-title-wrap">
        <div class="detail-title">${escapeHtml(detail.community_name)} · ${escapeHtml(detail.layout_text || '优选房源')}</div>
        <div class="detail-subtitle">
          <span>${escapeHtml([detail.district_name, detail.biz_circle].filter(Boolean).join(' · '))}</span>
          <button type="button" class="code-copy-btn" id="copy-code-btn" title="点击复制房源编号">${escapeHtml(detail.public_code)} 📋</button>
        </div>
      </div>
      <button type="button" class="drawer-close-btn" id="detail-close-x" aria-label="关闭详情">✕</button>
    </div>

    <div class="detail-scroll">
      <div class="gallery-box" id="detail-gallery-box"></div>
      ${
        groups.length > 1
          ? `<div class="gallery-tabs" id="detail-gallery-tabs">${groups
              .map(
                (g, i) =>
                  `<button type="button" class="gallery-tab ${i === 0 ? 'is-active' : ''}" data-group="${escapeHtml(g)}">${escapeHtml(g)}</button>`
              )
              .join('')}</div>`
          : ''
      }

      <div class="detail-price-banner">
        <div>
          <span class="detail-price-main">${escapeHtml(priceStr)}</span>
          ${detail.is_trusteeship ? '<span class="v-tag" style="margin-left:8px">省心租</span>' : ''}
        </div>
        <span class="detail-price-unit">${escapeHtml(unitStr)}</span>
      </div>

      <div class="specs-grid">
        <div class="spec-cell"><div class="spec-cell-label">户型</div><div class="spec-cell-val">${escapeHtml(detail.layout_text || '--')}</div></div>
        <div class="spec-cell"><div class="spec-cell-label">建筑面积</div><div class="spec-cell-val">${detail.area_sqm ? `${detail.area_sqm}㎡` : '--'}</div></div>
        <div class="spec-cell"><div class="spec-cell-label">朝向</div><div class="spec-cell-val">${escapeHtml(detail.orientation || '--')}</div></div>
        <div class="spec-cell"><div class="spec-cell-label">楼层位置</div><div class="spec-cell-val">${escapeHtml(floorText || '--')}</div></div>
        <div class="spec-cell"><div class="spec-cell-label">${isSale ? '电梯' : '装修/方式'}</div><div class="spec-cell-val">${escapeHtml(
          isSale
            ? detail.has_elevator === true
              ? '有电梯'
              : detail.has_elevator === false
                ? '无电梯'
                : '--'
            : [detail.fitment, detail.rent_mode].filter(Boolean).join(' · ') || '--'
        )}</div></div>
        <div class="spec-cell"><div class="spec-cell-label">建成年份</div><div class="spec-cell-val">${detail.build_year ? `${detail.build_year}年` : prof?.build_year ? `${prof.build_year}年` : '--'}</div></div>
      </div>

      <div class="detail-section">
        <div class="detail-section-title">✨ AI 实勘客观清单</div>
        ${
          highlights.length || notices.length
            ? `<div class="vision-pills">
                ${highlights.map((h) => `<span class="vision-hl-pill">✓ ${escapeHtml(h)}</span>`).join('')}
                ${notices.map((n) => `<span class="vision-nt-pill">ⓘ ${escapeHtml(n)}</span>`).join('')}
              </div>`
            : '<div class="cp-sub">暂无额外实勘标注，建议实地看房确认细节</div>'
        }
      </div>

      <div class="detail-section">
        <div class="detail-section-title">📊 同小区同户型性价比水位条（样本 ${bm.sampleCount} 套）</div>
        <div class="benchmark-card" id="price-benchmark-card">
          <div class="benchmark-headline ${bm.isGood ? 'is-good' : ''}">${escapeHtml(bm.headline)}</div>
          <div class="benchmark-bar-wrap">
            <div class="benchmark-marker" style="left:${bm.pos.toFixed(1)}%" title="本房源 ${escapeHtml(priceStr)}"></div>
          </div>
          <div class="benchmark-ticks">
            <span>P25: ${escapeHtml(fmtBmVal(bm.p25))}</span>
            <span>P50中位: ${escapeHtml(fmtBmVal(bm.p50))}</span>
            <span>P75: ${escapeHtml(fmtBmVal(bm.p75))}</span>
          </div>
        </div>
      </div>

      ${
        prof
          ? `<div class="detail-section">
              <div class="detail-section-title">🏢 小区档案</div>
              <div class="specs-grid">
                <div class="spec-cell"><div class="spec-cell-label">建筑类型</div><div class="spec-cell-val">${escapeHtml(prof.build_type || '--')}</div></div>
                <div class="spec-cell"><div class="spec-cell-label">物业费</div><div class="spec-cell-val">${escapeHtml(prof.tenement_fee || '--')}</div></div>
                <div class="spec-cell"><div class="spec-cell-label">梯户比</div><div class="spec-cell-val">${escapeHtml(prof.lift_house_ratio || '--')}</div></div>
                <div class="spec-cell"><div class="spec-cell-label">绿化率</div><div class="spec-cell-val">${prof.green_rate != null ? `${prof.green_rate}%` : '--'}</div></div>
                <div class="spec-cell"><div class="spec-cell-label">车位比</div><div class="spec-cell-val">${escapeHtml(prof.car_ratio || '--')}</div></div>
                <div class="spec-cell"><div class="spec-cell-label">水电燃气</div><div class="spec-cell-val">${escapeHtml([prof.water_type, prof.electric_type, prof.gas].filter(Boolean).join('/') || '--')}</div></div>
              </div>
              ${prof.school_info ? `<div class="cp-sub">周边学校参考：${escapeHtml(prof.school_info)}</div>` : ''}
            </div>`
          : ''
      }

      ${
        subways.length
          ? `<div class="detail-section">
              <div class="detail-section-title">🚇 最近地铁站</div>
              <div class="vision-pills">
                ${subways
                  .map(
                    (s) =>
                      `<span class="vision-nt-pill">${escapeHtml(s.line_name)} · ${escapeHtml(s.station_name)}（约${s.distance_m}m · 步行${s.walk_minutes}分钟）</span>`
                  )
                  .join('')}
              </div>
            </div>`
          : ''
      }

      ${
        comps.length
          ? `<div class="detail-section">
              <div class="detail-section-title">🔁 同小区可比房源（Top ${comps.length}）</div>
              <div class="comparables-grid">
                ${comps
                  .map(
                    (c) => `
                  <button type="button" class="comp-card" data-comp-code="${escapeHtml(c.public_code)}">
                    <div class="comp-price">${escapeHtml(formatPrice(c.price_num, c.biz_type))}</div>
                    <div class="comp-meta">${escapeHtml([c.layout_text, c.area_sqm ? `${c.area_sqm}㎡` : null, c.floor_band].filter(Boolean).join(' · '))}</div>
                  </button>`
                  )
                  .join('')}
              </div>
            </div>`
          : ''
      }

      <div id="share-result-box" class="collection-banner is-hidden" style="margin: 10px 0 0"></div>
      ${
        detail.detail_source
          ? `<div class="detail-source-hint" data-detail-source="${escapeHtml(detail.detail_source)}">${
              detail.detail_source === 'live_archived'
                ? '⚡ 刚实时同步最新房源档案'
                : detail.detail_source === 'archive_stale_outside_window'
                  ? '✓ 历史实勘档案（夜间只读回显）'
                  : '✓ 已核实实勘档案'
            }</div>`
          : ''
      }
    </div>

    <div class="detail-footer">
      <button type="button" class="secondary-btn ${compared ? 'is-compared' : ''}" id="detail-compare-btn">${compared ? '✓ 已在对比' : '+ 加入对比'}</button>
      <button type="button" class="secondary-btn" id="detail-fav-btn">${saved ? '♥ 已收藏' : '♡ 加入心愿单'}</button>
      <button type="button" class="primary-btn" id="detail-share-btn">🔗 分享短链</button>
    </div>
  `;

  drawer.querySelector('#detail-close-x')?.addEventListener('click', closeDetailDrawer);
  drawer.querySelector('#copy-code-btn')?.addEventListener('click', async () => {
    await copyTextToClipboard(detail.public_code);
    showToast(`已复制编号 ${detail.public_code}`);
  });

  // Carousel rendering
  const galleryBox = drawer.querySelector('#detail-gallery-box');
  function filteredSlides() {
    if (activeGroup === '全部') return slides;
    return slides.filter((s) => s.group === activeGroup);
  }

  function renderGallery() {
    if (!galleryBox) return;
    const list = filteredSlides();
    if (!list.length) {
      galleryBox.innerHTML = `<div class="thumb-placeholder" style="color:#cbd5e1;background:#1e293b"><span>暂无实勘图片</span></div>`;
      return;
    }
    if (currentIdx >= list.length) currentIdx = 0;
    const cur = list[currentIdx];
    galleryBox.innerHTML = `
      <img src="${escapeHtml(cur.url)}" alt="${escapeHtml(detail.community_name)}-${escapeHtml(cur.group)}" referrerpolicy="no-referrer" class="${
        cur.isFloorPlan ? 'is-floorplan' : ''
      }" />
      ${list.length > 1 ? '<button type="button" class="gallery-nav gallery-prev" aria-label="上一张">‹</button><button type="button" class="gallery-nav gallery-next" aria-label="下一张">›</button>' : ''}
      <span class="gallery-counter">${escapeHtml(cur.group)} · ${currentIdx + 1}/${list.length}</span>
    `;
    galleryBox.querySelector('img')?.addEventListener('error', (e) => {
      e.target.replaceWith(
        Object.assign(document.createElement('div'), {
          className: 'thumb-placeholder',
          textContent: '图片加载失败',
        })
      );
    });
    galleryBox.querySelector('.gallery-prev')?.addEventListener('click', () => {
      currentIdx = (currentIdx - 1 + list.length) % list.length;
      renderGallery();
    });
    galleryBox.querySelector('.gallery-next')?.addEventListener('click', () => {
      currentIdx = (currentIdx + 1) % list.length;
      renderGallery();
    });
  }
  renderGallery();

  drawer.querySelectorAll('.gallery-tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      activeGroup = tab.dataset.group;
      currentIdx = 0;
      drawer.querySelectorAll('.gallery-tab').forEach((t) => t.classList.toggle('is-active', t === tab));
      renderGallery();
    });
  });

  // Comparable switch without closing drawer
  drawer.querySelectorAll('.comp-card').forEach((btn) => {
    btn.addEventListener('click', () => {
      const code = btn.dataset.compCode;
      if (code) openDetailDrawer(code);
    });
  });

  // Compare toggle
  const cmpBtn = drawer.querySelector('#detail-compare-btn');
  cmpBtn?.addEventListener('click', () => {
    toggleCompareItem({
      public_code: detail.public_code,
      biz_type: detail.biz_type,
      community_name: detail.community_name,
      price_num: detail.price_num,
      layout_text: detail.layout_text,
      area_sqm: detail.area_sqm,
      cover_thumb_url: detail.cover_thumb_url,
    });
    const nowCmp = isCompared(detail.public_code);
    cmpBtn.classList.toggle('is-compared', nowCmp);
    cmpBtn.textContent = nowCmp ? '✓ 已在对比' : '+ 加入对比';
    detailCallbacks.onCompareChange();
    if (nowCmp) showToast('已加入对比栏');
  });

  // Wishlist toggle
  const favBtn = drawer.querySelector('#detail-fav-btn');
  favBtn?.addEventListener('click', () => {
    const added = toggleWishlistItem({
      public_code: detail.public_code,
      biz_type: detail.biz_type,
      community_name: detail.community_name,
      price_num: detail.price_num,
      layout_text: detail.layout_text,
      area_sqm: detail.area_sqm,
      cover_thumb_url: detail.cover_thumb_url,
    });
    favBtn.textContent = added ? '♥ 已收藏' : '♡ 加入心愿单';
    detailCallbacks.onWishlistChange();
    showToast(added ? '已加入心愿单' : '已从心愿单移除');
  });

  // Share short link generation
  const shareBtn = drawer.querySelector('#detail-share-btn');
  shareBtn?.addEventListener('click', async () => {
    shareBtn.disabled = true;
    shareBtn.textContent = '生成中...';
    try {
      const res = await createCollection({
        kind: 'client_wishlist',
        title: `${detail.community_name} ${detail.layout_text || ''}`.trim(),
        subtitle: `${priceStr} · ${detail.public_code}`,
        default_biz: detail.biz_type,
        config: {
          zoom: state.zoom,
          center: state.center,
          community_key: detail.community_key,
          filters: buildCleanFiltersPayload(),
        },
        pinned_codes: [detail.public_code],
      });
      const shareUrl = `${window.location.origin}/s/${res.short_id}`;
      await copyTextToClipboard(shareUrl);
      const shareBox = drawer.querySelector('#share-result-box');
      if (shareBox) {
        shareBox.classList.remove('is-hidden');
        shareBox.innerHTML = `
          <div style="min-width:0">
            <div class="collection-banner-title">分享短链已生成并复制</div>
            <div class="collection-banner-sub" style="word-break:break-all"><a href="${escapeHtml(shareUrl)}" id="generated-share-link">${escapeHtml(shareUrl)}</a></div>
          </div>
          <button type="button" class="cp-back-btn" id="recopy-share-btn">复制</button>
        `;
        shareBox.querySelector('#recopy-share-btn')?.addEventListener('click', async () => {
          await copyTextToClipboard(shareUrl);
          showToast('短链已复制');
        });
      }
      showToast(`已生成并复制短链 /s/${res.short_id}`);
    } catch (err) {
      showToast(`生成短链失败: ${err.message}`);
    } finally {
      shareBtn.disabled = false;
      shareBtn.textContent = '🔗 分享短链';
    }
  });
}

// ==================== Wishlist Modal ====================
export function closeWishlistDrawer() {
  document.getElementById('wishlist-backdrop')?.classList.add('is-hidden');
  const drawer = document.getElementById('wishlist-drawer');
  if (drawer) {
    drawer.classList.add('is-hidden');
    drawer.innerHTML = '';
  }
}

export function openWishlistDrawer() {
  const backdrop = document.getElementById('wishlist-backdrop');
  const drawer = document.getElementById('wishlist-drawer');
  if (!drawer || !backdrop) return;
  wlBizFilter = 'all';
  wlSelectedCodes = new Set(state.wishlist.map((it) => it.public_code));
  wlShareResult = null;
  backdrop.classList.remove('is-hidden');
  drawer.classList.remove('is-hidden');
  renderWishlistDrawer(drawer);
}

function buildWechatShareText(title, items, shareUrl) {
  const lines = [`【${title}】共 ${items.length} 套意向房源`];
  items.forEach((it, idx) => {
    const specs = [it.layout_text, it.area_sqm ? `${it.area_sqm}㎡` : null].filter(Boolean).join('/');
    const price = formatPrice(it.price_num, it.biz_type);
    lines.push(
      `${idx + 1}. ${it.community_name}${specs ? ` | ${specs}` : ''} | ${price} | 编号 ${it.public_code}`
    );
  });
  lines.push(`看房地图链接：${shareUrl}`);
  return lines.join('\n');
}

function renderWishlistDrawer(drawer) {
  const allItems = state.wishlist || [];
  const allCodeSet = new Set(allItems.map((it) => it.public_code));
  wlSelectedCodes = new Set([...wlSelectedCodes].filter((c) => allCodeSet.has(c)));

  const rentalCount = allItems.filter((it) => it.biz_type === 'rental').length;
  const saleCount = allItems.filter((it) => it.biz_type === 'sale').length;
  const visibleItems =
    wlBizFilter === 'all' ? allItems : allItems.filter((it) => it.biz_type === wlBizFilter);
  const selectedVisible = visibleItems.filter((it) => wlSelectedCodes.has(it.public_code));
  const allVisibleSelected =
    visibleItems.length > 0 && selectedVisible.length === visibleItems.length;

  drawer.innerHTML = `
    <div class="detail-header">
      <div class="detail-title-wrap">
        <div class="detail-title">♡ 我的心愿单（${allItems.length} 套）</div>
        <div class="detail-subtitle">支持分组筛选、批量对比与一键生成微信看房清单</div>
      </div>
      <button type="button" class="drawer-close-btn" id="wl-close-x" aria-label="关闭心愿单">✕</button>
    </div>
    ${
      allItems.length > 0
        ? `<div class="wl-toolbar">
            <div class="wl-filter-pills" role="tablist" aria-label="心愿单业态分组">
              <button type="button" class="wl-filter-pill ${wlBizFilter === 'all' ? 'is-active' : ''}" data-wl-biz="all">全部 (${allItems.length})</button>
              <button type="button" class="wl-filter-pill ${wlBizFilter === 'rental' ? 'is-active' : ''}" data-wl-biz="rental">租房 (${rentalCount})</button>
              <button type="button" class="wl-filter-pill ${wlBizFilter === 'sale' ? 'is-active' : ''}" data-wl-biz="sale">二手 (${saleCount})</button>
            </div>
            <div class="wl-batch-row">
              <label class="wl-select-all">
                <input type="checkbox" id="wl-select-all-chk" ${allVisibleSelected ? 'checked' : ''} />
                <span>${allVisibleSelected ? '取消全选' : '全选'} (${selectedVisible.length}/${visibleItems.length})</span>
              </label>
              <div class="wl-batch-actions">
                <button type="button" class="cp-back-btn" id="wl-batch-compare-btn">加入对比 (2-4)</button>
                <button type="button" class="cp-back-btn" id="wl-batch-remove-btn">移除所选</button>
                <button type="button" class="cp-back-btn wl-danger-btn" id="wl-clear-btn">清空</button>
              </div>
            </div>
          </div>`
        : ''
    }
    <div class="detail-scroll" id="wl-list-body">
      ${
        allItems.length === 0
          ? '<div class="empty-state"><div class="empty-state-title">心愿单还是空的</div><div class="empty-state-desc">浏览地图或列表时点击 ♡ 即可收藏心仪房源</div></div>'
          : visibleItems.length === 0
            ? '<div class="empty-state"><div class="empty-state-title">当前业态下暂无收藏房源</div><div class="empty-state-desc">可切换上方「全部 / 租房 / 二手」查看</div></div>'
            : visibleItems
                .map((it) => {
                  const checked = wlSelectedCodes.has(it.public_code);
                  const bizLabel = it.biz_type === 'sale' ? '二手' : '租房';
                  return `
                  <div class="listing-card wl-card" style="margin-bottom:10px" data-wl-code="${escapeHtml(it.public_code)}">
                    <label class="wl-check-wrap" title="勾选房源">
                      <input type="checkbox" class="wl-item-check" data-wl-check="${escapeHtml(it.public_code)}" ${checked ? 'checked' : ''} />
                    </label>
                    <div class="card-thumb-wrap" style="width:86px;height:70px">
                      ${
                        it.cover_thumb_url
                          ? `<img src="${escapeHtml(it.cover_thumb_url)}" alt="${escapeHtml(it.community_name)}" referrerpolicy="no-referrer" loading="lazy" />`
                          : '<div class="thumb-placeholder"><span>无封面</span></div>'
                      }
                    </div>
                    <div class="card-body">
                      <div class="card-title-row">
                        <div class="card-title">${escapeHtml(it.community_name)}</div>
                        <button type="button" class="cp-back-btn wl-remove-btn" data-remove-code="${escapeHtml(it.public_code)}">移除</button>
                      </div>
                      <div class="card-meta">${escapeHtml([bizLabel, it.layout_text, it.area_sqm ? `${it.area_sqm}㎡` : null].filter(Boolean).join(' · '))}</div>
                      <div class="card-price-row">
                        <span class="card-price">${escapeHtml(formatPrice(it.price_num, it.biz_type))}</span>
                        <span class="card-unit-price">${escapeHtml(it.public_code)}</span>
                      </div>
                    </div>
                  </div>`;
                })
                .join('')
      }
      <div id="wl-share-box" class="wl-share-box ${wlShareResult ? '' : 'is-hidden'}">
        ${
          wlShareResult
            ? `<div class="collection-banner-title">看房清单已生成（${wlShareResult.count} 套）</div>
               <div class="wl-share-link-row">
                 <a href="${escapeHtml(wlShareResult.url)}" id="wl-generated-share-link">${escapeHtml(wlShareResult.url)}</a>
                 <button type="button" class="cp-back-btn" id="wl-copy-link-btn">复制短链</button>
               </div>
               <label class="wl-wechat-label" for="wl-wechat-text">微信看房清单（纯文本预览）</label>
               <textarea id="wl-wechat-text" class="wl-wechat-textarea" rows="5" readonly>${escapeHtml(wlShareResult.wechatText)}</textarea>
               <button type="button" class="primary-btn wl-copy-wechat-btn" id="wl-copy-wechat-btn">📋 一键复制微信看房清单</button>`
            : ''
        }
      </div>
    </div>
    ${
      allItems.length > 0
        ? `<div class="wl-footer">
            <input type="text" id="wl-note-input" class="wl-note-input" maxlength="60" placeholder="清单备注/称呼（如：周末想看的 3 套房）" value="${escapeHtml(wlNoteDraft)}" />
            <button type="button" class="primary-btn" id="wl-share-btn">🔗 生成看房清单发给顾问 (${selectedVisible.length}套)</button>
          </div>`
        : ''
    }
  `;

  drawer.querySelector('#wl-close-x')?.addEventListener('click', closeWishlistDrawer);

  drawer.querySelector('#wl-note-input')?.addEventListener('input', (e) => {
    wlNoteDraft = e.target.value;
  });

  drawer.querySelectorAll('[data-wl-biz]').forEach((btn) => {
    btn.addEventListener('click', () => {
      wlBizFilter = btn.dataset.wlBiz || 'all';
      renderWishlistDrawer(drawer);
    });
  });

  drawer.querySelector('#wl-select-all-chk')?.addEventListener('change', (e) => {
    const chk = Boolean(e.target.checked);
    for (const it of visibleItems) {
      if (chk) wlSelectedCodes.add(it.public_code);
      else wlSelectedCodes.delete(it.public_code);
    }
    renderWishlistDrawer(drawer);
  });

  drawer.querySelectorAll('[data-wl-check]').forEach((input) => {
    input.addEventListener('click', (e) => e.stopPropagation());
    input.addEventListener('change', (e) => {
      const code = input.dataset.wlCheck;
      if (!code) return;
      if (e.target.checked) wlSelectedCodes.add(code);
      else wlSelectedCodes.delete(code);
      renderWishlistDrawer(drawer);
    });
  });

  drawer.querySelector('#wl-batch-compare-btn')?.addEventListener('click', () => {
    if (selectedVisible.length < 2) {
      showToast('请先勾选 2–4 套房源加入对比');
      return;
    }
    if (selectedVisible.length > 4) {
      showToast('最多同时对比 4 套房源');
      return;
    }
    setCompareItems(selectedVisible);
    detailCallbacks.onCompareChange();
    showToast(`已将 ${selectedVisible.length} 套房源加入对比栏`);
  });

  drawer.querySelector('#wl-batch-remove-btn')?.addEventListener('click', () => {
    if (!selectedVisible.length) {
      showToast('请先勾选要移除的房源');
      return;
    }
    const codes = selectedVisible.map((it) => it.public_code);
    removeWishlistItems(codes);
    codes.forEach((c) => wlSelectedCodes.delete(c));
    wlShareResult = null;
    detailCallbacks.onWishlistChange();
    renderWishlistDrawer(drawer);
    showToast(`已移除 ${codes.length} 套房源`);
  });

  drawer.querySelector('#wl-clear-btn')?.addEventListener('click', () => {
    clearWishlist();
    wlSelectedCodes.clear();
    wlShareResult = null;
    detailCallbacks.onWishlistChange();
    renderWishlistDrawer(drawer);
    showToast('心愿单已清空');
  });

  drawer.querySelectorAll('.wl-remove-btn').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const code = btn.dataset.removeCode;
      toggleWishlistItem({ public_code: code });
      wlSelectedCodes.delete(code);
      detailCallbacks.onWishlistChange();
      renderWishlistDrawer(drawer);
    });
  });

  drawer.querySelectorAll('[data-wl-code]').forEach((card) => {
    card.addEventListener('click', (e) => {
      if (e.target.closest('.wl-check-wrap') || e.target.closest('button')) return;
      const code = card.dataset.wlCode;
      closeWishlistDrawer();
      if (code) openDetailDrawer(code);
    });
  });

  drawer.querySelector('#wl-copy-link-btn')?.addEventListener('click', async () => {
    if (wlShareResult?.url) {
      await copyTextToClipboard(wlShareResult.url);
      showToast('分享短链已复制');
    }
  });

  drawer.querySelector('#wl-copy-wechat-btn')?.addEventListener('click', async () => {
    if (wlShareResult?.wechatText) {
      await copyTextToClipboard(wlShareResult.wechatText);
      showToast('微信看房清单已复制');
    }
  });

  drawer.querySelector('#wl-share-btn')?.addEventListener('click', async () => {
    if (!selectedVisible.length) {
      showToast('请先勾选至少 1 套房源');
      return;
    }
    const picked = selectedVisible.slice(0, 50);
    const codes = picked.map((i) => i.public_code);
    const title = wlNoteDraft.trim() || `我的看房心愿单 (${codes.length}套)`;
    const bizSet = new Set(picked.map((i) => i.biz_type).filter(Boolean));
    const defaultBiz = bizSet.size === 1 ? [...bizSet][0] : state.bizType;
    try {
      const res = await createCollection({
        kind: 'client_wishlist',
        title,
        subtitle: `共 ${codes.length} 套意向房源`,
        default_biz: defaultBiz,
        config: {
          zoom: state.zoom,
          center: state.center,
          filters: buildCleanFiltersPayload(),
        },
        pinned_codes: codes,
      });
      const url = `${window.location.origin}/s/${res.short_id}`;
      const wechatText = buildWechatShareText(title, picked, url);
      wlShareResult = { shortId: res.short_id, url, wechatText, count: codes.length };
      await copyTextToClipboard(url);
      renderWishlistDrawer(drawer);
      showToast(`看房清单短链 /s/${res.short_id} 已复制`);
    } catch (err) {
      showToast(`生成失败: ${err.message}`);
    }
  });
}
