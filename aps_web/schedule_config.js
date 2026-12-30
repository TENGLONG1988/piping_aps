/* ==========================================================================
   计划排布 · 排程输入设置中心（schedule_config.js）
   挂载于「计划管理 -> 排程输入设置」
   整合项目看板需求池、异常明细闭环状态、下料车间参数、配料/组对工位产能与人工缺件标记
   ========================================================================== */
(function () {
  'use strict';

  const ST = {
    mounted: false,
    tab: 'readiness', // readiness | policy | cutting | kitting | fitup
    cfg: null,
    readiness: null,
    projectNo: 'all',
    statusFilter: 'all',
    q: '',
    page: 1,
    pageSize: 50,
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
    el._t = setTimeout(() => { el.className = 'toast'; }, 2800);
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

  function canEdit() {
    if (!window.EXC || typeof window.EXC.perm !== 'function') return false;
    return !!(window.EXC.perm('plan_edit') || window.EXC.perm('users'));
  }

  /* ---------- 1. 菜单与视图挂载 ---------- */
  function injectNavAndView() {
    if (ST.mounted) return;
    const planMain = document.querySelector('#app-plan > .main');
    if (!planMain) return;
    ST.mounted = true;

    // 1) 在所有侧边栏的「计划管理」二级菜单末尾注入「排程输入设置」
    document.querySelectorAll('.tree-l2[data-owner="plan"]').forEach(menu => {
      if (menu.querySelector('[data-plan-view="sched_cfg"]')) return;
      const a = document.createElement('a');
      a.className = 'nav-item';
      a.dataset.planView = 'sched_cfg';
      a.innerHTML =
        '<span class="ni"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
        '<path d="M12 20a8 8 0 1 0 0-16 8 8 0 0 0 0 16Z"/><path d="M12 14a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z"/>' +
        '<path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/>' +
        '<path d="M2 12h2"/><path d="M20 12h2"/></svg></span><span>排程输入设置</span>';
      a.addEventListener('click', e => {
        e.preventDefault();
        e.stopPropagation();
        openSchedCfgView();
      });
      menu.appendChild(a);
    });

    // 2) 在 #app-plan > .main 下创建视图容器
    if (!$('plan-view-sched_cfg')) {
      const sec = document.createElement('section');
      sec.className = 'view';
      sec.id = 'plan-view-sched_cfg';
      sec.innerHTML = '<div id="schedCfgRoot"></div>';
      planMain.appendChild(sec);
    }

    // 3) 兼容其他计划子菜单点击时隐藏本视图
    document.querySelectorAll('.tree-l2[data-owner="plan"] .nav-item:not([data-plan-view="sched_cfg"])').forEach(a => {
      if (a._scHooked) return;
      a._scHooked = true;
      a.addEventListener('click', () => {
        const v = $('plan-view-sched_cfg');
        if (v) v.classList.remove('active');
        document.querySelectorAll('[data-plan-view="sched_cfg"]').forEach(n => n.classList.remove('active'));
      });
    });
  }

  function openSchedCfgView() {
    if (window.EXC && typeof window.EXC.switchPage === 'function') {
      window.EXC.switchPage('plan');
    }
    document.querySelectorAll('.tree-l2[data-owner="plan"] .nav-item').forEach(n =>
      n.classList.toggle('active', n.dataset.planView === 'sched_cfg')
    );
    document.querySelectorAll('#app-plan .view').forEach(s =>
      s.classList.toggle('active', s.id === 'plan-view-sched_cfg')
    );
    const t = $('planViewTitle');
    if (t) t.textContent = '排程输入设置';
    const cr = $('planCrumb');
    if (cr) cr.textContent = '计划管理 / 排程输入设置';
    const bf = $('planBoardFilters');
    if (bf) bf.style.display = 'none';
    loadAll();
  }

  /* ---------- 2. 数据加载 ---------- */
  async function loadAll() {
    ST.loading = true;
    render();
    try {
      const [cfg, rd] = await Promise.all([
        apiFetch('/api/schedule/config'),
        apiFetch(buildReadinessUrl()),
      ]);
      ST.cfg = cfg;
      ST.readiness = rd;
    } catch (err) {
      toast(err.message || '加载排程配置失败', true);
    } finally {
      ST.loading = false;
      render();
    }
  }

  function buildReadinessUrl() {
    const qs = new URLSearchParams({
      project_no: ST.projectNo || 'all',
      status: ST.statusFilter || 'all',
      q: ST.q || '',
      page: String(ST.page || 1),
      page_size: String(ST.pageSize || 50),
    });
    return '/api/schedule/readiness?' + qs.toString();
  }

  async function reloadReadiness() {
    try {
      ST.readiness = await apiFetch(buildReadinessUrl());
      render();
    } catch (err) {
      toast(err.message || '刷新准入池失败', true);
    }
  }

  /* ---------- 3. 主渲染入口 ---------- */
  function render() {
    const root = $('schedCfgRoot');
    if (!root) return;
    const tabs = [
      ['readiness', '① 准入池与齐套检查'],
      ['policy', '② 全局日历与策略'],
      ['cutting', '③ 下料工序（已整合）'],
      ['kitting', '④ 配料工序配置'],
      ['fitup', '⑤ 组对工序配置'],
    ];
    let html = '<div class="sc-tabs" role="tablist">' +
      tabs.map(([k, label]) =>
        '<button type="button" class="sc-tab' + (ST.tab === k ? ' active' : '') + '" data-sc-tab="' + k + '">' + label + '</button>'
      ).join('') + '</div>';

    if (ST.loading && !ST.cfg) {
      html += '<div class="panel"><div class="panel-body" style="padding:28px;text-align:center;color:var(--ink-3)">正在加载排程输入配置与管段准入池…</div></div>';
      root.innerHTML = html;
      bindTabEvents(root);
      return;
    }

    if (ST.tab === 'readiness') html += renderReadinessTab();
    else if (ST.tab === 'policy') html += renderPolicyTab();
    else if (ST.tab === 'cutting') html += renderCuttingTab();
    else if (ST.tab === 'kitting') html += renderWorkcentersTab('kitting');
    else if (ST.tab === 'fitup') html += renderWorkcentersTab('fitup');

    root.innerHTML = html;
    bindTabEvents(root);
    bindActiveTabEvents(root);
  }

  function bindTabEvents(root) {
    root.querySelectorAll('[data-sc-tab]').forEach(btn => {
      btn.addEventListener('click', () => {
        ST.tab = btn.dataset.scTab;
        render();
      });
    });
  }

  /* ---------- Tab 1: 准入池与齐套检查 ---------- */
  function renderReadinessTab() {
    const rd = ST.readiness || { summary: {}, items: [], total_filtered: 0, page: 1, page_size: 50 };
    const s = rd.summary || {};
    const projs = (ST.cfg && ST.cfg.projects) || [];
    const editable = canEdit();
    const totalPages = Math.max(1, Math.ceil((rd.total_filtered || 0) / (rd.page_size || 50)));

    const kpis = [
      ['all', '有效未交接管段', s.total_active || 0, '来自项目看板台账(SSOT)', ''],
      ['schedulable', '可排产池（双条件满足）', s.schedulable_cnt || 0, '有开料日期 且 异常已关闭', 'is-ok'],
      ['kitting_ready', '可进入配料计划', s.kitting_ready_cnt || 0, '已下料 + 无异常 + 无缺件', 'is-blue'],
      ['blocked_no_open', '缺开料日期阻塞', s.blocked_no_open_cnt || 0, '材料理论未齐全', 'is-warn'],
      ['blocked_exc', '未闭环异常阻塞', s.blocked_open_exc_cnt || 0, '异常明细未关闭（含人工缺件 ' + (s.blocked_shortage_cnt || 0) + '）', 'is-bad'],
    ];

    let html =
      '<div class="sc-rule-banner">' +
        '<div><b>排产准入硬条件：</b>① 管段有<b>开料日期</b>（材料理论齐全） <b>且</b> ② 管段<b>异常明细已关闭</b>（实际可作业）→ 进入可排产池；' +
        '下料完成后即可进入<b>配料计划</b>，缺件管段可直接勾选人工缺件标记暂缓。</div>' +
        '<button type="button" class="btn" id="scBtnRefresh">刷新准入池</button>' +
      '</div>' +
      '<div class="sc-kpis">' +
        kpis.map(([flt, lbl, val, sub, cls]) =>
          '<div class="sc-kpi ' + cls + (ST.statusFilter === flt ? ' active' : '') + '" data-sc-flt="' + flt + '">' +
            '<div class="sc-kpi-label">' + lbl + '</div>' +
            '<div class="sc-kpi-val">' + val + '</div>' +
            '<div class="sc-kpi-sub">' + sub + '</div>' +
          '</div>'
        ).join('') +
      '</div>' +
      '<div class="panel"><div class="panel-body">' +
        '<div class="sc-toolbar">' +
          '<div class="sc-toolbar-l">' +
            '<select class="sc-select" id="scProjSel">' +
              '<option value="all">全部项目</option>' +
              projs.map(p => '<option value="' + esc(p.project_no) + '"' + (ST.projectNo === p.project_no ? ' selected' : '') + '>' + esc(p.project_no) + '（未交接 ' + p.unfinished_spools + '）</option>').join('') +
            '</select>' +
            '<select class="sc-select" id="scStatusSel">' +
              '<option value="all"' + (ST.statusFilter === 'all' ? ' selected' : '') + '>全部状态</option>' +
              '<option value="schedulable"' + (ST.statusFilter === 'schedulable' ? ' selected' : '') + '>可排产（双条件满足）</option>' +
              '<option value="kitting_ready"' + (ST.statusFilter === 'kitting_ready' ? ' selected' : '') + '>可配料（已下料无缺件）</option>' +
              '<option value="fitup_ready"' + (ST.statusFilter === 'fitup_ready' ? ' selected' : '') + '>可组对候选</option>' +
              '<option value="blocked_no_open"' + (ST.statusFilter === 'blocked_no_open' ? ' selected' : '') + '>阻塞：缺开料日期</option>' +
              '<option value="blocked_exc"' + (ST.statusFilter === 'blocked_exc' ? ' selected' : '') + '>阻塞：异常未关闭</option>' +
              '<option value="blocked_shortage"' + (ST.statusFilter === 'blocked_shortage' ? ' selected' : '') + '>挂起：人工标记缺件</option>' +
            '</select>' +
            '<input class="sc-input" id="scSearchIn" value="' + esc(ST.q) + '" placeholder="搜管段号 / 托盘 / 分段 / 班组…">' +
          '</div>' +
          '<div class="sc-toolbar-r"><span class="panel-note">共匹配 ' + (rd.total_filtered || 0) + ' 根管段</span></div>' +
        '</div>' +
        '<div class="table-wrap"><table class="pj-table"><thead><tr>' +
          '<th>项目号</th><th>管段号</th><th>制作托盘</th><th>材质 / 管径</th><th>需求交期</th>' +
          '<th>开料日期(材料齐)</th><th>下料日期</th><th>异常状态(可作业)</th>' +
          '<th>配料人工缺件标记</th><th>准入结论</th>' +
        '</tr></thead><tbody>' +
        ((rd.items || []).map(it => {
          const openCell = it.open_date ? '<span class="sc-pill ok">' + esc(it.open_date) + '</span>' : '<span class="sc-pill warn">未开料</span>';
          const excCell = it.open_exc_cnt === 0
            ? '<span class="sc-pill ok">已闭环 / 无异常</span>'
            : '<span class="sc-pill bad" title="' + esc(it.open_exc_cats) + '">未闭环 ' + it.open_exc_cnt + ' 条</span>';
          let verdict = '';
          if (it.kitting_ready) verdict = '<span class="sc-pill blue">可配料 / 可排产</span>';
          else if (it.schedulable && !it.is_shortage) verdict = '<span class="sc-pill ok">可排产（待下料）</span>';
          else verdict = '<span class="sc-pill bad">' + esc((it.block_reasons || []).join('；') || '暂不可排') + '</span>';

          return '<tr>' +
            '<td><b>' + esc(it.project_no) + '</b></td>' +
            '<td style="font-family:var(--font-mono)">' + esc(it.spool_no) + '</td>' +
            '<td>' + esc(it.fab_pallet || '—') + '</td>' +
            '<td>' + esc(it.material || '—') + (it.dn_mm ? ' · DN' + Math.round(it.dn_mm) : '') + '</td>' +
            '<td>' + esc(it.due_date || '—') + '</td>' +
            '<td>' + openCell + '</td>' +
            '<td>' + esc(it.cut_date || '—') + '</td>' +
            '<td>' + excCell + '</td>' +
            '<td><div class="sc-shortage-cell">' +
              '<input type="checkbox" class="sc-sh-chk" data-p="' + esc(it.project_no) + '" data-s="' + esc(it.spool_no) + '" data-pal="' + esc(it.fab_pallet) + '"' + (it.is_shortage ? ' checked' : '') + (editable ? '' : ' disabled') + '>' +
              '<input type="text" class="sc-shortage-note" data-p="' + esc(it.project_no) + '" data-s="' + esc(it.spool_no) + '" data-pal="' + esc(it.fab_pallet) + '" value="' + esc(it.shortage_note) + '" placeholder="缺件备注…"' + (editable ? '' : ' disabled') + '>' +
            '</div></td>' +
            '<td>' + verdict + '</td>' +
          '</tr>';
        }).join('') || '<tr><td colspan="10" style="text-align:center;padding:24px;color:var(--ink-3)">暂无匹配管段（请先在「项目看板」导入管段台账）</td></tr>') +
        '</tbody></table></div>' +
        '<div class="sc-pager">' +
          '<span>第 ' + (rd.page || 1) + ' / ' + totalPages + ' 页</span>' +
          '<div style="display:flex;gap:6px">' +
            '<button type="button" class="btn" id="scPrev"' + ((rd.page || 1) <= 1 ? ' disabled' : '') + '>上一页</button>' +
            '<button type="button" class="btn" id="scNext"' + ((rd.page || 1) >= totalPages ? ' disabled' : '') + '>下一页</button>' +
          '</div>' +
        '</div>' +
      '</div></div>';
    return html;
  }

  /* ---------- Tab 2: 全局日历与策略 ---------- */
  function renderPolicyTab() {
    const pol = (ST.cfg && ST.cfg.policy) || {};
    const cals = (ST.cfg && ST.cfg.calendars) || [];
    const editable = canEdit();
    const dis = editable ? '' : ' disabled';
    const dayLabels = { workday: '正常班', overtime: '加班', holiday: '节假日/休息', maintenance: '设备检修停机' };

    return '<div class="sc-grid-2">' +
      '<div class="panel"><div class="panel-head"><h2>排产准入与全局优化策略</h2><span class="panel-note">配料 / 组对排程引擎共用</span></div><div class="panel-body">' +
        '<div style="display:flex;flex-direction:column;gap:8px;margin-bottom:14px">' +
          '<label class="sc-chk-row"><input type="checkbox" id="scReqOpen"' + (pol.require_open_date ? ' checked' : '') + dis + '><span><b>准入条件 1：</b>管段须有「开料日期」（说明材料理论齐全）</span></label>' +
          '<label class="sc-chk-row"><input type="checkbox" id="scReqExc"' + (pol.require_exc_closed ? ' checked' : '') + dis + '><span><b>准入条件 2：</b>管段「异常明细已关闭」（说明实际可作业）</span></label>' +
          '<label class="sc-chk-row"><input type="checkbox" id="scKitCut"' + (pol.kitting_require_cut_date ? ' checked' : '') + dis + '><span><b>配料前置：</b>下料完成（有下料日期）且未标记缺件即可配料</span></label>' +
        '</div>' +
        '<div class="sc-form-grid">' +
          '<div class="sc-field"><label>滚动排程窗口（天）</label><input class="sc-input" type="number" id="scHorizon" value="' + (pol.horizon_days || 14) + '" min="1" max="90"' + dis + '></div>' +
          '<div class="sc-field"><label>排产冻结期（天）</label><input class="sc-input" type="number" id="scFreeze" value="' + (pol.freeze_days || 1) + '" min="0" max="14"' + dis + '></div>' +
          '<div class="sc-field"><label>配料提前缓冲（天）</label><input class="sc-input" type="number" id="scKitBuf" value="' + (pol.kitting_buffer_days || 1) + '" min="0" max="14"' + dis + '></div>' +
          '<div class="sc-field"><label>交期紧迫权重</label><input class="sc-input" type="number" id="scWDue" value="' + (pol.weight_due || 50) + '" min="0" max="100"' + dis + '></div>' +
          '<div class="sc-field"><label>托盘齐套权重</label><input class="sc-input" type="number" id="scWKit" value="' + (pol.weight_kit || 35) + '" min="0" max="100"' + dis + '></div>' +
          '<div class="sc-field"><label>少换模/材质权重</label><input class="sc-input" type="number" id="scWSetup" value="' + (pol.weight_setup || 15) + '" min="0" max="100"' + dis + '></div>' +
          '<div class="sc-field"><label>配料日托盘上限</label><input class="sc-input" type="number" id="scKitCap" value="' + (pol.kitting_daily_pallet_cap || 20) + '" min="1" max="500"' + dis + '></div>' +
          '<div class="sc-field"><label>组对在制 WIP 上限(根)</label><input class="sc-input" type="number" id="scFitWip" value="' + (pol.fitup_wip_cap || 60) + '" min="1" max="5000"' + dis + '></div>' +
        '</div>' +
        '<div style="margin-top:14px;display:flex;justify-content:flex-end">' +
          '<button type="button" class="btn btn-primary" id="scSavePolicy"' + dis + '>保存排程策略</button>' +
        '</div>' +
      '</div></div>' +

      '<div class="panel"><div class="panel-head"><h2>工厂日历与停机/加班例外</h2><span class="panel-note">默认工作日 8h，此处登记例外</span></div><div class="panel-body">' +
        '<div class="sc-toolbar">' +
          '<input class="sc-input" type="date" id="scCalDate"' + dis + '>' +
          '<select class="sc-select" id="scCalScope"' + dis + '><option value="ALL">全车间</option><option value="cutting">下料</option><option value="kitting">配料</option><option value="fitup">组对</option></select>' +
          '<select class="sc-select" id="scCalType"' + dis + '><option value="holiday">节假日/休息(0h)</option><option value="maintenance">设备检修停机(0h)</option><option value="overtime">加班(10h)</option><option value="workday">调休上班(8h)</option></select>' +
          '<input class="sc-input" type="number" id="scCalHours" value="0" min="0" max="24" step="0.5" style="width:72px" title="可用小时"' + dis + '>' +
          '<input class="sc-input" id="scCalNote" placeholder="说明（如元旦/检修）" style="width:140px"' + dis + '>' +
          '<button type="button" class="btn btn-primary" id="scAddCal"' + dis + '>＋ 添加</button>' +
        '</div>' +
        '<div class="table-wrap"><table class="pj-table"><thead><tr><th>日期</th><th>作用范围</th><th>类型</th><th>时长(h)</th><th>说明</th><th>操作</th></tr></thead><tbody>' +
        (cals.map(x =>
          '<tr><td style="font-family:var(--font-mono)">' + esc(x.cal_date) + '</td><td>' + esc(x.scope) + '</td><td>' + esc(dayLabels[x.day_type] || x.day_type) + '</td>' +
          '<td>' + x.shift_hours + '</td><td>' + esc(x.note || '—') + '</td>' +
          '<td><button type="button" class="btn" data-sc-del-cal="' + x.id + '"' + dis + '>删除</button></td></tr>'
        ).join('') || '<tr><td colspan="6" style="text-align:center;padding:18px;color:var(--ink-3)">暂无日历例外（按常规工作日 8 小时排产）</td></tr>') +
        '</tbody></table></div>' +
      '</div></div>' +
    '</div>';
  }

  /* ---------- Tab 3: 下料工序（只读整合） ---------- */
  function renderCuttingTab() {
    const cps = (ST.cfg && ST.cfg.cutting_params) || [];
    const projs = (ST.cfg && ST.cfg.projects) || [];
    return '<div class="panel"><div class="panel-head"><h2>下料工序参数（已与「下料作业」自动同步）</h2>' +
      '<button type="button" class="btn btn-primary" id="scJumpCutting">前往下料参数编辑 →</button></div><div class="panel-body">' +
      '<div class="sc-rule-banner"><div>下料机台台账、开机台数、DIN 定额与锯床/等离子分流规则仍以「下料作业 → 原始表导入」为唯一维护入口，此处实时只读引用，避免重复配置。</div></div>' +
      '<div class="table-wrap"><table class="pj-table"><thead><tr><th>车间作用域</th><th>已配置参数项数</th><th>最近更新时间</th></tr></thead><tbody>' +
      (cps.map(x => '<tr><td><b>' + esc(x.workshop) + '</b></td><td>' + x.param_count + ' 项</td><td>' + esc(x.updated_at || '默认基线') + '</td></tr>').join('') ||
        '<tr><td colspan="3" style="text-align:center;padding:18px;color:var(--ink-3)">当前使用引擎 spec 默认参数（未自定义覆盖）</td></tr>') +
      '</tbody></table></div>' +
    '</div></div>' +
    '<div class="panel" style="margin-top:14px"><div class="panel-head"><h2>项目需求数据源（已与「项目看板」自动同步）</h2>' +
      '<button type="button" class="btn" id="scJumpProject">前往项目看板 →</button></div><div class="panel-body">' +
      '<div class="table-wrap"><table class="pj-table"><thead><tr><th>项目号</th><th>类型</th><th>有效管段</th><th>未交接管段</th><th>已开料(材料齐)</th><th>已下料</th><th>需求计划托盘(含交期)</th></tr></thead><tbody>' +
      (projs.map(p =>
        '<tr><td><b>' + esc(p.project_no) + '</b></td><td>' + esc(p.project_type) + '</td><td>' + p.active_spools + '</td>' +
        '<td>' + p.unfinished_spools + '</td><td>' + p.with_open_date + '</td><td>' + p.with_cut_date + '</td>' +
        '<td>' + p.demand_pallets + '（' + p.dated_pallets + '）</td></tr>'
      ).join('') || '<tr><td colspan="7" style="text-align:center;padding:18px;color:var(--ink-3)">项目看板暂无导入项目</td></tr>') +
      '</tbody></table></div>' +
    '</div></div>';
  }

  /* ---------- Tab 4 & 5: 配料 / 组对工位产能台账 ---------- */
  function renderWorkcentersTab(stage) {
    const title = stage === 'kitting' ? '配料区 / 发料工位产能台账' : '组对班组 / 平台工位产能台账';
    const wcs = ((ST.cfg && ST.cfg.workcenters) || []).filter(w => w.stage === stage);
    const editable = canEdit();
    const dis = editable ? '' : ' disabled';
    const defaultUnit = stage === 'kitting' ? '托盘/天' : '寸径/天';

    return '<div class="panel"><div class="panel-head"><h2>' + title + '</h2><span class="panel-note">用于下一步自动生成' + (stage === 'kitting' ? '配料波次计划' : '组对日/周排程') + '</span></div><div class="panel-body">' +
      '<div class="sc-toolbar">' +
        '<input class="sc-input" id="scWcCode" placeholder="编号如 ' + (stage === 'kitting' ? 'KIT-CS-02' : 'FIT-CS-03') + '" style="width:125px"' + dis + '>' +
        '<input class="sc-input" id="scWcName" placeholder="工位/班组名称" style="width:165px"' + dis + '>' +
        '<input class="sc-input" id="scWcTeam" placeholder="归属班组" style="width:110px"' + dis + '>' +
        '<select class="sc-select" id="scWcMat"' + dis + '><option value="ALL">不限材质</option><option value="C.S">碳钢(C.S)</option><option value="SS_ALL">不锈钢(SS/DSS)</option></select>' +
        '<input class="sc-input" type="number" id="scWcDnMin" value="0" placeholder="最小DN" style="width:78px"' + dis + '>' +
        '<input class="sc-input" type="number" id="scWcDnMax" value="1200" placeholder="最大DN" style="width:82px"' + dis + '>' +
        '<input class="sc-input" type="number" id="scWcCap" value="' + (stage === 'kitting' ? 10 : 120) + '" placeholder="日产能" style="width:82px"' + dis + '>' +
        '<select class="sc-select" id="scWcUnit"' + dis + '>' +
          ['托盘/天', '寸径/天', '根/天', '吨/天'].map(u => '<option value="' + u + '"' + (u === defaultUnit ? ' selected' : '') + '>' + u + '</option>').join('') +
        '</select>' +
        '<input class="sc-input" type="number" id="scWcStd" value="15" placeholder="定额(分)" style="width:82px"' + dis + '>' +
        '<button type="button" class="btn btn-primary" id="scSaveWc" data-stage="' + stage + '"' + dis + '>＋ 新增/更新</button>' +
      '</div>' +
      '<div class="table-wrap"><table class="pj-table"><thead><tr>' +
        '<th>编号</th><th>名称</th><th>车间 / 班组</th><th>材质范围</th><th>管径范围(DN)</th>' +
        '<th>日产能上限</th><th>单位工时(分)</th><th>状态</th><th>操作</th>' +
      '</tr></thead><tbody>' +
      (wcs.map(w =>
        '<tr><td style="font-family:var(--font-mono)"><b>' + esc(w.code) + '</b></td>' +
        '<td>' + esc(w.name) + (w.note ? '<div style="font-size:11px;color:var(--ink-4)">' + esc(w.note) + '</div>' : '') + '</td>' +
        '<td>' + esc(w.workshop || '—') + ' / ' + esc(w.team_name || '—') + '</td>' +
        '<td>' + esc(w.material_scope) + '</td>' +
        '<td>DN' + Math.round(w.dn_min || 0) + ' ~ DN' + Math.round(w.dn_max || 0) + '</td>' +
        '<td><b>' + w.daily_cap_value + '</b> ' + esc(w.cap_unit) + '</td>' +
        '<td>' + w.std_min_per_unit + '</td>' +
        '<td><span class="sc-pill ' + (w.enabled ? 'ok' : 'muted') + '">' + (w.enabled ? '启用' : '停用') + '</span></td>' +
        '<td><button type="button" class="btn" data-sc-del-wc="' + esc(w.code) + '"' + dis + '>删除</button></td></tr>'
      ).join('') || '<tr><td colspan="9" style="text-align:center;padding:18px;color:var(--ink-3)">暂无工位配置</td></tr>') +
      '</tbody></table></div>' +
    '</div></div>';
  }

  /* ---------- 4. 事件绑定 ---------- */
  function bindActiveTabEvents(root) {
    if (ST.tab === 'readiness') {
      const btnRef = $('scBtnRefresh');
      if (btnRef) btnRef.onclick = () => loadAll();
      root.querySelectorAll('[data-sc-flt]').forEach(el => {
        el.onclick = () => { ST.statusFilter = el.dataset.scFlt; ST.page = 1; reloadReadiness(); };
      });
      const ps = $('scProjSel');
      if (ps) ps.onchange = () => { ST.projectNo = ps.value; ST.page = 1; reloadReadiness(); };
      const ss = $('scStatusSel');
      if (ss) ss.onchange = () => { ST.statusFilter = ss.value; ST.page = 1; reloadReadiness(); };
      const si = $('scSearchIn');
      if (si) {
        let timer = null;
        si.oninput = () => {
          clearTimeout(timer);
          timer = setTimeout(() => { ST.q = si.value.trim(); ST.page = 1; reloadReadiness(); }, 260);
        };
      }
      const prev = $('scPrev'), next = $('scNext');
      if (prev) prev.onclick = () => { ST.page = Math.max(1, ST.page - 1); reloadReadiness(); };
      if (next) next.onclick = () => { ST.page += 1; reloadReadiness(); };

      // 人工缺件勾选与备注保存
      root.querySelectorAll('.sc-sh-chk').forEach(chk => {
        chk.onchange = async () => {
          const noteEl = chk.parentElement.querySelector('.sc-shortage-note');
          try {
            await apiFetch('/api/schedule/shortage', {
              project_no: chk.dataset.p,
              spool_no: chk.dataset.s,
              fab_pallet: chk.dataset.pal,
              is_shortage: chk.checked ? 1 : 0,
              shortage_note: noteEl ? noteEl.value.trim() : '',
            });
            toast(chk.checked ? '已标记人工缺件（暂缓配料）' : '已取消缺件标记');
            reloadReadiness();
          } catch (err) {
            chk.checked = !chk.checked;
            toast(err.message, true);
          }
        };
      });
      root.querySelectorAll('.sc-shortage-note').forEach(inp => {
        inp.onchange = async () => {
          const chk = inp.parentElement.querySelector('.sc-sh-chk');
          const hasNote = !!inp.value.trim();
          const checked = chk ? (chk.checked || hasNote) : hasNote;
          try {
            await apiFetch('/api/schedule/shortage', {
              project_no: inp.dataset.p,
              spool_no: inp.dataset.s,
              fab_pallet: inp.dataset.pal,
              is_shortage: checked ? 1 : 0,
              shortage_note: inp.value.trim(),
            });
            toast('缺件备注已保存');
            reloadReadiness();
          } catch (err) {
            toast(err.message, true);
          }
        };
      });
    } else if (ST.tab === 'policy') {
      const btnSave = $('scSavePolicy');
      if (btnSave) {
        btnSave.onclick = async () => {
          try {
            const res = await apiFetch('/api/schedule/policy', {
              require_open_date: $('scReqOpen').checked ? 1 : 0,
              require_exc_closed: $('scReqExc').checked ? 1 : 0,
              kitting_require_cut_date: $('scKitCut').checked ? 1 : 0,
              horizon_days: Number($('scHorizon').value),
              freeze_days: Number($('scFreeze').value),
              kitting_buffer_days: Number($('scKitBuf').value),
              weight_due: Number($('scWDue').value),
              weight_kit: Number($('scWKit').value),
              weight_setup: Number($('scWSetup').value),
              kitting_daily_pallet_cap: Number($('scKitCap').value),
              fitup_wip_cap: Number($('scFitWip').value),
            });
            ST.cfg.policy = res.policy;
            toast('排程策略已保存');
            reloadReadiness();
          } catch (err) { toast(err.message, true); }
        };
      }
      const btnCal = $('scAddCal');
      if (btnCal) {
        btnCal.onclick = async () => {
          try {
            await apiFetch('/api/schedule/calendar', {
              cal_date: $('scCalDate').value,
              scope: $('scCalScope').value,
              day_type: $('scCalType').value,
              shift_hours: Number($('scCalHours').value),
              note: $('scCalNote').value.trim(),
            });
            toast('日历例外已添加');
            loadAll();
          } catch (err) { toast(err.message, true); }
        };
      }
      root.querySelectorAll('[data-sc-del-cal]').forEach(btn => {
        btn.onclick = async () => {
          try {
            await apiFetch('/api/schedule/calendar', { action: 'delete', id: Number(btn.dataset.scDelCal) });
            toast('已删除日历记录');
            loadAll();
          } catch (err) { toast(err.message, true); }
        };
      });
    } else if (ST.tab === 'cutting') {
      const jc = $('scJumpCutting');
      if (jc) jc.onclick = () => {
        if (window.EXC) window.EXC.switchPage('cutting');
        if (typeof window.switchView === 'function') window.switchView('import');
      };
      const jp = $('scJumpProject');
      if (jp) jp.onclick = () => {
        if (window.EXC) window.EXC.switchPage('project');
      };
    } else if (ST.tab === 'kitting' || ST.tab === 'fitup') {
      const btnWc = $('scSaveWc');
      if (btnWc) {
        btnWc.onclick = async () => {
          try {
            await apiFetch('/api/schedule/workcenter', {
              stage: btnWc.dataset.stage,
              code: $('scWcCode').value.trim(),
              name: $('scWcName').value.trim(),
              team_name: $('scWcTeam').value.trim(),
              material_scope: $('scWcMat').value,
              dn_min: Number($('scWcDnMin').value),
              dn_max: Number($('scWcDnMax').value),
              daily_cap_value: Number($('scWcCap').value),
              cap_unit: $('scWcUnit').value,
              std_min_per_unit: Number($('scWcStd').value),
              enabled: 1,
            });
            toast('工位产能配置已保存');
            loadAll();
          } catch (err) { toast(err.message, true); }
        };
      }
      root.querySelectorAll('[data-sc-del-wc]').forEach(btn => {
        btn.onclick = async () => {
          try {
            await apiFetch('/api/schedule/workcenter/delete', { code: btn.dataset.scDelWc });
            toast('已删除工位配置');
            loadAll();
          } catch (err) { toast(err.message, true); }
        };
      });
    }
  }

  /* ---------- 5. 启动挂载（兼容延迟克隆的侧边栏） ---------- */
  function boot() {
    injectNavAndView();
    // 兼容 project.js / energy.js 克隆侧边栏后补挂载菜单项
    let tries = 0;
    const t = setInterval(() => {
      tries += 1;
      document.querySelectorAll('.tree-l2[data-owner="plan"]').forEach(menu => {
        if (menu.querySelector('[data-plan-view="sched_cfg"]')) return;
        const a = document.createElement('a');
        a.className = 'nav-item';
        a.dataset.planView = 'sched_cfg';
        a.innerHTML =
          '<span class="ni"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
          '<path d="M12 20a8 8 0 1 0 0-16 8 8 0 0 0 0 16Z"/><path d="M12 14a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z"/>' +
          '<path d="M12 2v2"/><path d="M12 20v2"/></svg></span><span>排程输入设置</span>';
        a.addEventListener('click', e => { e.preventDefault(); e.stopPropagation(); openSchedCfgView(); });
        menu.appendChild(a);
      });
      if (tries >= 25) clearInterval(t);
    }, 300);
  }

  window.SCHED_CFG = { open: openSchedCfgView, reload: loadAll };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
