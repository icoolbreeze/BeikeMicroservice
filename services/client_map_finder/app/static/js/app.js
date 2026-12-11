import {
  abortListings,
  debounce,
  fetchBubbles,
  fetchCollection,
  fetchListings,
  fetchMapInit,
} from './api.js';
import {
  closeDetailDrawer,
  initDetailDrawer,
  openDetailDrawer,
  openWishlistDrawer,
  syncDetailActionStates,
} from './detail_drawer.js';
import { initCompareUI, renderCompareTray } from './compare_ui.js';
import {
  initFiltersUI,
  syncDrawBarUI,
  syncFilterUI,
  syncSubwayPanelUI,
  syncWishlistBadge,
  updateLandmarkBar,
} from './filters_ui.js';
import {
  closeListingsDrawer,
  initListDrawer,
  openListingsDrawer,
  renderListingsLoading,
  renderListingsState,
  syncCardActionStates,
  syncSortLabels,
} from './list_drawer.js';
import {
  applyTileConfig,
  enterFreehandDrawMode,
  exitFreehandDrawMode,
  fitSubwayLineBounds,
  initMapEngine,
  renderBubbles,
  renderDrawnPolygon,
  renderLandmarkCircle,
  renderSubwayOverlay,
  resetToChengduCenter,
  setMapView,
  syncSelectedCommunityBubble,
} from './map_engine.js';
import {
  buildCleanFiltersPayload,
  CHENGDU_CENTER,
  countFilterDimensions,
  DEFAULT_ZOOM,
  hasAnySpatialRestriction,
  resetAllFilters,
  showToast,
  state,
} from './state.js';

let listingsQuerySeq = 0;
let mapPreviewCommunityKey = null;

function buildSharedFilterScope() {
  const filters = buildCleanFiltersPayload();
  const isPolygon = state.drawMode === 'active' && state.polygon && state.polygon.length >= 3;
  return {
    biz_type: state.bizType,
    filters,
    district_id: state.selectedBizcircle?.district_id || state.selectedDistrict?.id || null,
    biz_circle: state.selectedBizcircle?.name || null,
    community_key: state.selectedCommunity || null,
    subway_line_id: state.subway.lineId || null,
    subway_station_id: state.subway.stationId || null,
    max_subway_distance_m:
      state.subway.lineId || state.subway.stationId ? state.subway.maxDistanceM || 1500 : 1500,
    circle: state.circle
      ? {
          lat: state.circle.lat,
          lng: state.circle.lng,
          radius_m: state.circle.radius_m,
        }
      : null,
    polygon: isPolygon ? state.polygon : null,
  };
}

function buildBubblesPayload() {
  const scope = buildSharedFilterScope();
  if (scope.community_key !== mapPreviewCommunityKey) mapPreviewCommunityKey = null;
  if (mapPreviewCommunityKey) scope.community_key = null;
  const zoom = scope.polygon ? Math.max(state.zoom, 16) : state.zoom;
  const payload = {
    ...scope,
    zoom,
  };
  if (zoom >= 14 && state.bounds && !scope.circle && !scope.polygon && !scope.subway_line_id && !scope.subway_station_id) {
    payload.bounds = state.bounds;
  }
  return payload;
}

function buildListingsPayload(page = 1) {
  const scope = buildSharedFilterScope();
  const payload = {
    ...scope,
    sort: state.sort,
    page,
    page_size: state.pageSize,
  };
  if (!hasAnySpatialRestriction() && state.zoom >= 16 && state.bounds) {
    payload.bounds = state.bounds;
  }
  return payload;
}

