import { debounce, fetchSuggest } from './api.js';
import { getSubwayLineColor } from './map_engine.js';
import {
  clearSearchHistory,
  countFilterDimensions,
  escapeHtml,
  pushSearchHistory,
  resetAllFilters,
  state,
} from './state.js';

let openPanel = null;
let uiCallbacks = {
  onBizTypeChange: () => {},
  onFiltersChange: () => {},
  onSearchSelect: () => {},
  onLandmarkRadiusChange: () => {},
  onLandmarkClear: () => {},
  onSubwayOpenToggle: () => {},
  onSubwayLineSelect: () => {},
  onSubwayRadiusChange: () => {},
  onSubwayExit: () => {},
  onDrawToggle: () => {},
  onDrawRedraw: () => {},
  onDrawExit: () => {},
  onOpenWishlist: () => {},
};

const QUICK_CHIPS_BY_BIZ = {
  rental: [
    { type: 'vision', key: 'has_balcony', label: '带阳台' },
    { type: 'toilet', value: 'sitting', label: '坐便器' },
    { type: 'vision', key: 'has_bright_bathroom', label: '明卫' },
    { type: 'vision', key: 'has_wet_dry_separation', label: '干湿分离' },
    { type: 'vision', key: 'has_floor_to_ceiling_window', label: '落地窗' },
    { type: 'vision', key: 'has_washing_machine', label: '带洗衣机' },
    { type: 'vision', key: 'has_fridge', label: '带冰箱' },
    { type: 'excludeFloor', value: '不看顶层', band: '顶层', label: '不看顶层' },
    { type: 'excludeFloor', value: '不看地下室', band: '地下室', label: '不看地下室' },
    { type: 'vision', key: 'exclude_fake_plan', label: '过滤假户型图' },
  ],
  sale: [
    { type: 'vision', key: 'has_garden', label: '带花园' },
    { type: 'vision', key: 'has_terrace', label: '带露台' },
    { type: 'vision', key: 'has_study', label: '独立书房' },
    { type: 'vision', key: 'has_walk_in_closet', label: '衣帽间' },
    { type: 'vision', key: 'has_open_kitchen', label: '开放厨房' },
    { type: 'vision', key: 'is_duplex', label: '复式' },
    { type: 'vision', key: 'has_bright_bathroom', label: '明卫' },
    { type: 'excludeFloor', value: '不看顶层', band: '顶层', label: '不看顶层' },
    { type: 'vision', key: 'exclude_fake_plan', label: '过滤假户型图' },
  ],
};

function isChipActive(chip) {
  if (chip.type === 'vision') return state.filters[chip.key] === true;
  if (chip.type === 'toilet') return state.filters.toilet_type === chip.value;
  if (chip.type === 'excludeFloor') return state.filters.exclude_floor_bands.includes(chip.band);
  return false;
}

function toggleQuickChip(chip) {
  if (chip.type === 'vision') {
    state.filters[chip.key] = !state.filters[chip.key];
  } else if (chip.type === 'toilet') {
    state.filters.toilet_type = state.filters.toilet_type === chip.value ? null : chip.value;
  } else if (chip.type === 'excludeFloor') {
    const idx = state.filters.exclude_floor_bands.indexOf(chip.band);
    if (idx >= 0) {
      state.filters.exclude_floor_bands.splice(idx, 1);
    } else {
      state.filters.exclude_floor_bands.push(chip.band);
    }
  }
  syncFilterUI();
  uiCallbacks.onFiltersChange();
}

