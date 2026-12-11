import { createCollection, fetchListingDetail } from './api.js';
import {
  buildCleanFiltersPayload,
  clearCompareList,
  copyTextToClipboard,
  escapeHtml,
  formatPrice,
  MAX_COMPARE_ITEMS,
  removeCompareItem,
  showToast,
  state,
} from './state.js';

const detailCache = new Map();

let compareCallbacks = {
  onCompareChange: () => {},
  onOpenDetail: () => {},
};
let onlyDiff = false;
let lastShareInfo = null;

export function initCompareUI(cb) {
  compareCallbacks = { ...compareCallbacks, ...(cb || {}) };
  document.getElementById('compare-backdrop')?.addEventListener('click', closeCompareModal);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      closeCompareModal();
    }
  });
  renderCompareTray();
}

export function renderCompareTray() {
  const tray = document.getElementById('compare-tray');
  if (!tray) return;

  tray.dataset.drawerSnap = state.mobileSnap || 'half';
  const items = state.compareList || [];
  if (items.length === 0) {
    tray.classList.add('is-hidden');
    tray.innerHTML = '';
    return;
  }

  tray.classList.remove('is-hidden');
  tray.innerHTML = `
    <div class="compare-tray-items" id="compare-tray-items">
      ${items
        .map(
          (it) => `
        <div class="compare-pill" data-code="${escapeHtml(it.public_code)}">
          <span class="compare-pill-label" title="${escapeHtml(it.community_name)}">${escapeHtml(it.community_name)} · ${escapeHtml(formatPrice(it.price_num, it.biz_type))}</span>
          <button type="button" class="compare-pill-remove" data-remove-compare="${escapeHtml(it.public_code)}" aria-label="移除对比">×</button>
        </div>`
        )
        .join('')}
    </div>
    <div class="compare-tray-actions">
      <button type="button" class="compare-clear-btn" id="compare-tray-clear">清空</button>
      <button type="button" class="compare-start-btn" id="compare-tray-start">开始对比 (${items.length}/${MAX_COMPARE_ITEMS})</button>
    </div>
  `;

  tray.querySelectorAll('[data-remove-compare]').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const code = btn.dataset.removeCompare;
      if (code) {
        removeCompareItem(code);
        renderCompareTray();
        compareCallbacks.onCompareChange();
      }
    });
  });

  tray.querySelector('#compare-tray-clear')?.addEventListener('click', () => {
    clearCompareList();
    renderCompareTray();
    compareCallbacks.onCompareChange();
  });

  tray.querySelector('#compare-tray-start')?.addEventListener('click', () => {
    if (state.compareList.length < 2) {
      showToast('请至少选择 2 套房源开始对比');
      return;
    }
    openCompareModal();
  });
}

export function closeCompareModal() {
  document.getElementById('compare-backdrop')?.classList.add('is-hidden');
  const modal = document.getElementById('compare-modal');
  if (modal) {
    modal.classList.add('is-hidden');
    modal.innerHTML = '';
  }
}

async function fetchDetailWithCache(code) {
  if (detailCache.has(code)) {
    return detailCache.get(code);
  }
  const detail = await fetchListingDetail(code, { abortPrevious: false });
  detailCache.set(code, detail);
  return detail;
}

function fmtTriBool(val, trueLabel = '有', falseLabel = '无', unknownLabel = '未标注') {
  if (val === 1 || val === true) return trueLabel;
  if (val === 0 || val === false) return falseLabel;
  return unknownLabel;
}

function fmtToilet(val) {
  if (val === 'sitting') return '坐便器';
  if (val === 'squat') return '蹲便器';
  if (val === 'both') return '坐便+蹲便';
  return '未标注';
}

function fmtUnitPrice(d) {
  if (d.unit_price == null) return '--';
  const rounded = Math.round(Number(d.unit_price)).toLocaleString('zh-CN');
  return d.biz_type === 'sale' ? `${rounded} 元/㎡` : `${rounded} 元/㎡·月`;
}