function syncLiveWindowState(err) {
  let banner = document.getElementById('live-window-banner');
  if (!banner) {
    const stage = document.getElementById('map-stage');
    if (stage) {
      banner = document.createElement('div');
      banner.id = 'live-window-banner';
      banner.className = 'tile-degraded-banner live-sleep-banner is-hidden';
      banner.setAttribute('role', 'status');
      banner.setAttribute('aria-live', 'polite');
      stage.appendChild(banner);
    }
  }
  if (!err) {
    state.liveStatusError = null;
    if (banner) banner.classList.add('is-hidden');
    return;
  }
  state.liveStatusError = {
    code: err.code || 'CRM_UPSTREAM_UNAVAILABLE',
    message: err.message || '实时服务暂不可用',
  };
  if (err.code === 'OUTSIDE_CRM_WINDOW') {
    state.bubbles = [];
    renderBubbles({ level: 'district', bubbles: [], hasFilterOrScope: true });
    if (banner) {
      banner.textContent =
        err.message ||
        '🌙 当前处于实时找房休眠时段；您仍可打开右上角「心愿单」查看已归档房源详情';
      banner.classList.remove('is-hidden');
    }
  } else if (banner) {
    banner.classList.add('is-hidden');
  }
}

async function refreshBubblesOnly() {
  const payload = buildBubblesPayload();
  const level = payload.zoom <= 13 ? 'district' : payload.zoom <= 15 ? 'bizcircle' : 'community';
  const coverage = document.getElementById('map-coverage-note');
  coverage?.classList.add('is-hidden');
  if (level !== state.bubblesLevel) {
    state.bubbles = [];
    renderBubbles({ level, bubbles: [], hasFilterOrScope: true });
  }
  try {
    const bData = await fetchBubbles(payload);
    syncLiveWindowState(null);
    state.bubblesLevel = bData.level;
    state.bubbles = bData.bubbles || [];
    coverage?.classList.toggle('is-hidden', !bData.partial_results || bData.level === 'district');
    const { total: fCount } = countFilterDimensions();
    renderBubbles({
      level: bData.level,
      bubbles: state.bubbles,
      hasFilterOrScope: fCount > 0 || hasAnySpatialRestriction(),
    });
    if (state.drawMode === 'active' && state.polygon) {
      renderDrawnPolygon({
        communityCount: state.bubbles.length,
        listingCount: bData.total_count ?? state.listingsTotal,
      });
      syncDrawBarUI({
        communityCount: state.bubbles.length,
        listingCount: bData.total_count ?? state.listingsTotal,
      });
    }
  } catch (err) {
    if (err.name !== 'AbortError') {
      if (
        err.code === 'OUTSIDE_CRM_WINDOW' ||
        err.code === 'CRM_AUTH_REQUIRED' ||
        err.code === 'CRM_UPSTREAM_RATE_LIMITED' ||
        (err.code === 'CRM_UPSTREAM_UNAVAILABLE' || err.code === 'PUBLICATION_UNAVAILABLE' || err.code === 'LIVE_MAP_DISABLED')
      ) {
        syncLiveWindowState(err);
        if (err.code !== 'OUTSIDE_CRM_WINDOW') {
          showToast(err.message);
        }
      } else {
        showToast(`地图气泡加载失败: ${err.message}`);
      }
    }
  }
}