export function initFiltersUI(cb) {
  uiCallbacks = { ...uiCallbacks, ...(cb || {}) };

  // Biz type toggle
  document.querySelectorAll('.biz-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const nextBiz = btn.dataset.biz;
      if (!nextBiz || nextBiz === state.bizType) return;
      state.bizType = nextBiz;
      // Clear incompatible scale filters when switching between rent & sale
      state.filters.price_min = null;
      state.filters.price_max = null;
      state.filters.area_min = null;
      state.filters.area_max = null;
      if (nextBiz === 'sale') {
        state.filters.rent_mode = null;
        state.filters.is_trusteeship = null;
        state.filters.fitment = null;
        state.filters.toilet_type = null;
      }
      closePopover();
      syncFilterUI();
      uiCallbacks.onBizTypeChange(nextBiz);
    });
  });

  // Popover triggers (PC + mobile)
  document.querySelectorAll('[data-panel]').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const panel = btn.dataset.panel;
      if (openPanel === panel) {
        closePopover();
      } else {
        openPopoverFor(panel, btn);
      }
    });
  });

  // Reset buttons
  const doReset = () => {
    resetAllFilters();
    closePopover();
    syncFilterUI();
    uiCallbacks.onFiltersChange();
  };
  document.getElementById('reset-filters-btn')?.addEventListener('click', doReset);
  document.getElementById('m-reset-btn')?.addEventListener('click', doReset);

  // Outside click closes popovers & search dropdown
  document.addEventListener('click', (e) => {
    const pop = document.getElementById('filter-popover');
    if (pop && !pop.classList.contains('is-hidden')) {
      if (!pop.contains(e.target) && !e.target.closest('[data-panel]')) {
        closePopover();
      }
    }
    const sw = document.getElementById('search-wrap');
    const dd = document.getElementById('search-dropdown');
    if (sw && dd && !sw.contains(e.target)) {
      dd.classList.add('is-hidden');
    }
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      closePopover();
      document.getElementById('search-dropdown')?.classList.add('is-hidden');
    }
  });

  setupSearchBox();
  setupLandmarkControls();
  setupSubwayControls();
  setupDrawControls();
  document.getElementById('wishlist-btn')?.addEventListener('click', () => {
    uiCallbacks.onOpenWishlist();
  });

  syncFilterUI();
}

export function syncFilterUI() {
  // Biz buttons
  document.querySelectorAll('.biz-btn').forEach((btn) => {
    const active = btn.dataset.biz === state.bizType;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-selected', active ? 'true' : 'false');
  });

  // Quick vision bars (PC + Mobile)
  renderQuickChipsBars();

  // Trigger highlights & badges
  const { total, visionCount, moreCount } = countFilterDimensions();
  const hasPrice = state.filters.price_min != null || state.filters.price_max != null;
  const hasBed =
    state.filters.bedrooms.length > 0 ||
    Boolean(state.filters.rent_mode) ||
    state.filters.is_trusteeship === true;
  const hasArea = state.filters.area_min != null || state.filters.area_max != null;

  document.getElementById('trigger-price')?.classList.toggle('has-value', hasPrice);
  document.getElementById('trigger-bedrooms')?.classList.toggle('has-value', hasBed);
  document.getElementById('trigger-area')?.classList.toggle('has-value', hasArea);
  document.getElementById('trigger-vision')?.classList.toggle('has-value', visionCount > 0);
  document.getElementById('trigger-more')?.classList.toggle('has-value', moreCount > 0);

  document.getElementById('m-trigger-price')?.classList.toggle('is-active', hasPrice);
  document.getElementById('m-trigger-bedrooms')?.classList.toggle('is-active', hasBed);
  document.getElementById('m-trigger-area')?.classList.toggle('is-active', hasArea);
  document.getElementById('m-trigger-more')?.classList.toggle('is-active', moreCount > 0);

  const vBadge = document.getElementById('vision-count-badge');
  if (vBadge) {
    vBadge.textContent = String(visionCount);
    vBadge.classList.toggle('is-hidden', visionCount === 0);
  }
  const mBadge = document.getElementById('more-count-badge');
  if (mBadge) {
    mBadge.textContent = String(moreCount);
    mBadge.classList.toggle('is-hidden', moreCount === 0);
  }

  const resetBtn = document.getElementById('reset-filters-btn');
  const totalBadge = document.getElementById('total-filter-badge');
  if (resetBtn && totalBadge) {
    totalBadge.textContent = String(total);
    resetBtn.classList.toggle('is-hidden', total === 0);
  }
  const mReset = document.getElementById('m-reset-btn');
  if (mReset) {
    mReset.textContent = total > 0 ? `重置(${total})` : '重置';
    mReset.classList.toggle('is-hidden', total === 0);
  }

  syncWishlistBadge();
  syncToolButtons();
}

export function syncWishlistBadge() {
  const badge = document.getElementById('wishlist-count-badge');
  if (!badge) return;
  const n = state.wishlist.length;
  badge.textContent = String(n);
  badge.classList.toggle('is-hidden', n === 0);
}

