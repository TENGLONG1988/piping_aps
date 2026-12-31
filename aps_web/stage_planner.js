/* ==========================================================================
   计划管理 · 配料与组对计划工作台（stage_planner.js）
   挂载于「计划管理 -> 配料与组对计划」
   「前紧后顺」双模排产：
     - 前道：配料波次日计划 + 组对班组日负荷计划（到班组/工位组，不锁死工人胎架）
     - 后道：焊接 → 当晚 NDT / 次日 14:00 闸门 → 试压 → 放行交接顺流推演 + 在制滞留预警
   ========================================================================== */
(function () {
  'use strict';

  const ST = {
    mounted: false,
    tab: 'overview', // overview | kitting | fitup | stalls
    overview: null,
    runId: null,
    projectNo: 'all',
    startDate: new Date().toISOString().slice(0, 10),
    horizonDays: 14,
    // 明细过滤
    filterWc: 'all',
    filterDate: 'all',
    filterDue: 'all',
    q: '',
    page: 1,
    pageSize: 60,
    itemsData: null,
    // 滞留预警
    stallsData: null,
    fitStallDays: 3,
    weldStallDays: 3,
    releaseStallDays: 2,
    loading: false,
  };

  function $(id) { return document.getElementById(id); }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function toast(msg, isErr) {
    if (window.EXC && typeof window.EXC.toast === 'function') {
      window.EXC.toast(msg, isErr);
      return;
    }
    const el = $('toast');
    if (!el) return;
    el.textContent = msg;
    el.className = 'toast show' + (isErr ? ' err' : '');
    clearTimeout(el._t);
    el._t = setTimeout(() => { el.className = 'toast'; }, 3000);
  }

  function canEdit() {
    if (!window.EXC || typeof window.EXC.perm !== 'function') return false;
    return !!(window.EXC.perm('plan_edit') || window.EXC.perm('users'));
  }

  function apiFetch(path, body) {
    const opts = {
      method: body ? 'POST' : 'GET',
      credentials: 'same-origin',
      headers: { 'X-APS-Client': '1' },
    };
    if (body) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(async r => {
      let j = {};
      try { j = await r.json(); } catch (_) {}
      if (!r.ok || j.ok === false) {
        const err = new Error(j.error || ('请求失败 (' + r.status + ')'));
        err.status = r.status;
        throw err;
      }
      return j;
    });
  }

  /* ---------- 1. 菜单与视图挂载 ---------- */
  function injectNavAndView() {
    if (ST.mounted) return;
    const planMain = document.querySelector('#app-plan > .main');
    if (!planMain) return;
    ST.mounted = true;

    document.querySelectorAll('.tree-l2[data-owner="plan"]').forEach(menu => {
      if (menu.querySelector('[data-plan-view="stage_plan"]')) return;
      const a = document.createElement('a');
      a.className = 'nav-item';
      a.dataset.planView = 'stage_plan';
      a.innerHTML =
        '<span class="ni"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
        '<rect x="3" y="4" width="7" height="7" rx="1.5"/><rect x="14" y="4" width="7" height="7" rx="1.5"/>' +
        '<rect x="3" y="14" width="7" height="7" rx="1.5"/><path d="M14 17.5h7"/><path d="M17.5 14v7"/></svg></span>' +
        '<span>配料与组对计划</span>';
      a.addEventListener('click', e => {
        e.preventDefault();
        e.stopPropagation();
        openStagePlanView();
      });
      const cfgItem = menu.querySelector('[data-plan-view="sched_cfg"]');
      if (cfgItem) {
        menu.insertBefore(a, cfgItem);
      } else {
        menu.appendChild(a);
      }
    });

    if (!$('plan-view-stage_plan')) {
      const sec = document.createElement('section');
      sec.className = 'view';
      sec.id = 'plan-view-stage_plan';
      sec.innerHTML = '<div id="stagePlannerRoot"></div>';
      planMain.appendChild(sec);
    }

    // 切换其他子菜单时隐藏本视图
    document.addEventListener('click', e => {
      const nav = e.target && e.target.closest && e.target.closest('.tree-l2[data-owner="plan"] .nav-item');
      if (!nav || nav.dataset.planView === 'stage_plan') return;
      const sec = $('plan-view-stage_plan');
      if (sec) sec.classList.remove('active');
      document.querySelectorAll('.tree-l2[data-owner="plan"] [data-plan-view="stage_plan"]').forEach(el => {
        el.classList.remove('active');
      });
    }, true);
  }

  function openStagePlanView() {
    if (typeof window.switchPage === 'function') {
      window.switchPage('plan');
    } else {
      document.querySelectorAll('.app-shell').forEach(s => s.classList.remove('active'));
      const appPlan = $('app-plan');
      if (appPlan) appPlan.classList.add('active');
    }
    document.querySelectorAll('#app-plan > .main > .view').forEach(v => v.classList.remove('active'));
    const sec = $('plan-view-stage_plan');
    if (sec) sec.classList.add('active');
    document.querySelectorAll('.tree-l2[data-owner="plan"] .nav-item').forEach(el => {
      el.classList.toggle('active', el.dataset.planView === 'stage_plan');
    });
    loadOverview();
  }

  /* ---------- 2. 数据加载 ---------- */
  async function loadOverview(runId) {
    ST.loading = true;
    render();
    try {
      const qs = new URLSearchParams();
      if (runId) qs.set('run_id', String(runId));
      if (ST.projectNo && ST.projectNo !== 'all') qs.set('project_no', ST.projectNo);
      const res = await apiFetch('/api/stage-plan/overview?' + qs.toString());
      ST.overview = res;
      ST.runId = res.active_run ? res.active_run.id : null;
      if (res.active_run && !runId) {
        ST.startDate = res.active_run.start_date || ST.startDate;
        ST.horizonDays = res.active_run.horizon_days || ST.horizonDays;
      }
      if (ST.tab === 'kitting' || ST.tab === 'fitup') {
        await loadItems(false);
      } else if (ST.tab === 'stalls') {
        await loadStalls(false);
      }
    } catch (err) {
      toast(err.message || '加载排程总览失败', true);
    } finally {
      ST.loading = false;
      render();
    }
  }

  async function loadItems(doRender) {
    if (!ST.runId) {
      ST.itemsData = { items: [], total: 0, page: 1, page_size: ST.pageSize };
      if (doRender !== false) render();
      return;
    }
    const stage = ST.tab === 'kitting' ? 'kitting' : 'fitup';
    const qs = new URLSearchParams({
      run_id: String(ST.runId),
      stage,
      workcenter_code: ST.filterWc,
      plan_date: ST.filterDate,
      due_status: ST.filterDue,
      q: ST.q,
      page: String(ST.page),
      page_size: String(ST.pageSize),
    });
    try {
      ST.itemsData = await apiFetch('/api/stage-plan/items?' + qs.toString());
    } catch (err) {
      toast(err.message || '加载明细失败', true);
    }
    if (doRender !== false) render();
  }

  async function loadStalls(doRender) {
    const qs = new URLSearchParams({
      project_no: ST.projectNo,
      fit_stall_days: String(ST.fitStallDays),
      weld_stall_days: String(ST.weldStallDays),
      release_stall_days: String(ST.releaseStallDays),
    });
    try {
      ST.stallsData = await apiFetch('/api/stage-plan/wip-stalls?' + qs.toString());
    } catch (err) {
      toast(err.message || '加载滞留预警失败', true);
    }
    if (doRender !== false) render();
  }

  /* ---------- 3. 动作：一键生成 / 发布 / 手工微调 / 导出 ---------- */
  async function handleGenerate() {
    if (!canEdit()) return toast('当前账号无计划编辑权限', true);
    ST.loading = true;
    render();
    try {
      const res = await apiFetch('/api/stage-plan/generate', {
        project_no: ST.projectNo,
        start_date: ST.startDate,
        horizon_days: Number(ST.horizonDays) || 14,
      });
      ST.overview = res;
      ST.runId = res.active_run ? res.active_run.id : null;
      ST.page = 1;
      toast('已生成最新配料波次与组对班组日计划');
      if (ST.tab === 'kitting' || ST.tab === 'fitup') {
        await loadItems(false);
      }
    } catch (err) {
      toast(err.message || '生成计划失败', true);
    } finally {
      ST.loading = false;
      render();
    }
  }

  async function handlePublish() {
    if (!canEdit() || !ST.runId) return;
    try {
      await apiFetch('/api/stage-plan/publish', { run_id: ST.runId });
      toast('计划版本 #' + ST.runId + ' 已发布');
      await loadOverview(ST.runId);
    } catch (err) {
      toast(err.message || '发布失败', true);
    }
  }

  async function handleMoveItem(itemId, planDate, wcCode) {
    if (!canEdit()) return toast('当前账号无计划编辑权限', true);
    try {
      const res = await apiFetch('/api/stage-plan/item/move', {
        item_id: Number(itemId),
        plan_date: planDate,
        workcenter_code: wcCode,
      });
      if (res.warning) {
        toast('已微调，但触发红线提醒：' + res.warning, true);
      } else {
        toast('计划已微调，后道焊接/NDT(次日14:00)/试压日期已联动重算');
      }
      await loadOverview(ST.runId);
    } catch (err) {
      toast(err.message || '微调失败', true);
    }
  }

  function handleExport() {
    if (!ST.runId) return toast('请先生成计划后再导出', true);
    window.open('/api/stage-plan/export?run_id=' + encodeURIComponent(ST.runId), '_blank');
  }

  /* ---------- 4. 渲染 ---------- */
  function dueBadge(st) {
    const map = {
      on_time: ['正常', 'on_time'],
      at_risk: ['紧张(≤2天)', 'at_risk'],
      overdue: ['逾期风险', 'overdue'],
      no_due: ['无需求日', 'no_due'],
    };
    const [txt, cls] = map[st] || [st || '-', 'no_due'];
    return '<span class="sp-badge ' + cls + '">' + esc(txt) + '</span>';
  }

  function renderOverviewTab(ov) {
    const lm = ov.load_matrix || { dates: [], matrix: { kitting: [], fitup: [] }, overload_cells: 0 };
    const dates = lm.dates || [];
    if (!ov.active_run) {
      return '<div class="sp-card"><div class="sp-empty">暂无排程方案。请点击右上角 <strong>「一键生成计划」</strong>，系统将自动读取排程输入设置、双条件准入管段与车间日历生成配料波次与组对班组日负荷计划。</div></div>';
    }

    function renderMatrixSection(title, stageKey, rows) {
      if (!rows || !rows.length) {
        return '<div class="sp-card"><div class="sp-card-hdr"><div class="sp-card-title">' + esc(title) + '</div></div><div class="sp-empty">未配置启用中的工位/班组（可在「排程输入设置」中维护）</div></div>';
      }
      let h = '<div class="sp-card"><div class="sp-card-hdr"><div class="sp-card-title">' + esc(title) + '</div>' +
        '<span style="font-size:11px;color:var(--ink-3)">点击任意负荷格子可钻取当日该班组明细</span></div>' +
        '<div class="sp-table-scroll"><table class="sp-table"><thead><tr>' +
        '<th>班组 / 工位组</th><th>日产能红线</th>';
      dates.forEach(d => { h += '<th style="text-align:center">' + esc(d.slice(5)) + '</th>'; });
      h += '</tr></thead><tbody>';

      rows.forEach(row => {
        h += '<tr><td><strong>' + esc(row.name) + '</strong><div style="font-size:11px;color:var(--ink-3)">' + esc(row.team_name) + ' · ' + esc(row.code) + '</div></td>' +
          '<td>' + esc(row.daily_cap_value) + ' ' + esc(row.cap_unit) + '</td>';
        (row.cells || []).forEach(c => {
          const lbl = c.status === 'off' ? '休/检' : (c.used + '/' + c.cap);
          const sub = c.status === 'off' ? '0%' : (c.pct + '%' + (c.has_overtime ? ' ·加班' : ''));
          h += '<td class="sp-hm-cell" data-drill-stage="' + stageKey + '" data-drill-wc="' + esc(row.code) + '" data-drill-date="' + esc(c.date) + '">' +
            '<div class="sp-hm-pill ' + esc(c.status) + '"><span>' + esc(lbl) + '</span><span style="font-size:10px;opacity:.8">' + esc(sub) + '</span></div></td>';
        });
        h += '</tr>';
      });
      h += '</tbody></table></div></div>';
      return h;
    }

    return (
      renderMatrixSection('一、组对班组日负荷热力图（全车间总节拍器 · 到班组/工位组）', 'fitup', lm.matrix.fitup) +
      renderMatrixSection('二、配料发料区日工时负荷（小时/天 · 按大/中/小管工时当量核算）', 'kitting', lm.matrix.kitting)
    );
  }

  function renderItemsTab(ov, stage) {
    const editable = canEdit();
    const matrixRows = (ov.load_matrix && ov.load_matrix.matrix && ov.load_matrix.matrix[stage]) || [];
    const wcs = (stage === 'fitup' && matrixRows.length)
      ? matrixRows
      : (ov.workcenters || []).filter(w => w.stage === stage && w.enabled);
    const dates = (ov.load_matrix && ov.load_matrix.dates) || [];
    const data = ST.itemsData || { items: [], total: 0, page: 1, page_size: ST.pageSize };
    const items = data.items || [];

    let h = '<div class="sp-card">';
    h += '<div class="sp-card-hdr"><div class="sp-card-title">' +
      (stage === 'kitting' ? '配料波次日计划明细（按制作托盘波次发料）' : '组对班组日计划与后道顺流推演（含 NDT 次日 14:00 闸门）') +
      '</div><div class="sp-controls">';

    h += '<select id="spFltWc"><option value="all">全部班组/工位组</option>';
    wcs.forEach(w => {
      h += '<option value="' + esc(w.code) + '"' + (ST.filterWc === w.code ? ' selected' : '') + '>' + esc(w.name) + ' (' + esc(w.team_name) + ')</option>';
    });
    h += '</select>';

    h += '<select id="spFltDate"><option value="all">全部日期</option>';
    dates.forEach(d => {
      h += '<option value="' + esc(d) + '"' + (ST.filterDate === d ? ' selected' : '') + '>' + esc(d) + '</option>';
    });
    h += '</select>';

    if (stage === 'fitup') {
      h += '<select id="spFltDue">' +
        '<option value="all"' + (ST.filterDue === 'all' ? ' selected' : '') + '>全部交期状态</option>' +
        '<option value="overdue"' + (ST.filterDue === 'overdue' ? ' selected' : '') + '>仅逾期风险</option>' +
        '<option value="at_risk"' + (ST.filterDue === 'at_risk' ? ' selected' : '') + '>仅紧张(≤2天)</option>' +
        '<option value="on_time"' + (ST.filterDue === 'on_time' ? ' selected' : '') + '>仅正常</option>' +
        '</select>';
    }

    h += '<input type="text" id="spFltQ" placeholder="搜管段/托盘/分段..." value="' + esc(ST.q) + '" style="width:160px">';
    h += '</div></div>';

    if (!items.length) {
      h += '<div class="sp-empty">当前筛选条件下无排程明细。</div></div>';
      return h;
    }

    h += '<div class="sp-table-scroll"><table class="sp-table"><thead><tr>' +
      '<th>计划日期</th><th>班组 / 工位组</th><th>项目 / 托盘</th><th>管段号</th><th>材质 / DN / 寸径</th><th>安装需求日</th>';
    if (stage === 'fitup') {
      h += '<th>后道顺流推演（焊接 → NDT次日14:00 → 试压 → 交接）</th><th>交期状态</th>';
    } else {
      h += '<th>管径档位</th><th>物理载具（铁托盘 / 大管位）</th><th>实体包号</th><th>标准工时(分)</th>';
    }
    if (editable) h += '<th>微调</th>';
    h += '</tr></thead><tbody>';

    items.forEach(it => {
      h += '<tr data-item-id="' + it.id + '">';
      if (editable) {
        h += '<td><input type="date" class="sp-inline-edit sp-edit-date" value="' + esc(it.plan_date) + '"></td>';
        h += '<td><select class="sp-inline-edit sp-edit-wc">';
        wcs.forEach(w => {
          h += '<option value="' + esc(w.code) + '"' + (it.workcenter_code === w.code ? ' selected' : '') + '>' + esc(w.team_name) + ' · ' + esc(w.code) + '</option>';
        });
        h += '</select></td>';
      } else {
        h += '<td>' + esc(it.plan_date) + '</td><td>' + esc(it.team_name) + ' · ' + esc(it.workcenter_code) + '</td>';
      }
      h += '<td><strong>' + esc(it.project_no) + '</strong><div style="font-size:11px;color:var(--ink-3)">' + esc(it.fab_pallet || '-') + '</div></td>';
      h += '<td><strong>' + esc(it.spool_no) + '</strong></td>';
      h += '<td>' + esc(it.material || '-') + ' · DN' + esc(it.dn_mm || 0) + ' · <strong>' + esc(it.inch_dia) + '"</strong></td>';
      h += '<td>' + esc(it.install_req_date || '-') + '</td>';

      if (stage === 'fitup') {
        h += '<td><div class="sp-flow-chain">' +
          '<span class="sp-flow-node">焊 ' + esc((it.est_weld_date || '').slice(5)) + '</span>→' +
          '<span class="sp-flow-node ndt">NDT ' + esc((it.est_ndt_ready_at || '').slice(5)) + '</span>→' +
          '<span class="sp-flow-node">试 ' + esc((it.est_test_date || '').slice(5)) + '</span>→' +
          '<span class="sp-flow-node">交 ' + esc((it.est_handover_date || '').slice(5)) + '</span>' +
          '</div></td>';
        h += '<td>' + dueBadge(it.due_status) + '</td>';
      } else {
        const bCn = { small: '小管', medium: '中管', large: '大管' };
        const isGround = it.carrier_type === 'ground_slot';
        h += '<td><span class="sp-badge ' + (it.dn_band === 'large' ? 'at_risk' : 'on_time') + '">' + esc(bCn[it.dn_band] || it.dn_band || '-') + '</span></td>' +
          '<td>' + esc(it.carrier_name || it.carrier_code || '-') + (isGround ? ' <span class="sp-badge at_risk">不进铁托盘</span>' : '') + '</td>' +
          '<td>' + esc(it.pack_label || it.note || '-') + '</td>' +
          '<td><strong>' + (it.labor_min != null ? Number(it.labor_min).toFixed(1) : '-') + '</strong> 分</td>';
      }

      if (editable) {
        h += '<td><button class="sp-btn sp-save-move" style="height:26px;padding:0 8px;font-size:11px">保存</button></td>';
      }
      h += '</tr>';
    });

    h += '</tbody></table></div>';
    const totalPages = Math.max(1, Math.ceil((data.total || 0) / ST.pageSize));
    h += '<div class="sp-pager"><span>共 ' + (data.total || 0) + ' 条 · 第 ' + ST.page + '/' + totalPages + ' 页</span>' +
      '<div class="sp-controls"><button class="sp-btn" id="spPrevPage"' + (ST.page <= 1 ? ' disabled' : '') + '>上一页</button>' +
      '<button class="sp-btn" id="spNextPage"' + (ST.page >= totalPages ? ' disabled' : '') + '>下一页</button></div></div>';
    h += '</div>';
    return h;
  }

  function renderStallsTab() {
    const st = ST.stallsData || { summary: {}, items: [], ref_date: '' };
    const items = st.items || [];
    let h = '<div class="sp-card">';
    h += '<div class="sp-card-hdr"><div class="sp-card-title">后道在制滞留预警（基准日：' + esc(st.ref_date || '-') + '）</div>' +
      '<div class="sp-controls">' +
      '<label style="font-size:12px;color:var(--ink-2)">组对未焊≥<input type="number" id="spThrFit" min="1" max="30" value="' + ST.fitStallDays + '" style="width:54px;margin:0 4px">天</label>' +
      '<label style="font-size:12px;color:var(--ink-2)">焊完未试压≥<input type="number" id="spThrWeld" min="1" max="30" value="' + ST.weldStallDays + '" style="width:54px;margin:0 4px">天</label>' +
      '<label style="font-size:12px;color:var(--ink-2)">放行未交接≥<input type="number" id="spThrRel" min="1" max="30" value="' + ST.releaseStallDays + '" style="width:54px;margin:0 4px">天</label>' +
      '<button class="sp-btn" id="spRefreshStalls">刷新扫描</button>' +
      '</div></div>';

    if (!items.length) {
      h += '<div class="sp-empty">当前阈值下未发现后道超期滞留管段，工序流转顺畅。</div></div>';
      return h;
    }

    h += '<div class="sp-table-scroll"><table class="sp-table"><thead><tr>' +
      '<th>滞留环节</th><th>滞留天数</th><th>项目 / 托盘</th><th>管段号</th><th>责任班组</th><th>材质 / DN</th>' +
      '<th>组对日</th><th>焊接日</th><th>NDT 次日14:00 闸门备注</th><th>试压 / 放行日</th>' +
      '</tr></thead><tbody>';
    items.forEach(x => {
      const badgeCls = x.stalled_days >= 7 ? 'overdue' : 'at_risk';
      h += '<tr>' +
        '<td><span class="sp-badge ' + badgeCls + '">' + esc(x.stall_label) + '</span></td>' +
        '<td><strong style="color:#dc2626">' + x.stalled_days + ' 天</strong></td>' +
        '<td><strong>' + esc(x.project_no) + '</strong><div style="font-size:11px;color:var(--ink-3)">' + esc(x.fab_pallet || '-') + '</div></td>' +
        '<td><strong>' + esc(x.spool_no) + '</strong></td>' +
        '<td>' + esc(x.assigned_team || '-') + '</td>' +
        '<td>' + esc(x.material || '-') + ' · DN' + esc(x.dn_mm || 0) + '</td>' +
        '<td>' + esc(x.fit_date || '-') + '</td>' +
        '<td>' + esc(x.weld_date || '-') + '</td>' +
        '<td>' + esc(x.ndt_gate_note || '-') + '</td>' +
        '<td>' + esc(x.test_date || x.release_date || '-') + '</td>' +
        '</tr>';
    });
    h += '</tbody></table></div></div>';
    return h;
  }

  function render() {
    const root = $('stagePlannerRoot');
    if (!root) return;
    const ov = ST.overview || { active_run: null, runs: [], projects: [], workcenters: [], load_matrix: { overload_cells: 0 }, wip_stall_summary: {} };
    const run = ov.active_run;
    const summ = (run && run.summary) || {};
    const due = summ.due_counts || {};
    const stallSumm = ov.wip_stall_summary || {};
    const editable = canEdit();

    let html = '<div class="sp-wrap">';

    // 顶部控制栏
    html += '<div class="sp-header"><div class="sp-title-group">' +
      '<div class="sp-title">配料与组对计划' +
      (run ? (' <span class="sp-badge ' + esc(run.status) + '">' + (run.status === 'published' ? '已发布' : '草稿') + ' #' + run.id + '</span>') : '') +
      '</div><div class="sp-subtitle">前道三工序（下料→配料→组对）精排到班组日负荷；后道（焊接→NDT次日14:00→试压→放行交接）顺流推演与滞留预警</div></div>';

    html += '<div class="sp-controls">';
    html += '<select id="spProjSel"><option value="all">全部项目</option>';
    (ov.projects || []).forEach(p => {
      html += '<option value="' + esc(p) + '"' + (ST.projectNo === p ? ' selected' : '') + '>' + esc(p) + '</option>';
    });
    html += '</select>';
    html += '<input type="date" id="spStartDate" value="' + esc(ST.startDate) + '" title="排程起始日">';
    html += '<input type="number" id="spHorizon" min="3" max="60" value="' + esc(ST.horizonDays) + '" style="width:64px" title="排程滚动天数">';
    if (ov.runs && ov.runs.length) {
      html += '<select id="spRunSel" title="切换历史版本">';
      ov.runs.forEach(r => {
        html += '<option value="' + r.id + '"' + (ST.runId === r.id ? ' selected' : '') + '>#' + r.id + ' ' + esc(r.start_date) + ' (' + (r.status === 'published' ? '已发布' : '草稿') + ')</option>';
      });
      html += '</select>';
    }
    if (editable) {
      html += '<button class="sp-btn primary" id="spBtnGen"' + (ST.loading ? ' disabled' : '') + '>' + (ST.loading ? '排程中...' : '一键生成计划') + '</button>';
      if (run && run.status !== 'published') {
        html += '<button class="sp-btn success" id="spBtnPub">发布计划</button>';
      }
    }
    html += '<button class="sp-btn" id="spBtnExp"' + (!run ? ' disabled' : '') + '>导出 Excel</button>';
    html += '</div></div>';

    // KPI 卡片
    html += '<div class="sp-kpis">' +
      '<div class="sp-kpi" data-jump-tab="kitting"><div class="sp-kpi-lbl">配料载具与工时当量</div>' +
      '<div class="sp-kpi-val">' + (summ.kitting_carriers || summ.kitting_pallets || 0) + ' <span style="font-size:13px;font-weight:500">载具</span></div>' +
      '<div class="sp-kpi-sub">技术托盘 ' + (summ.kitting_tech_pallets || summ.kitting_pallets || 0) + ' · 大管地面位 ' + (summ.kitting_large_ground_slots || 0) + ' · ' + (summ.kitting_total_hours || 0) + 'h</div></div>' +

      '<div class="sp-kpi ok" data-jump-tab="fitup"><div class="sp-kpi-lbl">组对排产（管段 / 总寸径）</div>' +
      '<div class="sp-kpi-val">' + (summ.fitup_spools || 0) + ' <span style="font-size:13px;font-weight:500">根</span></div>' +
      '<div class="sp-kpi-sub">累计 ' + (summ.fitup_total_inch_dia || 0) + ' 寸径（到班组/工位组）</div></div>' +

      '<div class="sp-kpi ' + ((due.overdue || 0) > 0 ? 'danger' : 'ok') + '" data-jump-tab="fitup" data-jump-due="overdue"><div class="sp-kpi-lbl">推演逾期风险（含 NDT 14:00 闸门）</div>' +
      '<div class="sp-kpi-val">' + (due.overdue || 0) + '</div>' +
      '<div class="sp-kpi-sub">紧张(≤2天)：' + (due.at_risk || 0) + ' · 正常：' + (due.on_time || 0) + '</div></div>' +

      '<div class="sp-kpi ' + ((stallSumm.total || 0) > 0 ? 'warn' : 'ok') + '" data-jump-tab="stalls"><div class="sp-kpi-lbl">后道在制滞留预警</div>' +
      '<div class="sp-kpi-val">' + (stallSumm.total || 0) + '</div>' +
      '<div class="sp-kpi-sub">未焊 ' + (stallSumm.fit_done_no_weld || 0) + ' · 未试压 ' + (stallSumm.weld_done_no_test || 0) + ' · 未交接 ' + (stallSumm.release_done_no_handover || 0) + '</div></div>' +

      '<div class="sp-kpi ' + (((ov.load_matrix && ov.load_matrix.overload_cells) || 0) > 0 ? 'danger' : 'ok') + '" data-jump-tab="overview"><div class="sp-kpi-lbl">班组产能红线状态</div>' +
      '<div class="sp-kpi-val">' + ((ov.load_matrix && ov.load_matrix.overload_cells) || 0) + ' <span style="font-size:13px;font-weight:500">处超载</span></div>' +
      '<div class="sp-kpi-sub">缺件拦截 ' + ((summ.blocked_counts && summ.blocked_counts.kitting_shortage) || 0) + ' · 异常拦截 ' + ((summ.blocked_counts && summ.blocked_counts.open_exception) || 0) + '</div></div>' +
      '</div>';

    // 双模排产提示条
    html += '<div class="sp-mode-banner">' +
      '<span><strong>「组对拉动配料（Pull）+ 后道顺流推演」：</strong>先按管工项目分配与加班计划排定组对总节拍，再按提前期窗口倒排拉动配料波次（实体铁托盘/大管地面位）；后道焊接完成日 D 当晚 NDT、<strong>次日 14:00 出结果</strong>后自动推演试压与放行交接。</span>' +
      '</div>';

    // 4 个 Tab
    html += '<div class="sp-tabs">' +
      '<button class="sp-tab' + (ST.tab === 'overview' ? ' active' : '') + '" data-sp-tab="overview">班组日负荷热力图</button>' +
      '<button class="sp-tab' + (ST.tab === 'kitting' ? ' active' : '') + '" data-sp-tab="kitting">配料波次日计划</button>' +
      '<button class="sp-tab' + (ST.tab === 'fitup' ? ' active' : '') + '" data-sp-tab="fitup">组对班组日计划 & 后道推演</button>' +
      '<button class="sp-tab' + (ST.tab === 'stalls' ? ' active' : '') + '" data-sp-tab="stalls">后道在制滞留预警 (' + (stallSumm.total || 0) + ')</button>' +
      '</div>';

    if (ST.tab === 'overview') html += renderOverviewTab(ov);
    else if (ST.tab === 'kitting') html += renderItemsTab(ov, 'kitting');
    else if (ST.tab === 'fitup') html += renderItemsTab(ov, 'fitup');
    else html += renderStallsTab();

    html += '</div>';
    root.innerHTML = html;
    bindEvents(root);
  }

  function bindEvents(root) {
    const projSel = $('spProjSel');
    if (projSel) projSel.onchange = () => { ST.projectNo = projSel.value; loadOverview(ST.runId); };
    const startInp = $('spStartDate');
    if (startInp) startInp.onchange = () => { ST.startDate = startInp.value; };
    const horInp = $('spHorizon');
    if (horInp) horInp.onchange = () => { ST.horizonDays = Number(horInp.value) || 14; };
    const runSel = $('spRunSel');
    if (runSel) runSel.onchange = () => { ST.page = 1; loadOverview(Number(runSel.value)); };
    const btnGen = $('spBtnGen');
    if (btnGen) btnGen.onclick = handleGenerate;
    const btnPub = $('spBtnPub');
    if (btnPub) btnPub.onclick = handlePublish;
    const btnExp = $('spBtnExp');
    if (btnExp) btnExp.onclick = handleExport;

    root.querySelectorAll('[data-sp-tab]').forEach(btn => {
      btn.onclick = () => {
        ST.tab = btn.dataset.spTab;
        ST.page = 1;
        if (ST.tab === 'kitting' || ST.tab === 'fitup') {
          ST.filterWc = 'all';
          ST.filterDate = 'all';
          loadItems(true);
        } else if (ST.tab === 'stalls') {
          loadStalls(true);
        } else {
          render();
        }
      };
    });

    root.querySelectorAll('[data-jump-tab]').forEach(card => {
      card.onclick = () => {
        ST.tab = card.dataset.jumpTab;
        ST.filterWc = 'all';
        ST.filterDate = 'all';
        ST.filterDue = card.dataset.jumpDue || 'all';
        ST.page = 1;
        if (ST.tab === 'kitting' || ST.tab === 'fitup') loadItems(true);
        else if (ST.tab === 'stalls') loadStalls(true);
        else render();
      };
    });

    root.querySelectorAll('[data-drill-stage]').forEach(cell => {
      cell.onclick = () => {
        ST.tab = cell.dataset.drillStage;
        ST.filterWc = cell.dataset.drillWc;
        ST.filterDate = cell.dataset.drillDate;
        ST.filterDue = 'all';
        ST.page = 1;
        loadItems(true);
      };
    });

    const fWc = $('spFltWc');
    if (fWc) fWc.onchange = () => { ST.filterWc = fWc.value; ST.page = 1; loadItems(true); };
    const fDate = $('spFltDate');
    if (fDate) fDate.onchange = () => { ST.filterDate = fDate.value; ST.page = 1; loadItems(true); };
    const fDue = $('spFltDue');
    if (fDue) fDue.onchange = () => { ST.filterDue = fDue.value; ST.page = 1; loadItems(true); };
    const fQ = $('spFltQ');
    if (fQ) fQ.onkeydown = e => { if (e.key === 'Enter') { ST.q = fQ.value.trim(); ST.page = 1; loadItems(true); } };

    const prev = $('spPrevPage');
    if (prev) prev.onclick = () => { if (ST.page > 1) { ST.page--; loadItems(true); } };
    const next = $('spNextPage');
    if (next) next.onclick = () => { ST.page++; loadItems(true); };

    root.querySelectorAll('.sp-save-move').forEach(btn => {
      btn.onclick = () => {
        const tr = btn.closest('tr');
        const id = tr && tr.dataset.itemId;
        const dEl = tr && tr.querySelector('.sp-edit-date');
        const wEl = tr && tr.querySelector('.sp-edit-wc');
        if (id && dEl && wEl) {
          handleMoveItem(id, dEl.value, wEl.value);
        }
      };
    });

    const refStalls = $('spRefreshStalls');
    if (refStalls) {
      refStalls.onclick = () => {
        ST.fitStallDays = Number(($('spThrFit') && $('spThrFit').value) || 3);
        ST.weldStallDays = Number(($('spThrWeld') && $('spThrWeld').value) || 3);
        ST.releaseStallDays = Number(($('spThrRel') && $('spThrRel').value) || 2);
        loadStalls(true);
      };
    }
  }

  function boot() {
    injectNavAndView();
    if (!ST.mounted) {
      setTimeout(injectNavAndView, 300);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }

  window.STAGE_PLANNER = { open: openStagePlanView, reload: loadOverview };
})();