function fmtPriceVsCommunity(d) {
  const pct = d.price_benchmark?.price_vs_community_pct;
  if (pct == null || Number.isNaN(Number(pct))) return '--';
  const num = Number(pct);
  if (num <= -0.5) return `低于小区均价 ${Math.abs(num).toFixed(1)}%`;
  if (num >= 0.5) return `高于小区均价 ${num.toFixed(1)}%`;
  return '处于小区中位水平';
}

function fmtRoomLayout(d) {
  if (d.bedrooms != null || d.halls != null || d.bathrooms != null) {
    return `${d.bedrooms ?? 0}室${d.halls ?? 0}厅${d.bathrooms ?? 0}卫`;
  }
  return d.layout_text || '--';
}

function fmtFloorPos(d) {
  const parts = [d.floor_band, d.total_floors ? `共${d.total_floors}层` : null].filter(Boolean);
  return parts.length ? parts.join(' / ') : '--';
}

function fmtFitmentOrRent(d) {
  if (d.biz_type === 'sale') {
    return d.fitment || d.vision?.decoration_level || '--';
  }
  const parts = [
    d.fitment || d.vision?.decoration_level,
    d.rent_mode,
    d.is_trusteeship ? '省心租' : null,
  ].filter(Boolean);
  return parts.length ? parts.join(' · ') : '--';
}

function fmtSubway(d) {
  const s = (d.nearest_subways || [])[0];
  if (!s) return '暂无近铁标注';
  return `${s.line_name} · ${s.station_name}（约${s.distance_m}m / 步行${s.walk_minutes}分）`;
}

function fmtGardenTerrace(v) {
  const parts = [];
  if (v.has_garden === 1) {
    parts.push(v.garden_position ? `带花园(${v.garden_position})` : '带花园');
  }
  if (v.has_terrace === 1) {
    parts.push('带露台');
  }
  if (parts.length) return parts.join(' / ');
  if (v.has_garden === 0 && v.has_terrace === 0) return '无';
  return '未标注';
}

function fmtStudyCloset(v) {
  const parts = [];
  if (v.has_study === 1) parts.push('独立书房');
  if (v.has_walk_in_closet === 1) parts.push('衣帽间');
  if (parts.length) return parts.join(' / ');
  if (v.has_study === 0 && v.has_walk_in_closet === 0) return '无';
  return '未标注';
}

function fmtAppliances(v) {
  const parts = [];
  if (v.has_washing_machine === 1) parts.push('洗衣机');
  if (v.has_fridge === 1) parts.push('冰箱');
  if (parts.length) return parts.join(' / ');
  if (v.has_washing_machine === 0 && v.has_fridge === 0) return '未配/无';
  return '未标注';
}