export function syncToolButtons() {
  const subwayActive = state.subway.open || Boolean(state.subway.lineId);
  document.getElementById('subway-tool-btn')?.classList.toggle('is-active', subwayActive);
  document.getElementById('m-subway-btn')?.classList.toggle('is-active', subwayActive);

  const drawActive = state.drawMode !== 'idle';
  document.getElementById('draw-tool-btn')?.classList.toggle('is-active', drawActive);
  document.getElementById('m-draw-btn')?.classList.toggle('is-active', drawActive);
}

function renderQuickChipsBars() {
  const chips = QUICK_CHIPS_BY_BIZ[state.bizType] || QUICK_CHIPS_BY_BIZ.rental;
  const pcBar = document.getElementById('quick-chips-bar');
  if (pcBar) {
    pcBar.innerHTML = `<span class="quick-chip-label">✨ AI 精筛</span>`;
    for (const chip of chips) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'quick-chip';
      if (chip.type === 'excludeFloor') btn.classList.add('is-exclude');
      if (isChipActive(chip)) btn.classList.add('is-active');
      btn.textContent = chip.label;
      btn.dataset.filterChip = chip.key || chip.value;
      btn.addEventListener('click', () => toggleQuickChip(chip));
      pcBar.appendChild(btn);
    }
  }

  const mBar = document.getElementById('mobile-quick-vision-pills');
  if (mBar) {
    mBar.innerHTML = '';
    for (const chip of chips.slice(0, 6)) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'm-pill is-vision';
      if (isChipActive(chip)) btn.classList.add('is-active');
      btn.textContent = chip.label;
      btn.dataset.filterChip = chip.key || chip.value;
      btn.addEventListener('click', () => toggleQuickChip(chip));
      mBar.appendChild(btn);
    }
  }
}

function closePopover() {
  openPanel = null;
  const pop = document.getElementById('filter-popover');
  pop?.classList.add('is-hidden');
  document.getElementById('filter-backdrop')?.classList.add('is-hidden');
  document.querySelectorAll('[data-panel]').forEach((b) => {
    b.classList.remove('is-open');
    b.setAttribute('aria-expanded', 'false');
  });
}

function openPopoverFor(panel, triggerEl) {
  openPanel = panel;
  document.getElementById('search-input')?.blur();
  document.getElementById('search-dropdown')?.classList.add('is-hidden');
  document.querySelectorAll('[data-panel]').forEach((b) => {
    const open = b.dataset.panel === panel;
    b.classList.toggle('is-open', open);
    b.setAttribute('aria-expanded', String(open));
    b.setAttribute('aria-controls', 'filter-popover');
  });
  const pop = document.getElementById('filter-popover');
  if (!pop) return;

  if (window.innerWidth >= 900 && triggerEl) {
    const rect = triggerEl.getBoundingClientRect();
    const left = Math.max(16, Math.min(window.innerWidth - 516, rect.left));
    pop.style.left = `${left}px`;
  } else {
    pop.style.left = '';
  }

  renderPopoverContent(pop, panel);
  pop.classList.remove('is-hidden');
  if (window.innerWidth < 900) {
    document.getElementById('filter-backdrop')?.classList.remove('is-hidden');
    pop.focus({ preventScroll: true });
  }
}

