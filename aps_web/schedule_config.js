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
    if (ST.tab === 'cutting' || ST.tab === 'kitting') ST.tab = 'readiness';
    const tabs = [
      ['readiness', '① 准入池与齐套检查'],
      ['policy', '② 全局日历与策略'],
      ['fitup', '③ 组对工序配置'],
    ];
    let html = '<div class="sc-rule-banner" style="margin-bottom:10px;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">' +
      '<span><b>单源管理提示：</b>下料设备工艺、优先级规则及<b>配料定额/实体载具/配料发料区工位</b>已全部移植至「下料与配料 → 参数中心」统一维护，本页专注组对与全局日历策略。</span>' +
      '<button type="button" class="btn" id="scJumpCuttingCenter">前往「下料与配料 · 参数中心」→</button></div>' +
      '<div class="sc-tabs" role="tablist">' +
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
    else if (ST.tab === 'kitting') html += renderKittingTab();
    else if (ST.tab === 'fitup') html += renderFitupTab();

    root.innerHTML = html;
    bindTabEvents(root);
    bindActiveTabEvents(root);
  }

  function bindTabEvents(root) {
    const jcc = $('scJumpCuttingCenter');
    if (jcc) {
      jcc.onclick = () => {
        if (window.EXC && typeof window.EXC.switchPage === 'function') window.EXC.switchPage('cutting');
        if (typeof window.switchView === 'function') window.switchView('import', 'kitting_config');
      };
    }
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


  /* ---------- Tab 4: 配料工序深度配置（口径分级 + 工时当量 + 实体载具台账 + 配料区班组人数） ---------- */
  function renderKittingTab() {
    const kc = (ST.cfg && ST.cfg.kitting_config) || {};
    const cars = (ST.cfg && ST.cfg.kitting_carriers) || [];
    const editable = canEdit();
    const dis = editable ? '' : ' disabled';
    const smDn = kc.small_max_dn != null ? kc.small_max_dn : 80;
    const mdDn = kc.medium_max_dn != null ? kc.medium_max_dn : 200;
    const shiftH = kc.default_shift_hours != null ? kc.default_shift_hours : 7.5;

    const ctypeLbl = {
      steel_pallet: '实体铁托盘/料筐',
      long_rack: '中管长料架',
      ground_slot: '大管地面托位(不进铁托盘)',
    };
    const bandLbl = { small: '小管', medium: '中管', large: '大管' };

    let h = '';
    // 面板 1：口径分级、工时当量定额与拆包/齐套规则
    h += '<div class="panel" style="margin-bottom:14px">' +
      '<div class="panel-head"><h2>一、配料口径分级、工时当量定额与拆包策略</h2>' +
      '<span class="panel-note">区分「技术托盘」与「实体铁托盘」；大管自动走地面托位不进铁托盘；日产能按工时当量（人数×班次小时）核算</span></div>' +
      '<div class="panel-body">' +
      '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;margin-bottom:12px">' +
        '<div><label style="font-size:12px;color:var(--ink-2);display:block;margin-bottom:4px">小管上限口径 (≤ DN)</label>' +
          '<input class="sc-input" type="number" id="scKcSmDn" value="' + smDn + '" min="15" max="300" style="width:100%"' + dis + '></div>' +
        '<div><label style="font-size:12px;color:var(--ink-2);display:block;margin-bottom:4px">中管上限口径 (≤ DN，大于此值为大管)</label>' +
          '<input class="sc-input" type="number" id="scKcMdDn" value="' + mdDn + '" min="25" max="1000" style="width:100%"' + dis + '></div>' +
        '<div><label style="font-size:12px;color:var(--ink-2);display:block;margin-bottom:4px">班次有效配料工时 (小时/人·天)</label>' +
          '<input class="sc-input" type="number" step="0.5" id="scKcShiftH" value="' + shiftH + '" min="1" max="24" style="width:100%"' + dis + '></div>' +
        '<div><label style="font-size:12px;color:var(--ink-2);display:block;margin-bottom:4px">小管标准配料工时 (分钟/根)</label>' +
          '<input class="sc-input" type="number" step="0.5" id="scKcSmMin" value="' + (kc.small_min_per_spool != null ? kc.small_min_per_spool : 6) + '" min="0.5" max="180" style="width:100%"' + dis + '></div>' +
        '<div><label style="font-size:12px;color:var(--ink-2);display:block;margin-bottom:4px">中管标准配料工时 (分钟/根)</label>' +
          '<input class="sc-input" type="number" step="0.5" id="scKcMdMin" value="' + (kc.medium_min_per_spool != null ? kc.medium_min_per_spool : 12) + '" min="0.5" max="240" style="width:100%"' + dis + '></div>' +
        '<div><label style="font-size:12px;color:var(--ink-2);display:block;margin-bottom:4px">大管标准配料工时 (分钟/根 · 含吊运)</label>' +
          '<input class="sc-input" type="number" step="0.5" id="scKcLgMin" value="' + (kc.large_min_per_spool != null ? kc.large_min_per_spool : 25) + '" min="1" max="480" style="width:100%"' + dis + '></div>' +
        '<div><label style="font-size:12px;color:var(--ink-2);display:block;margin-bottom:4px">单载具核对/转运固定工时 (分钟/筐或位)</label>' +
          '<input class="sc-input" type="number" step="0.5" id="scKcSetupMin" value="' + (kc.carrier_setup_min != null ? kc.carrier_setup_min : 10) + '" min="0" max="120" style="width:100%"' + dis + '></div>' +
        '<div><label style="font-size:12px;color:var(--ink-2);display:block;margin-bottom:4px">最小 / 最大提前期 (天 · 防过早占场)</label>' +
          '<div style="display:flex;gap:6px">' +
            '<input class="sc-input" type="number" id="scKcMinLead" value="' + (kc.min_lead_days != null ? kc.min_lead_days : 1) + '" min="0" max="14" style="width:50%" title="最小提前期"' + dis + '>' +
            '<input class="sc-input" type="number" id="scKcMaxLead" value="' + (kc.max_lead_days != null ? kc.max_lead_days : 3) + '" min="1" max="30" style="width:50%" title="最大提前期"' + dis + '>' +
          '</div></div>' +
      '</div>' +
      '<div style="display:flex;flex-wrap:wrap;gap:14px;align-items:center;margin-bottom:12px;font-size:12px;color:var(--ink-2)">' +
        '<label><input type="checkbox" id="scKcSplitDn"' + (kc.split_by_dn_band !== 0 ? ' checked' : '') + dis + '> 技术托盘内按大/中/小管分档拆包</label>' +
        '<label><input type="checkbox" id="scKcCrossDay"' + (kc.allow_cross_day_split !== 0 ? ' checked' : '') + dis + '> 特大技术托盘允许跨天分批配料</label>' +
        '<label><input type="checkbox" id="scKcFullCut"' + (kc.require_full_pallet_cut ? ' checked' : '') + dis + '> 必须整技术托盘下料完才允许配料</label>' +
        '<label>小技术托盘处理：<select class="sc-select" id="scKcMergeMode"' + dis + '>' +
          '<option value="separate"' + ((kc.small_pallet_merge_mode || 'separate') === 'separate' ? ' selected' : '') + '>独立装筐（不混托盘）</option>' +
          '<option value="merge_same_team"' + (kc.small_pallet_merge_mode === 'merge_same_team' ? ' selected' : '') + '>同班组同交期可拼筐</option>' +
        '</select></label>' +
        '<span class="sc-pill ok">大管（> DN' + mdDn + '）强制不进铁托盘 → 走地面托位/行车吊运</span>' +
      '</div>' +
      '<button type="button" class="btn btn-primary" id="scSaveKitCfg"' + dis + '>保存配料核心规则</button>' +
      '</div></div>';

    // 面板 2：实体铁托盘 / 料架 / 大管地面托位台账
    h += '<div class="panel" style="margin-bottom:14px">' +
      '<div class="panel-head"><h2>二、实体铁托盘 / 料架 / 大管地面托位台账</h2>' +
      '<span class="panel-note">定义物理载具装载红线（最大根数 / 载重kg / 寸径）与车间周转池、待组对缓存位上限</span></div>' +
      '<div class="panel-body">' +
      '<div class="sc-toolbar">' +
        '<input class="sc-input" id="scCarCode" placeholder="编码如 CAR-CS-SM" style="width:125px"' + dis + '>' +
        '<input class="sc-input" id="scCarName" placeholder="载具名称" style="width:170px"' + dis + '>' +
        '<select class="sc-select" id="scCarBand"' + dis + '>' +
          '<option value="small">小管 (≤DN' + smDn + ')</option>' +
          '<option value="medium">中管 (DN' + (smDn + 1) + '~' + mdDn + ')</option>' +
          '<option value="large">大管 (>DN' + mdDn + ' · 不进铁托盘)</option>' +
        '</select>' +
        '<select class="sc-select" id="scCarType"' + dis + '>' +
          '<option value="steel_pallet">实体铁托盘/料筐</option>' +
          '<option value="long_rack">中管长料架</option>' +
          '<option value="ground_slot">大管地面托位(不进铁托盘)</option>' +
        '</select>' +
        '<select class="sc-select" id="scCarMat"' + dis + '>' +
          '<option value="C.S">碳钢(C.S)</option><option value="SS_ALL">不锈钢(SS/DSS)</option><option value="ALL">通用</option>' +
        '</select>' +
        '<input class="sc-input" type="number" id="scCarMaxSp" value="15" placeholder="最大根数" style="width:78px" title="单载具最大根数"' + dis + '>' +
        '<input class="sc-input" type="number" id="scCarMaxWt" value="1500" placeholder="限重kg" style="width:82px" title="单载具最大载重(kg)"' + dis + '>' +
        '<input class="sc-input" type="number" id="scCarMaxIn" value="50" placeholder="限寸径" style="width:74px" title="单载具最大寸径"' + dis + '>' +
        '<input class="sc-input" type="number" id="scCarPool" value="30" placeholder="周转池" style="width:72px" title="在库可用总数"' + dis + '>' +
        '<input class="sc-input" type="number" id="scCarBuf" value="20" placeholder="缓存位" style="width:72px" title="待组对缓存区库位上限"' + dis + '>' +
        '<button type="button" class="btn btn-primary" id="scSaveCar"' + dis + '>＋ 新增/更新载具</button>' +
      '</div>' +
      '<div class="table-wrap"><table class="pj-table"><thead><tr>' +
        '<th>载具编码</th><th>名称</th><th>口径档位</th><th>物理类型</th><th>材质隔离</th>' +
        '<th>装载红线（根 / kg / 寸径）</th><th>周转池 / 缓存位</th><th>状态</th><th>操作</th>' +
      '</tr></thead><tbody>' +
      (cars.map(car =>
        '<tr><td style="font-family:var(--font-mono)"><b>' + esc(car.code) + '</b></td>' +
        '<td>' + esc(car.name) + (car.note ? '<div style="font-size:11px;color:var(--ink-4)">' + esc(car.note) + '</div>' : '') + '</td>' +
        '<td><b>' + esc(bandLbl[car.dn_band] || car.dn_band) + '</b></td>' +
        '<td><span class="sc-pill ' + (car.carrier_type === 'ground_slot' ? 'warn' : 'ok') + '">' + esc(ctypeLbl[car.carrier_type] || car.carrier_type) + '</span></td>' +
        '<td>' + esc(car.material_scope) + '</td>' +
        '<td>≤ <b>' + car.max_spools + '</b> 根 · ≤ <b>' + Math.round(car.max_weight_kg || 0) + '</b> kg · ≤ <b>' + car.max_inch_dia + '</b>"</td>' +
        '<td>池 <b>' + car.total_pool_qty + '</b> / 缓存 <b>' + car.buffer_slot_cap + '</b></td>' +
        '<td><span class="sc-pill ' + (car.enabled ? 'ok' : 'muted') + '">' + (car.enabled ? '启用' : '停用') + '</span></td>' +
        '<td><button type="button" class="btn" data-sc-del-car="' + esc(car.code) + '"' + dis + '>删除</button></td></tr>'
      ).join('') || '<tr><td colspan="9" style="text-align:center;padding:18px;color:var(--ink-3)">暂无载具配置</td></tr>') +
      '</tbody></table></div>' +
      '</div></div>';

    // 面板 3：配料发料区（工位/班组人数，自动折算日工时产能）
    h += renderWorkcentersTab('kitting');
    return h;
  }

  /* ---------- Tab 5: 组对工序配置（管工项目分配 + 加班计划 + 定额导入设置，暂不分大小管） ---------- */
  function renderFitupTab() {
    const allocs = (ST.cfg && ST.cfg.fitup_allocations) || [];
    const ots = (ST.cfg && ST.cfg.fitup_overtime) || [];
    const qcfg = (ST.cfg && ST.cfg.fitup_quota_config) || {};
    const projs = (ST.cfg && ST.cfg.projects) || [];
    const cmap = qcfg.col_mapping || {};
    const editable = canEdit();
    const dis = editable ? '' : ' disabled';

    const projOpts = '<option value="ALL">ALL（全项目通用）</option>' +
      projs.map(p => '<option value="' + esc(p.project_no) + '">' + esc(p.project_no) + '</option>').join('');

    const teamNames = Array.from(new Set(allocs.map(a => a.team_name).filter(Boolean)));
    const teamOpts = '<option value="ALL">ALL（全部班组）</option>' +
      teamNames.map(t => '<option value="' + esc(t) + '">' + esc(t) + '</option>').join('');

    let h = '';
    h += '<div class="sc-rule-banner">' +
      '<div><b>组对拉动配料（Pull）总节拍器：</b>当前按<b>「管工项目分配 + 加班计划」</b>核算组对班组日产能（暂不拆分大小管），' +
      '排程引擎先排定组对节拍，再按提前期窗口自动倒排拉动配料波次。</div></div>';

    // 面板 1：管工项目分配台账
    h += '<div class="panel" style="margin-bottom:14px">' +
      '<div class="panel-head"><h2>一、管工项目分配台账（暂不分大小管）</h2>' +
      '<span class="panel-note">维护各项目/班组投入的管工人数、标准工时与人均日定额；专属项目优先匹配，未单配项目自动走 ALL 通用池</span></div>' +
      '<div class="panel-body">' +
      '<div class="sc-toolbar">' +
        '<select class="sc-select" id="scFaProj" title="所属项目"' + dis + '>' + projOpts + '</select>' +
        '<input class="sc-input" id="scFaTeam" placeholder="班组/管工组（如 集萃班组）" style="width:150px"' + dis + '>' +
        '<input class="sc-input" id="scFaWs" placeholder="车间（如 碳钢车间）" style="width:120px"' + dis + '>' +
        '<select class="sc-select" id="scFaMat"' + dis + '>' +
          '<option value="C.S">碳钢(C.S)</option><option value="SS_ALL">不锈钢(SS/DSS)</option><option value="ALL">不限材质</option>' +
        '</select>' +
        '<input class="sc-input" type="number" id="scFaCnt" value="6" min="1" max="200" style="width:76px" title="管工人数"' + dis + '>' +
        '<input class="sc-input" type="number" step="0.5" id="scFaHrs" value="8" min="1" max="24" style="width:72px" title="日标准工时(h)"' + dis + '>' +
        '<input class="sc-input" type="number" step="1" id="scFaQuota" value="25" min="1" max="500" style="width:82px" title="人均日定额"' + dis + '>' +
        '<select class="sc-select" id="scFaUnit"' + dis + '>' +
          '<option value="寸径/人·天">寸径/人·天</option><option value="根/人·天">根/人·天</option><option value="小时/人·天">小时/人·天</option>' +
        '</select>' +
        '<input class="sc-input" id="scFaNote" placeholder="备注" style="width:120px"' + dis + '>' +
        '<button type="button" class="btn btn-primary" id="scSaveFa"' + dis + '>＋ 保存分配</button>' +
      '</div>' +
      '<div class="table-wrap"><table class="pj-table"><thead><tr>' +
        '<th>项目号</th><th>班组 / 管工组</th><th>车间</th><th>材质范围</th>' +
        '<th>管工人数</th><th>标准工时</th><th>人均日定额</th><th>折算日总能力</th><th>操作</th>' +
      '</tr></thead><tbody>' +
      (allocs.map(a => {
        const capTotal = ((a.fitter_count || 0) * (a.quota_per_person_day || 0)).toFixed(1);
        const capU = (a.quota_unit || '寸径/人·天').replace('/人·天', '/天');
        return '<tr>' +
          '<td><span class="sc-pill ' + (a.project_no === 'ALL' ? 'muted' : 'blue') + '">' + esc(a.project_no === 'ALL' ? 'ALL 通用' : a.project_no) + '</span></td>' +
          '<td><b>' + esc(a.team_name) + '</b>' + (a.note ? '<div style="font-size:11px;color:var(--ink-4)">' + esc(a.note) + '</div>' : '') + '</td>' +
          '<td>' + esc(a.workshop || '—') + '</td>' +
          '<td>' + esc(a.material_scope) + '</td>' +
          '<td><b>' + a.fitter_count + '</b> 人</td>' +
          '<td>' + a.daily_hours + ' h/天</td>' +
          '<td>' + a.quota_per_person_day + ' ' + esc(a.quota_unit) + '</td>' +
          '<td><b>' + capTotal + '</b> ' + esc(capU) + '</td>' +
          '<td><button type="button" class="btn" data-sc-del-fa="' + a.id + '"' + dis + '>删除</button></td></tr>';
      }).join('') || '<tr><td colspan="9" style="text-align:center;padding:18px;color:var(--ink-3)">暂无管工项目分配记录</td></tr>') +
      '</tbody></table></div>' +
      '</div></div>';

    // 面板 2：组对加班计划
    h += '<div class="panel" style="margin-bottom:14px">' +
      '<div class="panel-head"><h2>二、组对加班计划</h2>' +
      '<span class="panel-note">按日期登记延长加班小时或临时增援管工；排程引擎自动在对应日期叠加日产能红线（支持休息日加班）</span></div>' +
      '<div class="panel-body">' +
      '<div class="sc-toolbar">' +
        '<input class="sc-input" type="date" id="scOtDate"' + dis + '>' +
        '<select class="sc-select" id="scOtProj" title="适用项目"' + dis + '>' + projOpts + '</select>' +
        '<select class="sc-select" id="scOtTeam" title="适用班组"' + dis + '>' + teamOpts + '</select>' +
        '<input class="sc-input" type="number" id="scOtExtra" value="0" min="0" max="100" style="width:92px" title="增援管工人数" placeholder="增援人数"' + dis + '>' +
        '<input class="sc-input" type="number" step="0.5" id="scOtHours" value="2" min="0" max="16" style="width:92px" title="人均加班小时" placeholder="加班小时"' + dis + '>' +
        '<input class="sc-input" id="scOtNote" placeholder="加班说明（如抢节点/周末加班）" style="width:180px"' + dis + '>' +
        '<button type="button" class="btn btn-primary" id="scSaveOt"' + dis + '>＋ 添加加班</button>' +
      '</div>' +
      '<div class="table-wrap"><table class="pj-table"><thead><tr>' +
        '<th>加班日期</th><th>适用项目</th><th>适用班组</th><th>增援管工</th><th>人均加班时长</th><th>说明</th><th>操作</th>' +
      '</tr></thead><tbody>' +
      (ots.map(o =>
        '<tr><td style="font-family:var(--font-mono)"><b>' + esc(o.plan_date) + '</b></td>' +
        '<td>' + esc(o.project_no === 'ALL' ? '全项目' : o.project_no) + '</td>' +
        '<td>' + esc(o.team_name === 'ALL' ? '全部班组' : o.team_name) + '</td>' +
        '<td>+' + (o.extra_fitters || 0) + ' 人</td>' +
        '<td><b>+' + (o.overtime_hours || 0) + ' h</b></td>' +
        '<td>' + esc(o.note || '—') + '</td>' +
        '<td><button type="button" class="btn" data-sc-del-ot="' + o.id + '"' + dis + '>删除</button></td></tr>'
      ).join('') || '<tr><td colspan="7" style="text-align:center;padding:18px;color:var(--ink-3)">暂无组对加班计划（按标准工时排产）</td></tr>') +
      '</tbody></table></div>' +
      '</div></div>';

    // 面板 3：组对定额导入设置（表头待定）
    h += '<div class="panel">' +
      '<div class="panel-head"><h2>三、组对定额导入设置（表头待定）</h2>' +
      '<span class="panel-note">预留 Excel 定额表映射规则，待定额表表头确定后直接填写对应列名即可启用自动导入</span></div>' +
      '<div class="panel-body">' +
      '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px;margin-bottom:12px">' +
        '<div><label style="font-size:12px;color:var(--ink-2);display:block;margin-bottom:4px">定额核算口径</label>' +
          '<select class="sc-select" id="scFqMode" style="width:100%"' + dis + '>' +
            '<option value="inch_dia"' + ((qcfg.quota_mode || 'inch_dia') === 'inch_dia' ? ' selected' : '') + '>寸径定额（inch-dia）</option>' +
            '<option value="labor_hour"' + (qcfg.quota_mode === 'labor_hour' ? ' selected' : '') + '>工时定额（小时/根）</option>' +
            '<option value="joint_count"' + (qcfg.quota_mode === 'joint_count' ? ' selected' : '') + '>焊口数定额（口/人·天）</option>' +
          '</select></div>' +
        '<div><label style="font-size:12px;color:var(--ink-2);display:block;margin-bottom:4px">Excel Sheet 名称（待定）</label>' +
          '<input class="sc-input" id="scFqSheet" value="' + esc(qcfg.sheet_name || '') + '" placeholder="留空默认首个工作表" style="width:100%"' + dis + '></div>' +
        '<div><label style="font-size:12px;color:var(--ink-2);display:block;margin-bottom:4px">表头所在行号</label>' +
          '<input class="sc-input" type="number" id="scFqHrow" value="' + (qcfg.header_row || 1) + '" min="1" max="50" style="width:100%"' + dis + '></div>' +
        '<div><label style="font-size:12px;color:var(--ink-2);display:block;margin-bottom:4px">默认工时折算系数（寸径/小时）</label>' +
          '<input class="sc-input" type="number" step="0.1" id="scFqIph" value="' + (qcfg.default_inch_per_hour != null ? qcfg.default_inch_per_hour : 3.0) + '" min="0.2" max="50" style="width:100%"' + dis + '></div>' +
      '</div>' +
      '<div style="font-size:12px;font-weight:600;color:var(--ink-2);margin-bottom:6px">定额表列头映射（表头待定，拿到定额表后填入实际表头名称）：</div>' +
      '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:10px;margin-bottom:12px">' +
        '<div><label style="font-size:11px;color:var(--ink-3);display:block;margin-bottom:3px">通径/DN 列名</label>' +
          '<input class="sc-input" id="scFqColDn" value="' + esc(cmap.dn_col || '') + '" placeholder="例：公称通径 / DN" style="width:100%"' + dis + '></div>' +
        '<div><label style="font-size:11px;color:var(--ink-3);display:block;margin-bottom:3px">壁厚/等级 列名</label>' +
          '<input class="sc-input" id="scFqColThk" value="' + esc(cmap.thickness_col || '') + '" placeholder="例：壁厚 / SCH" style="width:100%"' + dis + '></div>' +
        '<div><label style="font-size:11px;color:var(--ink-3);display:block;margin-bottom:3px">材质 列名</label>' +
          '<input class="sc-input" id="scFqColMat" value="' + esc(cmap.material_col || '') + '" placeholder="例：材质 / 钢种" style="width:100%"' + dis + '></div>' +
        '<div><label style="font-size:11px;color:var(--ink-3);display:block;margin-bottom:3px">定额值 列名</label>' +
          '<input class="sc-input" id="scFqColVal" value="' + esc(cmap.quota_val_col || '') + '" placeholder="例：组对定额 / 工时" style="width:100%"' + dis + '></div>' +
        '<div><label style="font-size:11px;color:var(--ink-3);display:block;margin-bottom:3px">定额单位 列名</label>' +
          '<input class="sc-input" id="scFqColUnit" value="' + esc(cmap.unit_col || '') + '" placeholder="例：单位" style="width:100%"' + dis + '></div>' +
      '</div>' +
      '<div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">' +
        '<input class="sc-input" id="scFqNote" value="' + esc(qcfg.status_note || '') + '" placeholder="备注（如：待工艺科确认定额表头）" style="flex:1;min-width:240px"' + dis + '>' +
        '<button type="button" class="btn btn-primary" id="scSaveFq"' + dis + '>保存定额导入设置</button>' +
      '</div>' +
      '</div></div>';

    return h;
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
        (stage === 'kitting' ? '<th>人数 / 日工时能力</th>' : '<th>日产能上限</th>') + '<th>单位工时(分)</th><th>状态</th><th>操作</th>' +
      '</tr></thead><tbody>' +
      (wcs.map(w =>
        '<tr><td style="font-family:var(--font-mono)"><b>' + esc(w.code) + '</b></td>' +
        '<td>' + esc(w.name) + (w.note ? '<div style="font-size:11px;color:var(--ink-4)">' + esc(w.note) + '</div>' : '') + '</td>' +
        '<td>' + esc(w.workshop || '—') + ' / ' + esc(w.team_name || '—') + '</td>' +
        '<td>' + esc(w.material_scope) + '</td>' +
        '<td>DN' + Math.round(w.dn_min || 0) + ' ~ DN' + Math.round(w.dn_max || 0) + '</td>' +
        (stage === 'kitting' ? ('<td><b>' + (w.headcount || 2) + ' 人</b> · ' + ((w.headcount || 2) * (((ST.cfg && ST.cfg.kitting_config && ST.cfg.kitting_config.default_shift_hours) || 7.5))).toFixed(1) + ' 小时/天</td>') : ('<td><b>' + w.daily_cap_value + '</b> ' + esc(w.cap_unit) + '</td>')) +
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
      if (ST.tab === 'kitting') {
        const btnKc = $('scSaveKitCfg');
        if (btnKc) {
          btnKc.onclick = async () => {
            try {
              const res = await apiFetch('/api/schedule/kitting-config', {
                small_max_dn: Number($('scKcSmDn').value),
                medium_max_dn: Number($('scKcMdDn').value),
                default_shift_hours: Number($('scKcShiftH').value),
                small_min_per_spool: Number($('scKcSmMin').value),
                medium_min_per_spool: Number($('scKcMdMin').value),
                large_min_per_spool: Number($('scKcLgMin').value),
                carrier_setup_min: Number($('scKcSetupMin').value),
                min_lead_days: Number($('scKcMinLead').value),
                max_lead_days: Number($('scKcMaxLead').value),
                split_by_dn_band: $('scKcSplitDn').checked ? 1 : 0,
                allow_cross_day_split: $('scKcCrossDay').checked ? 1 : 0,
                require_full_pallet_cut: $('scKcFullCut').checked ? 1 : 0,
                small_pallet_merge_mode: $('scKcMergeMode').value,
              });
              ST.cfg.kitting_config = res.kitting_config;
              toast('配料核心规则已保存');
              render();
            } catch (err) { toast(err.message, true); }
          };
        }
        const bandSel = $('scCarBand');
        const typeSel = $('scCarType');
        if (bandSel && typeSel) {
          bandSel.onchange = () => {
            if (bandSel.value === 'large') typeSel.value = 'ground_slot';
            else if (bandSel.value === 'medium') typeSel.value = 'long_rack';
            else typeSel.value = 'steel_pallet';
          };
        }
        const btnCar = $('scSaveCar');
        if (btnCar) {
          btnCar.onclick = async () => {
            try {
              await apiFetch('/api/schedule/kitting-carrier', {
                code: $('scCarCode').value.trim(),
                name: $('scCarName').value.trim(),
                dn_band: $('scCarBand').value,
                carrier_type: $('scCarType').value,
                material_scope: $('scCarMat').value,
                max_spools: Number($('scCarMaxSp').value),
                max_weight_kg: Number($('scCarMaxWt').value),
                max_inch_dia: Number($('scCarMaxIn').value),
                total_pool_qty: Number($('scCarPool').value),
                buffer_slot_cap: Number($('scCarBuf').value),
                enabled: 1,
              });
              toast('物理载具配置已保存');
              loadAll();
            } catch (err) { toast(err.message, true); }
          };
        }
        root.querySelectorAll('[data-sc-del-car]').forEach(btn => {
          btn.onclick = async () => {
            try {
              await apiFetch('/api/schedule/kitting-carrier/delete', { code: btn.dataset.scDelCar });
              toast('已删除载具记录');
              loadAll();
            } catch (err) { toast(err.message, true); }
          };
        });
      }
      if (ST.tab === 'fitup') {
        const btnFa = $('scSaveFa');
        if (btnFa) {
          btnFa.onclick = async () => {
            try {
              await apiFetch('/api/schedule/fitup-allocation', {
                project_no: $('scFaProj').value,
                team_name: $('scFaTeam').value.trim(),
                workshop: $('scFaWs').value.trim(),
                material_scope: $('scFaMat').value,
                fitter_count: Number($('scFaCnt').value),
                daily_hours: Number($('scFaHrs').value),
                quota_per_person_day: Number($('scFaQuota').value),
                quota_unit: $('scFaUnit').value,
                note: $('scFaNote').value.trim(),
                enabled: 1,
              });
              toast('管工项目分配已保存');
              loadAll();
            } catch (err) { toast(err.message, true); }
          };
        }
        root.querySelectorAll('[data-sc-del-fa]').forEach(btn => {
          btn.onclick = async () => {
            try {
              await apiFetch('/api/schedule/fitup-allocation/delete', { id: Number(btn.dataset.scDelFa) });
              toast('已删除管工分配记录');
              loadAll();
            } catch (err) { toast(err.message, true); }
          };
        });
        const btnOt = $('scSaveOt');
        if (btnOt) {
          btnOt.onclick = async () => {
            try {
              await apiFetch('/api/schedule/fitup-overtime', {
                plan_date: $('scOtDate').value,
                project_no: $('scOtProj').value,
                team_name: $('scOtTeam').value,
                extra_fitters: Number($('scOtExtra').value),
                overtime_hours: Number($('scOtHours').value),
                note: $('scOtNote').value.trim(),
              });
              toast('组对加班计划已添加');
              loadAll();
            } catch (err) { toast(err.message, true); }
          };
        }
        root.querySelectorAll('[data-sc-del-ot]').forEach(btn => {
          btn.onclick = async () => {
            try {
              await apiFetch('/api/schedule/fitup-overtime/delete', { id: Number(btn.dataset.scDelOt) });
              toast('已删除加班计划');
              loadAll();
            } catch (err) { toast(err.message, true); }
          };
        });
        const btnFq = $('scSaveFq');
        if (btnFq) {
          btnFq.onclick = async () => {
            try {
              const res = await apiFetch('/api/schedule/fitup-quota-config', {
                quota_mode: $('scFqMode').value,
                sheet_name: $('scFqSheet').value.trim(),
                header_row: Number($('scFqHrow').value),
                default_inch_per_hour: Number($('scFqIph').value),
                status_note: $('scFqNote').value.trim(),
                col_mapping: {
                  dn_col: $('scFqColDn').value.trim(),
                  thickness_col: $('scFqColThk').value.trim(),
                  material_col: $('scFqColMat').value.trim(),
                  quota_val_col: $('scFqColVal').value.trim(),
                  unit_col: $('scFqColUnit').value.trim(),
                },
              });
              ST.cfg.fitup_quota_config = res.fitup_quota_config;
              toast('组对定额导入设置已保存');
              render();
            } catch (err) { toast(err.message, true); }
          };
        }
      }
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