async function refreshListingsOnly({ append = false, showSkeleton = true, page = null } = {}) {
  const seq = ++listingsQuerySeq;
  const targetPage = append ? page ?? state.page + 1 : 1;
  if (!append && showSkeleton) {
    renderListingsLoading();
  }
  state.loadingListings = true;
  try {
    const data = await fetchListings(buildListingsPayload(targetPage));
    if (seq !== listingsQuerySeq) return;
    syncLiveWindowState(null);
    state.page = targetPage;
    state.listingsTotal = data.total ?? 0;
    state.listingsInventory = data.total_scope === 'crm_inventory';
    state.listingsPartial = Boolean(data.partial_results);
    state.hasMore = Boolean(data.has_more);
    state.communityProfile = state.selectedCommunity ? data.community_profile || null : null;
    let newItems = data.items || [];
    if (append) {
      const displayed = new Set(state.listings.map((item) => item.public_code));
      newItems = newItems.filter((item) => !displayed.has(item.public_code));
      state.listings = state.listings.concat(newItems);
    } else {
      state.listings = newItems;
    }
    state.loadingListings = false;
    renderListingsState({ append, newItemsCount: newItems.length });

    if (state.drawMode === 'active' && state.polygon) {
      renderDrawnPolygon({
        communityCount: state.bubbles.length,
        listingCount: state.listingsTotal,
      });
      syncDrawBarUI({
        communityCount: state.bubbles.length,
        listingCount: state.listingsTotal,
      });
    }
  } catch (err) {
    if (seq !== listingsQuerySeq) return;
    state.loadingListings = false;
    if (err.name !== 'AbortError') {
      const isSleep = err.code === 'OUTSIDE_CRM_WINDOW';
      if (
        isSleep ||
        err.code === 'CRM_AUTH_REQUIRED' ||
        err.code === 'CRM_UPSTREAM_RATE_LIMITED' ||
        (err.code === 'CRM_UPSTREAM_UNAVAILABLE' || err.code === 'PUBLICATION_UNAVAILABLE' || err.code === 'LIVE_MAP_DISABLED')
      ) {
        syncLiveWindowState(err);
        if (!append) {
          state.listings = [];
          state.listingsTotal = 0;
          state.listingsInventory = false;
          state.hasMore = false;
        }
        if (!isSleep) {
          showToast(err.message);
        }
      } else {
        showToast(`房源加载失败: ${err.message}`);
      }
      if (!append) {
        renderListingsState({ append: false });
      }
    }
  }
}

async function refreshMapAndList({ refreshList = true } = {}) {
  const tasks = [refreshBubblesOnly()];
  if (refreshList) {
    tasks.push(refreshListingsOnly({ append: false, showSkeleton: true }));
  }
  await Promise.all(tasks);
}

function dismissListForMapExplore() {
  abortListings();
  listingsQuerySeq += 1;
  state.loadingListings = false;
  state.selectedCommunity = null;
  state.selectedCommunityName = null;
  state.communityProfile = null;
  if (state.listOpen) {
    closeListingsDrawer();
  }
  syncSelectedCommunityBubble();
}

function shouldRefreshOpenList() {
  const hasPinned =
    Array.isArray(state.collectionView?.pinned_listings) &&
    state.collectionView.pinned_listings.length > 0;
  return Boolean(state.listOpen && (state.selectedCommunity || hasPinned));
}

const debouncedViewportRefresh = debounce(() => {
  // Auto-clear deeper selected scopes and close community drawer when zooming out
  if (state.zoom <= 13) {
    state.selectedDistrict = null;
    state.selectedBizcircle = null;
    if (state.selectedCommunity || state.listOpen) {
      dismissListForMapExplore();
    }
  } else if (state.zoom <= 15) {
    if (state.selectedCommunity || state.listOpen) {
      dismissListForMapExplore();
    }
  }
  refreshBubblesOnly();
}, 300);

function clearNonSubwayScopesForSubway() {
  state.selectedDistrict = null;
  state.selectedBizcircle = null;
  dismissListForMapExplore();
  state.circle = null;
  updateLandmarkBar(null);
  renderLandmarkCircle(null);
  exitFreehandDrawMode({ clearPolygon: true });
  syncDrawBarUI();
}

function parseCollectionShortIdFromUrl() {
  const pathMatch = window.location.pathname.match(/^\/s\/([A-Za-z0-9_-]+)/);
  if (pathMatch) return pathMatch[1];
  const params = new URLSearchParams(window.location.search);
  const q = params.get('collection');
  return q ? q.trim() : null;
}

function resetAllSpatialScopes() {
  state.selectedDistrict = null;
  state.selectedBizcircle = null;
  dismissListForMapExplore();
  state.circle = null;
  updateLandmarkBar(null);
  renderLandmarkCircle(null);
  state.subway.open = false;
  state.subway.lineId = null;
  state.subway.lineName = null;
  state.subway.stationId = null;
  state.subway.stationName = null;
  state.subway.maxDistanceM = 1500;
  syncSubwayPanelUI();
  renderSubwayOverlay();
  exitFreehandDrawMode({ clearPolygon: true });
  syncDrawBarUI();
}

