/* ==========================================================================
   Piping APS · 项目看板扩展：
   1. 需求计划导入入口（按预制托盘号关联安装需求日期与 5 节点结构实际日期）
   2. 管段台账默认展示「托盘聚合」，按安装需求日期升序排序
   3. 托盘聚合：新增「结构制作状态」+ 7 道工序累计未完成数（未配齐/未开料/未下料/未组对/未焊接/未放行/未交接），点击直达对应未完成管段明细
   4. 管段明细：新增「安装需求日期」「结构制作状态」「材料配齐」「已开料」及关联「异常管理」未关闭异常三列（异常大类/异常小类/异常描述）
   ========================================================================== */
(function () {
  if (typeof window === 'undefined' || window._apsProjectDemandInited) return;
  window._apsProjectDemandInited = true;

  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  const UN_STAGES = [
    { key: 'un_mat_ready', label: '未配齐' },
    { key: 'un_open', label: '未开料' },
    { key: 'un_cut', label: '未下料' },
    { key: 'un_fit', label: '未组对' },
    { key: 'un_weld', label: '未焊接' },
    { key: 'un_release', label: '未放行' },
    { key: 'un_handover', label: '未交接' },
  ];

  let lastSpoolsData = null;
  let lastReqSeq = 0;
  let defaultedPallet = false;
  let dailyPlanFilter = '';
  let pendingRestorePage = 0;
  let pendingRestoreScrollY = null;
  let skipDrillPush = false;
  let lastReqPallet = '';
  let lastReqBlock = '';

  function canDemandImport() {
    return typeof EXC !== 'undefined' && !!(EXC.perm && EXC.perm('project_demand_import'));
  }

  function toast(msg, bad) {
    if (typeof EXC !== 'undefined' && EXC.toast) EXC.toast(msg, bad);
  }

  function fmt(v, digits) {
    if (v === null || v === undefined || v === '' || Number.isNaN(Number(v))) return '—';
    const n = Number(v);
    if (digits === 0) return Math.round(n).toLocaleString('zh-CN');
    return n.toLocaleString('zh-CN', { minimumFractionDigits: 0, maximumFractionDigits: digits == null ? 1 : digits });
  }

  function currentProjectNo() {
    const sel = $('pjProjSel');
    return (sel && sel.value) ? sel.value.trim() : 'S416-1';
  }

  function syncDemandBtnPerm() {
    const btn = $('pjBtnDemandImport');
    if (!btn) return;
    const ok = canDemandImport();
    btn.disabled = !ok;
    btn.classList.toggle('pj-btn-disabled', !ok);
    btn.title = ok ? '' : '无「需求计划导入」权限，请联系管理员开通';
  }

  function injectStyles() {
    if ($('apsProjectDemandStyle')) return;
    const st = document.createElement('style');
    st.id = 'apsProjectDemandStyle';
    st.textContent =
      '.pj-un-btn{border:0;background:transparent;padding:2px 7px;border-radius:5px;font-weight:700;font-size:inherit;font-variant-numeric:tabular-nums;cursor:pointer;color:var(--blue);transition:background .12s,color .12s}' +
      '.pj-un-btn:hover{background:var(--blue-soft);text-decoration:underline}' +
      '.pj-un-btn.urgent{color:var(--orange)}' +
      '.pj-un-btn.urgent:hover{background:var(--orange-soft)}' +
      '.pj-un-btn.handover{color:var(--red)}' +
      '.pj-un-btn.handover:hover{background:var(--red-soft)}' +
      '.pj-un-zero{color:var(--ink-4);font-weight:400}' +
      '.pj-pal-link{color:var(--ink);font-weight:700;cursor:pointer;text-decoration:none}' +
      '.pj-pal-link:hover{color:var(--blue);text-decoration:underline}' +
      '.pj-struct-sub{font-size:10px;color:var(--ink-3);margin-top:2px;font-variant-numeric:tabular-nums}' +
      '.pj-exc-desc{max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:inline-block;vertical-align:middle}' +
      '.pj-dp-btn{display:inline-flex;flex-direction:column;align-items:flex-start;gap:2px;background:none;border:0;padding:0;cursor:pointer;text-align:left;font:inherit}' +
      '.pj-dp-btn:hover .pj-pill{filter:brightness(0.95);text-decoration:underline}' +
      '.pj-dp-sub{font-size:11px;color:var(--ink-3);white-space:nowrap;line-height:1.2}' +
      '.pj-dp-cnt{font-size:10px;color:var(--ink-3);margin-left:3px;font-weight:700}' +
      '.pj-dp-ov{display:inline-block;margin-left:4px;padding:0 5px;border-radius:999px;background:rgba(220,38,38,.12);color:#dc2626;font-size:10px;font-weight:700}' +
      '.exc-modal.pj-dp-modal-wide{width:min(1180px,95vw);max-width:95vw;max-height:90vh;display:flex;flex-direction:column}' +
      '.exc-modal.pj-dp-modal-wide .exc-modal-b{display:block;flex:1 1 auto;overflow:hidden;padding:16px 20px}' +
      '.exc-modal.pj-dp-modal-wide .pj-dp-hist-meta{font-size:13px;color:var(--ink-3);margin-bottom:10px}' +
      '.exc-modal.pj-dp-modal-wide .pj-dp-hist-wrap{max-height:calc(90vh - 175px);overflow:auto;border:1px solid var(--line);border-radius:8px}' +
      '.exc-modal.pj-dp-modal-wide .pj-table{width:100%;min-width:860px;font-size:13px}' +
      '.exc-modal.pj-dp-modal-wide .pj-table thead th{position:sticky;top:0;z-index:2;background:var(--surface-2)}' +
      '.exc-modal.pj-dp-modal-wide .pj-dp-hist-desc{min-width:240px;max-width:460px;white-space:normal;word-break:break-word;line-height:1.45}';
    document.head.appendChild(st);
  }

  /* 捕获 /api/project/spools 响应，确保在 project.js 渲染 DOM 之前拿到最新结构化数据 */
  const rawFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    let url = typeof input === 'string' ? input : (input && input.url) || '';
    let reqInput = input;
    if (url.indexOf('/api/project/spools') !== -1 && url.indexOf('/export') === -1) {
      let nextUrl = url;
      if (pendingRestorePage > 1) {
        if (/[?&]page=\d+/.test(nextUrl)) {
          nextUrl = nextUrl.replace(/([?&]page=)\d+/, '$1' + pendingRestorePage);
        } else {
          nextUrl += (nextUrl.indexOf('?') !== -1 ? '&' : '?') + 'page=' + pendingRestorePage;
        }
        pendingRestorePage = 0;
      }
      if (dailyPlanFilter && nextUrl.indexOf('daily_plan=') === -1) {
        nextUrl += (nextUrl.indexOf('?') !== -1 ? '&' : '?') + 'daily_plan=' + encodeURIComponent(dailyPlanFilter);
      }
      if (nextUrl !== url) {
        url = nextUrl;
        reqInput = typeof input === 'string' ? nextUrl : new Request(nextUrl, input);
      }
      try {
        const sp = new URL(nextUrl, window.location.origin).searchParams;
        lastReqPallet = sp.get('pallet') || '';
        lastReqBlock = sp.get('block') || '';
      } catch (_) {}
    }
    const p = rawFetch(reqInput, init);
    if (url.indexOf('/api/project/spools') !== -1 && url.indexOf('/export') === -1) {
      const seq = ++lastReqSeq;
      return p.then(async res => {
        if (res && res.ok) {
          try {
            const d = await res.clone().json();
            if (seq >= lastReqSeq && d && d.ok !== false && Array.isArray(d.items)) {
              lastSpoolsData = d;
              if (pendingRestoreScrollY != null && window.APS_DRILL && window.APS_DRILL.restoreScroll) {
                const targetY = pendingRestoreScrollY;
                pendingRestoreScrollY = null;
                setTimeout(() => window.APS_DRILL.restoreScroll(targetY), 60);
              }
            }
          } catch (_) {}
        }
        return res;
      });
    }
    return p;
  };

  function renderStructCell(item, hasUnfinished) {
    const st = item.struct_status || '';
    if (!st) return '<span style="color:var(--ink-4)">—</span>';
    const step = Number(item.struct_step == null ? -1 : item.struct_step);
    let cls = 'muted';
    if (step >= 5) cls = hasUnfinished ? 'bad' : 'ok';
    else if (step === 4) cls = hasUnfinished ? 'warn' : 'ok';
    else if (step === 3) cls = 'blue';
    const dtShort = item.struct_date ? item.struct_date.slice(5) : '';
    const tip = item.struct_detail || st;
    return '<span class="pj-pill ' + cls + '" title="' + esc(tip) + '">' + esc(st) + '</span>' +
      (dtShort ? '<div class="pj-struct-sub">' + esc(dtShort) + '</div>' : '');
  }

  function renderUnfinishedCell(pal, stKey, cnt, label) {
    const n = Number(cnt || 0);
    if (stKey === 'un_handover' && n === 0) {
      return '<td class="num"><span class="pj-pill ok">齐套</span></td>';
    }
    if (n <= 0) {
      return '<td class="num"><span class="pj-un-zero">0</span></td>';
    }
    const extraCls = stKey === 'un_handover' ? ' handover' : ((stKey === 'un_fit' || stKey === 'un_weld' || stKey === 'un_release') ? ' urgent' : '');
    return '<td class="num"><button type="button" class="pj-un-btn' + extraCls + '" data-un-pal="' + esc(pal) + '" data-un-stage="' + esc(stKey) + '" title="点击查看 ' + esc(pal) + ' 「' + esc(label) + '」的 ' + n + ' 根管段">' + n + '</button></td>';
  }

  function renderDailyPlanCell(s, idx) {
    const st = s.dp_status || 'none';
    if (st === 'none' || !s.dp_count) {
      return '<span style="color:var(--ink-4);font-size:12px">未排计划</span>';
    }
    let cls = 'blue';
    let pillTxt = s.dp_status_label || '计划中';
    let subTxt = (s.dp_supervisor || '未填主管');
    if (st === 'done') {
      cls = 'ok';
      pillTxt = '已落实';
      if (s.dp_actual_date) subTxt += ' · ' + s.dp_actual_date.slice(5);
    } else if (st === 'overdue') {
      cls = 'bad';
      pillTxt = s.dp_overdue_days > 0 ? ('逾' + s.dp_overdue_days + '天') : '已逾期';
      if (s.dp_plan_date) subTxt += ' · 计' + s.dp_plan_date.slice(5);
    } else {
      cls = 'blue';
      pillTxt = '计划中';
      if (s.dp_plan_date) subTxt += ' · 计' + s.dp_plan_date.slice(5);
    }
    const cntHtml = s.dp_count > 1 ? '<span class="pj-dp-cnt">×' + s.dp_count + '</span>' : '';
    const tip = s.dp_tooltip || (pillTxt + ' · ' + subTxt);
    return '<button type="button" class="pj-dp-btn" data-dp-idx="' + idx + '" title="' + esc(tip) + '（点击查看日计划记录）">' +
      '<span><span class="pj-pill ' + cls + '">' + esc(pillTxt) + '</span>' + cntHtml + '</span>' +
      '<span class="pj-dp-sub">' + esc(subTxt) + '</span></button>';
  }

  function renderGroupDailyPlanCell(attrName, keyVal, item) {
    const planned = Number(item.dp_planned || 0);
    const done = Number(item.dp_done || 0);
    const ov = Number(item.dp_overdue || 0);
    if (planned <= 0) {
      return '<td class="num"><span class="pj-un-zero">0</span></td>';
    }
    const color = done >= planned ? 'var(--green)' : (ov > 0 ? '#dc2626' : 'var(--blue)');
    const ovBadge = ov > 0 ? '<span class="pj-dp-ov">逾' + ov + '</span>' : '';
    return '<td class="num"><button type="button" class="pj-un-btn" style="color:' + color + '" ' +
      attrName + '="' + esc(keyVal) + '" data-dp-drill="has" ' +
      'title="点击查看已排日计划的 ' + planned + ' 根管段（已落实 ' + done + '，逾期 ' + ov + '）">' +
      done + '/' + planned + ovBadge + '</button></td>';
  }

  function bindDpModalCleanup(mask) {
    if (!mask || mask._dpWideCleanupBound || typeof MutationObserver === 'undefined') return;
    mask._dpWideCleanupBound = true;
    new MutationObserver(() => {
      if (!mask.classList.contains('active')) {
        const box = mask.querySelector('.exc-modal');
        if (box) box.classList.remove('pj-dp-modal-wide');
      }
    }).observe(mask, { attributes: true, attributeFilter: ['class'] });
  }

  function openDailyPlanHistoryModal(s) {
    const mask = $('excMask');
    if (!s || !mask) return;
    bindDpModalCleanup(mask);
    const box = mask.querySelector('.exc-modal');
    if (box) box.classList.add('pj-dp-modal-wide');
    const hist = Array.isArray(s.dp_history) ? s.dp_history : [];
    $('excModalTitle').textContent = '日计划落实记录 · ' + (s.spool_no || '');
    const rowsHtml = hist.map((h, i) => {
      const cls = h.status === 'done' ? 'ok' : (h.status === 'overdue' ? 'bad' : 'blue');
      return '<tr>' +
        '<td class="ctr" style="width:42px">' + (i + 1) + '</td>' +
        '<td style="white-space:nowrap"><span class="pj-pill ' + cls + '">' + esc(h.status_label || h.status) + '</span></td>' +
        '<td style="white-space:nowrap"><b>' + esc(h.supervisor || '—') + '</b></td>' +
        '<td style="white-space:nowrap">' + esc(h.plan_date || '—') + '</td>' +
        '<td style="white-space:nowrap">' + esc(h.actual_date || '—') + '</td>' +
        '<td style="white-space:nowrap">' + esc([h.cat1, h.cat2].filter(Boolean).join(' / ') || '—') + '</td>' +
        '<td class="pj-dp-hist-desc">' + esc(h.descr || '—') + '</td>' +
      '</tr>';
    }).join('') || '<tr><td colspan="7" class="ctr">暂无日计划记录</td></tr>';
    $('excModalBody').innerHTML =
      '<div class="pj-dp-hist-meta">共关联 <b>' + (s.dp_count || hist.length) + '</b> 条日计划（按计划日期倒序，列表默认展示最新一条）：</div>' +
      '<div class="pj-table-wrap pj-dp-hist-wrap"><table class="pj-table"><thead><tr>' +
        '<th>#</th><th>落实状态</th><th>责任工程师</th><th>计划日期</th><th>实际完成</th><th>分类</th><th>任务/异常描述</th>' +
      '</tr></thead><tbody>' + rowsHtml + '</tbody></table></div>';
    $('excModalFoot').innerHTML = '<button type="button" class="btn primary" id="pjDpHistClose">关闭</button>';
    $('pjDpHistClose').onclick = () => {
      if (box) box.classList.remove('pj-dp-modal-wide');
      if (window.EXC && EXC.closeModal) EXC.closeModal();
      else mask.classList.remove('active');
    };
    mask.classList.add('active');
  }

  function bindDailyPlanModalClicks(tbl, items) {
    tbl.querySelectorAll('[data-dp-idx]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.preventDefault();
        e.stopPropagation();
        const it = items[Number(btn.dataset.dpIdx)];
        if (it) openDailyPlanHistoryModal(it);
      });
    });
  }

  function setDailyPlanFilter(val) {
    dailyPlanFilter = val || '';
    const sel = $('pjSpDailyPlan');
    if (sel) sel.value = dailyPlanFilter;
  }

  function currentProjectSubView() {
    const v = document.querySelector('#app-project .view.active');
    return v ? v.id.replace(/^project-view-/, '') : 'overview';
  }

  function captureProjectSnapshot() {
    const subView = currentProjectSubView();
    const scrollY = Math.max(0, Math.round(window.scrollY || document.documentElement.scrollTop || 0));
    const snap = {
      subView,
      scrollY,
      dailyPlanFilter,
    };
    const VIEW_LABELS = {
      overview: '项目总览',
      profile: '项目画像',
      anomalies: '数据异常',
      spools: '管段台账',
      batches: '导入记录',
    };
    let label = VIEW_LABELS[subView] || '项目看板';
    if (subView === 'spools') {
      const activeModeBtn = document.querySelector('#project-view-spools [data-sp-mode].active');
      const mode = (activeModeBtn && activeModeBtn.dataset.spMode) || (lastSpoolsData && lastSpoolsData.mode) || 'spool';
      const isBlk = !!(lastSpoolsData && (lastSpoolsData.group_by_block || (lastSpoolsData.capabilities && lastSpoolsData.capabilities.has_pallet === false)));
      label = mode === 'pallet' ? (isBlk ? '分段聚合' : '托盘聚合') : '管段明细';
      snap.spoolsOpts = {
        mode,
        area1: ($('pjSpArea1') && $('pjSpArea1').value) || 'all',
        stage: ($('pjSpStage') && $('pjSpStage').value) || 'all',
        team: ($('pjSpTeam') && $('pjSpTeam').value) || 'all',
        material: ($('pjSpMat') && $('pjSpMat').value) || 'all',
        dn_band: ($('pjSpDn') && $('pjSpDn').value) || 'all',
        wip_overdue: ($('pjSpWipOver') && $('pjSpWipOver').value) || '',
        excluded: ($('pjSpExcl') && $('pjSpExcl').value) || '0',
        q: ($('pjSpSearch') && $('pjSpSearch').value) || '',
        pallet: mode === 'spool' ? lastReqPallet : '',
        block: mode === 'spool' ? lastReqBlock : '',
      };
      snap.page = (lastSpoolsData && Number(lastSpoolsData.page)) || 1;
    }
    snap.label = label;
    return snap;
  }

  function restoreProjectSnapshot(snap) {
    if (!snap) return;
    setDailyPlanFilter(snap.dailyPlanFilter || '');
    if (snap.subView === 'spools' && snap.spoolsOpts && window.PROJECT && typeof window.PROJECT.drillToSpools === 'function') {
      pendingRestorePage = snap.page > 1 ? snap.page : 0;
      pendingRestoreScrollY = snap.scrollY;
      window.PROJECT.drillToSpools(snap.spoolsOpts);
    } else if (window.PROJECT && typeof window.PROJECT.switchView === 'function') {
      window.PROJECT.switchView(snap.subView || 'overview');
    }
  }

  function activeSpoolFilters() {
    const val = (id, defVal) => {
      const el = $(id);
      return el && el.value !== '' ? el.value : defVal;
    };
    return {
      area1: val('pjSpArea1', 'all'),
      team: val('pjSpTeam', 'all'),
      material: val('pjSpMat', 'all'),
      dn_band: val('pjSpDn', 'all'),
      wip_overdue: ($('pjSpWipOver') && $('pjSpWipOver').value) || '',
      excluded: val('pjSpExcl', '0'),
      q: ($('pjSpSearch') && $('pjSpSearch').value) || '',
    };
  }

  function handleBackToPallet() {
    if (window.APS_DRILL && typeof window.APS_DRILL.depth === 'function' && window.APS_DRILL.depth() > 0) {
      window.APS_DRILL.back();
      return;
    }
    setDailyPlanFilter('');
    if (window.PROJECT && typeof window.PROJECT.drillToSpools === 'function') {
      skipDrillPush = true;
      try {
        window.PROJECT.drillToSpools({ mode: 'pallet' });
      } finally {
        skipDrillPush = false;
      }
    }
  }

  function enhanceSpoolsTable() {
    const wrap = $('pjSpoolsTableWrap');
    if (!wrap || !lastSpoolsData) return;
    const tbl = wrap.querySelector('table.pj-table');
    if (!tbl || tbl.dataset.demandEnhanced === '1') return;

    const d = lastSpoolsData;
    const items = d.items || [];
    const caps = d.capabilities || {};
    const isBlockMode = !!(d.group_by_block || (d.mode === 'pallet' && caps.has_pallet === false));
    const isOffshoreSpool = d.mode !== 'pallet' && caps.has_pallet === false && (caps.has_field_data || caps.has_inch_dia);
    tbl.dataset.demandEnhanced = '1';

    const palTabBtn = document.querySelector('#project-view-spools [data-sp-mode="pallet"]');
    if (palTabBtn) {
      palTabBtn.textContent = (caps.has_pallet === false || d.group_by_block) ? '分段聚合' : '托盘聚合';
    }

    if (d.mode === 'pallet' && isBlockMode) {
      const renderBlkUn = (blk, stKey, cnt, label) => {
        const n = Number(cnt || 0);
        if (stKey === 'un_handover' && n === 0) return '<td class="num"><span class="pj-pill ok">齐套</span></td>';
        if (n <= 0) return '<td class="num"><span class="pj-un-zero">0</span></td>';
        const extraCls = stKey === 'un_handover' ? ' handover' : ((stKey === 'un_fit' || stKey === 'un_weld' || stKey === 'un_release') ? ' urgent' : '');
        return '<td class="num"><button type="button" class="pj-un-btn' + extraCls + '" data-un-blk="' + esc(blk) + '" data-un-stage="' + esc(stKey) + '" title="点击查看分段 ' + esc(blk) + ' 「' + esc(label) + '」的 ' + n + ' 根管段">' + n + '</button></td>';
      };
      const thead = '<thead><tr>' +
        '<th>分段号</th><th>所属区域</th><th class="num">总根数</th><th class="num">总寸径</th><th class="num">总重(t)</th>' +
        '<th class="num" title="累计未下料（点击下钻）">未下料</th>' +
        '<th class="num" title="累计未组对（点击下钻）">未组对</th>' +
        '<th class="num" title="累计未焊接（点击下钻）">未焊接</th>' +
        '<th class="num" title="累计未放行（点击下钻）">未放行</th>' +
        '<th class="num" title="累计未交接（点击下钻）">未交接</th>' +
        '<th class="num">已吊装</th><th class="num">已安装</th><th class="num" title="已落实 / 已排日计划管段数（点击下钻）">日计划(落实/已排)</th><th class="num">交接齐套率</th>' +
      '</tr></thead>';
      const tbodyRows = items.map(b => {
        const blk = b.block || b.block_raw || '';
        const hasUn = Number(b.un_handover || 0) > 0;
        return '<tr>' +
          '<td><a href="javascript:void(0)" class="pj-pal-link" data-un-blk="' + esc(blk) + '" data-un-stage="' + (hasUn ? 'un_handover' : 'all') + '" title="点击查看分段 ' + esc(blk) + ' 管段明细">' + esc(blk) + '</a></td>' +
          '<td>' + esc(b.area1) + '</td>' +
          '<td class="num"><button type="button" class="pj-un-btn" style="color:var(--ink)" data-un-blk="' + esc(blk) + '" data-un-stage="all">' + b.total + '</button></td>' +
          '<td class="num">' + fmt(b.total_inch, 1) + '</td>' +
          '<td class="num">' + fmt(b.wt_t, 2) + '</td>' +
          renderBlkUn(blk, 'un_cut', b.un_cut, '未下料') +
          renderBlkUn(blk, 'un_fit', b.un_fit, '未组对') +
          renderBlkUn(blk, 'un_weld', b.un_weld, '未焊接') +
          renderBlkUn(blk, 'un_release', b.un_release, '未放行') +
          renderBlkUn(blk, 'un_handover', b.un_handover, '未交接') +
          '<td class="num"><button type="button" class="pj-un-btn" style="color:#7c3aed" data-un-blk="' + esc(blk) + '" data-un-stage="hoist">' + fmt(b.hoist, 0) + ' (' + fmt(b.hoist_pct, 0) + '%)</button></td>' +
          '<td class="num"><button type="button" class="pj-un-btn" style="color:var(--green)" data-un-blk="' + esc(blk) + '" data-un-stage="install_done">' + fmt(b.install_done, 0) + ' (' + fmt(b.install_pct, 0) + '%)</button></td>' +
          renderGroupDailyPlanCell('data-un-blk', blk, b) +
          '<td class="num"><b>' + fmt(b.handover_pct, 1) + '%</b></td>' +
        '</tr>';
      }).join('') || '<tr><td colspan="14" class="ctr">暂无分段数据</td></tr>';
      tbl.innerHTML = thead + '<tbody>' + tbodyRows + '</tbody>';
      tbl.querySelectorAll('[data-un-blk]').forEach(el => {
        el.addEventListener('click', e => {
          e.preventDefault();
          e.stopPropagation();
          setDailyPlanFilter(el.dataset.dpDrill || '');
          if (window.PROJECT && typeof window.PROJECT.drillToSpools === 'function') {
            window.PROJECT.drillToSpools(Object.assign({}, activeSpoolFilters(), {
              mode: 'spool',
              block: el.dataset.unBlk,
              stage: el.dataset.dpDrill ? 'all' : (el.dataset.unStage || 'un_handover'),
            }));
          }
        });
      });
      return;
    }

    if (d.mode === 'pallet') {
      const thead = '<thead><tr>' +
        '<th>制作托盘号</th><th>区域/分段</th><th title="按安装需求日期升序排序（空值置底）">安装需求日期 ↑</th>' +
        '<th>安装场地</th><th>结构制作状态</th><th class="num">总根数</th><th class="num">总重(t)</th>' +
        '<th class="num" title="累计未配齐（点击下钻）">未配齐</th>' +
        '<th class="num" title="累计未开料（点击下钻）">未开料</th>' +
        '<th class="num" title="累计未下料（点击下钻）">未下料</th>' +
        '<th class="num" title="累计未组对（点击下钻）">未组对</th>' +
        '<th class="num" title="累计未焊接（点击下钻）">未焊接</th>' +
        '<th class="num" title="累计未放行（点击下钻）">未放行</th>' +
        '<th class="num" title="累计未交接（点击下钻）">未交接</th>' +
        '<th class="num" title="已落实 / 已排日计划管段数（点击下钻）">日计划(落实/已排)</th>' +
        '<th class="num">齐套率</th>' +
      '</tr></thead>';

      const tbodyRows = items.map(p => {
        const dt = p.install_req_date || '';
        const site = p.install_site || '';
        const hasUn = Number(p.un_handover || 0) > 0;
        const pal = p.fab_pallet || '';
        return '<tr>' +
          '<td><a href="javascript:void(0)" class="pj-pal-link" data-un-pal="' + esc(pal) + '" data-un-stage="' + (hasUn ? 'un_handover' : 'all') + '" title="点击查看该托盘' + (hasUn ? '未交接' : '全部') + '管段">' + esc(pal) + '</a></td>' +
          '<td>' + esc(p.area1) + '/' + esc(p.block) + '</td>' +
          '<td style="white-space:nowrap">' + (dt ? ('<b>' + esc(dt) + '</b>') : '<span style="color:var(--ink-4)">—</span>') + '</td>' +
          '<td style="white-space:nowrap">' + (site ? esc(site) : '<span style="color:var(--ink-4)">—</span>') + '</td>' +
          '<td>' + renderStructCell(p, hasUn) + '</td>' +
          '<td class="num"><button type="button" class="pj-un-btn" style="color:var(--ink)" data-un-pal="' + esc(pal) + '" data-un-stage="all" title="查看该托盘全部 ' + p.total + ' 根管段">' + p.total + '</button></td>' +
          '<td class="num">' + fmt(p.wt_t, 2) + '</td>' +
          renderUnfinishedCell(pal, 'un_mat_ready', p.un_mat_ready, '未配齐') +
          renderUnfinishedCell(pal, 'un_open', p.un_open, '未开料') +
          renderUnfinishedCell(pal, 'un_cut', p.un_cut, '未下料') +
          renderUnfinishedCell(pal, 'un_fit', p.un_fit, '未组对') +
          renderUnfinishedCell(pal, 'un_weld', p.un_weld, '未焊接') +
          renderUnfinishedCell(pal, 'un_release', p.un_release, '未放行') +
          renderUnfinishedCell(pal, 'un_handover', p.un_handover, '未交接') +
          renderGroupDailyPlanCell('data-un-pal', pal, p) +
          '<td class="num">' + fmt(p.handover_pct, 1) + '%</td>' +
        '</tr>';
      }).join('') || '<tr><td colspan="16" class="ctr">暂无托盘数据</td></tr>';

      tbl.innerHTML = thead + '<tbody>' + tbodyRows + '</tbody>';
      tbl.querySelectorAll('[data-un-pal]').forEach(el => {
        el.addEventListener('click', e => {
          e.preventDefault();
          e.stopPropagation();
          setDailyPlanFilter(el.dataset.dpDrill || '');
          if (window.PROJECT && typeof window.PROJECT.drillToSpools === 'function') {
            window.PROJECT.drillToSpools(Object.assign({}, activeSpoolFilters(), {
              mode: 'spool',
              pallet: el.dataset.unPal,
              stage: el.dataset.dpDrill ? 'all' : (el.dataset.unStage || 'un_handover'),
            }));
          }
        });
      });
      return;
    }

    if (isOffshoreSpool) {
      const thead = '<thead><tr>' +
        '<th>管段号</th><th>区域/分段</th><th>内场班组</th><th>材质 · 寸径(DN)</th><th class="num">重量(kg)</th>' +
        '<th>当前阶段</th><th class="num">滞留(天)</th><th>日计划落实</th>' +
        '<th>下料</th><th>组对</th><th>焊接</th><th>试压 / 报告</th><th>放行 / 报告</th><th>交接集配</th>' +
        '<th>吊装日期</th><th>安装班组</th><th>安装完成</th><th>变更单 / 版本</th><th>现场异常</th>' +
      '</tr></thead>';
      const tbodyRows = items.map((s, idx) => {
        const dwellHtml = s.dwell_days != null
          ? '<span class="pj-pill ' + (s.dwell_days > 14 ? 'bad' : (s.dwell_days > 7 ? 'warn' : 'muted')) + '">' + s.dwell_days + '天</span>'
          : '—';
        const hasExc = !!(s.exc_cat1 || s.exc_cat2 || s.exc_descr);
        const excHtml = hasExc
          ? '<span class="pj-pill warn" title="' + esc(s.exc_tooltip || '') + '">' + esc(s.exc_cat1 || '异常') + '</span>'
          : '<span style="color:var(--ink-4)">—</span>';
        const testCell = s.test_date
          ? (esc(s.test_date) + (s.test_report ? ('<div class="pj-struct-sub" title="试压报告：' + esc(s.test_report) + (s.test_pressure_actual ? ' / 压力 ' + esc(s.test_pressure_actual) : '') + '">' + esc(s.test_report.slice(-14)) + '</div>') : ''))
          : '—';
        const relCell = s.release_date
          ? (esc(s.release_date) + (s.release_report ? ('<div class="pj-struct-sub" title="放行报告：' + esc(s.release_report) + '">' + esc(s.release_report.slice(-14)) + '</div>') : ''))
          : '—';
        const dcrCell = (s.dcr_no || (s.revision && s.revision !== '00'))
          ? ((s.dcr_no ? ('<span class="pj-pill warn" title="' + esc(s.dcr_no) + '">' + esc(s.dcr_no.slice(-12)) + '</span>') : '') + (s.revision ? (' <span class="pj-struct-sub">v' + esc(s.revision) + '</span>') : ''))
          : '<span style="color:var(--ink-4)">' + esc(s.revision ? ('v' + s.revision) : '—') + '</span>';
        return '<tr>' +
          '<td><b>' + esc(s.spool_no) + '</b>' + (s.is_excluded ? ' <span class="pj-pill muted">' + esc(s.exclude_reason) + '</span>' : '') + '</td>' +
          '<td>' + esc(s.area1) + '/' + esc(s.block) + '</td>' +
          '<td>' + esc(s.assigned_team) + '</td>' +
          '<td>' + esc(s.material) + ' · <b>' + fmt(s.inch_dia, 2) + '"</b> <span style="color:var(--ink-4)">(DN' + fmt(s.dn_mm, 0) + ')</span></td>' +
          '<td class="num">' + fmt(s.weight_kg, 1) + '</td>' +
          '<td><span class="pj-pill ' + (s.current_stage === 'handover' ? 'ok' : (s.current_stage === 'not_started' ? 'muted' : 'blue')) + '">' + esc(s.stage_label) + '</span></td>' +
          '<td class="num">' + dwellHtml + '</td>' +
          '<td>' + renderDailyPlanCell(s, idx) + '</td>' +
          '<td>' + esc(s.cut_date || '—') + '</td>' +
          '<td>' + esc(s.fit_date || '—') + '</td>' +
          '<td>' + esc(s.weld_date || '—') + '</td>' +
          '<td>' + testCell + '</td>' +
          '<td>' + relCell + '</td>' +
          '<td>' + esc(s.handover_date || '—') + '</td>' +
          '<td>' + (s.hoist_date ? ('<span style="color:#7c3aed;font-weight:600">' + esc(s.hoist_date) + '</span>') : '—') + '</td>' +
          '<td>' + esc(s.install_team || '—') + '</td>' +
          '<td>' + (s.install_done_date ? ('<span style="color:var(--green);font-weight:600">' + esc(s.install_done_date) + '</span>') : '—') + '</td>' +
          '<td>' + dcrCell + '</td>' +
          '<td>' + excHtml + '</td>' +
        '</tr>';
      }).join('') || '<tr><td colspan="19" class="ctr">暂无匹配管段</td></tr>';
      tbl.innerHTML = thead + '<tbody>' + tbodyRows + '</tbody>';
      bindDailyPlanModalClicks(tbl, items);
      const clrBlk = $('pjClrBlk');
      if (clrBlk && clrBlk.parentElement && !$('pjBackToPallet')) {
        const backBtn = document.createElement('button');
        backBtn.type = 'button';
        backBtn.id = 'pjBackToPallet';
        backBtn.className = 'btn';
        backBtn.style.cssText = 'margin-left:8px;margin-bottom:8px;height:26px;padding:0 10px;font-size:12px';
        backBtn.textContent = '← 返回分段聚合';
        backBtn.addEventListener('click', handleBackToPallet);
        clrBlk.parentElement.insertAdjacentElement('afterend', backBtn);
      }
      return;
    }

    // 管段明细视图（含材料配齐、已开料、结构制作状态及异常明细三列）
    const thead = '<thead><tr>' +
      '<th>管段号</th><th>区域/分段</th><th>制作托盘</th>' +
      '<th title="按安装需求日期升序排序（空值置底）">安装需求日期 ↑</th>' +
      '<th>结构制作状态</th><th>应属班组</th><th>材质/DN</th><th class="num">重量(kg)</th>' +
      '<th>当前阶段</th><th class="num">滞留(天)</th><th>日计划落实</th>' +
      '<th>材料配齐</th><th>已开料</th><th>下料</th><th>组对</th><th>焊接</th><th>放行</th><th>交接集配</th>' +
      '<th>异常大类</th><th>异常小类</th><th>异常描述</th>' +
    '</tr></thead>';

    const tbodyRows = items.map((s, idx) => {
      const dwellHtml = s.dwell_days != null
        ? '<span class="pj-pill ' + (s.dwell_days > 14 ? 'bad' : (s.dwell_days > 7 ? 'warn' : 'muted')) + '">' + s.dwell_days + '天</span>'
        : '—';
      const dt = s.install_req_date || '';
      const hasUn = s.current_stage !== 'handover';
      const hasExc = !!(s.exc_cat1 || s.exc_cat2 || s.exc_descr);
      const excTip = s.exc_tooltip || '';
      const cat1Html = hasExc
        ? '<span class="pj-pill warn" title="' + esc(excTip) + '">' + esc(s.exc_cat1 || '异常') + (s.exc_count > 1 ? ' +' + (s.exc_count - 1) : '') + '</span>'
        : '<span style="color:var(--ink-4)">—</span>';
      const cat2Html = s.exc_cat2 ? ('<span title="' + esc(excTip) + '">' + esc(s.exc_cat2) + '</span>') : '<span style="color:var(--ink-4)">—</span>';
      const descrHtml = s.exc_descr
        ? ('<span class="pj-exc-desc" title="' + esc(excTip) + '">' + esc(s.exc_descr) + '</span>')
        : '<span style="color:var(--ink-4)">—</span>';

      return '<tr>' +
        '<td><b>' + esc(s.spool_no) + '</b>' + (s.is_excluded ? ' <span class="pj-pill muted">' + esc(s.exclude_reason) + '</span>' : '') + '</td>' +
        '<td>' + esc(s.area1) + '/' + esc(s.block) + '</td>' +
        '<td>' + esc(s.fab_pallet) + '</td>' +
        '<td style="white-space:nowrap">' + (dt ? ('<b>' + esc(dt) + '</b>') : '<span style="color:var(--ink-4)">—</span>') + '</td>' +
        '<td>' + renderStructCell(s, hasUn) + '</td>' +
        '<td>' + esc(s.assigned_team) + '</td>' +
        '<td>' + esc(s.material) + ' · DN' + fmt(s.dn_mm, 0) + '</td>' +
        '<td class="num">' + fmt(s.weight_kg, 1) + '</td>' +
        '<td><span class="pj-pill ' + (s.current_stage === 'handover' ? 'ok' : (s.current_stage === 'not_started' ? 'muted' : 'blue')) + '">' + esc(s.stage_label) + '</span></td>' +
        '<td class="num">' + dwellHtml + '</td>' +
        '<td>' + renderDailyPlanCell(s, idx) + '</td>' +
        '<td>' + esc(s.mat_ready_date || '—') + '</td>' +
        '<td>' + esc(s.open_date || '—') + '</td>' +
        '<td>' + esc(s.cut_date || '—') + '</td>' +
        '<td>' + esc(s.fit_date || '—') + '</td>' +
        '<td>' + esc(s.weld_date || '—') + '</td>' +
        '<td>' + esc(s.release_date || '—') + '</td>' +
        '<td>' + esc(s.handover_date || '—') + '</td>' +
        '<td>' + cat1Html + '</td>' +
        '<td>' + cat2Html + '</td>' +
        '<td>' + descrHtml + '</td>' +
      '</tr>';
    }).join('') || '<tr><td colspan="21" class="ctr">暂无匹配管段</td></tr>';

    tbl.innerHTML = thead + '<tbody>' + tbodyRows + '</tbody>';
    bindDailyPlanModalClicks(tbl, items);

    // 若从托盘下钻而来，在托盘筛选胶囊旁提供一键返回托盘聚合按钮
    const clrPal = $('pjClrPal');
    if (clrPal && clrPal.parentElement && !$('pjBackToPallet')) {
      const backBtn = document.createElement('button');
      backBtn.type = 'button';
      backBtn.id = 'pjBackToPallet';
      backBtn.className = 'btn';
      backBtn.style.cssText = 'margin-left:8px;margin-bottom:8px;height:26px;padding:0 10px;font-size:12px';
      backBtn.textContent = '← 返回托盘聚合';
      backBtn.addEventListener('click', handleBackToPallet);
      clrPal.parentElement.insertAdjacentElement('afterend', backBtn);
    }
  }

  function openDemandImportModal() {
    if (!canDemandImport()) { toast('无「需求计划导入」权限', true); return; }
    let selectedFile = null;
    let previewRes = null;

    $('excModalTitle').textContent = '管段需求计划导入（按预制托盘号关联安装需求日期与分段结构状态）';
    $('excModalBody').innerHTML =
      '<div class="form-grid">' +
        '<div class="field"><label>项目号</label><input id="pjDemProj" type="text" value="' + esc(currentProjectNo()) + '" placeholder="如 S416-1"></div>' +
        '<div class="field"><label>选择需求计划表 (.xlsx)</label><input id="pjDemFile" type="file" accept=".xlsx,.xlsm"></div>' +
      '</div>' +
      '<div style="margin-top:8px;font-size:12px;color:var(--ink-2)">' +
        '<label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer">' +
          '<input type="checkbox" id="pjDemReplace"> 清空该项目原有需求计划后全量覆盖（默认按预制托盘号合并更新）' +
        '</label>' +
      '</div>' +
      '<div id="pjDemPreviewBox" style="margin-top:10px;font-size:12px;color:var(--ink-3)">支持《管段需求计划.xlsx》（需含「预制托盘号」「安装需求日期」，并自动关联切割开始~分段涂装开始 5 列实际日期生成分段结构状态）。</div>';
    $('excModalFoot').innerHTML =
      '<button class="btn" id="pjDemCancel">取消</button>' +
      '<button class="btn primary" id="pjDemPreviewBtn">第一步：解析并预览匹配</button>' +
      '<button class="btn primary" id="pjDemCommitBtn" style="display:none">第二步：确认导入需求计划</button>';

    $('pjDemCancel').onclick = () => EXC.closeModal();
    $('pjDemFile').onchange = e => {
      selectedFile = e.target.files && e.target.files[0];
      previewRes = null;
      $('pjDemCommitBtn').style.display = 'none';
    };

    $('pjDemPreviewBtn').onclick = async () => {
      const proj = ($('pjDemProj').value || '').trim();
      if (!proj) { toast('请输入项目号', true); return; }
      if (!selectedFile) { toast('请选择 Excel 文件', true); return; }
      $('pjDemPreviewBox').innerHTML = '正在解析需求计划并匹配库内托盘，请稍候…';
      try {
        const fd = new FormData();
        fd.append('project_no', proj);
        fd.append('file', selectedFile);
        const r = await rawFetch('/api/project/demand/preview_xlsx', {
          method: 'POST', credentials: 'same-origin', headers: { 'X-APS-Client': '1' }, body: fd,
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || !j.ok) throw new Error(j.error || ('预览失败 ' + r.status));
        previewRes = j;

        const rangeStr = (j.date_min && j.date_max) ? (j.date_min + ' ~ ' + j.date_max) : '—';
        const unmHtml = (j.unmatched_samples && j.unmatched_samples.length)
          ? '<div style="margin-top:6px;font-size:12px;color:var(--ink-3)">未在当前管段台账中找到的托盘示例（将仍入库保存，后续导入管段后自动关联）：' + esc(j.unmatched_samples.join('、')) + '</div>'
          : '';
        $('pjDemPreviewBox').innerHTML =
          '<div style="color:var(--ink);font-weight:600">文件：' + esc(j.filename) + ' · 安装需求日期区间：' + esc(rangeStr) + '</div>' +
          '<div class="pj-diff-grid">' +
            '<div class="pj-diff-box"><div class="v">' + j.total_rows + '</div><div class="k">需求托盘数' + (j.dup_merged_cnt ? '(合并重行' + j.dup_merged_cnt + ')' : '') + '</div></div>' +
            '<div class="pj-diff-box"><div class="v" style="color:var(--blue)">' + j.with_date_cnt + '</div><div class="k">含安装需求日期</div></div>' +
            '<div class="pj-diff-box"><div class="v" style="color:var(--green)">' + j.matched_pallets + '</div><div class="k">匹配库内托盘</div></div>' +
            '<div class="pj-diff-box"><div class="v" style="color:var(--green)">' + j.matched_spools + '</div><div class="k">覆盖有效管段</div></div>' +
            '<div class="pj-diff-box"><div class="v" style="color:var(--orange)">' + j.unmatched_pallets + '</div><div class="k">库内暂无托盘</div></div>' +
            '<div class="pj-diff-box"><div class="v">' + j.existing_cnt + '</div><div class="k">库中原有计划数</div></div>' +
          '</div>' +
          unmHtml;
        $('pjDemCommitBtn').style.display = '';
      } catch (e) {
        $('pjDemPreviewBox').innerHTML = '<div class="pj-danger-box">预览失败：' + esc(e.message) + '</div>';
      }
    };

    $('pjDemCommitBtn').onclick = async () => {
      if (!previewRes || !selectedFile) return;
      const replaceMode = !!($('pjDemReplace') && $('pjDemReplace').checked);
      $('pjDemCommitBtn').disabled = true;
      $('pjDemCommitBtn').textContent = '正在导入…';
      try {
        const fd = new FormData();
        fd.append('project_no', previewRes.project_no);
        fd.append('file', selectedFile);
        if (replaceMode) fd.append('replace', '1');
        const r = await rawFetch('/api/project/demand/import_xlsx', {
          method: 'POST', credentials: 'same-origin', headers: { 'X-APS-Client': '1' }, body: fd,
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || !j.ok) throw new Error(j.error || ('导入失败 ' + r.status));
        EXC.closeModal();
        toast('需求计划导入完成：共 ' + j.total_rows + ' 个托盘，匹配 ' + j.matched_pallets + ' 个托盘（覆盖 ' + j.matched_spools + ' 根管段）');
        const refreshBtn = $('pjBtnRefresh');
        if (refreshBtn) refreshBtn.click();
      } catch (e) {
        toast('导入失败：' + e.message, true);
        $('pjDemCommitBtn').disabled = false;
        $('pjDemCommitBtn').textContent = '第二步：确认导入需求计划';
      }
    };

    if (window.EXC && EXC.setModalSize) EXC.setModalSize('wide');
    $('excMask').classList.add('active');
  }

  function ensureStageOptions() {
    const sel = $('pjSpStage');
    if (sel && sel.dataset.unOptsAdded !== '1') {
      sel.dataset.unOptsAdded = '1';
      const grp = document.createElement('optgroup');
      grp.label = '按未完成工序筛选';
      UN_STAGES.forEach(st => {
        const opt = document.createElement('option');
        opt.value = st.key;
        opt.textContent = st.label;
        grp.appendChild(opt);
      });
      sel.appendChild(grp);
    }
    const excl = $('pjSpExcl');
    if (excl && !$('pjSpDailyPlan')) {
      const dpSel = document.createElement('select');
      dpSel.id = 'pjSpDailyPlan';
      dpSel.className = 'pj-select';
      dpSel.title = '按日计划落实状态筛选';
      dpSel.innerHTML =
        '<option value="">日计划：全部</option>' +
        '<option value="none">未排日计划</option>' +
        '<option value="overdue">日计划已逾期</option>' +
        '<option value="planned">日计划进行中</option>' +
        '<option value="done">日计划已落实</option>' +
        '<option value="has">已排日计划(全部)</option>';
      dpSel.value = dailyPlanFilter;
      dpSel.addEventListener('change', () => {
        dailyPlanFilter = dpSel.value || '';
        const modeSpoolBtn = document.querySelector('#project-view-spools [data-sp-mode="spool"]');
        if (dailyPlanFilter && modeSpoolBtn && !modeSpoolBtn.classList.contains('active')) {
          modeSpoolBtn.click();
          return;
        }
        excl.dispatchEvent(new Event('change'));
      });
      excl.insertAdjacentElement('afterend', dpSel);
    }
    const expBtn = $('pjSpExport');
    if (expBtn && !expBtn.dataset.dpExportBound) {
      expBtn.dataset.dpExportBound = '1';
      expBtn.addEventListener('click', e => {
        if (!dailyPlanFilter) return;
        e.preventDefault();
        e.stopImmediatePropagation();
        const proj = currentProjectNo();
        if (!proj) return;
        const qs = new URLSearchParams({
          project: proj,
          area1: ($('pjSpArea1') && $('pjSpArea1').value) || '',
          block: lastReqBlock || '',
          pallet: lastReqPallet || '',
          stage: ($('pjSpStage') && $('pjSpStage').value) || '',
          team: ($('pjSpTeam') && $('pjSpTeam').value) || '',
          material: ($('pjSpMat') && $('pjSpMat').value) || '',
          dn_band: ($('pjSpDn') && $('pjSpDn').value) || '',
          wip_overdue: ($('pjSpWipOver') && $('pjSpWipOver').value) || '',
          excluded: ($('pjSpExcl') && $('pjSpExcl').value) || '0',
          q: ($('pjSpSearch') && $('pjSpSearch').value) || '',
          daily_plan: dailyPlanFilter,
        });
        window.location.href = '/api/project/spools/export?' + qs.toString();
      }, true);
    }
  }

  function ensureDefaultPalletMode() {
    if (defaultedPallet) return;
    const spoolBtn = document.querySelector('#project-view-spools [data-sp-mode="spool"]');
    const palletBtn = document.querySelector('#project-view-spools [data-sp-mode="pallet"]');
    if (!spoolBtn || !palletBtn) return;
    defaultedPallet = true;
    // 将「托盘聚合」置于「管段明细」左侧并设为默认
    if (palletBtn.parentElement === spoolBtn.parentElement && spoolBtn.nextSibling === palletBtn) {
      palletBtn.parentElement.insertBefore(palletBtn, spoolBtn);
    }
    if (!palletBtn.classList.contains('active') && !lastSpoolsData) {
      palletBtn.click();
    }
  }

  function mountDemandUi() {
    injectStyles();
    const impBtn = $('pjBtnImport');
    if (impBtn && !$('pjBtnDemandImport')) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn';
      btn.id = 'pjBtnDemandImport';
      btn.textContent = '需求计划导入';
      btn.addEventListener('click', openDemandImportModal);
      impBtn.insertAdjacentElement('afterend', btn);
      syncDemandBtnPerm();
    }

    ensureStageOptions();
    ensureDefaultPalletMode();

    const wrap = $('pjSpoolsTableWrap');
    if (wrap && !wrap._demandObsBound) {
      wrap._demandObsBound = true;
      const mo = new MutationObserver(() => enhanceSpoolsTable());
      mo.observe(wrap, { childList: true });
      enhanceSpoolsTable();
    }

    if (window.PROJECT && typeof window.PROJECT.drillToSpools === 'function' && !window.PROJECT._demandDrillWrapped) {
      window.PROJECT._demandDrillWrapped = true;
      const origDrill = window.PROJECT.drillToSpools;
      window.PROJECT.drillToSpools = function (opts) {
        const restoring = !!(window.APS_DRILL && typeof window.APS_DRILL.isRestoring === 'function' && window.APS_DRILL.isRestoring());
        if (!restoring && !skipDrillPush && window.APS_DRILL && typeof window.APS_DRILL.push === 'function') {
          const snap = captureProjectSnapshot();
          window.APS_DRILL.push({
            page: 'project',
            subView: snap.subView,
            scrollY: snap.scrollY,
            label: snap.label,
            restore: () => restoreProjectSnapshot(snap),
          });
        }
        return origDrill(opts || {});
      };
    }

    if (window.PROJECT && typeof window.PROJECT.applyPerm === 'function' && !window.PROJECT._demandPermWrapped) {
      window.PROJECT._demandPermWrapped = true;
      const origApply = window.PROJECT.applyPerm;
      window.PROJECT.applyPerm = function () {
        origApply();
        syncDemandBtnPerm();
      };
      window.PROJECT.openDemandImportModal = openDemandImportModal;
    }
  }

  function scheduleMount() {
    mountDemandUi();
    if (!$('pjBtnDemandImport') || !$('pjSpoolsTableWrap') || !defaultedPallet) {
      let tries = 0;
      const timer = setInterval(() => {
        tries += 1;
        mountDemandUi();
        if (($('pjBtnDemandImport') && $('pjSpoolsTableWrap') && defaultedPallet) || tries >= 40) {
          clearInterval(timer);
        }
      }, 150);
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', scheduleMount);
  else scheduleMount();
  window.addEventListener('load', () => { mountDemandUi(); syncDemandBtnPerm(); });
})();