function renderPopoverContent(pop, panel) {
  const dict = state.initData?.filters?.[state.bizType] || {};
  const f = state.filters;

  if (panel === 'price') {
    const unit = state.bizType === 'sale' ? '万' : '元/月';
    const bands = dict.price_bands || [];
    pop.innerHTML = `
      <div class="popover-section">
        <div class="popover-title"><span>${state.bizType === 'sale' ? '总价预算' : '月租预算'}</span><span>单位: ${unit}</span></div>
        <div class="chip-grid" id="pop-price-bands"></div>
        <div class="custom-range-row">
          <input type="number" class="range-input" id="custom-price-min" placeholder="最低" value="${f.price_min ?? ''}" />
          <span>—</span>
          <input type="number" class="range-input" id="custom-price-max" placeholder="最高" value="${f.price_max ?? ''}" />
          <button type="button" class="apply-range-btn" id="apply-price-btn">应用</button>
        </div>
      </div>
      <div class="popover-footer">
        <button type="button" class="popover-close-btn" id="pop-done-btn">完成</button>
      </div>
    `;
    const grid = pop.querySelector('#pop-price-bands');
    for (const band of bands) {
      const isAct = f.price_min === band.min && f.price_max === band.max;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `choice-chip ${isAct ? 'is-active' : ''}`;
      btn.textContent = band.label;
      btn.addEventListener('click', () => {
        if (isAct) {
          f.price_min = null;
          f.price_max = null;
        } else {
          f.price_min = band.min;
          f.price_max = band.max;
        }
        syncFilterUI();
        renderPopoverContent(pop, 'price');
        uiCallbacks.onFiltersChange();
      });
      grid.appendChild(btn);
    }
    pop.querySelector('#apply-price-btn')?.addEventListener('click', () => {
      const minV = pop.querySelector('#custom-price-min').value.trim();
      const maxV = pop.querySelector('#custom-price-max').value.trim();
      f.price_min = minV === '' ? null : Number(minV);
      f.price_max = maxV === '' ? null : Number(maxV);
      syncFilterUI();
      closePopover();
      uiCallbacks.onFiltersChange();
    });
  } else if (panel === 'bedrooms') {
    const beds = dict.bedrooms || [];
    pop.innerHTML = `
      <div class="popover-section">
        <div class="popover-title"><span>居室（可多选）</span></div>
        <div class="chip-grid" id="pop-bedrooms-grid"></div>
      </div>
      ${
        state.bizType === 'rental'
          ? `<div class="popover-section">
              <div class="popover-title"><span>租赁方式与产品</span></div>
              <div class="chip-grid" id="pop-rentmode-grid"></div>
            </div>`
          : ''
      }
      <div class="popover-footer">
        <button type="button" class="popover-close-btn" id="pop-done-btn">完成</button>
      </div>
    `;
    const bedGrid = pop.querySelector('#pop-bedrooms-grid');
    for (const b of beds) {
      const isAct = f.bedrooms.includes(b.value);
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `choice-chip ${isAct ? 'is-active' : ''}`;
      btn.textContent = b.label;
      btn.addEventListener('click', () => {
        const idx = f.bedrooms.indexOf(b.value);
        if (idx >= 0) f.bedrooms.splice(idx, 1);
        else f.bedrooms.push(b.value);
        syncFilterUI();
        renderPopoverContent(pop, 'bedrooms');
        uiCallbacks.onFiltersChange();
      });
      bedGrid.appendChild(btn);
    }
    if (state.bizType === 'rental') {
      const rmGrid = pop.querySelector('#pop-rentmode-grid');
      for (const rm of dict.rent_modes || ['整租', '合租']) {
        const isAct = f.rent_mode === rm;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = `choice-chip ${isAct ? 'is-active' : ''}`;
        btn.textContent = rm;
        btn.addEventListener('click', () => {
          f.rent_mode = isAct ? null : rm;
          syncFilterUI();
          renderPopoverContent(pop, 'bedrooms');
          uiCallbacks.onFiltersChange();
        });
        rmGrid.appendChild(btn);
      }
      const trustBtn = document.createElement('button');
      trustBtn.type = 'button';
      trustBtn.className = `choice-chip ${f.is_trusteeship === true ? 'is-active' : ''}`;
      trustBtn.textContent = '省心租';
      trustBtn.addEventListener('click', () => {
        f.is_trusteeship = f.is_trusteeship === true ? null : true;
        syncFilterUI();
        renderPopoverContent(pop, 'bedrooms');
        uiCallbacks.onFiltersChange();
      });
      rmGrid.appendChild(trustBtn);
    }
  } else if (panel === 'area') {
    const bands = dict.area_bands || [];
    pop.innerHTML = `
      <div class="popover-section">
        <div class="popover-title"><span>建筑面积</span><span>单位: ㎡</span></div>
        <div class="chip-grid" id="pop-area-bands"></div>
        <div class="custom-range-row">
          <input type="number" class="range-input" id="custom-area-min" placeholder="最小㎡" value="${f.area_min ?? ''}" />
          <span>—</span>
          <input type="number" class="range-input" id="custom-area-max" placeholder="最大㎡" value="${f.area_max ?? ''}" />
          <button type="button" class="apply-range-btn" id="apply-area-btn">应用</button>
        </div>
      </div>
      <div class="popover-footer">
        <button type="button" class="popover-close-btn" id="pop-done-btn">完成</button>
      </div>
    `;
    const grid = pop.querySelector('#pop-area-bands');
    for (const band of bands) {
      const isAct = f.area_min === band.min && f.area_max === band.max;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `choice-chip ${isAct ? 'is-active' : ''}`;
      btn.textContent = band.label;
      btn.addEventListener('click', () => {
        if (isAct) {
          f.area_min = null;
          f.area_max = null;
        } else {
          f.area_min = band.min;
          f.area_max = band.max;
        }
        syncFilterUI();
        renderPopoverContent(pop, 'area');
        uiCallbacks.onFiltersChange();
      });
      grid.appendChild(btn);
    }
    pop.querySelector('#apply-area-btn')?.addEventListener('click', () => {
      const minV = pop.querySelector('#custom-area-min').value.trim();
      const maxV = pop.querySelector('#custom-area-max').value.trim();
      f.area_min = minV === '' ? null : Number(minV);
      f.area_max = maxV === '' ? null : Number(maxV);
      syncFilterUI();
      closePopover();
      uiCallbacks.onFiltersChange();
    });
  } else if (panel === 'vision') {
    const tags = dict.vision_tags || [];
    pop.innerHTML = `
      <div class="popover-section">
        <div class="popover-title"><span>✨ AI 实勘视觉精筛（即点即生效）</span></div>
        <div class="chip-grid" id="pop-vision-grid"></div>
      </div>
      <div class="popover-section">
        <div class="popover-title"><span>户型图可信度过滤</span></div>
        <div class="chip-grid" id="pop-fakeplan-grid"></div>
      </div>
      <div class="popover-footer">
        <button type="button" class="popover-close-btn" id="pop-done-btn">完成</button>
      </div>
    `;
    const vGrid = pop.querySelector('#pop-vision-grid');
    if (state.bizType === 'rental') {
      const ttBtn = document.createElement('button');
      ttBtn.type = 'button';
      ttBtn.className = `choice-chip is-vision ${f.toilet_type === 'sitting' ? 'is-active' : ''}`;
      ttBtn.textContent = '坐便器';
      ttBtn.addEventListener('click', () => {
        f.toilet_type = f.toilet_type === 'sitting' ? null : 'sitting';
        syncFilterUI();
        renderPopoverContent(pop, 'vision');
        uiCallbacks.onFiltersChange();
      });
      vGrid.appendChild(ttBtn);
    }
    for (const tag of tags) {
      const isAct = f[tag.key] === true;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `choice-chip is-vision ${isAct ? 'is-active' : ''}`;
      btn.textContent = tag.label;
      btn.addEventListener('click', () => {
        f[tag.key] = !isAct;
        syncFilterUI();
        renderPopoverContent(pop, 'vision');
        uiCallbacks.onFiltersChange();
      });
      vGrid.appendChild(btn);
    }
    const fpGrid = pop.querySelector('#pop-fakeplan-grid');
    const fpBtn = document.createElement('button');
    fpBtn.type = 'button';
    fpBtn.className = `choice-chip is-vision ${f.exclude_fake_plan ? 'is-active' : ''}`;
    fpBtn.textContent = '过滤假户型图（仅看实测真实户型图）';
    fpBtn.addEventListener('click', () => {
      f.exclude_fake_plan = !f.exclude_fake_plan;
      syncFilterUI();
      renderPopoverContent(pop, 'vision');
      uiCallbacks.onFiltersChange();
    });
    fpGrid.appendChild(fpBtn);
  } else if (panel === 'more') {
    const exOptions = dict.exclude_floor_bands || [
      { key: '一层', label: '不看一层' },
      { key: '顶层', label: '不看顶层' },
      { key: '地下室', label: '不看地下室' },
    ];
    const orientations = dict.orientations || ['南', '东南', '东', '西南', '西', '北'];
    const fitments = dict.fitments || [];
    pop.innerHTML = `
      <div class="popover-section">
        <div class="popover-title"><span>楼层避坑排除（可多选）</span></div>
        <div class="chip-grid" id="pop-exfloor-grid"></div>
      </div>
      <div class="popover-section">
        <div class="popover-title"><span>指定楼层段</span></div>
        <div class="chip-grid" id="pop-floor-grid"></div>
      </div>
      <div class="popover-section">
        <div class="popover-title"><span>朝向</span></div>
        <div class="chip-grid" id="pop-orient-grid"></div>
      </div>
      <div class="popover-section">
        <div class="popover-title"><span>电梯与配置</span></div>
        <div class="chip-grid" id="pop-misc-grid"></div>
      </div>
      ${
        fitments.length
          ? `<div class="popover-section">
              <div class="popover-title"><span>装修</span></div>
              <div class="chip-grid" id="pop-fitment-grid"></div>
            </div>`
          : ''
      }
      <div class="popover-footer">
        <button type="button" class="popover-close-btn" id="pop-done-btn">完成</button>
      </div>
    `;

    const exGrid = pop.querySelector('#pop-exfloor-grid');
    for (const opt of exOptions) {
      const isAct = f.exclude_floor_bands.includes(opt.key);
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `choice-chip is-exclude ${isAct ? 'is-active' : ''}`;
      btn.textContent = opt.label;
      btn.addEventListener('click', () => {
        const idx = f.exclude_floor_bands.indexOf(opt.key);
        if (idx >= 0) f.exclude_floor_bands.splice(idx, 1);
        else f.exclude_floor_bands.push(opt.key);
        syncFilterUI();
        renderPopoverContent(pop, 'more');
        uiCallbacks.onFiltersChange();
      });
      exGrid.appendChild(btn);
    }

    const flGrid = pop.querySelector('#pop-floor-grid');
    for (const fl of dict.floor_bands || ['低楼层', '中楼层', '高楼层']) {
      const isAct = f.floor_band === fl;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `choice-chip ${isAct ? 'is-active' : ''}`;
      btn.textContent = fl;
      btn.addEventListener('click', () => {
        f.floor_band = isAct ? null : fl;
        syncFilterUI();
        renderPopoverContent(pop, 'more');
        uiCallbacks.onFiltersChange();
      });
      flGrid.appendChild(btn);
    }

    const orGrid = pop.querySelector('#pop-orient-grid');
    for (const ori of orientations) {
      const isAct = f.orientation === ori;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `choice-chip ${isAct ? 'is-active' : ''}`;
      btn.textContent = ori;
      btn.addEventListener('click', () => {
        f.orientation = isAct ? null : ori;
        syncFilterUI();
        renderPopoverContent(pop, 'more');
        uiCallbacks.onFiltersChange();
      });
      orGrid.appendChild(btn);
    }

    const miscGrid = pop.querySelector('#pop-misc-grid');
    for (const [val, label] of [
      [true, '有电梯'],
      [false, '无电梯'],
    ]) {
      const isAct = f.has_elevator === val;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `choice-chip ${isAct ? 'is-active' : ''}`;
      btn.textContent = label;
      btn.addEventListener('click', () => {
        f.has_elevator = isAct ? null : val;
        syncFilterUI();
        renderPopoverContent(pop, 'more');
        uiCallbacks.onFiltersChange();
      });
      miscGrid.appendChild(btn);
    }
    if (state.bizType === 'rental') {
      for (const opt of dict.toilet_type || [
        { key: 'sitting', label: '坐便器' },
        { key: 'squat', label: '蹲便器' },
      ]) {
        const isAct = f.toilet_type === opt.key;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = `choice-chip is-vision ${isAct ? 'is-active' : ''}`;
        btn.textContent = opt.label;
        btn.addEventListener('click', () => {
          f.toilet_type = isAct ? null : opt.key;
          syncFilterUI();
          renderPopoverContent(pop, 'more');
          uiCallbacks.onFiltersChange();
        });
        miscGrid.appendChild(btn);
      }
    }
    // Include quick vision checkboxes in mobile "更多" as well
    const fpBtn = document.createElement('button');
    fpBtn.type = 'button';
    fpBtn.className = `choice-chip is-vision ${f.exclude_fake_plan ? 'is-active' : ''}`;
    fpBtn.textContent = '过滤假户型图';
    fpBtn.addEventListener('click', () => {
      f.exclude_fake_plan = !f.exclude_fake_plan;
      syncFilterUI();
      renderPopoverContent(pop, 'more');
      uiCallbacks.onFiltersChange();
    });
    miscGrid.appendChild(fpBtn);

    if (fitments.length) {
      const fitGrid = pop.querySelector('#pop-fitment-grid');
      for (const fit of fitments) {
        const isAct = f.fitment === fit;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = `choice-chip ${isAct ? 'is-active' : ''}`;
        btn.textContent = fit;
        btn.addEventListener('click', () => {
          f.fitment = isAct ? null : fit;
          syncFilterUI();
          renderPopoverContent(pop, 'more');
          uiCallbacks.onFiltersChange();
        });
        fitGrid.appendChild(btn);
      }
    }
  }

  pop.querySelector('#pop-done-btn')?.addEventListener('click', closePopover);
}