function buildComparisonSections(details) {
  return [
    {
      title: '1. 价格与性价比',
      rows: [
        { label: '挂牌价格', values: details.map((d) => formatPrice(d.price_num, d.biz_type)) },
        { label: '折合单价', values: details.map((d) => fmtUnitPrice(d)) },
        { label: '同小区中位价对比', values: details.map((d) => fmtPriceVsCommunity(d)) },
      ],
    },
    {
      title: '2. 户型与空间',
      rows: [
        {
          label: '建筑面积',
          values: details.map((d) => (d.area_sqm ? `${d.area_sqm}㎡` : '--')),
        },
        { label: '室厅卫', values: details.map((d) => fmtRoomLayout(d)) },
        { label: '朝向', values: details.map((d) => d.orientation || '--') },
        { label: '楼层位置', values: details.map((d) => fmtFloorPos(d)) },
        { label: '装修 / 租住方式', values: details.map((d) => fmtFitmentOrRent(d)) },
      ],
    },
    {
      title: '3. 交通与楼盘',
      rows: [
        {
          label: '建成年份',
          values: details.map((d) => {
            const yr = d.build_year || d.community_profile?.build_year;
            return yr ? `${yr}年` : '--';
          }),
        },
        {
          label: '电梯配置',
          values: details.map((d) =>
            d.has_elevator === true
              ? '有电梯'
              : d.has_elevator === false
                ? '无电梯'
                : d.community_profile?.has_lift || '--'
          ),
        },
        { label: '最近地铁站', values: details.map((d) => fmtSubway(d)) },
        {
          label: '小区物业费',
          values: details.map((d) => d.community_profile?.tenement_fee || '--'),
        },
        {
          label: '梯户比',
          values: details.map((d) => d.community_profile?.lift_house_ratio || '--'),
        },
        {
          label: '绿化率',
          values: details.map((d) =>
            d.community_profile?.green_rate != null ? `${d.community_profile.green_rate}%` : '--'
          ),
        },
        {
          label: '车位比',
          values: details.map((d) => d.community_profile?.car_ratio || '--'),
        },
      ],
    },
    {
      title: '4. AI 实勘视觉拆解',
      rows: [
        { label: '卫浴马桶', values: details.map((d) => fmtToilet(d.vision?.toilet_type)) },
        {
          label: '明卫',
          values: details.map((d) => fmtTriBool(d.vision?.has_bright_bathroom, '明卫', '暗卫/无', '未标注')),
        },
        {
          label: '干湿分离',
          values: details.map((d) => fmtTriBool(d.vision?.has_wet_dry_separation, '干湿分离', '否', '未标注')),
        },
        {
          label: '带阳台（含数量）',
          values: details.map((d) => {
            const v = d.vision || {};
            if (v.has_balcony === 1) {
              return v.balcony_count ? `带阳台 (${v.balcony_count}个)` : '带阳台';
            }
            if (v.has_balcony === 0) return '无阳台';
            return '未标注';
          }),
        },
        { label: '花园 / 露台', values: details.map((d) => fmtGardenTerrace(d.vision || {})) },
        { label: '独立书房 / 衣帽间', values: details.map((d) => fmtStudyCloset(d.vision || {})) },
        {
          label: '落地窗',
          values: details.map((d) => fmtTriBool(d.vision?.has_floor_to_ceiling_window, '有落地窗', '无', '未标注')),
        },
        { label: '洗衣机 / 冰箱', values: details.map((d) => fmtAppliances(d.vision || {})) },
        {
          label: '客观亮点汇总',
          values: details.map((d) =>
            (d.vision?.highlights || []).length ? d.vision.highlights.join('、') : '暂无额外标注'
          ),
        },
        {
          label: '客观提醒汇总',
          values: details.map((d) =>
            (d.vision?.notices || []).length ? d.vision.notices.join('、') : '无明显风险项'
          ),
        },
      ],
    },
  ];
}

function rowHasDifference(values) {
  if (values.length <= 1) return false;
  const first = values[0];
  return values.some((v) => v !== first);
}

export async function openCompareModal() {
  const items = state.compareList || [];
  if (items.length < 2) {
    showToast('请至少选择 2 套房源开始对比');
    return;
  }

  lastShareInfo = null;
  const backdrop = document.getElementById('compare-backdrop');
  const modal = document.getElementById('compare-modal');
  if (!backdrop || !modal) return;

  backdrop.classList.remove('is-hidden');
  modal.classList.remove('is-hidden');
  modal.innerHTML = `
    <div class="compare-modal-head">
      <div>
        <div class="detail-title">房源同屏对比（${items.length} 套）</div>
        <div class="detail-subtitle">正在并行拉取实勘详情与小区档案...</div>
      </div>
      <button type="button" class="drawer-close-btn" id="compare-close-x" aria-label="关闭对比">✕</button>
    </div>
    <div class="compare-modal-body" style="padding:20px">
      <div class="skel-box" style="height:180px;margin-bottom:14px"></div>
      <div class="skel-box" style="height:260px"></div>
    </div>
  `;
  modal.querySelector('#compare-close-x')?.addEventListener('click', closeCompareModal);

  try {
    const details = await Promise.all(items.map((it) => fetchDetailWithCache(it.public_code)));
    renderCompareModalContent(modal, details);
  } catch (err) {
    modal.innerHTML = `
      <div class="compare-modal-head">
        <div class="detail-title">对比数据加载失败</div>
        <button type="button" class="drawer-close-btn" id="compare-close-x" aria-label="关闭对比">✕</button>
      </div>
      <div class="compare-modal-body" style="padding:24px">
        <p class="empty-state-desc">${escapeHtml(err.message || '请稍后再试')}</p>
      </div>
    `;
    modal.querySelector('#compare-close-x')?.addEventListener('click', closeCompareModal);
  }
}

