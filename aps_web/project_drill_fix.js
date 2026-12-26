/* ==========================================================================
   Piping APS · 项目看板管段台账下钻精准筛选补丁
   1. 托盘聚合 / 分段聚合点击未完成工序下钻时，保留当前区域/班组/材质/口径/不制作/搜索等筛选条件
   2. 海工/无托盘项目「分段聚合」下钻时，补齐 block 参数透传与「分段筛选 ✕」清除标签
   ========================================================================== */
(function () {
  if (window.__apsProjectDrillFixLoaded) return;
  window.__apsProjectDrillFixLoaded = true;

  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  let pendingDrillFilters = null;
  let activeDrillBlock = '';

  function collectSpoolFilters() {
    return {
      area1: ($('pjSpArea1') && $('pjSpArea1').value) || 'all',
      team: ($('pjSpTeam') && $('pjSpTeam').value) || 'all',
      material: ($('pjSpMat') && $('pjSpMat').value) || 'all',
      dn_band: ($('pjSpDn') && $('pjSpDn').value) || 'all',
      wip_overdue: ($('pjSpWipOver') && $('pjSpWipOver').value) || '',
      excluded: ($('pjSpExcl') && $('pjSpExcl').value) || '0',
      q: ($('pjSpSearch') && $('pjSpSearch').value) || '',
    };
  }

  /* 捕获阶段记录下钻前筛选条件与分段号（先于 project_demand.js 的点击监听执行） */
  document.addEventListener('click', e => {
    const t = e.target;
    if (!t || typeof t.closest !== 'function') return;

    const drillBtn = t.closest('#pjSpoolsTableWrap [data-un-pal], #pjSpoolsTableWrap [data-un-blk]');
    if (drillBtn) {
      pendingDrillFilters = collectSpoolFilters();
      activeDrillBlock = drillBtn.dataset.unBlk || '';
      return;
    }

    if (t.closest('#project-view-spools [data-sp-mode="pallet"]')) {
      activeDrillBlock = '';
      pendingDrillFilters = null;
      return;
    }

    if (t.closest('#pjBtnBackToPallet')) {
      activeDrillBlock = '';
      pendingDrillFilters = null;
    }
  }, true);

  /* fetch 层注入 block 参数，并在切回托盘/分段聚合时清空 */
  const rawFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    if (url.indexOf('/api/project/spools') !== -1) {
      try {
        const u = new URL(url, window.location.origin);
        const isExport = u.pathname.indexOf('/export') !== -1;
        if (!isExport && u.searchParams.get('mode') === 'pallet') {
          activeDrillBlock = '';
        } else if (activeDrillBlock && !u.searchParams.get('block')) {
          u.searchParams.set('block', activeDrillBlock);
          const nextUrl = u.pathname + u.search;
          const nextInput = typeof input === 'string' ? nextUrl : new Request(nextUrl, input);
          return rawFetch(nextInput, init);
        }
      } catch (_) {}
    }
    return rawFetch(input, init);
  };

  function syncBlockTag() {
    const wrap = $('pjSpoolsTableWrap');
    if (!wrap) return;
    const oldTag = $('pjClrBlkTag');
    const spoolTab = document.querySelector('#project-view-spools [data-sp-mode="spool"]');
    const isSpoolMode = !spoolTab || spoolTab.classList.contains('active');
    if (!activeDrillBlock || !isSpoolMode) {
      if (oldTag) oldTag.remove();
      return;
    }
    if (oldTag) {
      if (oldTag.dataset.blk === activeDrillBlock) return;
      oldTag.remove();
    }
    const tag = document.createElement('span');
    tag.id = 'pjClrBlkTag';
    tag.className = 'pj-pill blue';
    tag.dataset.blk = activeDrillBlock;
    tag.style.cssText = 'margin-bottom:8px;margin-right:6px';
    tag.innerHTML = '分段筛选：' + esc(activeDrillBlock) +
      ' <a href="javascript:void(0)" id="pjClrBlkBtn" style="margin-left:4px;color:inherit">✕</a>';
    wrap.insertBefore(tag, wrap.firstChild);
    const clrBtn = $('pjClrBlkBtn');
    if (clrBtn) {
      clrBtn.onclick = () => {
        activeDrillBlock = '';
        tag.remove();
        const stSel = $('pjSpStage');
        if (stSel) stSel.dispatchEvent(new Event('change'));
      };
    }
  }

  function wrapDrillToSpools() {
    if (!window.PROJECT || typeof window.PROJECT.drillToSpools !== 'function') return false;
    if (window.PROJECT._drillPreciseFixWrapped) return true;
    // 优先等待 project_demand.js 先完成它的包装
    const origDrill = window.PROJECT.drillToSpools;
    window.PROJECT._drillPreciseFixWrapped = true;
    window.PROJECT.drillToSpools = function (opts) {
      const o = opts ? Object.assign({}, opts) : {};
      const merged = pendingDrillFilters ? Object.assign({}, pendingDrillFilters, o) : o;
      pendingDrillFilters = null;
      if (merged.block) {
        activeDrillBlock = merged.block;
      } else if (merged.mode === 'pallet' || merged.pallet || ('block' in o && !o.block)) {
        activeDrillBlock = '';
      }
      return origDrill(merged);
    };
    return true;
  }

  function bindObserver() {
    const wrap = $('pjSpoolsTableWrap');
    if (!wrap || wrap._drillBlkObsBound) return;
    wrap._drillBlkObsBound = true;
    const mo = new MutationObserver(() => syncBlockTag());
    mo.observe(wrap, { childList: true });
    syncBlockTag();
  }

  function mount() {
    bindObserver();
    if (window.PROJECT && window.PROJECT._demandDrillWrapped) {
      wrapDrillToSpools();
    }
  }

  function init() {
    mount();
    let tries = 0;
    const timer = setInterval(() => {
      tries += 1;
      mount();
      const ready = window.PROJECT && window.PROJECT._drillPreciseFixWrapped && $('pjSpoolsTableWrap');
      if (ready || tries >= 40) {
        if (!ready) wrapDrillToSpools();
        clearInterval(timer);
      }
    }, 150);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
  window.addEventListener('load', mount);
})();