// ==================== Search Box & Suggest ====================
function setupSearchBox() {
  const input = document.getElementById('search-input');
  const clearBtn = document.getElementById('search-clear');
  const dropdown = document.getElementById('search-dropdown');
  if (!input || !dropdown) return;

  const typeLabel = {
    community: '小区',
    subway_station: '地铁站',
    bizcircle: '商圈',
    district: '行政区',
    poi: '地标',
  };

  function renderItems(items, isHistory) {
    if (!items.length) {
      dropdown.innerHTML = `<div class="suggest-section-title"><span>${
        isHistory ? '暂无搜索历史，试试搜“牛市口”或“翡翠”' : '未找到匹配地点'
      }</span></div>`;
      dropdown.classList.remove('is-hidden');
      return;
    }

    dropdown.innerHTML = isHistory
      ? `<div class="suggest-section-title"><span>最近搜索</span><button type="button" class="suggest-clear-history" id="clear-hist-btn">清空</button></div>`
      : `<div class="suggest-section-title"><span>推荐地点</span></div>`;

    dropdown.querySelector('#clear-hist-btn')?.addEventListener('click', (e) => {
      e.stopPropagation();
      clearSearchHistory();
      renderItems([], true);
    });

    for (const item of items) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'suggest-item';
      const countText = item.listing_count > 0 ? ` · ${item.listing_count}套` : '';
      btn.innerHTML = `
        <div class="suggest-main">
          <span class="suggest-title">${escapeHtml(item.title)}</span>
          <span class="suggest-sub">${escapeHtml(item.subtitle || item.district_name || '')}${countText}</span>
        </div>
        <span class="suggest-type-tag">${typeLabel[item.item_type] || '地点'}</span>
      `;
      btn.addEventListener('click', () => {
        input.value = item.title;
        clearBtn?.classList.remove('is-hidden');
        dropdown.classList.add('is-hidden');
        input.blur();
        pushSearchHistory(item);
        uiCallbacks.onSearchSelect(item);
      });
      dropdown.appendChild(btn);
    }
    dropdown.classList.remove('is-hidden');
  }

  const doSuggest = debounce(async (q) => {
    try {
      const data = await fetchSuggest(q, state.bizType, 10);
      if (document.activeElement === input && input.value.trim() === q) {
        renderItems(data?.items || [], false);
      }
    } catch (err) {
      if (err.name !== 'AbortError' && document.activeElement === input && input.value.trim() === q) {
        renderItems([], false);
      }
    }
  }, 180);

  input.addEventListener('focus', () => {
    const q = input.value.trim();
    if (!q) {
      renderItems(state.searchHistory, true);
    } else {
      doSuggest(q);
    }
  });

  input.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' || event.isComposing) return;
    event.preventDefault();
    const first = dropdown.querySelector('.suggest-item');
    if (first && !dropdown.classList.contains('is-hidden')) first.click();
  });

  input.addEventListener('input', () => {
    const q = input.value.trim();
    clearBtn?.classList.toggle('is-hidden', !q);
    if (!q) {
      renderItems(state.searchHistory, true);
      return;
    }
    doSuggest(q);
  });

  clearBtn?.addEventListener('click', () => {
    input.value = '';
    clearBtn.classList.add('is-hidden');
    renderItems(state.searchHistory, true);
    input.focus();
  });
}