async function applyCollectionIfPresent(shortId) {
  if (!shortId) return false;
  try {
    const col = await fetchCollection(shortId);
    resetAllSpatialScopes();
    resetAllFilters();
    state.collectionView = col;
    if (col.default_biz === 'rental' || col.default_biz === 'sale') {
      state.bizType = col.default_biz;
    }

    const cfg = col.config || {};
    if (cfg.filters && typeof cfg.filters === 'object') {
      for (const [k, v] of Object.entries(cfg.filters)) {
        if (k in state.filters && v !== undefined && v !== null) {
          if (k === 'bedrooms' || k === 'exclude_floor_bands') {
            state.filters[k] = Array.isArray(v) ? [...v] : [];
          } else {
            state.filters[k] = v;
          }
        }
      }
    }

    const districts = state.initData?.districts || [];
    const bizcircles = state.initData?.bizcircles || [];
    const subwayLines = state.initData?.subway_lines || [];

    let matchedDistrict = null;
    if (cfg.district_id) {
      const did = String(cfg.district_id);
      matchedDistrict = districts.find((d) => String(d.district_id) === did) || null;
      state.selectedDistrict = {
        id: did,
        name: matchedDistrict?.name || cfg.district_name || did,
      };
    }

    let matchedBizcircle = null;
    if (cfg.biz_circle) {
      const bname = String(cfg.biz_circle);
      const did = cfg.district_id ? String(cfg.district_id) : null;
      matchedBizcircle =
        bizcircles.find((b) => (!did || String(b.district_id) === did) && b.name === bname) ||
        bizcircles.find((b) => b.name === bname) ||
        null;
      state.selectedBizcircle = {
        name: bname,
        district_id: did || matchedBizcircle?.district_id || null,
      };
    }

    let matchedStation = null;
    if (cfg.subway_line_id || cfg.subway_station_id) {
      let lineObj = cfg.subway_line_id
        ? subwayLines.find((l) => String(l.line_id) === String(cfg.subway_line_id)) || null
        : null;
      if (!lineObj && cfg.subway_station_id) {
        lineObj =
          subwayLines.find((l) =>
            (l.stations || []).some((s) => String(s.station_id) === String(cfg.subway_station_id))
          ) || null;
      }
      if (lineObj && cfg.subway_station_id) {
        matchedStation =
          (lineObj.stations || []).find(
            (s) => String(s.station_id) === String(cfg.subway_station_id)
          ) || null;
      }
      state.subway = {
        open: true,
        lineId: lineObj?.line_id || (cfg.subway_line_id ? String(cfg.subway_line_id) : null),
        lineName: lineObj?.name || cfg.subway_line_name || null,
        stationId:
          matchedStation?.station_id ||
          (cfg.subway_station_id ? String(cfg.subway_station_id) : null),
        stationName: matchedStation?.name || cfg.subway_station_name || null,
        maxDistanceM: Number(cfg.max_subway_distance_m) || 1500,
      };
      syncSubwayPanelUI();
      renderSubwayOverlay();
    }

    if (cfg.circle && cfg.circle.lat != null && cfg.circle.lng != null) {
      state.circle = {
        title: cfg.circle.title || '定制范围',
        lat: Number(cfg.circle.lat),
        lng: Number(cfg.circle.lng),
        radius_m: Number(cfg.circle.radius_m) || 1000,
      };
      updateLandmarkBar(state.circle);
      renderLandmarkCircle(state.circle);
    }

    if (cfg.community_key) {
      mapPreviewCommunityKey = null;
      state.selectedCommunity = String(cfg.community_key);
      state.selectedCommunityName = col.title || null;
    }

    if (cfg.center?.lat != null && cfg.center?.lng != null) {
      const targetZoom =
        Number(cfg.zoom) ||
        (cfg.community_key ? 16 : cfg.biz_circle ? 15 : cfg.district_id ? 14 : 13);
      setMapView(Number(cfg.center.lat), Number(cfg.center.lng), targetZoom, {
        silent: true,
        animate: false,
      });
    } else if (matchedStation?.lat != null && matchedStation?.lng != null) {
      setMapView(Number(matchedStation.lat), Number(matchedStation.lng), Number(cfg.zoom) || 15, {
        silent: true,
        animate: false,
      });
    } else if (state.subway.lineId) {
      fitSubwayLineBounds(state.subway.lineId);
    } else if (state.circle) {
      setMapView(state.circle.lat, state.circle.lng, Number(cfg.zoom) || 15, {
        silent: true,
        animate: false,
      });
    } else if (matchedBizcircle?.center_lat != null && matchedBizcircle?.center_lng != null) {
      setMapView(
        Number(matchedBizcircle.center_lat),
        Number(matchedBizcircle.center_lng),
        Number(cfg.zoom) || 15,
        { silent: true, animate: false }
      );
    } else if (matchedDistrict?.center_lat != null && matchedDistrict?.center_lng != null) {
      setMapView(
        Number(matchedDistrict.center_lat),
        Number(matchedDistrict.center_lng),
        Number(cfg.zoom) || 14,
        { silent: true, animate: false }
      );
    }

    syncFilterUI();
    syncSortLabels();
    syncSubwayPanelUI();

    const pinnedCount = Array.isArray(col.pinned_listings) ? col.pinned_listings.length : 0;
    if (cfg.community_key || pinnedCount > 0) {
      openListingsDrawer('half');
      await refreshMapAndList({ refreshList: true });
    } else {
      dismissListForMapExplore();
      await refreshBubblesOnly();
      showToast(`已还原「${col.title || '定制找房'}」范围，点击小区气泡查看房源`);
    }
    return true;
  } catch {
    state.collectionView = null;
    showToast('分享链接不存在或已失效，已为您展示全城视图');
    return false;
  }
}