function renderCompareModalContent(modal, details) {
  if (!details.length) {
    closeCompareModal();
    return;
  }

  const sameBiz = details.every((d) => d.biz_type === details[0].biz_type);
  const validPrices = details
    .map((d) => Number(d.price_num))
    .filter((n) => Number.isFinite(n) && n > 0);
  const minPrice = sameBiz && validPrices.length ? Math.min(...validPrices) : null;

  const pctList = details
    .map((d) => d.price_benchmark?.price_vs_community_pct)
    .filter((v) => v != null && Number.isFinite(Number(v)))
    .map((v) => Number(v));
  const bestPct = pctList.length ? Math.min(...pctList) : null;

  const sections = buildComparisonSections(details);
  const visibleSections = sections
    .map((sec) => ({
      title: sec.title,
      rows: onlyDiff ? sec.rows.filter((r) => rowHasDifference(r.values)) : sec.rows,
    }))
    .filter((sec) => sec.rows.length > 0);

  modal.innerHTML = `
    <div class="compare-modal-head">
      <div class="compare-head-left">
        <div class="detail-title">房源同屏对比（${details.length} 套）</div>
        <label class="compare-diff-toggle">
          <input type="checkbox" id="compare-diff-only-toggle" ${onlyDiff ? 'checked' : ''} />
          <span>仅看差异项</span>
        </label>
      </div>
      <button type="button" class="drawer-close-btn" id="compare-close-x" aria-label="关闭对比">✕</button>
    </div>

    <div class="compare-modal-body">
      <div class="compare-table-wrap">
        <table class="compare-table" aria-label="房源维度对比表">
          <thead>
            <tr>
              <th class="compare-dim-col">对比维度</th>
              ${details
                .map((d) => {
                  const isLowest = minPrice !== null && Number(d.price_num) === minPrice;
                  const pct = d.price_benchmark?.price_vs_community_pct;
                  const isBestVal = bestPct !== null && pct != null && Number(pct) === bestPct;
                  const coverUrl = d.cover_thumb_url || d.cover_large_url || '';
                  return `
                  <th class="compare-item-col" data-compare-col="${escapeHtml(d.public_code)}">
                    <div class="compare-col-card">
                      <button type="button" class="compare-col-remove" data-col-remove="${escapeHtml(d.public_code)}" title="移出对比" aria-label="移出对比">×</button>
                      <div class="compare-col-thumb">
                        ${
                          coverUrl
                            ? `<img src="${escapeHtml(coverUrl)}" alt="${escapeHtml(d.community_name)}" referrerpolicy="no-referrer" />`
                            : '<div class="thumb-placeholder"><span>暂无封面</span></div>'
                        }
                      </div>
                      <div class="compare-col-name" title="${escapeHtml(d.community_name)}">${escapeHtml(d.community_name)}</div>
                      <div class="compare-col-layout">${escapeHtml([d.layout_text, d.area_sqm ? `${d.area_sqm}㎡` : null].filter(Boolean).join(' · ') || '--')}</div>
                      <div class="compare-col-price">${escapeHtml(formatPrice(d.price_num, d.biz_type))}</div>
                      <div class="compare-col-badges">
                        ${isLowest ? '<span class="cmp-badge-good">最低价</span>' : ''}
                        ${isBestVal ? '<span class="cmp-badge-good">性价比最优</span>' : ''}
                      </div>
                      <div class="compare-col-code">${escapeHtml(d.public_code)}</div>
                      <button type="button" class="cp-back-btn compare-col-detail" data-col-detail="${escapeHtml(d.public_code)}">看详情</button>
                    </div>
                  </th>`;
                })
                .join('')}
            </tr>
          </thead>
          <tbody>
            ${
              visibleSections.length === 0
                ? `<tr><td colspan="${details.length + 1}" class="compare-no-diff">当前所选房源在所有展示维度下完全一致，取消勾选「仅看差异项」查看全部参数</td></tr>`
                : visibleSections
                    .map(
                      (sec) => `
                  <tr class="compare-group-row">
                    <th colspan="${details.length + 1}">${escapeHtml(sec.title)}</th>
                  </tr>
                  ${sec.rows
                    .map((row) => {
                      const diff = rowHasDifference(row.values);
                      return `
                      <tr class="compare-data-row ${diff ? 'is-diff' : ''}">
                        <th class="compare-dim-col">${escapeHtml(row.label)}</th>
                        ${row.values.map((val) => `<td>${escapeHtml(val)}</td>`).join('')}
                      </tr>`;
                    })
                    .join('')}`
                    )
                    .join('')
            }
          </tbody>
        </table>
      </div>
      <div id="compare-share-result" class="collection-banner ${lastShareInfo ? '' : 'is-hidden'}" style="margin: 12px 16px 0">
        ${
          lastShareInfo
            ? `<div style="min-width:0">
                <div class="collection-banner-title">对比清单短链已生成并复制</div>
                <div class="collection-banner-sub" style="word-break:break-all"><a href="${escapeHtml(lastShareInfo.url)}" id="compare-generated-share-link">${escapeHtml(lastShareInfo.url)}</a></div>
              </div>
              <button type="button" class="cp-back-btn" id="compare-recopy-btn">复制</button>`
            : ''
        }
      </div>
    </div>

    <div class="compare-modal-footer">
      <button type="button" class="secondary-btn" id="compare-modal-close-btn">关闭</button>
      <button type="button" class="primary-btn" id="compare-share-btn">🔗 一键生成对比清单短链</button>
    </div>
  `;

  modal.querySelector('#compare-close-x')?.addEventListener('click', closeCompareModal);
  modal.querySelector('#compare-modal-close-btn')?.addEventListener('click', closeCompareModal);

  modal.querySelector('#compare-diff-only-toggle')?.addEventListener('change', (e) => {
    onlyDiff = Boolean(e.target.checked);
    renderCompareModalContent(modal, details);
  });

  modal.querySelectorAll('[data-col-remove]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const code = btn.dataset.colRemove;
      if (!code) return;
      removeCompareItem(code);
      renderCompareTray();
      compareCallbacks.onCompareChange();
      const nextDetails = details.filter((d) => d.public_code !== code);
      if (nextDetails.length < 2) {
        closeCompareModal();
        showToast('对比房源不足 2 套，已关闭对比弹窗');
        return;
      }
      renderCompareModalContent(modal, nextDetails);
    });
  });

  modal.querySelectorAll('[data-col-detail]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const code = btn.dataset.colDetail;
      if (!code) return;
      closeCompareModal();
      compareCallbacks.onOpenDetail(code);
    });
  });

  modal.querySelector('#compare-recopy-btn')?.addEventListener('click', async () => {
    if (lastShareInfo?.url) {
      await copyTextToClipboard(lastShareInfo.url);
      showToast('对比清单短链已复制');
    }
  });

  const shareBtn = modal.querySelector('#compare-share-btn');
  shareBtn?.addEventListener('click', async () => {
    shareBtn.disabled = true;
    shareBtn.textContent = '生成中...';
    try {
      const codes = details.map((d) => d.public_code);
      const biz = sameBiz ? details[0].biz_type : state.bizType;
      const res = await createCollection({
        kind: 'client_wishlist',
        title: `房源同屏对比清单 (${codes.length}套)`,
        subtitle: details.map((d) => d.community_name).join(' vs '),
        default_biz: biz,
        config: {
          zoom: state.zoom,
          center: state.center,
          filters: buildCleanFiltersPayload(),
        },
        pinned_codes: codes,
      });
      const url = `${window.location.origin}/s/${res.short_id}`;
      lastShareInfo = { shortId: res.short_id, url };
      await copyTextToClipboard(url);
      renderCompareModalContent(modal, details);
      showToast(`对比清单短链 /s/${res.short_id} 已复制`);
    } catch (err) {
      showToast(`生成短链失败: ${err.message}`);
      shareBtn.disabled = false;
      shareBtn.textContent = '🔗 一键生成对比清单短链';
    }
  });
}