// ==================== Landmark Radius Bar ====================
function setupLandmarkControls() {
  document.getElementById('landmark-radius-group')?.addEventListener('click', (e) => {
    const btn = e.target.closest('.radius-pill');
    if (!btn) return;
    const radius = Number(btn.dataset.radius);
    if (!Number.isFinite(radius)) return;
    updateLandmarkBar({ ...state.circle, radius_m: radius });
    uiCallbacks.onLandmarkRadiusChange(radius);
  });

  document.getElementById('landmark-clear-btn')?.addEventListener('click', () => {
    const searchInput = document.getElementById('search-input');
    const searchClear = document.getElementById('search-clear');
    if (searchInput) searchInput.value = '';
    if (searchClear) searchClear.classList.add('is-hidden');
    updateLandmarkBar(null);
    uiCallbacks.onLandmarkClear();
  });
}

export function updateLandmarkBar(circle) {
  const bar = document.getElementById('landmark-bar');
  const nameEl = document.getElementById('landmark-name');
  if (!bar || !nameEl) return;
  if (!circle) {
    bar.classList.add('is-hidden');
    return;
  }
  nameEl.textContent = `${circle.title || '地标'}周边`;
  bar.querySelectorAll('.radius-pill').forEach((p) => {
    p.classList.toggle('is-active', Number(p.dataset.radius) === circle.radius_m);
  });
  bar.classList.remove('is-hidden');
}