async function bootstrap() {
  initFiltersUI({
    onBizTypeChange() {
      syncSortLabels();
      refreshMapAndList({ refreshList: shouldRefreshOpenList() });
    },
    onFiltersChange() {
      refreshMapAndList({ refreshList: shouldRefreshOpenList() });
    },
    onSearchSelect(item) {
      state.selectedDistrict = null;
      state.selectedBizcircle = null;
      dismissListForMapExplore();
      if (state.subway.open) {
        state.subway.open = false;
        state.subway.lineId = null;
        state.subway.stationId = null;
        renderSubwayOverlay();
        syncSubwayPanelUI();
      }
      exitFreehandDrawMode({ clearPolygon: true });
      syncDrawBarUI();

      if (item.item_type === 'community') {
        mapPreviewCommunityKey = null;
        state.selectedCommunity = item.item_id;
        state.selectedCommunityName = item.title || null;
        state.circle = null;
        updateLandmarkBar(null);
        renderLandmarkCircle(null);
        if (item.lat != null && item.lng != null) {
          setMapView(Number(item.lat), Number(item.lng), 16, { silent: true });
        }
        openListingsDrawer('half');
        refreshMapAndList({ refreshList: true });
      } else if (item.lat != null && item.lng != null) {
        const targetZoom =
          item.item_type === 'district' ? 13 : item.item_type === 'bizcircle' ? 14 : 15;
        state.circle = {
          title: item.title,
          lat: Number(item.lat),
          lng: Number(item.lng),
          radius_m: 1000,
        };
        updateLandmarkBar(state.circle);
        renderLandmarkCircle(state.circle);
        setMapView(state.circle.lat, state.circle.lng, targetZoom, { silent: true });
        refreshBubblesOnly();
      } else if (item.item_type === 'bizcircle') {
        state.selectedBizcircle = { name: item.title, district_id: item.district_id };
        refreshBubblesOnly();
      } else if (item.item_type === 'district') {
        state.selectedDistrict = { id: item.item_id, name: item.title };
        refreshBubblesOnly();
      }
    },
    onLandmarkRadiusChange(radius) {
      if (!state.circle) return;
      state.circle.radius_m = radius;
      renderLandmarkCircle(state.circle);
      dismissListForMapExplore();
      refreshBubblesOnly();
    },
    onLandmarkClear() {
      state.circle = null;
      renderLandmarkCircle(null);
      dismissListForMapExplore();
      refreshBubblesOnly();
    },
    onSubwayOpenToggle() {
      state.subway.open = !state.subway.open;
      if (!state.subway.open && !state.subway.lineId) {
        syncSubwayPanelUI();
        return;
      }
      if (state.subway.open) {
        clearNonSubwayScopesForSubway();
      } else {
        state.subway.lineId = null;
        state.subway.lineName = null;
        state.subway.stationId = null;
        state.subway.stationName = null;
        renderSubwayOverlay();
        dismissListForMapExplore();
        refreshBubblesOnly();
      }
      syncSubwayPanelUI();
    },
    onSubwayLineSelect(line) {
      clearNonSubwayScopesForSubway();
      state.subway.open = true;
      state.subway.lineId = line.line_id;
      state.subway.lineName = line.name;
      state.subway.stationId = null;
      state.subway.stationName = null;
      syncSubwayPanelUI();
      renderSubwayOverlay();
      fitSubwayLineBounds(line.line_id);
      refreshBubblesOnly();
    },
    onSubwayRadiusChange() {
      renderSubwayOverlay();
      dismissListForMapExplore();
      refreshBubblesOnly();
    },
    onSubwayExit() {
      state.subway.open = false;
      state.subway.lineId = null;
      state.subway.lineName = null;
      state.subway.stationId = null;
      state.subway.stationName = null;
      syncSubwayPanelUI();
      renderSubwayOverlay();
      dismissListForMapExplore();
      refreshBubblesOnly();
    },
    onDrawToggle() {
      if (state.drawMode === 'drawing') {
        exitFreehandDrawMode({ clearPolygon: true });
        syncDrawBarUI();
        dismissListForMapExplore();
        refreshBubblesOnly();
        return;
      }
      state.selectedDistrict = null;
      state.selectedBizcircle = null;
      dismissListForMapExplore();
      state.circle = null;
      updateLandmarkBar(null);
      renderLandmarkCircle(null);
      if (state.subway.open || state.subway.lineId) {
        state.subway.open = false;
        state.subway.lineId = null;
        state.subway.stationId = null;
        syncSubwayPanelUI();
        renderSubwayOverlay();
      }
      enterFreehandDrawMode();
      syncDrawBarUI();
    },
    onDrawRedraw() {
      exitFreehandDrawMode({ clearPolygon: true });
      dismissListForMapExplore();
      enterFreehandDrawMode();
      syncDrawBarUI();
    },
    onDrawExit() {
      exitFreehandDrawMode({ clearPolygon: true });
      syncDrawBarUI();
      dismissListForMapExplore();
      refreshBubblesOnly();
    },
    onOpenWishlist() {
      openWishlistDrawer();
    },
  });

  initListDrawer({
    onSortChange() {
      if (shouldRefreshOpenList()) {
        refreshListingsOnly({ append: false, showSkeleton: true });
      }
    },
    onCloseList() {
      dismissListForMapExplore();
    },
    onLoadMore() {
      if (!shouldRefreshOpenList()) return;
      const nextPage = state.page + 1;
      refreshListingsOnly({ append: true, showSkeleton: false, page: nextPage });
    },
    onClearCommunity() {
      dismissListForMapExplore();
    },
    onClearScope(key) {
      if (key === 'district') state.selectedDistrict = null;
      if (key === 'bizcircle') state.selectedBizcircle = null;
      if (key === 'circle') {
        state.circle = null;
        updateLandmarkBar(null);
        renderLandmarkCircle(null);
      }
      if (key === 'subway') {
        state.subway.open = false;
        state.subway.lineId = null;
        state.subway.lineName = null;
        state.subway.stationId = null;
        state.subway.stationName = null;
        syncSubwayPanelUI();
        renderSubwayOverlay();
      }
      if (key === 'polygon') {
        exitFreehandDrawMode({ clearPolygon: true });
        syncDrawBarUI();
      }
      refreshMapAndList({ refreshList: shouldRefreshOpenList() });
    },
    onOpenDetail(code) {
      openDetailDrawer(code);
    },
    onWishlistChange() {
      syncWishlistBadge();
      syncDetailActionStates();
    },
    onCompareChange() {
      renderCompareTray();
      syncDetailActionStates();
    },
    onEmptyReset() {
      resetAllFilters();
      resetAllSpatialScopes();
      syncFilterUI();
      refreshBubblesOnly();
    },
    onExitCollection() {
      state.collectionView = null;
      resetAllSpatialScopes();
      resetAllFilters();
      syncFilterUI();
      if (window.location.pathname.startsWith('/s/')) {
        window.history.replaceState({}, '', '/map');
      }
      resetToChengduCenter();
      refreshBubblesOnly();
    },
    onLiveRetry() {
      if (shouldRefreshOpenList()) {
        refreshListingsOnly({ append: false, showSkeleton: true });
      } else {
        refreshBubblesOnly();
      }
    },
    onOpenWishlist() {
      openWishlistDrawer();
    },
  });

  initDetailDrawer({
    onWishlistChange() {
      syncWishlistBadge();
      syncCardActionStates();
    },
    onCompareChange() {
      renderCompareTray();
      syncCardActionStates();
    },
  });

  initCompareUI({
    onCompareChange() {
      syncCardActionStates();
      syncDetailActionStates();
    },
    onOpenDetail(code) {
      openDetailDrawer(code);
    },
  });

  initMapEngine({
    onViewportChange() {
      debouncedViewportRefresh();
    },
    onDistrictSelect(bubble) {
      dismissListForMapExplore();
      state.selectedDistrict = { id: bubble.district_id || bubble.id, name: bubble.name };
      state.selectedBizcircle = null;
      setMapView(bubble.lat, bubble.lng, 14, { silent: true });
      refreshBubblesOnly();
    },
    onBizcircleSelect(bubble) {
      dismissListForMapExplore();
      state.selectedBizcircle = {
        name: bubble.name,
        district_id: bubble.district_id || null,
      };
      setMapView(bubble.lat, bubble.lng, 16, { silent: true });
      refreshBubblesOnly();
    },
    onCommunitySelect(bubble) {
      mapPreviewCommunityKey = bubble.id;
      state.selectedCommunity = bubble.id;
      state.selectedCommunityName = bubble.name || null;
      syncSelectedCommunityBubble();
      openListingsDrawer('half');
      refreshListingsOnly({ append: false, showSkeleton: true });
    },
    onSubwayStationSelect(station, lineObj) {
      dismissListForMapExplore();
      state.subway.lineId = lineObj.line_id;
      state.subway.lineName = lineObj.name;
      state.subway.stationId = station.station_id;
      state.subway.stationName = station.name;
      syncSubwayPanelUI();
      renderSubwayOverlay();
      setMapView(station.lat, station.lng, Math.max(state.zoom, 15), { silent: true });
      refreshBubblesOnly();
    },
    onPolygonComplete() {
      dismissListForMapExplore();
      syncDrawBarUI({ communityCount: 0, listingCount: 0 });
      refreshBubblesOnly();
    },
  });

  try {
    state.initData = await fetchMapInit(true);
    applyTileConfig(state.initData?.tile_config);
    syncFilterUI();
  } catch (err) {
    applyTileConfig(null);
    showToast(`初始化地理底图数据失败: ${err.message}`);
  }

  const shortId = parseCollectionShortIdFromUrl();
  const loadedShare = await applyCollectionIfPresent(shortId);
  if (!loadedShare) {
    await refreshBubblesOnly();
  }
}

document.addEventListener('DOMContentLoaded', () => {
  bootstrap();
});