// ==================== Subway Finder Panel ====================
function setupSubwayControls() {
  const toggleSubway = () => uiCallbacks.onSubwayOpenToggle();
  document.getElementById('subway-tool-btn')?.addEventListener('click', toggleSubway);
  document.getElementById('m-subway-btn')?.addEventListener('click', toggleSubway);
  document.getElementById('subway-exit-btn')?.addEventListener('click', () => {
    uiCallbacks.onSubwayExit();
  });

  document.getElementById('subway-radius-group')?.addEventListener('click', (e) => {
    const btn = e.target.closest('.radius-pill');
    if (!btn) return;
    const r = Number(btn.dataset.radius);
    if (!Number.isFinite(r)) return;
    state.subway.maxDistanceM = r;
    syncSubwayPanelUI();
    uiCallbacks.onSubwayRadiusChange(r);
  });
}

export function syncSubwayPanelUI() {
  const panel = document.getElementById('subway-panel');
  const listEl = document.getElementById('subway-lines-list');
  const hintEl = document.getElementById('subway-station-hint');
  if (!panel || !listEl) return;

  syncToolButtons();
  if (!state.subway.open) {
    panel.classList.add('is-hidden');
    return;
  }
  panel.classList.remove('is-hidden');

  panel.querySelectorAll('#subway-radius-group .radius-pill').forEach((p) => {
    p.classList.toggle('is-active', Number(p.dataset.radius) === state.subway.maxDistanceM);
  });

  const lines = state.initData?.subway_lines || [];
  listEl.innerHTML = '';
  for (const line of lines) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `subway-line-pill ${state.subway.lineId === line.line_id ? 'is-active' : ''}`;
    btn.dataset.lineId = line.line_id;
    const color = getSubwayLineColor(line.name);
    btn.innerHTML = `<span class="line-swatch" style="background:${color}"></span><span>${escapeHtml(line.name)}</span>`;
    btn.addEventListener('click', () => {
      uiCallbacks.onSubwayLineSelect(line);
    });
    listEl.appendChild(btn);
  }

  if (hintEl) {
    if (state.subway.stationName) {
      hintEl.textContent = `已选站点：${state.subway.lineName} · ${state.subway.stationName}（步行 ${state.subway.maxDistanceM}m 内）`;
      hintEl.classList.remove('is-hidden');
    } else if (state.subway.lineName) {
      hintEl.textContent = `已高亮「${state.subway.lineName}」，点击地图站点气泡可精准筛选站口房源`;
      hintEl.classList.remove('is-hidden');
    } else {
      hintEl.classList.add('is-hidden');
    }
  }
}

// ==================== Draw Controls ====================
function setupDrawControls() {
  const toggleDraw = () => uiCallbacks.onDrawToggle();
  document.getElementById('draw-tool-btn')?.addEventListener('click', toggleDraw);
  document.getElementById('m-draw-btn')?.addEventListener('click', toggleDraw);
  document.getElementById('draw-redraw-btn')?.addEventListener('click', () => {
    uiCallbacks.onDrawRedraw();
  });
  document.getElementById('draw-exit-btn')?.addEventListener('click', () => {
    uiCallbacks.onDrawExit();
  });
}

export function syncDrawBarUI({ communityCount = 0, listingCount = 0 } = {}) {
  const bar = document.getElementById('draw-bar');
  const txt = document.getElementById('draw-bar-text');
  const redrawBtn = document.getElementById('draw-redraw-btn');
  if (!bar || !txt || !redrawBtn) return;

  syncToolButtons();
  if (state.drawMode === 'idle') {
    bar.classList.add('is-hidden');
    return;
  }
  bar.classList.remove('is-hidden');
  if (state.drawMode === 'drawing') {
    txt.textContent = '按住拖动画出想找的区域';
    redrawBtn.classList.add('is-hidden');
  } else {
    txt.textContent = `已画圈筛选：圈内 ${communityCount} 个小区 · ${listingCount} 套房`;
    redrawBtn.classList.remove('is-hidden');
  }
}
