/* ==========================================================================
   Piping APS · 项目看板前端模块 (PROJECT)
   4 个子页：项目总览 / 项目特征大数据 / 数据异常闭环 / 管段台账
   ========================================================================== */
window.PROJECT = (function () {
  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  const ST = {
    inited: false,
    view: 'overview', // overview | profile | anomalies | spools
    project: '',
    projects: [],
    users: [],
    // overview filters
    ovTeam: 'all',
    ovMat: 'all',
    ovStage: 'all',
    ovChartMode: 'daily', // daily | scurve
    ovMetric: 'cnt', // cnt | wt
    ovTailFilter: 'all', // all | r3 | r5
    expandedAreas: {},
    // profile toggles
    pfMetric: 'cnt', // cnt | wt
    sysSort: 'wt', // wt | cnt
    // anomalies filters
    anCat: 'all',
    anCode: 'all',
    anSev: 'all',
    anStatus: 'active',
    anTeam: 'all',
    anQ: '',
    anPage: 1,
    anTrendCode: 'all',
    anSelected: new Set(),
    // spools filters
    spMode: 'spool', // spool | pallet
    spArea1: 'all',
    spBlock: '',
    spPallet: '',
    spStage: 'all',
    spTeam: 'all',
    spMat: 'all',
    spDn: 'all',
    spWipOver: '',
    spExcluded: '0',
    spQ: '',
    spPage: 1,
    // caches
    ovData: null,
    pfData: null,
    anData: null,
    spData: null,
  };

  function canImportSpools() {
    return typeof EXC !== 'undefined' && !!(EXC.perm && EXC.perm('project_import'));
  }
  function canManageProject() {
    return typeof EXC !== 'undefined' && !!(EXC.perm && EXC.perm('project_manage'));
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

  async function apiGet(path) {
    const r = await fetch('/api/project/' + path, { credentials: 'same-origin' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) throw new Error(j.error || ('请求失败 ' + r.status));
    return j;
  }

  async function apiPost(path, body) {
    const r = await fetch('/api/project/' + path, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-APS-Client': '1' },
      body: JSON.stringify(body || {}),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) throw new Error(j.error || ('操作失败 ' + r.status));
    return j;
  }

  /* ---------- 视图切换与权限 ---------- */
  const VIEW_TITLES = {
    overview: ['项目交付总览', '双口径进度（根数 + 吨位）、班组对比、工序漏斗与托盘齐套督办'],
    profile: ['项目特征大数据', '管段全量结构画像：管径帕累托、工艺系统权重、材质/表面处理与检测负荷'],
    anomalies: ['数据异常与整改闭环', '技术 / 生产 / 质量三大类 22 项标准化异常、收敛趋势、转发处理与自动核销'],
    spools: ['项目管段台账', '全量管段明细穿透、托盘齐套聚合检索与全量导入批次记录'],
  };

  function switchView(v) {
    ST.view = VIEW_TITLES[v] ? v : 'overview';
    document.querySelectorAll('.tree-l2[data-owner="project"] .nav-item').forEach(n => {
      n.classList.toggle('active', n.dataset.projectView === ST.view);
    });
    document.querySelectorAll('#app-project .view').forEach(s => {
      s.classList.toggle('active', s.id === 'project-view-' + ST.view);
    });
    const t = VIEW_TITLES[ST.view];
    if ($('projectViewTitle')) $('projectViewTitle').textContent = t[0];
    if ($('projectViewSub')) $('projectViewSub').textContent = t[1];
    loadCurrentView();
  }

  function applyPerm() {
    const okImport = canImportSpools();
    const okManage = canManageProject();
    const setBtn = (el, ok, label) => {
      if (!el) return;
      el.disabled = !ok;
      el.classList.toggle('pj-btn-disabled', !ok);
      el.title = ok ? '' : ('无「' + label + '」权限，请联系管理员开通');
    };
    setBtn($('pjBtnImport'), okImport, '管段状态导入');
    ['pjBtnConfig', 'pjBtnForwardSel', 'pjBtnForwardAll'].forEach(id => {
      setBtn($(id), okManage, '项目规则与异常');
    });
    document.querySelectorAll('#app-project [data-an-fwd], #app-project [data-an-close]').forEach(el => {
      setBtn(el, okManage, '项目规则与异常');
    });
  }

  /* ---------- 数据加载 ---------- */
  async function loadProjects() {
    try {
      const res = await apiGet('projects');
      ST.projects = res.projects || [];
      ST.users = res.users || [];
      if (!ST.project && ST.projects.length) ST.project = ST.projects[0].project_no;
      if (ST.project && ST.projects.length && !ST.projects.some(p => p.project_no === ST.project)) {
        ST.project = ST.projects[0].project_no;
      }
      renderProjectSelect();
    } catch (e) {
      toast('项目列表加载失败：' + e.message, true);
    }
  }

  function fmtSyncTime(ts) {
    const s = String(ts || '').trim();
    if (!s) return '';
    return s.length >= 16 ? s.slice(0, 16) : s;
  }

  function renderSyncBar() {
    const bar = $('pjSyncBar');
    if (!bar) return;
    const p = ST.projects.find(x => x.project_no === ST.project);
    if (!p) {
      bar.style.display = 'none';
      bar.innerHTML = '';
      return;
    }
    const lb = p.last_batch || null;
    const db = p.last_demand_batch || null;
    const fullTime = lb && lb.imported_at ? fmtSyncTime(lb.imported_at) : '';
    const demTime = db && db.imported_at ? fmtSyncTime(db.imported_at) : '';

    const fullTip = lb
      ? ('全量导入批次 #' + lb.id +
        ' · 导入时间：' + (lb.imported_at || '—') +
        (lb.ref_date ? (' · 基准日：' + lb.ref_date) : '') +
        (lb.imported_by ? (' · 操作人：' + lb.imported_by) : '') +
        (lb.filename ? (' · 文件：' + lb.filename) : ''))
      : '当前项目尚未执行全量导入';
    const demTip = db
      ? ('需求计划导入批次 #' + db.id +
        ' · 导入时间：' + (db.imported_at || '—') +
        ' · 模式：' + (db.import_mode === 'replace' ? '全量覆盖' : '按托盘合并') +
        ' · 匹配托盘：' + (db.matched_pallets || 0) + '/' + (db.total_rows || 0) +
        (db.imported_by ? (' · 操作人：' + db.imported_by) : '') +
        (db.filename ? (' · 文件：' + db.filename) : ''))
      : '当前项目尚未导入需求计划';

    bar.style.display = 'flex';
    bar.innerHTML =
      '<div class="pj-sync-item" title="' + esc(fullTip) + '">' +
        '<span class="pj-sync-dot ' + (fullTime ? 'ok' : 'muted') + '"></span>' +
        '<span class="pj-sync-label">全量导入更新</span>' +
        '<span class="pj-sync-val' + (fullTime ? '' : ' is-empty') + '">' + esc(fullTime || '未导入') + '</span>' +
        (lb && lb.imported_by ? '<span class="pj-sync-by">· ' + esc(lb.imported_by) + '</span>' : '') +
      '</div>' +
      '<span class="pj-sync-sep"></span>' +
      '<div class="pj-sync-item" title="' + esc(demTip) + '">' +
        '<span class="pj-sync-dot ' + (demTime ? 'blue' : 'muted') + '"></span>' +
        '<span class="pj-sync-label">需求计划导入更新</span>' +
        '<span class="pj-sync-val' + (demTime ? '' : ' is-empty') + '">' + esc(demTime || '未导入') + '</span>' +
        (db && db.imported_by ? '<span class="pj-sync-by">· ' + esc(db.imported_by) + '</span>' : '') +
      '</div>';
  }

  function renderProjectSelect() {
    const sel = $('pjProjSel');
    if (!sel) return;
    if (!ST.projects.length) {
      sel.innerHTML = '<option value="">暂无项目（请先全量导入）</option>';
      renderSyncBar();
      return;
    }
    sel.innerHTML = ST.projects.map(p =>
      '<option value="' + esc(p.project_no) + '"' + (p.project_no === ST.project ? ' selected' : '') + '>' +
      esc(p.project_no) + '（' + fmt(p.effective_rows, 0) + '根 / ' + fmt(p.weight_ton, 1) + 't）</option>'
    ).join('');
    renderSyncBar();
  }

  async function loadCurrentView() {
    if (!ST.projects.length) await loadProjects();
    renderSyncBar();
    applyPerm();
    if (ST.view === 'overview') return loadOverview();
    if (ST.view === 'profile') return loadProfile();
    if (ST.view === 'anomalies') return loadAnomalies();
    if (ST.view === 'spools') return loadSpools();
  }

  function drillToSpools(opts) {
    ST.spMode = opts.mode || 'spool';
    ST.spArea1 = opts.area1 || 'all';
    ST.spBlock = opts.block || '';
    ST.spPallet = opts.pallet || '';
    ST.spStage = opts.stage || 'all';
    ST.spTeam = opts.team || 'all';
    ST.spMat = opts.material || 'all';
    ST.spDn = opts.dn_band || 'all';
    ST.spWipOver = opts.wip_overdue || '';
    ST.spExcluded = opts.excluded != null ? String(opts.excluded) : '0';
    ST.spQ = opts.q || '';
    ST.spPage = 1;
    syncSpoolFilterControls();
    switchView('spools');
  }

  /* ========================================================================
     视图 1：项目总览 (Overview)
     ======================================================================== */
  let ovReqSeq = 0;
  async function loadOverview() {
    const wrap = $('pjOverviewBody');
    if (!wrap) return;
    if (!ST.project) {
      wrap.innerHTML = emptyGuideHtml();
      return;
    }
    const mySeq = ++ovReqSeq;
    try {
      const qs = new URLSearchParams({
        project: ST.project, team: ST.ovTeam, material: ST.ovMat, working_stage: ST.ovStage,
      });
      const d = await apiGet('overview?' + qs.toString());
      if (mySeq !== ovReqSeq) return;
      ST.ovData = d;
      if (d.empty) { wrap.innerHTML = emptyGuideHtml(); return; }
      renderOverview(d);
    } catch (e) {
      if (mySeq !== ovReqSeq) return;
      toast('加载项目总览失败：' + e.message, true);
    }
  }

  function emptyGuideHtml() {
    return '<div class="pj-panel"><div class="pj-empty">尚未导入项目管段清单' +
      '<div class="pj-empty-sub">点击右上角「全量导入」上传《VLCC管段状态表.xlsx》等全量管段表（如 S416-1），系统将自动完成班组判定、进度聚合、项目特征画像与 22 项数据异常体检。</div>' +
      '</div></div>';
  }

  function renderOverview(d) {
    const wrap = $('pjOverviewBody');
    const k = d.kpi || {};
    const lb = d.last_batch;
    const dl = d.delta;
    const pace = d.pace || {};
    const isWt = ST.ovMetric === 'wt';

    const etaPill = pace.active_days > 0
      ? '<span class="pj-pill ok" title="按近 ' + pace.active_days + ' 个活跃日均交接速率估算">近' + pace.active_days + '日均交接 ' + fmt(pace.avg_handover, 1) + '根/' + fmt(pace.avg_handover_wt_t, 1) + 't' +
        (pace.est_days_cnt != null ? ' · 预计余 ' + fmt(pace.est_days_cnt, 0) + ' 活跃日' : '') + '</span>'
      : '';
    const anomPill = k.active_anomalies > 0
      ? '<span class="pj-pill ' + (k.active_anomalies_p0 > 0 ? 'bad' : 'warn') + ' pj-pill-click" id="pjOvGoAnom" title="点击跳转至数据异常闭环">活跃异常 ' + fmt(k.active_anomalies, 0) + ' 项' + (k.active_anomalies_p0 > 0 ? ' (P0:' + k.active_anomalies_p0 + ')' : '') + ' ↗</span>'
      : '<span class="pj-pill ok">数据零异常</span>';

    const batchBar = '<div class="pj-obs-bar pj-obs-between">' +
      '<div class="pj-obs-left">' +
        (lb
          ? '<span><b>最新批次：</b>#' + lb.id + ' · ' + esc(lb.filename) + '</span>' +
            '<span><b>基准日：</b>' + esc(lb.ref_date) + '</span>' +
            (dl ? '<span class="pj-pill blue">较 ' + esc(dl.prev_date) + ' 净增 ' + (dl.handover_cnt >= 0 ? '+' : '') + dl.handover_cnt + '根 / ' + (dl.handover_wt_t >= 0 ? '+' : '') + fmt(dl.handover_wt_t, 1) + 't</span>' : '')
          : '<span>当前项目概览</span>') +
        etaPill + anomPill +
      '</div>' +
      '<div class="pj-seg">' +
        '<button type="button" class="pj-seg-btn' + (!isWt ? ' active' : '') + '" data-ov-metric="cnt">按根数</button>' +
        '<button type="button" class="pj-seg-btn' + (isWt ? ' active' : '') + '" data-ov-metric="wt">按吨位</button>' +
      '</div>' +
    '</div>';

    // 1. 4 张双口径 KPI 卡
    const btlText = pace.bottleneck_stage ? (esc(pace.bottleneck_stage) + ' (' + pace.bottleneck_cnt + '根)') : '无明显积压';
    const kpiHtml = '<div class="pj-kpi-grid">' +
      '<div class="pj-kpi-card clickable" id="pjKpiTotal">' +
        '<div class="pj-kpi-head"><span class="pj-kpi-title">有效制作盘子</span><span class="pj-pill muted">已剔除 ' + k.excluded_cnt + ' 根</span></div>' +
        '<div class="pj-kpi-val">' + fmt(k.effective_cnt, 0) + ' <span style="font-size:13px;font-weight:500;color:var(--ink-3)">根</span></div>' +
        '<div class="pj-kpi-sub">总重量 <b>' + fmt(k.total_wt_t, 2) + ' 吨</b> · 未开始 <b>' + fmt(k.not_started_cnt, 0) + '</b> 根</div>' +
        '<div class="pj-kpi-meta"><div>原始总行数 <b>' + fmt(k.total_all, 0) + '</b></div><div>剩余待交接 <b>' + fmt(k.effective_cnt - k.handover_cnt, 0) + ' 根</b></div></div>' +
      '</div>' +
      '<div class="pj-kpi-card st-ok clickable" id="pjKpiHand">' +
        '<div class="pj-kpi-head"><span class="pj-kpi-title">最终交接集配（双口径）</span><span class="pj-pill ok">吨位 ' + fmt(k.handover_wt_pct, 1) + '%</span></div>' +
        '<div class="pj-kpi-val">' + fmt(isWt ? k.handover_wt_pct : k.handover_pct, 1) + '% <span style="font-size:13px;font-weight:500;color:var(--ink-3)">(' + (isWt ? (fmt(k.handover_wt_t, 1) + 't') : (fmt(k.handover_cnt, 0) + '根')) + ')</span></div>' +
        '<div class="pj-dual-bars">' +
          '<div class="pj-dual-row"><span>根数</span><div class="pj-bar-track"><div class="pj-bar-fill blue" style="width:' + Math.min(100, k.handover_pct) + '%"></div></div><b>' + fmt(k.handover_pct, 1) + '%</b></div>' +
          '<div class="pj-dual-row"><span>吨位</span><div class="pj-bar-track"><div class="pj-bar-fill green" style="width:' + Math.min(100, k.handover_wt_pct) + '%"></div></div><b>' + fmt(k.handover_wt_pct, 1) + '%</b></div>' +
        '</div>' +
        '<div class="pj-kpi-meta"><div>已交接 <b>' + fmt(k.handover_cnt, 0) + ' 根</b></div><div>已交接吨位 <b>' + fmt(k.handover_wt_t, 2) + ' t</b></div></div>' +
      '</div>' +
      '<div class="pj-kpi-card ' + (k.wip_overdue_14d > 0 ? 'st-bad' : (k.wip_overdue_7d > 0 ? 'st-warn' : 'st-ok')) + ' clickable" id="pjKpiWip">' +
        '<div class="pj-kpi-head"><span class="pj-kpi-title">在制 WIP 堆积与瓶颈</span><span class="pj-pill ' + (k.wip_overdue_14d > 0 ? 'bad' : 'warn') + '">&gt;14天 ' + k.wip_overdue_14d + ' 根</span></div>' +
        '<div class="pj-kpi-val">' + fmt(k.wip_total, 0) + ' <span style="font-size:13px;font-weight:500;color:var(--ink-3)">根 · ' + fmt(k.wip_wt_t, 1) + 't</span></div>' +
        '<div class="pj-kpi-sub">当前最大瓶颈：<b>' + btlText + '</b></div>' +
        '<div class="pj-kpi-meta"><div>滞留 &gt;7 天 <b style="color:var(--orange)">' + k.wip_overdue_7d + ' 根</b></div><div>滞留 &gt;14 天 <b style="color:var(--red)">' + k.wip_overdue_14d + ' 根</b></div></div>' +
      '</div>' +
      '<div class="pj-kpi-card st-ok clickable" id="pjKpiPal">' +
        '<div class="pj-kpi-head"><span class="pj-kpi-title">制作托盘齐套率</span><span class="pj-pill blue">' + k.complete_pallets + ' / ' + k.total_pallets + '</span></div>' +
        '<div class="pj-kpi-val">' + fmt(k.pallet_complete_pct, 1) + '%</div>' +
        '<div class="pj-bar-track"><div class="pj-bar-fill green" style="width:' + Math.min(100, k.pallet_complete_pct) + '%"></div></div>' +
        '<div class="pj-kpi-meta"><div>在制 / 未开始 <b>' + k.in_progress_pallets + ' / ' + k.not_started_pallets + '</b></div><div>差≤5根冲刺 <b style="color:var(--orange)">' + (k.near_complete_pallets || 0) + ' 个</b></div></div>' +
      '</div>' +
    '</div>';

    // 1.5 全链路各工序进度柱状图（发图 → 材料配齐 → 开料 → 下料 → 组对 → 焊接 → 放行 → 交接集配 [→ 涂装]）
    const pBars = d.process_bars || [];
    const pBarPanel = pBars.length ? renderProcessBarPanel(pBars, k, isWt) : '';

    // 2. 全盘工序状态全景条（100% 堆叠，点击直达对应阶段台账）
    const STAGE_COLORS = {
      handover: '#10b981',
      release: '#0891b2',
      weld: '#2563eb',
      fit: '#8b5cf6',
      cut: '#f59e0b',
      not_started: '#94a3b8',
    };
    const stageDist = d.stage_dist || [];
    const stageSegs = stageDist.filter(s => (isWt ? s.wt_pct : s.cnt_pct) > 0).map(s => {
      const pct = isWt ? s.wt_pct : s.cnt_pct;
      const col = STAGE_COLORS[s.key] || '#64748b';
      const tip = s.label + '：' + s.cnt + ' 根 (' + s.cnt_pct + '%) · ' + fmt(s.wt_t, 2) + 't (' + s.wt_pct + '%) · 点击穿透台账';
      const lbl = pct >= 9 ? (esc(s.label.replace('已交接集配', '已交接').replace('已放行待交接', '待交接').replace('已焊接待放行', '待放行').replace('已组对待焊接', '待焊接').replace('已下料待组对', '待组对')) + ' ' + pct + '%') : '';
      return '<div class="pj-stack-seg clickable" data-drill-stage="' + esc(s.key) + '" style="width:' + Math.max(0.8, pct) + '%;background:' + col + '" title="' + esc(tip) + '">' + lbl + '</div>';
    }).join('');
    const stageLegends = stageDist.map(s => {
      const col = STAGE_COLORS[s.key] || '#64748b';
      const val = isWt ? (fmt(s.wt_t, 1) + 't / ' + s.wt_pct + '%') : (s.cnt + '根 / ' + s.cnt_pct + '%');
      return '<span class="pj-stack-lg clickable" data-drill-stage="' + esc(s.key) + '" title="点击筛选该阶段管段"><i style="background:' + col + '"></i>' + esc(s.label) + ' <b>' + val + '</b></span>';
    }).join('');
    const stageBarPanel = stageDist.length
      ? '<div class="pj-panel pj-stage-pan">' +
          '<div class="pj-panel-head" style="margin-bottom:8px">' +
            '<div class="pj-panel-title">全盘管段状态全景分布（100% 堆叠 · ' + (isWt ? '按吨位' : '按根数') + '）</div>' +
            '<span style="font-size:var(--fs-xs);color:var(--ink-3)">点击任意色段或图例直达对应阶段管段明细</span>' +
          '</div>' +
          '<div class="pj-stack-bar pj-stack-bar-lg">' + stageSegs + '</div>' +
          '<div class="pj-stack-legend" style="margin-top:8px">' + stageLegends + '</div>' +
        '</div>'
      : '';

    // 3. 双班组进度对比卡（支持迷你 6 色状态条 + WIP/超期 + 点击下钻）
    const teamHtml = (d.teams || []).length
      ? '<div class="pj-team-grid">' + d.teams.map(t => {
          const tTotal = Math.max(1, t.total || 0);
          const miniSegs = [
            ['handover', t.st_handover], ['release', t.st_release], ['weld', t.st_weld],
            ['fit', t.st_fit], ['cut', t.st_cut], ['not_started', t.st_not_started],
          ].filter(([, v]) => v > 0).map(([sk, v]) => {
            const p = Math.round((v * 1000) / tTotal) / 10;
            return '<div class="pj-mini-seg" style="width:' + p + '%;background:' + STAGE_COLORS[sk] + '" title="' + sk + ': ' + v + '根 (' + p + '%)"></div>';
          }).join('');
          return '<div class="pj-team-card clickable" data-drill-team="' + esc(t.team) + '" title="点击查看 ' + esc(t.team) + ' 管段明细">' +
            '<div class="pj-team-top">' +
              '<span class="pj-team-name">' + esc(t.team) + '</span>' +
              '<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">' +
                '<span class="pj-pill muted">占根数 ' + t.cnt_share + '% · 占吨位 ' + t.wt_share + '%</span>' +
                (t.wip_overdue_14d > 0
                  ? '<span class="pj-pill bad">超14天 ' + t.wip_overdue_14d + '</span>'
                  : (t.wip_overdue_7d > 0 ? '<span class="pj-pill warn">超7天 ' + t.wip_overdue_7d + '</span>' : '')) +
              '</div>' +
            '</div>' +
            '<div class="pj-dual-bars" style="margin-bottom:6px">' +
              '<div class="pj-dual-row"><span>根数</span><div class="pj-bar-track"><div class="pj-bar-fill blue" style="width:' + Math.min(100, t.handover_pct) + '%"></div></div><b>' + t.handover + '/' + t.total + ' (' + t.handover_pct + '%)</b></div>' +
              '<div class="pj-dual-row"><span>吨位</span><div class="pj-bar-track"><div class="pj-bar-fill green" style="width:' + Math.min(100, t.hand_wt_pct) + '%"></div></div><b>' + fmt(t.hand_wt_t, 1) + '/' + fmt(t.wt_t, 1) + 't (' + t.hand_wt_pct + '%)</b></div>' +
            '</div>' +
            (miniSegs ? '<div class="pj-mini-stack" title="班组当前工序状态分布（绿已交/青待交/蓝待放/紫待焊/橙待组/灰未开）">' + miniSegs + '</div>' : '') +
            '<div class="pj-team-nums">' +
              '<span>下料 <b>' + t.cut + '</b></span><span>组对 <b>' + t.fit + '</b></span>' +
              '<span>焊接 <b>' + t.weld + '</b></span><span>放行 <b>' + t.release + '</b></span>' +
              '<span>交接 <b>' + t.handover + '</b></span>' +
              '<span style="margin-left:auto">在制 WIP <b>' + (t.wip_cnt || 0) + '</b> 根</span>' +
            '</div>' +
          '</div>';
        }).join('') + '</div>'
      : '';

    // 4. 工序漏斗 + 日产出/S曲线
    const funnelSteps = d.funnel || [];
    const funnelCols = Math.min(7, Math.max(5, funnelSteps.length));
    const funnelHtml = '<div class="pj-panel">' +
      '<div class="pj-panel-head">' +
        '<div class="pj-panel-title">工序推进漏斗 &amp; 在制 WIP 滞留</div>' +
        '<div style="font-size:11px;color:var(--ink-3)">放行主管签审率 <b>' + k.rel_sup_rate + '%</b> · 放行质检签审率 <b>' + k.rel_qc_rate + '%</b></div>' +
      '</div>' +
      '<div class="pj-funnel" style="--fn-cols:' + funnelCols + '">' + funnelSteps.map(f => {
        const pct = isWt ? f.cum_wt_pct : f.cum_pct;
        const barCol = f.key === 'handover' ? 'green' : (f.is_bottleneck ? 'red' : 'blue');
        return '<div class="pj-funnel-step' + (f.is_bottleneck ? ' is-bottleneck' : '') + '" data-drill-stage="' + esc(f.key) + '">' +
          '<div class="pj-funnel-head">' +
            '<span class="pj-funnel-lbl">' + esc(f.label) + '</span>' +
            (f.is_bottleneck ? '<span class="pj-pill bad" style="padding:0 5px;font-size:10px">瓶颈</span>' : '') +
          '</div>' +
          '<div class="pj-funnel-cnt">' + fmt(f.cum_cnt, 0) + ' <span style="font-size:11px;font-weight:500;color:var(--ink-3)">(' + f.cum_pct + '%)</span></div>' +
          '<div class="pj-bar-track" style="margin:5px 0 4px;height:6px"><div class="pj-bar-fill ' + barCol + '" style="width:' + Math.min(100, pct) + '%"></div></div>' +
          '<div class="pj-funnel-sub">' + fmt(f.cum_wt_t, 1) + ' t (' + f.cum_wt_pct + '%)</div>' +
          (f.key !== 'handover'
            ? '<div class="pj-funnel-wip">积压 <b>' + f.wip_cnt + '</b> 根 · 中位 ' + f.median_dwell + '天' +
              (f.overdue_7d > 0 ? '<br><span style="color:var(--orange)">&gt;7天 ' + f.overdue_7d + '</span>' : '') +
              (f.overdue_14d > 0 ? ' · <span style="color:var(--red)">&gt;14天 ' + f.overdue_14d + '</span>' : '') +
              '</div>'
            : '<div class="pj-funnel-wip" style="color:var(--green)">最终交付达成</div>') +
        '</div>';
      }).join('') + '</div>' +
    '</div>';

    const chartPanel = '<div class="pj-panel">' +
      '<div class="pj-panel-head">' +
        '<div class="pj-panel-title">' + (ST.ovChartMode === 'daily' ? '近 14 个活跃日各工序产出（根）' : '历次全量导入 S 曲线（累计交接）') + '</div>' +
        '<div class="pj-seg">' +
          '<button type="button" class="pj-seg-btn' + (ST.ovChartMode === 'daily' ? ' active' : '') + '" data-ov-chart="daily">日产出</button>' +
          '<button type="button" class="pj-seg-btn' + (ST.ovChartMode === 'scurve' ? ' active' : '') + '" data-ov-chart="scurve">S 曲线</button>' +
        '</div>' +
      '</div>' +
      (ST.ovChartMode === 'daily' ? renderDailyChartSvg(d.daily_trend || []) : renderSCurveSvg(d.s_curve || [])) +
    '</div>';

    // 5. 区域层级进度矩阵（补齐待交接列 + 内嵌可视化进度条）
    let areaRowsHtml = '';
    (d.areas || []).forEach(a => {
      const exp = !!ST.expandedAreas[a.area1];
      const barPct = isWt ? a.hand_wt_pct : a.handover_pct;
      areaRowsHtml += '<tr class="pj-row-click" data-toggle-area="' + esc(a.area1) + '">' +
        '<td><b>' + (exp ? '▾ ' : '▸ ') + esc(a.area1) + '</b>' + (a.wip_overdue_7d > 0 ? ' <span class="pj-pill warn" style="padding:0 5px;font-size:10px" title="滞留>7天管段数">滞' + a.wip_overdue_7d + '</span>' : '') + '</td>' +
        '<td class="num">' + a.total + '</td><td class="num">' + fmt(a.wt_t, 1) + '</td>' +
        '<td class="num">' + a.not_started + '</td><td class="num">' + a.cut + '</td>' +
        '<td class="num">' + a.fit + '</td><td class="num">' + a.weld + '</td><td class="num">' + (a.release || 0) + '</td>' +
        '<td class="num"><div class="pj-cell-prog"><span><b>' + a.handover + '</b> (' + barPct + '%)</span><div class="pj-bar-track"><div class="pj-bar-fill green" style="width:' + Math.min(100, barPct) + '%"></div></div></div></td>' +
        '<td class="ctr"><button type="button" class="en-op-btn" data-drill-area="' + esc(a.area1) + '">明细</button></td>' +
      '</tr>';
      if (exp) {
        (a.children || []).forEach(ch => {
          const chPct = isWt ? ch.hand_wt_pct : ch.handover_pct;
          areaRowsHtml += '<tr class="pj-sub-row">' +
            '<td style="padding-left:22px">' + esc(ch.area2) + '</td>' +
            '<td class="num">' + ch.total + '</td><td class="num">' + fmt(ch.wt_t, 1) + '</td>' +
            '<td class="num">' + (ch.not_started != null ? ch.not_started : '—') + '</td><td class="num">' + ch.cut + '</td>' +
            '<td class="num">' + ch.fit + '</td><td class="num">' + ch.weld + '</td><td class="num">' + (ch.release || 0) + '</td>' +
            '<td class="num"><div class="pj-cell-prog"><span>' + ch.handover + ' (' + chPct + '%)</span><div class="pj-bar-track"><div class="pj-bar-fill blue" style="width:' + Math.min(100, chPct) + '%"></div></div></div></td><td></td>' +
          '</tr>';
        });
      }
    });

    const areaPanel = '<div class="pj-panel">' +
      '<div class="pj-panel-head"><div class="pj-panel-title">区域进度矩阵（点击展开二级区域 · 进度条' + (isWt ? '按吨位' : '按根数') + '）</div></div>' +
      '<div class="pj-table-wrap"><table class="pj-table"><thead><tr>' +
        '<th>区域</th><th class="num">有效根</th><th class="num">吨位(t)</th>' +
        '<th class="num">未开始</th><th class="num">待组对</th><th class="num">待焊接</th><th class="num">待放行</th><th class="num">待交接</th>' +
        '<th class="num">已交接进度</th><th class="ctr">穿透</th>' +
      '</tr></thead><tbody>' + (areaRowsHtml || '<tr><td colspan="10" class="ctr">暂无数据</td></tr>') + '</tbody></table></div>' +
    '</div>';

    // 6. 托盘齐套与尾项督办（含快捷过滤 + 进度条 + 卡点微标）
    const allTails = d.tail_pallets || [];
    const filteredTails = allTails.filter(p => {
      if (ST.ovTailFilter === 'r3') return p.remaining <= 3;
      if (ST.ovTailFilter === 'r5') return p.remaining <= 5;
      return true;
    });
    const tailRows = filteredTails.map(p => {
      let stuckTag = '';
      if ((p.release || 0) > p.handover) stuckTag = '<span class="pj-pill blue" style="padding:0 5px;font-size:10px">待交接</span>';
      else if ((p.not_started || 0) > 0) stuckTag = '<span class="pj-pill muted" style="padding:0 5px;font-size:10px">含未下料' + p.not_started + '</span>';
      else stuckTag = '<span class="pj-pill warn" style="padding:0 5px;font-size:10px">在制冲刺</span>';
      return '<tr class="pj-row-click" data-drill-pallet="' + esc(p.fab_pallet) + '">' +
        '<td><b>' + esc(p.fab_pallet) + '</b></td>' +
        '<td>' + esc(p.area1) + '/' + esc(p.block) + '</td>' +
        '<td class="num">' + p.handover + '/' + p.total + '</td>' +
        '<td class="num"><span class="pj-pill ' + (p.remaining <= 3 ? 'bad' : (p.remaining <= 5 ? 'warn' : 'muted')) + '">差 ' + p.remaining + ' 根</span> ' + stuckTag + '</td>' +
        '<td class="num"><div class="pj-cell-prog"><span>' + p.handover_pct + '%</span><div class="pj-bar-track"><div class="pj-bar-fill ' + (p.handover_pct >= 80 ? 'green' : 'blue') + '" style="width:' + Math.min(100, p.handover_pct) + '%"></div></div></div></td>' +
        '<td class="num">' + fmt(p.wt_t, 2) + '</td>' +
      '</tr>';
    }).join('');

    const tailPanel = '<div class="pj-panel">' +
      '<div class="pj-panel-head">' +
        '<div class="pj-panel-title">托盘齐套与“临门一脚”尾项督办</div>' +
        '<div class="pj-seg">' +
          '<button type="button" class="pj-seg-btn' + (ST.ovTailFilter === 'all' ? ' active' : '') + '" data-ov-tail="all">全部(' + allTails.length + ')</button>' +
          '<button type="button" class="pj-seg-btn' + (ST.ovTailFilter === 'r3' ? ' active' : '') + '" data-ov-tail="r3">差≤3根</button>' +
          '<button type="button" class="pj-seg-btn' + (ST.ovTailFilter === 'r5' ? ' active' : '') + '" data-ov-tail="r5">差≤5根</button>' +
        '</div>' +
      '</div>' +
      '<div class="pj-table-wrap" style="max-height:360px;overflow-y:auto"><table class="pj-table"><thead><tr>' +
        '<th>制作托盘号</th><th>区域/分段</th><th class="num">交接/总</th><th class="num">尾项与卡点</th><th class="num">齐套率</th><th class="num">吨位(t)</th>' +
      '</tr></thead><tbody>' + (tailRows || '<tr><td colspan="6" class="ctr">当前筛选无尾项托盘</td></tr>') + '</tbody></table></div>' +
    '</div>';

    wrap.innerHTML = batchBar + kpiHtml + pBarPanel + stageBarPanel + teamHtml +
      '<div class="pj-grid-60-40">' + funnelHtml + chartPanel + '</div>' +
      '<div class="pj-grid-2">' + areaPanel + tailPanel + '</div>';

    // 事件绑定
    const on = (id, fn) => { const el = $(id); if (el) el.addEventListener('click', fn); };
    const ovDrill = extra => {
      const base = {};
      if (ST.ovTeam && ST.ovTeam !== 'all') base.team = ST.ovTeam;
      if (ST.ovMat && ST.ovMat !== 'all') base.material = ST.ovMat;
      drillToSpools(Object.assign(base, extra || {}));
    };
    on('pjOvGoAnom', () => switchView('anomalies'));
    on('pjKpiTotal', () => ovDrill({}));
    on('pjKpiHand', () => ovDrill({ stage: 'handover' }));
    on('pjKpiWip', () => ovDrill({ stage: 'wip', wip_overdue: '7' }));
    on('pjKpiPal', () => ovDrill({ mode: 'pallet' }));
    wrap.querySelectorAll('[data-ov-metric]').forEach(btn => {
      btn.addEventListener('click', () => { ST.ovMetric = btn.dataset.ovMetric; renderOverview(ST.ovData); });
    });
    wrap.querySelectorAll('[data-ov-tail]').forEach(btn => {
      btn.addEventListener('click', () => { ST.ovTailFilter = btn.dataset.ovTail; renderOverview(ST.ovData); });
    });
    wrap.querySelectorAll('[data-drill-stage]').forEach(el => {
      el.addEventListener('click', () => {
        const st = el.dataset.drillStage;
        ovDrill(st === 'issued' ? {} : { stage: st });
      });
    });
    wrap.querySelectorAll('[data-drill-team]').forEach(el => {
      el.addEventListener('click', () => ovDrill({ team: el.dataset.drillTeam }));
    });
    wrap.querySelectorAll('[data-ov-chart]').forEach(btn => {
      btn.addEventListener('click', () => { ST.ovChartMode = btn.dataset.ovChart; renderOverview(ST.ovData); });
    });
    wrap.querySelectorAll('[data-toggle-area]').forEach(tr => {
      tr.addEventListener('click', e => {
        if (e.target.closest('button')) return;
        const a = tr.dataset.toggleArea;
        ST.expandedAreas[a] = !ST.expandedAreas[a];
        renderOverview(ST.ovData);
      });
    });
    wrap.querySelectorAll('[data-drill-area]').forEach(btn => {
      btn.addEventListener('click', () => ovDrill({ area1: btn.dataset.drillArea }));
    });
    wrap.querySelectorAll('[data-drill-pallet]').forEach(tr => {
      tr.addEventListener('click', () => ovDrill({ pallet: tr.dataset.drillPallet, stage: 'unfinished' }));
    });
  }

  function renderProcessBarPanel(bars, k, isWt) {
    const eff = k.effective_cnt || 0;
    const colsHtml = bars.map(b => {
      const pct = isWt ? (b.wt_pct || 0) : (b.cnt_pct || 0);
      const valText = isWt ? (fmt(b.wt_t, 1) + 't') : (fmt(b.cnt, 0) + '根');
      const isPending = b.group === 'prep' && b.key !== 'issued' && !b.filled;
      const fillCls = b.is_bottleneck ? 'bottleneck' : (b.group || 'fab');
      const hPct = isPending ? 18 : (pct > 0 ? Math.max(3, Math.min(100, pct)) : 0);
      const gapCnt = Math.max(0, eff - (b.cnt || 0));
      let subHtml = '';
      const PENDING_LBL = { cut: '待组对', fit: '待焊接', weld: '待放行', release: '待交接' };
      const wipText = isWt ? (fmt(b.wip_wt_t || 0, 1) + 't') : (fmt(b.wip_cnt || 0, 0) + '根');
      if (b.key === 'issued') {
        subHtml = '有效盘子' + (k.excluded_cnt > 0 ? ' (剔' + k.excluded_cnt + ')' : '');
      } else if (isPending) {
        subHtml = '<span class="pj-pbar-tag pending">待补录</span>';
      } else if (b.group === 'prep') {
        subHtml = gapCnt > 0 ? ('待补 ' + fmt(gapCnt, 0) + ' 根') : '<span style="color:var(--green)">已齐套</span>';
      } else if (b.key === 'handover') {
        subHtml = '<span style="color:var(--green)">最终交付</span>';
      } else if (b.key === 'paint_in' || b.key === 'paint_out') {
        subHtml = '涂装节点';
      } else if (b.key === 'ndt' || b.key === 'test') {
        subHtml = '质检节点';
      } else if (b.key === 'hoist') {
        subHtml = (b.wip_cnt || 0) > 0 ? ('待吊装 <b>' + wipText + '</b>') : '已交接待吊装';
      } else if (b.key === 'install_done') {
        subHtml = (b.wip_cnt || 0) > 0 ? ('待安装 <b>' + wipText + '</b>') : '<span style="color:var(--green)">安装闭环</span>';
      } else {
        subHtml = (b.is_bottleneck ? '<span class="pj-pbar-tag bad">瓶颈</span> ' : '') +
          (PENDING_LBL[b.key] || '待下道') + ' <b>' + wipText + '</b>';
      }
      let drillHint = ' · 点击查看累计完成管段明细';
      let wipTip = '';
      if (PENDING_LBL[b.key]) {
        wipTip = ' · 本道已完' + PENDING_LBL[b.key] + ' ' + fmt(b.wip_cnt || 0, 0) + ' 根 (' + fmt(b.wip_wt_t || 0, 2) + 't)' +
          ((b.wip_cnt || 0) > 0 ? ('，中位滞留 ' + b.median_dwell + ' 天') : '');
        drillHint = ' · 点击查看当前滞留（' + PENDING_LBL[b.key] + '）管段明细';
      } else if (b.key === 'hoist') {
        wipTip = ' · 已交接待吊装 ' + fmt(b.wip_cnt || 0, 0) + ' 根 (' + fmt(b.wip_wt_t || 0, 2) + 't)';
      } else if (b.key === 'install_done') {
        wipTip = ' · 已吊装待安装 ' + fmt(b.wip_cnt || 0, 0) + ' 根 (' + fmt(b.wip_wt_t || 0, 2) + 't)';
      }
      const tip = b.label + '：' + fmt(b.cnt, 0) + ' 根 (' + b.cnt_pct + '%) · ' + fmt(b.wt_t, 2) + 't (' + b.wt_pct + '%)' +
        (isPending ? '（表头已对接，待后续补录数据）' : '') +
        wipTip + drillHint;
      return '<div class="pj-pbar-col clickable' + (b.is_bottleneck ? ' is-bottleneck' : '') + (isPending ? ' is-pending' : '') + '" data-drill-stage="' + esc(b.key) + '" title="' + esc(tip) + '">' +
        '<div class="pj-pbar-top">' +
          '<div class="pj-pbar-pct">' + (isPending ? '—' : (fmt(pct, 1) + '%')) + '</div>' +
          '<div class="pj-pbar-val">' + (isPending ? '待填报' : valText) + '</div>' +
        '</div>' +
        '<div class="pj-pbar-well">' +
          '<div class="pj-pbar-fill ' + fillCls + (isPending ? ' pending' : '') + '" style="height:' + hPct + '%"></div>' +
        '</div>' +
        '<div class="pj-pbar-lbl">' + esc(b.label) + '</div>' +
        '<div class="pj-pbar-sub">' + subHtml + '</div>' +
      '</div>';
    }).join('');
    return '<div class="pj-panel pj-pbar-panel">' +
      '<div class="pj-panel-head" style="margin-bottom:10px">' +
        '<div class="pj-panel-title">全链路各工序进度柱状图（' + (isWt ? '按吨位' : '按根数') + ' · 发图→备料→制造→交接）</div>' +
        '<div class="pj-pbar-legend">' +
          '<span><i style="background:#6366f1"></i>上游准备</span>' +
          '<span><i style="background:#2563eb"></i>车间制造</span>' +
          '<span><i style="background:#10b981"></i>交接/涂装</span>' +
          '<span><i style="background:#ef4444"></i>最大积压瓶颈</span>' +
        '</div>' +
      '</div>' +
      '<div class="pj-pbar-plot">' +
        '<div class="pj-pbar-gridlines" aria-hidden="true">' +
          '<span style="bottom:100%">100%</span>' +
          '<span style="bottom:75%">75%</span>' +
          '<span style="bottom:50%">50%</span>' +
          '<span style="bottom:25%">25%</span>' +
          '<span style="bottom:0%">0%</span>' +
        '</div>' +
        '<div class="pj-pbar-cols" style="--pb-cols:' + bars.length + '">' + colsHtml + '</div>' +
      '</div>' +
    '</div>';
  }

  function renderDailyChartSvg(rows) {
    if (!rows.length) return '<div class="pj-empty">暂无日产出数据</div>';
    const W = 520, H = 220, padL = 38, padR = 14, padT = 18, padB = 28;
    const pw = W - padL - padR, ph = H - padT - padB;
    const maxV = Math.max(10, ...rows.map(r => Math.max(r.cut, r.fit, r.weld, r.handover)));
    const avgHand = rows.reduce((a, r) => a + (r.handover || 0), 0) / rows.length;
    const xOf = i => padL + (i + 0.5) * (pw / rows.length);
    const yOf = v => padT + ph - (v / maxV) * ph;
    let svg = '';
    for (let g = 0; g <= 4; g++) {
      const val = (maxV * g) / 4;
      const y = yOf(val);
      svg += '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + y.toFixed(1) + '" stroke="var(--line)" stroke-dasharray="' + (g ? '3 3' : '') + '"/>';
      svg += '<text x="' + (padL - 5) + '" y="' + (y + 3).toFixed(1) + '" text-anchor="end" font-size="10" fill="var(--ink-4)">' + Math.round(val) + '</text>';
    }
    if (avgHand > 0) {
      const ay = yOf(avgHand);
      svg += '<line x1="' + padL + '" y1="' + ay.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + ay.toFixed(1) + '" stroke="var(--green)" stroke-width="1" stroke-dasharray="4 3" opacity="0.7"/>';
      svg += '<text x="' + (W - padR) + '" y="' + (ay - 3).toFixed(1) + '" text-anchor="end" font-size="9" font-weight="600" fill="var(--green)">日均交接 ' + avgHand.toFixed(1) + '</text>';
    }
    const bw = Math.max(6, (pw / rows.length) * 0.45);
    rows.forEach((r, i) => {
      const x = xOf(i);
      const bh = (r.cut / maxV) * ph;
      const tip = r.date + ' · 下料 ' + r.cut + ' / 组对 ' + r.fit + ' / 焊接 ' + r.weld + ' / 交接 ' + r.handover + ' 根' + (r.handover_wt_t ? (' (' + r.handover_wt_t + 't)') : '');
      svg += '<rect x="' + (x - bw / 2).toFixed(1) + '" y="' + (padT + ph - bh).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + bh.toFixed(1) + '" rx="2" fill="var(--blue-soft)" stroke="var(--blue-ring)" stroke-width="0.6"><title>' + esc(tip) + '</title></rect>';
      if (rows.length <= 10 || i % 2 === 0) {
        svg += '<text x="' + x.toFixed(1) + '" y="' + (H - 8) + '" text-anchor="middle" font-size="9" fill="var(--ink-3)">' + esc(r.date.slice(5)) + '</text>';
      }
    });
    const lineFor = (key, color, showDots) => {
      const d = rows.map((r, i) => (i ? 'L ' : 'M ') + xOf(i).toFixed(1) + ' ' + yOf(r[key]).toFixed(1)).join(' ');
      let dots = '';
      if (showDots) {
        rows.forEach((r, i) => {
          const tip = r.date + ' 交接：' + r.handover + ' 根' + (r.handover_wt_t ? (' / ' + r.handover_wt_t + 't') : '');
          dots += '<circle cx="' + xOf(i).toFixed(1) + '" cy="' + yOf(r[key]).toFixed(1) + '" r="3" fill="' + color + '"><title>' + esc(tip) + '</title></circle>';
        });
      }
      return '<path d="' + d + '" fill="none" stroke="' + color + '" stroke-width="2"/>' + dots;
    };
    svg += lineFor('fit', 'var(--orange)', false) + lineFor('weld', 'var(--blue)', false) + lineFor('handover', 'var(--green)', true);
    return '<svg class="pj-svg" viewBox="0 0 ' + W + ' ' + H + '">' + svg + '</svg>' +
      '<div style="display:flex;gap:12px;font-size:11px;color:var(--ink-3);justify-content:flex-end">' +
      '<span>■ 下料(柱)</span><span style="color:var(--orange)">— 组对</span><span style="color:var(--blue)">— 焊接</span><span style="color:var(--green)">● 交接(含日均线)</span></div>';
  }

  function renderSCurveSvg(snaps) {
    if (!snaps.length) return '<div class="pj-empty">多次全量导入后自动生成项目 S 曲线</div>';
    const W = 520, H = 220, padL = 42, padR = 24, padT = 18, padB = 28;
    const pw = W - padL - padR, ph = H - padT - padB;
    const maxV = Math.max(10, ...snaps.map(s => Math.max(s.effective || 0, s.cut, s.handover)));
    const xOf = i => snaps.length === 1 ? padL + pw / 2 : padL + (i / (snaps.length - 1)) * pw;
    const yOf = v => padT + ph - (v / maxV) * ph;
    let svg = '';
    for (let g = 0; g <= 4; g++) {
      const val = (maxV * g) / 4;
      const y = yOf(val);
      svg += '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + y.toFixed(1) + '" stroke="var(--line)" stroke-dasharray="' + (g ? '3 3' : '') + '"/>';
      svg += '<text x="' + (padL - 5) + '" y="' + (y + 3).toFixed(1) + '" text-anchor="end" font-size="10" fill="var(--ink-4)">' + Math.round(val) + '</text>';
    }
    const lastEff = snaps[snaps.length - 1].effective || 0;
    if (lastEff > 0) {
      const ey = yOf(lastEff);
      svg += '<line x1="' + padL + '" y1="' + ey.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + ey.toFixed(1) + '" stroke="var(--ink-4)" stroke-width="1" stroke-dasharray="4 3"/>';
      svg += '<text x="' + (W - padR) + '" y="' + (ey - 3).toFixed(1) + '" text-anchor="end" font-size="9" fill="var(--ink-3)">总有效 ' + lastEff + ' 根</text>';
    }
    const drawSeries = (key, lbl, color) => {
      let d = '', dots = '';
      snaps.forEach((s, i) => {
        const cx = xOf(i), cy = yOf(s[key]);
        d += (i ? ' L ' : 'M ') + cx.toFixed(1) + ' ' + cy.toFixed(1);
        const pct = s.effective ? (' (' + Math.round((s[key] * 1000) / s.effective) / 10 + '%)') : '';
        dots += '<circle cx="' + cx.toFixed(1) + '" cy="' + cy.toFixed(1) + '" r="3.5" fill="' + color + '"><title>' + esc(s.date + ' ' + lbl + '：' + s[key] + ' 根' + pct) + '</title></circle>';
      });
      return (snaps.length > 1 ? '<path d="' + d + '" fill="none" stroke="' + color + '" stroke-width="2.2"/>' : '') + dots;
    };
    svg += drawSeries('cut', '累计下料', 'var(--blue)') + drawSeries('weld', '累计焊接', 'var(--orange)') + drawSeries('handover', '累计交接', 'var(--green)');
    snaps.forEach((s, i) => {
      svg += '<text x="' + xOf(i).toFixed(1) + '" y="' + (H - 8) + '" text-anchor="middle" font-size="9" fill="var(--ink-3)">' + esc(s.date.slice(5)) + '</text>';
    });
    return '<svg class="pj-svg" viewBox="0 0 ' + W + ' ' + H + '">' + svg + '</svg>' +
      '<div style="display:flex;gap:12px;font-size:11px;color:var(--ink-3);justify-content:flex-end">' +
      '<span style="color:var(--blue)">● 累计下料</span><span style="color:var(--orange)">● 累计焊接</span><span style="color:var(--green)">● 累计交接</span></div>';
  }

  /* ========================================================================
     视图 2：项目特征大数据 (Profile)
     ======================================================================== */
  let pfReqSeq = 0;
  async function loadProfile() {
    const wrap = $('pjProfileBody');
    if (!wrap) return;
    if (!ST.project) { wrap.innerHTML = emptyGuideHtml(); return; }
    const mySeq = ++pfReqSeq;
    try {
      const d = await apiGet('profile?project=' + encodeURIComponent(ST.project));
      if (mySeq !== pfReqSeq) return;
      ST.pfData = d;
      if (d.empty) { wrap.innerHTML = emptyGuideHtml(); return; }
      renderProfile(d);
    } catch (e) {
      if (mySeq !== pfReqSeq) return;
      toast('加载项目特征失败：' + e.message, true);
    }
  }

  function renderProfile(d) {
    const wrap = $('pjProfileBody');
    const s = d.summary || {};
    const surf = d.surface_summary || {};
    const metric = ST.pfMetric === 'wt' ? 'wt' : 'cnt';
    const isWt = metric === 'wt';
    const effCnt = Number(s.effective_spools || 0);
    const totWt = Number(s.total_wt_t || 0);
    const pctOf = (num, den) => den ? Math.round((Number(num || 0) * 1000) / den) / 10 : 0;

    // 0. 顶部统计口径切换条
    const topBar = '<div class="pj-pf-topbar">' +
      '<div class="pj-pf-hint">点击任意 <b>材质 / 管径档 / 工艺系统</b> 条目可穿透至「管段台账」 · 表面处理与质检细分支持按根数或吨位双口径切换</div>' +
      '<div class="pj-seg">' +
        '<button type="button" class="pj-seg-btn' + (!isWt ? ' active' : '') + '" data-pf-metric="cnt">按根数</button>' +
        '<button type="button" class="pj-seg-btn' + (isWt ? ' active' : '') + '" data-pf-metric="wt">按吨位</button>' +
      '</div>' +
    '</div>';

    // 1. 6 张项目特征大数据卡
    const inReqPct = surf.in_req_pct != null ? surf.in_req_pct : pctOf(s.in_req_cnt, effCnt);
    const dualPct = surf.dual_pct != null ? surf.dual_pct : pctOf(s.dual_surface_cnt, effCnt);
    const ndtPct = pctOf(s.ndt_cnt, effCnt);
    const shopPct = pctOf(s.shop_test_cnt, effCnt);
    const cards = '<div class="pj-kpi-grid cols-6">' +
      '<div class="pj-kpi-card"><div class="pj-kpi-title">有效管段与总重</div><div class="pj-kpi-val">' + fmt(effCnt, 0) + ' 根</div><div class="pj-kpi-sub">总重 <b>' + fmt(totWt, 2) + ' 吨</b> · 总长 <b>' + fmt(s.total_len_m, 1) + ' 米</b></div></div>' +
      '<div class="pj-kpi-card"><div class="pj-kpi-title">单根统计特征</div><div class="pj-kpi-val">' + fmt(s.avg_wt_kg, 1) + ' <span style="font-size:13px;color:var(--ink-3)">kg/根</span></div><div class="pj-kpi-sub">中位重 <b>' + fmt(s.median_wt_kg, 1) + ' kg</b> · 最重 <b>' + fmt(s.max_wt_kg, 1) + ' kg</b> · 均长 ' + fmt(s.avg_len_m, 2) + 'm</div></div>' +
      '<div class="pj-kpi-card"><div class="pj-kpi-title">内外表面处理负荷</div><div class="pj-kpi-val">' + fmt(s.out_area_m2, 1) + ' <span style="font-size:13px;color:var(--ink-3)">m² 外 / ' + fmt(s.in_area_m2, 1) + ' 内</span></div><div class="pj-kpi-sub">内表面需处理 <b>' + fmt(s.in_req_cnt || 0, 0) + ' 根 (' + inReqPct + '%)</b> · 双面 <b>' + dualPct + '%</b></div></div>' +
      '<div class="pj-kpi-card st-ok"><div class="pj-kpi-title">空间与交付层级</div><div class="pj-kpi-val">' + s.pallet_cnt + ' <span style="font-size:13px;color:var(--ink-3)">制作托盘</span></div><div class="pj-kpi-sub">' + s.area1_cnt + ' 一级区 · ' + s.area2_cnt + ' 二级区 · ' + s.grand_block_cnt + ' 总段 · ' + s.block_cnt + ' 分段 · ' + s.iso_cnt + ' ISO</div></div>' +
      '<div class="pj-kpi-card st-warn"><div class="pj-kpi-title">工艺系统与特种管件</div><div class="pj-kpi-val">' + s.system_cnt + ' <span style="font-size:13px;color:var(--ink-3)">工艺系统</span></div><div class="pj-kpi-sub">穿舱件 <b>' + s.penetration_cnt + '</b> · 现校管 <b>' + s.field_fit_cnt + '</b> · 含保温 <b>' + s.insulation_cnt + '</b></div></div>' +
      '<div class="pj-kpi-card st-bad"><div class="pj-kpi-title">质量检测总负荷</div><div class="pj-kpi-val">' + fmt(s.shop_test_cnt, 0) + ' <span style="font-size:13px;color:var(--ink-3)">根试压 (' + shopPct + '%)</span></div><div class="pj-kpi-sub">需 NDT 无损检测 <b>' + fmt(s.ndt_cnt, 0) + ' 根 (' + ndtPct + '%)</b></div></div>' +
    '</div>';

    // 2. 100% 堆叠结构总览条（一眼看懂项目工艺底色）
    const STACK_COLORS = ['#2563eb', '#0891b2', '#10b981', '#f59e0b', '#8b5cf6', '#ec4899', '#64748b'];
    const buildStackRow = (title, rawItems, drillType) => {
      const items = (rawItems || []).filter(x => (isWt ? Number(x.wt_t || 0) : Number(x.cnt || 0)) > 0);
      if (!items.length) return '';
      const head = items.slice(0, 5);
      const rest = items.slice(5);
      const merged = head.map(x => ({
        name: x.name,
        val: isWt ? Number(x.wt_t || 0) : Number(x.cnt || 0),
        pct: isWt ? (x.wt_pct != null ? x.wt_pct : pctOf(x.wt_t, totWt)) : (x.cnt_pct != null ? x.cnt_pct : pctOf(x.cnt, effCnt)),
        cnt: x.cnt || 0,
        wt_t: x.wt_t || 0,
        key: x.key || x.name,
      }));
      if (rest.length) {
        const rv = rest.reduce((a, x) => a + (isWt ? Number(x.wt_t || 0) : Number(x.cnt || 0)), 0);
        const rp = rest.reduce((a, x) => a + Number(isWt ? (x.wt_pct || 0) : (x.cnt_pct || 0)), 0);
        merged.push({
          name: '其他(' + rest.length + '类)',
          val: rv,
          pct: Math.round(rp * 10) / 10,
          cnt: rest.reduce((a, x) => a + Number(x.cnt || 0), 0),
          wt_t: Math.round(rest.reduce((a, x) => a + Number(x.wt_t || 0), 0) * 100) / 100,
          key: '',
        });
      }
      const segsHtml = merged.map((m, idx) => {
        const col = STACK_COLORS[idx % STACK_COLORS.length];
        const w = Math.max(0.8, Number(m.pct || 0));
        const drillAttr = (drillType && m.key) ? (' data-pf-drill-type="' + drillType + '" data-pf-drill-val="' + esc(m.key) + '"') : '';
        const tip = m.name + '：' + m.cnt + ' 根 / ' + fmt(m.wt_t, 2) + 't (' + m.pct + '%)' + (drillAttr ? ' · 点击下钻台账' : '');
        const label = m.pct >= 11 ? (esc(m.name) + ' ' + m.pct + '%') : '';
        return '<div class="pj-stack-seg' + (drillAttr ? ' clickable' : '') + '" style="width:' + w + '%;background:' + col + '" title="' + esc(tip) + '"' + drillAttr + '>' + label + '</div>';
      }).join('');
      const legendHtml = merged.map((m, idx) => {
        const col = STACK_COLORS[idx % STACK_COLORS.length];
        return '<span class="pj-stack-lg"><i style="background:' + col + '"></i>' + esc(m.name) + ' <b>' + m.pct + '%</b></span>';
      }).join('');
      return '<div class="pj-stack-row">' +
        '<div class="pj-stack-title">' + esc(title) + '</div>' +
        '<div class="pj-stack-body">' +
          '<div class="pj-stack-bar">' + segsHtml + '</div>' +
          '<div class="pj-stack-legend">' + legendHtml + '</div>' +
        '</div>' +
      '</div>';
    };

    const matStackItems = (d.materials || []).map(m => ({ name: m.material, key: m.material, cnt: m.cnt, cnt_pct: m.cnt_pct, wt_t: m.wt_t, wt_pct: m.wt_pct }));
    const dnStackItems = (d.dn_bands || []).map(b => ({ name: b.label, key: b.key || '', cnt: b.cnt, cnt_pct: b.cnt_pct, wt_t: b.wt_t, wt_pct: b.wt_pct }));
    const stackPanel = '<div class="pj-panel">' +
      '<div class="pj-panel-head">' +
        '<div class="pj-panel-title">项目特征结构画像（100% 堆叠对比 · ' + (isWt ? '按吨位' : '按根数') + '）</div>' +
        '<span style="font-size:var(--fs-xs);color:var(--ink-3)">一眼识别项目材质底色、管径重型化程度、特种管段与内外表面处理覆盖率</span>' +
      '</div>' +
      '<div class="pj-stack-grid">' +
        buildStackRow('材质构成', matStackItems, 'material') +
        buildStackRow('管径结构', dnStackItems, 'dn_band') +
        buildStackRow('内表面处理', d.in_surfaces || [], '') +
        buildStackRow('管段类型', d.spool_types || [], '') +
      '</div>' +
    '</div>';

    // 3. 管径帕累托 SVG + 4 档管径对比表
    const dnPanel = '<div class="pj-panel">' +
      '<div class="pj-panel-head">' +
        '<div class="pj-panel-title">管径全谱系帕累托（柱：根数 / 红线：累计吨位% / 虚线：DN' + d.dn_threshold + ' 班组切分）</div>' +
      '</div>' +
      renderDnParetoSvg(d.dn_series || [], d.dn_threshold) +
      '<div class="pj-table-wrap" style="margin-top:10px"><table class="pj-table"><thead><tr>' +
        '<th>管径档</th><th class="num">根数</th><th class="num">根数占比</th><th class="num">吨位(t)</th><th class="num">吨位占比</th><th class="num">根数交接率</th><th class="num">吨位交接率</th>' +
      '</tr></thead><tbody>' + (d.dn_bands || []).map(b =>
        '<tr class="' + (b.key ? 'pj-row-click' : '') + '"' + (b.key ? (' data-pf-drill-type="dn_band" data-pf-drill-val="' + esc(b.key) + '" title="点击查看该管径档台账"') : '') + '>' +
        '<td><b>' + esc(b.label) + '</b></td><td class="num">' + b.cnt + '</td><td class="num">' + b.cnt_pct + '%</td>' +
        '<td class="num">' + fmt(b.wt_t, 2) + '</td><td class="num"><b>' + b.wt_pct + '%</b></td>' +
        '<td class="num">' + b.hand_cnt_pct + '%</td><td class="num">' + b.hand_wt_pct + '%</td></tr>'
      ).join('') + '</tbody></table></div>' +
    '</div>';

    // 4. 工艺系统 Top 15
    const sysList = ST.sysSort === 'wt' ? (d.systems_by_wt || []) : (d.systems_by_cnt || []);
    const sysMax = Math.max(1, ...sysList.map(x => ST.sysSort === 'wt' ? x.wt_t : x.cnt));
    const sysPanel = '<div class="pj-panel">' +
      '<div class="pj-panel-head">' +
        '<div class="pj-panel-title">工艺系统权重排行 Top 15</div>' +
        '<div class="pj-seg">' +
          '<button type="button" class="pj-seg-btn' + (ST.sysSort === 'wt' ? ' active' : '') + '" data-sys-sort="wt">按吨位</button>' +
          '<button type="button" class="pj-seg-btn' + (ST.sysSort === 'cnt' ? ' active' : '') + '" data-sys-sort="cnt">按根数</button>' +
        '</div>' +
      '</div>' +
      sysList.map(x => {
        const val = ST.sysSort === 'wt' ? x.wt_t : x.cnt;
        const pct = Math.max(2, (val / sysMax) * 100);
        const lbl = ST.sysSort === 'wt' ? (fmt(x.wt_t, 1) + 't (' + x.wt_pct + '%)') : (x.cnt + '根 (' + x.cnt_pct + '%)');
        const clickable = x.system && x.system !== '未标注';
        return '<div class="pj-hbar-row' + (clickable ? ' clickable' : '') + '"' + (clickable ? (' data-pf-drill-type="q" data-pf-drill-val="' + esc(x.system) + '" title="点击检索系统 ' + esc(x.system) + ' 管段台账"') : '') + '>' +
          '<div class="pj-hbar-name" title="' + esc(x.system) + '">' + esc(x.system) + '</div>' +
          '<div class="pj-bar-track"><div class="pj-bar-fill blue" style="width:' + pct.toFixed(1) + '%"></div></div>' +
          '<div class="pj-hbar-val">' + lbl + '</div>' +
        '</div>';
      }).join('') +
    '</div>';

    // 通用双口径横向条形图
    const dualBars = (arr, color, opts) => {
      const o = opts || {};
      if (!arr || !arr.length) return '<div style="font-size:var(--fs-xs);color:var(--ink-4);padding:8px 0">暂无数据</div>';
      return arr.map(x => {
        const pct = isWt
          ? (x.wt_pct != null ? x.wt_pct : pctOf(x.wt_t, totWt))
          : (x.cnt_pct != null ? x.cnt_pct : pctOf(x.cnt, effCnt));
        const isMiss = o.warnMissing && (x.name === '缺失' || x.name === '未标注');
        const barCol = isMiss ? 'red' : color;
        const valTxt = isWt
          ? (fmt(x.wt_t || 0, 1) + 't (' + pct + '%)')
          : (x.cnt + '根 (' + pct + '%)');
        const extra = [];
        if (o.showArea && x.area_m2 != null && Number(x.area_m2) > 0) extra.push(fmt(x.area_m2, 1) + 'm²');
        if (o.showHand && x.hand_pct != null) extra.push('交接 ' + x.hand_pct + '%');
        const tip = x.name + '：' + x.cnt + ' 根 (' + (x.cnt_pct != null ? x.cnt_pct : pctOf(x.cnt, effCnt)) + '%) · ' + fmt(x.wt_t || 0, 2) + 't' + (extra.length ? ' · ' + extra.join(' · ') : '');
        return '<div class="pj-hbar-row" title="' + esc(tip) + '">' +
          '<div class="pj-hbar-name' + (isMiss ? ' is-miss' : '') + '">' + esc(x.name) + '</div>' +
          '<div class="pj-bar-track"><div class="pj-bar-fill ' + barCol + '" style="width:' + Math.max(pct > 0 ? 2 : 0, Math.min(100, pct)) + '%"></div></div>' +
          '<div class="pj-hbar-val">' + valTxt + (o.showArea && Number(x.area_m2 || 0) > 0 ? '<span class="pj-hbar-sub">' + fmt(x.area_m2, 0) + 'm²</span>' : '') + '</div>' +
        '</div>';
      }).join('');
    };

    // 5. 表面处理专项对比面板（内表面处理 / 外表面处理 / 工艺路线）
    const routeMissCnt = surf.route_missing_cnt != null ? surf.route_missing_cnt : (s.route_missing_cnt || 0);
    const routeMissPct = surf.route_missing_pct != null ? surf.route_missing_pct : pctOf(routeMissCnt, effCnt);
    const surfPanel = '<div class="pj-panel">' +
      '<div class="pj-panel-head">' +
        '<div class="pj-panel-title">表面处理特征对比（内表面 / 外表面 / 工艺路线）</div>' +
        '<span style="font-size:var(--fs-xs);color:var(--ink-3)">悬停条形查看根数、吨位、表面积与交接率</span>' +
      '</div>' +
      '<div class="pj-surf-summary">' +
        '<div class="pj-surf-stat"><span class="k">内表面需处理</span><b>' + fmt(surf.in_req_cnt != null ? surf.in_req_cnt : (s.in_req_cnt || 0), 0) + ' 根 (' + inReqPct + '%)</b><span class="sub">总内表面积 ' + fmt(surf.in_area_m2 != null ? surf.in_area_m2 : s.in_area_m2, 1) + ' m²</span></div>' +
        '<div class="pj-surf-stat"><span class="k">外表面需处理</span><b>' + fmt(surf.out_req_cnt != null ? surf.out_req_cnt : (s.out_req_cnt || 0), 0) + ' 根 (' + (surf.out_req_pct != null ? surf.out_req_pct : pctOf(s.out_req_cnt, effCnt)) + '%)</b><span class="sub">总外表面积 ' + fmt(surf.out_area_m2 != null ? surf.out_area_m2 : s.out_area_m2, 1) + ' m²</span></div>' +
        '<div class="pj-surf-stat"><span class="k">内外双面处理</span><b>' + fmt(surf.dual_cnt != null ? surf.dual_cnt : (s.dual_surface_cnt || 0), 0) + ' 根 (' + dualPct + '%)</b><span class="sub">内+外同时要求</span></div>' +
        '<div class="pj-surf-stat' + (routeMissCnt > 0 ? ' is-warn' : ' is-ok') + '"><span class="k">工艺路线缺失</span><b>' + fmt(routeMissCnt, 0) + ' 根 (' + routeMissPct + '%)</b><span class="sub">' + (routeMissCnt > 0 ? '需补全 S1/S2/S3 路线' : '全部已标注') + '</span></div>' +
      '</div>' +
      '<div class="pj-grid-3" style="margin-bottom:0">' +
        '<div class="pj-subpanel"><div class="pj-subpanel-title">内表面处理分布 (Top 10)</div>' + dualBars(d.in_surfaces || [], 'cyan', { showArea: true, showHand: true }) + '</div>' +
        '<div class="pj-subpanel"><div class="pj-subpanel-title">外表面处理分布 (Top 10)</div>' + dualBars(d.out_surfaces || [], 'blue', { showArea: true, showHand: true }) + '</div>' +
        '<div class="pj-subpanel"><div class="pj-subpanel-title">表面处理工艺路线 (S1/S2/S3)</div>' + dualBars(d.surface_routes || [], 'green', { showArea: true, warnMissing: true }) + '</div>' +
      '</div>' +
    '</div>';

    // 6. 三列结构卡片：材质&管道级别 / 作业阶段&管段类型 / 质量检测与保温细分
    const col1 = '<div class="pj-panel"><div class="pj-panel-head"><div class="pj-panel-title">材质与管道级别</div></div>' +
      '<div class="pj-table-wrap" style="margin-bottom:10px"><table class="pj-table"><thead><tr><th>材质</th><th class="num">根数</th><th class="num">吨位(t)</th><th class="num">交接率</th></tr></thead><tbody>' +
      (d.materials || []).map(m =>
        '<tr class="' + (m.material && m.material !== '未知' ? 'pj-row-click' : '') + '"' + (m.material && m.material !== '未知' ? (' data-pf-drill-type="material" data-pf-drill-val="' + esc(m.material) + '" title="点击查看该材质台账"') : '') + '>' +
        '<td><b>' + esc(m.material) + '</b></td><td class="num">' + m.cnt + ' (' + m.cnt_pct + '%)</td><td class="num">' + fmt(m.wt_t, 2) + '</td><td class="num">' + m.hand_pct + '%</td></tr>'
      ).join('') +
      '</tbody></table></div>' +
      '<div class="pj-subpanel-title">管道级别 (LR I/II/III)</div>' +
      dualBars(d.pipe_grades || [], 'violet', { showHand: true }) + '</div>';

    const col2 = '<div class="pj-panel"><div class="pj-panel-head"><div class="pj-panel-title">作业阶段与管段类型</div></div>' +
      '<div class="pj-subpanel-title">作业阶段</div>' +
      dualBars(d.working_stages || [], 'green', { showHand: true }) +
      '<div class="pj-subpanel-title" style="margin-top:12px">管段类型</div>' +
      dualBars(d.spool_types || [], 'orange', { showHand: true }) + '</div>';

    const ndtList = d.ndt_breakdown || [
      { name: '车间试压', cnt: s.shop_test_cnt || 0, cnt_pct: shopPct, wt_t: 0, wt_pct: 0 },
      { name: '含保温管段', cnt: s.insulation_cnt || 0, cnt_pct: pctOf(s.insulation_cnt, effCnt), wt_t: 0, wt_pct: 0 },
    ];
    const col3 = '<div class="pj-panel"><div class="pj-panel-head"><div class="pj-panel-title">质量检测与保温细分负荷</div></div>' +
      '<div class="pj-subpanel-title">试压 / NDT 无损检测 / 保温覆盖率</div>' +
      dualBars(ndtList, 'blue') +
      '<div style="margin-top:10px;padding:8px 10px;border-radius:var(--radius-sm);background:var(--surface-2);font-size:var(--fs-xs);color:var(--ink-3)">' +
        'NDT 合计涉及 <b style="color:var(--ink)">' + fmt(s.ndt_cnt || 0, 0) + ' 根 (' + ndtPct + '%)</b>；同一管段可能同时含 RT/UT/MT/PT 多项检测。' +
      '</div></div>';

    wrap.innerHTML = topBar + cards + stackPanel + '<div class="pj-grid-60-40">' + dnPanel + sysPanel + '</div>' +
      surfPanel + '<div class="pj-grid-3">' + col1 + col2 + col3 + '</div>';

    wrap.querySelectorAll('[data-pf-metric]').forEach(btn => {
      btn.addEventListener('click', () => { ST.pfMetric = btn.dataset.pfMetric; renderProfile(ST.pfData); });
    });
    wrap.querySelectorAll('[data-sys-sort]').forEach(btn => {
      btn.addEventListener('click', () => { ST.sysSort = btn.dataset.sysSort; renderProfile(ST.pfData); });
    });
    wrap.querySelectorAll('[data-pf-drill-type]').forEach(el => {
      el.addEventListener('click', () => {
        const t = el.dataset.pfDrillType, v = el.dataset.pfDrillVal;
        if (!t || !v) return;
        const opts = {};
        if (t === 'material') opts.material = v;
        else if (t === 'dn_band') opts.dn_band = v;
        else if (t === 'q') opts.q = v;
        drillToSpools(opts);
      });
    });
  }
  function renderDnParetoSvg(series, thr) {
    if (!series.length) return '';
    const W = 640, H = 220, padL = 40, padR = 38, padT = 16, padB = 30;
    const pw = W - padL - padR, ph = H - padT - padB;
    const maxC = Math.max(10, ...series.map(x => x.cnt));
    const bw = Math.max(8, (pw / series.length) * 0.65);
    const xOf = i => padL + (i + 0.5) * (pw / series.length);
    const yC = v => padT + ph - (v / maxC) * ph;
    const yP = p => padT + ph - (p / 100) * ph;

    let svg = '';
    for (let g = 0; g <= 4; g++) {
      const y = padT + ph - (g / 4) * ph;
      svg += '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + y.toFixed(1) + '" stroke="var(--line)" stroke-dasharray="3 3"/>';
      svg += '<text x="' + (padL - 5) + '" y="' + (y + 3).toFixed(1) + '" text-anchor="end" font-size="9" fill="var(--ink-4)">' + Math.round((maxC * g) / 4) + '</text>';
      svg += '<text x="' + (W - padR + 4) + '" y="' + (y + 3).toFixed(1) + '" text-anchor="start" font-size="9" fill="var(--red)">' + (g * 25) + '%</text>';
    }

    let thrX = null, lineD = '';
    series.forEach((s, i) => {
      const x = xOf(i);
      if (thrX === null && s.above_team_thr) thrX = x - (pw / series.length) / 2;
      const bh = (s.cnt / maxC) * ph;
      const fill = s.above_team_thr ? 'var(--blue)' : 'var(--blue-soft)';
      svg += '<rect x="' + (x - bw / 2).toFixed(1) + '" y="' + (padT + ph - bh).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + bh.toFixed(1) + '" rx="2" fill="' + fill + '" stroke="var(--blue-ring)" stroke-width="0.6"><title>DN' + s.dn + '：' + s.cnt + '根 / ' + s.wt_t + 't (累计吨位 ' + s.cum_wt_pct + '%)</title></rect>';
      svg += '<text x="' + x.toFixed(1) + '" y="' + (H - 8) + '" text-anchor="middle" font-size="8.5" fill="var(--ink-3)">' + s.dn + '</text>';
      lineD += (i ? ' L ' : 'M ') + x.toFixed(1) + ' ' + yP(s.cum_wt_pct).toFixed(1);
    });
    if (thrX !== null) {
      svg += '<line x1="' + thrX.toFixed(1) + '" y1="' + padT + '" x2="' + thrX.toFixed(1) + '" y2="' + (padT + ph) + '" stroke="var(--orange)" stroke-width="1.6" stroke-dasharray="4 3"/>';
      svg += '<text x="' + (thrX + 4).toFixed(1) + '" y="' + (padT + 11) + '" font-size="9.5" font-weight="600" fill="var(--orange)">≥DN' + thr + ' 集萃 →</text>';
    }
    svg += '<path d="' + lineD + '" fill="none" stroke="var(--red)" stroke-width="2"/>';
    return '<svg class="pj-svg" viewBox="0 0 ' + W + ' ' + H + '">' + svg + '</svg>';
  }

  /* ========================================================================
     视图 3：数据异常与整改闭环 (Anomalies)
     ======================================================================== */
  let anReqSeq = 0;
  async function loadAnomalies() {
    const wrap = $('pjAnomaliesBody');
    if (!wrap) return;
    if (!ST.project) { wrap.innerHTML = emptyGuideHtml(); return; }
    const mySeq = ++anReqSeq;
    try {
      const qs = new URLSearchParams({
        project: ST.project, category: ST.anCat, code: ST.anCode, severity: ST.anSev,
        status: ST.anStatus, team: ST.anTeam, q: ST.anQ, page: String(ST.anPage), page_size: '50',
      });
      const d = await apiGet('anomalies?' + qs.toString());
      if (mySeq !== anReqSeq) return;
      ST.anData = d;
      ST.anSelected.clear();
      renderAnomalies(d);
    } catch (e) {
      if (mySeq !== anReqSeq) return;
      toast('加载数据异常看板失败：' + e.message, true);
    }
  }

  function renderAnomalies(d) {
    const wrap = $('pjAnomaliesBody');
    const k = d.kpi || {};
    const dl = d.delta;
    const obs = d.qc_obs || {};
    const deltaTag = v => (v == null ? '' : (' <span class="pj-pill ' + (v <= 0 ? 'ok' : 'bad') + '">' + (v > 0 ? '+' : '') + v + '</span>'));

    // 1. 4 张异常 KPI 卡
    const kpiHtml = '<div class="pj-kpi-grid">' +
      '<div class="pj-kpi-card st-bad"><div class="pj-kpi-head"><span class="pj-kpi-title">活跃异常总项数</span>' + deltaTag(dl && dl.total) + '</div>' +
        '<div class="pj-kpi-val">' + fmt(k.total_items, 0) + '</div>' +
        '<div class="pj-kpi-sub">涉及 <b>' + fmt(k.total_spools, 0) + '</b> 根管段 · 已转发 <b>' + k.forwarded_cnt + '</b> · 自动核销 <b>' + k.auto_closed_cnt + '</b></div></div>' +
      '<div class="pj-kpi-card st-warn clickable" data-cat-pick="tech"><div class="pj-kpi-head"><span class="pj-kpi-title">技术数据异常</span>' + deltaTag(dl && dl.tech) + '</div>' +
        '<div class="pj-kpi-val">' + fmt(k.tech, 0) + '</div><div class="pj-kpi-sub">归口：技术/设计部（点击筛选）</div></div>' +
      '<div class="pj-kpi-card st-bad clickable" data-cat-pick="prod"><div class="pj-kpi-head"><span class="pj-kpi-title">生产数据异常</span>' + deltaTag(dl && dl.prod) + '</div>' +
        '<div class="pj-kpi-val">' + fmt(k.prod, 0) + '</div><div class="pj-kpi-sub">归口：生产调度/车间主管（点击筛选）</div></div>' +
      '<div class="pj-kpi-card clickable" data-cat-pick="qual"><div class="pj-kpi-head"><span class="pj-kpi-title">质量数据异常</span>' + deltaTag(dl && dl.qual) + '</div>' +
        '<div class="pj-kpi-val">' + fmt(k.qual, 0) + '</div><div class="pj-kpi-sub">归口：质量部 QC（点击筛选）</div></div>' +
    '</div>';

    // 2. 过程签审覆盖率观测条
    const pctStr = (a, b) => b ? (Math.round((a * 1000) / b) / 10) + '%' : '—';
    const obsHtml = '<div class="pj-obs-bar">' +
      '<span><b>过程签审覆盖率观测（不计入异常噪音）：</b></span>' +
      '<span>组对质检确认：<b>' + obs.fit_qc + '/' + obs.fit_total + ' (' + pctStr(obs.fit_qc, obs.fit_total) + ')</b></span>' +
      '<span>焊接质检确认：<b>' + obs.weld_qc + '/' + obs.weld_total + ' (' + pctStr(obs.weld_qc, obs.weld_total) + ')</b></span>' +
      '<span>放行质检确认：<b>' + obs.release_qc + '/' + obs.release_total + ' (' + pctStr(obs.release_qc, obs.release_total) + ')</b></span>' +
    '</div>';

    // 3. 异常消缺趋势图
    const dict = d.dictionary || [];
    const trendOpts = '<option value="all">全部异常（按技术/生产/质量三类趋势）</option>' +
      dict.map(x => '<option value="' + esc(x.code) + '"' + (ST.anTrendCode === x.code ? ' selected' : '') + '>[' + x.severity + '] ' + esc(x.name) + '（当前 ' + x.total + '）</option>').join('');
    const trendPanel = '<div class="pj-panel">' +
      '<div class="pj-panel-head">' +
        '<div class="pj-panel-title">标准化异常消缺趋势图</div>' +
        '<select id="pjAnTrendSel" class="pj-select">' + trendOpts + '</select>' +
      '</div>' +
      renderAnomalyTrendSvg(d.trend || [], ST.anTrendCode) +
    '</div>';

    // 4. 三大类标准化异常字典矩阵
    const cats = [['tech', '技术数据异常（技术部）'], ['prod', '生产数据异常（生产调度/主管）'], ['qual', '质量数据异常（质量部）']];
    const dictHtml = '<div class="pj-dict-grid">' + cats.map(([ck, clbl]) => {
      const items = dict.filter(x => x.category === ck);
      const sum = items.reduce((a, b) => a + b.total, 0);
      return '<div class="pj-dict-col">' +
        '<div class="pj-dict-head"><span>' + clbl + '</span><span>' + sum + ' 项</span></div>' +
        items.map(x =>
          '<div class="pj-dict-item' + (ST.anCode === x.code ? ' active' : '') + '" data-dict-code="' + esc(x.code) + '"' + (x.rule_hint ? (' title="' + esc(x.rule_hint) + '"') : '') + '>' +
            '<span><span class="pj-sev ' + x.severity + '">' + x.severity + '</span> ' + esc(x.name) + (x.rule_hint ? ' <span style="color:var(--ink-4);font-size:10px">ⓘ</span>' : '') + '</span>' +
            '<span style="font-variant-numeric:tabular-nums">' + (x.total > 0 ? '<b>' + x.total + '</b>' : '<span style="color:var(--ink-4)">0</span>') +
            (x.forwarded > 0 ? ' <span class="pj-pill blue">转' + x.forwarded + '</span>' : '') + '</span>' +
          '</div>'
        ).join('') +
      '</div>';
    }).join('') + '</div>';

    // 5. 明细工具栏与表格
    const editable = canManageProject();
    const toolbar = '<div class="pj-toolbar">' +
      '<div class="pj-toolbar-l">' +
        '<select id="pjAnCatSel" class="pj-select">' +
          '<option value="all"' + (ST.anCat === 'all' ? ' selected' : '') + '>全部大类</option>' +
          '<option value="tech"' + (ST.anCat === 'tech' ? ' selected' : '') + '>技术数据异常</option>' +
          '<option value="prod"' + (ST.anCat === 'prod' ? ' selected' : '') + '>生产数据异常</option>' +
          '<option value="qual"' + (ST.anCat === 'qual' ? ' selected' : '') + '>质量数据异常</option>' +
        '</select>' +
        '<select id="pjAnSevSel" class="pj-select">' +
          '<option value="all"' + (ST.anSev === 'all' ? ' selected' : '') + '>全部级别</option>' +
          '<option value="P0"' + (ST.anSev === 'P0' ? ' selected' : '') + '>P0 严重</option>' +
          '<option value="P1"' + (ST.anSev === 'P1' ? ' selected' : '') + '>P1 重要</option>' +
          '<option value="P2"' + (ST.anSev === 'P2' ? ' selected' : '') + '>P2 提示</option>' +
        '</select>' +
        '<select id="pjAnStatusSel" class="pj-select">' +
          '<option value="active"' + (ST.anStatus === 'active' ? ' selected' : '') + '>全部活跃异常</option>' +
          '<option value="open"' + (ST.anStatus === 'open' ? ' selected' : '') + '>待处理</option>' +
          '<option value="forwarded"' + (ST.anStatus === 'forwarded' ? ' selected' : '') + '>已转发处理</option>' +
          '<option value="closed_all"' + (ST.anStatus === 'closed_all' ? ' selected' : '') + '>已闭环/自动核销</option>' +
        '</select>' +
        '<select id="pjAnTeamSel" class="pj-select">' +
          '<option value="all"' + (ST.anTeam === 'all' ? ' selected' : '') + '>全部班组</option>' +
          (() => {
            const list = (Array.isArray(d.teams) && d.teams.length) ? d.teams.slice() : ['集萃班组', '惠森班组'];
            if (ST.anTeam && ST.anTeam !== 'all' && !list.includes(ST.anTeam)) list.unshift(ST.anTeam);
            return list.map(t => '<option value="' + esc(t) + '"' + (ST.anTeam === t ? ' selected' : '') + '>' + esc(t) + '</option>').join('');
          })() +
        '</select>' +
        '<input id="pjAnSearch" class="pj-input" placeholder="搜管段/托盘/详情/责任人…" value="' + esc(ST.anQ) + '">' +
        (ST.anCode !== 'all' ? '<button type="button" class="btn" id="pjAnClearCode">清除单项筛选</button>' : '') +
      '</div>' +
      '<div class="pj-toolbar-r">' +
        '<button type="button" class="btn primary" id="pjBtnForwardSel"' + (editable ? '' : ' disabled') + '>转发勾选</button>' +
        '<button type="button" class="btn" id="pjBtnForwardAll"' + (editable ? '' : ' disabled') + '>按当前筛选批量转发</button>' +
        '<button type="button" class="btn" id="pjBtnExportAn">导出整改清单(.xlsx)</button>' +
      '</div>' +
    '</div>';

    const rowsHtml = (d.items || []).map(it => {
      const stCls = it.status === 'open' ? 'bad' : (it.status === 'forwarded' ? 'blue' : 'ok');
      return '<tr>' +
        '<td class="ctr"><input type="checkbox" class="pj-an-chk" data-id="' + it.id + '"></td>' +
        '<td><span class="pj-sev ' + it.severity + '">' + it.severity + '</span></td>' +
        '<td><b>' + esc(it.anomaly_name) + '</b><div style="font-size:10px;color:var(--ink-4)">' + esc(it.category_label) + ' · ' + esc(it.dept) + '</div></td>' +
        '<td><b>' + esc(it.spool_no) + '</b><div style="font-size:10px;color:var(--ink-4)">' + esc(it.area1) + '/' + esc(it.block_no) + ' · ' + esc(it.fab_pallet) + '</div></td>' +
        '<td>' + esc(it.assigned_team) + '</td>' +
        '<td style="white-space:normal;min-width:190px">' + esc(it.detail) + '</td>' +
        '<td class="ctr"><span class="pj-pill ' + stCls + '">' + esc(it.status_label) + '</span></td>' +
        '<td>' + esc(it.assignee || '—') + (it.due_date ? '<div style="font-size:10px;color:var(--ink-4)">截止 ' + esc(it.due_date) + '</div>' : '') + '</td>' +
        '<td class="ctr">' +
          '<button type="button" class="en-op-btn" data-an-fwd="' + it.id + '"' + (editable ? '' : ' disabled') + '>转发</button>' +
          '<button type="button" class="en-op-btn" data-an-close="' + it.id + '"' + (editable ? '' : ' disabled') + '>闭环</button>' +
        '</td>' +
      '</tr>';
    }).join('');

    const totalPages = Math.max(1, Math.ceil((d.total_filtered || 0) / (d.page_size || 50)));
    const pager = '<div class="pj-pager">' +
      '<span>共 <b>' + fmt(d.total_filtered, 0) + '</b> 项（第 ' + d.page + ' / ' + totalPages + ' 页）</span>' +
      '<div style="display:flex;gap:6px">' +
        '<button type="button" class="btn" id="pjAnPrev"' + (d.page <= 1 ? ' disabled' : '') + '>上一页</button>' +
        '<button type="button" class="btn" id="pjAnNext"' + (d.page >= totalPages ? ' disabled' : '') + '>下一页</button>' +
      '</div>' +
    '</div>';

    wrap.innerHTML = kpiHtml + obsHtml + trendPanel + dictHtml +
      '<div class="pj-panel">' + toolbar +
      '<div class="pj-table-wrap"><table class="pj-table"><thead><tr>' +
        '<th class="ctr"><input type="checkbox" id="pjAnChkAll"></th>' +
        '<th>级别</th><th>标准化异常名称</th><th>管段 / 区域 / 托盘</th><th>应属班组</th>' +
        '<th>异常详情</th><th class="ctr">状态</th><th>责任人 / 截止日</th><th class="ctr">操作</th>' +
      '</tr></thead><tbody>' + (rowsHtml || '<tr><td colspan="9" class="ctr">当前筛选无异常记录</td></tr>') + '</tbody></table></div>' +
      pager + '</div>';

    // 绑定事件
    wrap.querySelectorAll('[data-cat-pick]').forEach(el => {
      el.addEventListener('click', () => { ST.anCat = el.dataset.catPick; ST.anCode = 'all'; ST.anPage = 1; loadAnomalies(); });
    });
    wrap.querySelectorAll('[data-dict-code]').forEach(el => {
      el.addEventListener('click', () => {
        const c = el.dataset.dictCode;
        ST.anCode = (ST.anCode === c) ? 'all' : c;
        ST.anCat = 'all';
        ST.anPage = 1;
        loadAnomalies();
      });
    });
    const bindSel = (id, key) => {
      const el = $(id);
      if (el) el.addEventListener('change', () => { ST[key] = el.value; ST.anPage = 1; loadAnomalies(); });
    };
    bindSel('pjAnCatSel', 'anCat');
    bindSel('pjAnSevSel', 'anSev');
    bindSel('pjAnStatusSel', 'anStatus');
    bindSel('pjAnTeamSel', 'anTeam');
    if ($('pjAnTrendSel')) $('pjAnTrendSel').addEventListener('change', e => { ST.anTrendCode = e.target.value; renderAnomalies(ST.anData); });
    if ($('pjAnClearCode')) $('pjAnClearCode').addEventListener('click', () => { ST.anCode = 'all'; ST.anPage = 1; loadAnomalies(); });
    if ($('pjAnSearch')) $('pjAnSearch').addEventListener('keydown', e => {
      if (e.key === 'Enter') { ST.anQ = e.target.value.trim(); ST.anPage = 1; loadAnomalies(); }
    });
    if ($('pjAnChkAll')) $('pjAnChkAll').addEventListener('change', e => {
      wrap.querySelectorAll('.pj-an-chk').forEach(ch => {
        ch.checked = e.target.checked;
        const id = Number(ch.dataset.id);
        if (ch.checked) ST.anSelected.add(id); else ST.anSelected.delete(id);
      });
    });
    wrap.querySelectorAll('.pj-an-chk').forEach(ch => {
      ch.addEventListener('change', () => {
        const id = Number(ch.dataset.id);
        if (ch.checked) ST.anSelected.add(id); else ST.anSelected.delete(id);
      });
    });
    if ($('pjBtnForwardSel')) $('pjBtnForwardSel').addEventListener('click', () => {
      if (!ST.anSelected.size) { toast('请先勾选需要转发的异常行', true); return; }
      openForwardModal(Array.from(ST.anSelected), null);
    });
    if ($('pjBtnForwardAll')) $('pjBtnForwardAll').addEventListener('click', () => {
      openForwardModal(null, {
        category: ST.anCat, code: ST.anCode, severity: ST.anSev, status: ST.anStatus, team: ST.anTeam, q: ST.anQ,
      });
    });
    if ($('pjBtnExportAn')) $('pjBtnExportAn').addEventListener('click', () => {
      const qs = new URLSearchParams({
        project: ST.project, category: ST.anCat, code: ST.anCode, severity: ST.anSev, status: ST.anStatus, team: ST.anTeam, q: ST.anQ,
      });
      const a = document.createElement('a');
      a.href = '/api/project/anomalies/export?' + qs.toString();
      a.download = ST.project + '_数据异常整改清单.xlsx';
      a.click();
    });
    wrap.querySelectorAll('[data-an-fwd]').forEach(b => {
      b.addEventListener('click', () => openForwardModal([Number(b.dataset.anFwd)], null));
    });
    wrap.querySelectorAll('[data-an-close]').forEach(b => {
      b.addEventListener('click', async () => {
        if (!canManageProject()) { toast('无「项目规则与异常」权限', true); return; }
        if (b.disabled || b.dataset.busy === '1') return;
        const origText = b.textContent;
        b.dataset.busy = '1';
        b.disabled = true;
        b.textContent = '闭环中…';
        try {
          await apiPost('anomalies/status', { ids: [Number(b.dataset.anClose)], status: 'closed' });
          toast('已标记闭环');
          loadAnomalies();
        } catch (e) {
          b.dataset.busy = '';
          b.disabled = false;
          b.textContent = origText;
          toast('操作失败：' + e.message, true);
        }
      });
    });
    if ($('pjAnPrev')) $('pjAnPrev').addEventListener('click', () => { ST.anPage = Math.max(1, ST.anPage - 1); loadAnomalies(); });
    if ($('pjAnNext')) $('pjAnNext').addEventListener('click', () => { ST.anPage += 1; loadAnomalies(); });
  }

  function renderAnomalyTrendSvg(trend, codeFilter) {
    if (!trend.length) return '<div class="pj-empty">全量导入后自动沉淀异常消缺趋势</div>';
    const W = 660, H = 200, padL = 42, padR = 16, padT = 14, padB = 26;
    const pw = W - padL - padR, ph = H - padT - padB;
    const xOf = i => trend.length === 1 ? padL + pw / 2 : padL + (i / (trend.length - 1)) * pw;
    let maxV = 5;
    if (codeFilter && codeFilter !== 'all') {
      maxV = Math.max(5, ...trend.map(t => (t.by_code && t.by_code[codeFilter]) || 0));
    } else {
      maxV = Math.max(10, ...trend.map(t => Math.max(t.tech, t.prod, t.qual)));
    }
    const yOf = v => padT + ph - (v / maxV) * ph;
    let svg = '';
    for (let g = 0; g <= 4; g++) {
      const val = (maxV * g) / 4;
      const y = yOf(val);
      svg += '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + y.toFixed(1) + '" stroke="var(--line)" stroke-dasharray="3 3"/>';
      svg += '<text x="' + (padL - 5) + '" y="' + (y + 3).toFixed(1) + '" text-anchor="end" font-size="9.5" fill="var(--ink-4)">' + Math.round(val) + '</text>';
    }
    const draw = (getter, color) => {
      let d = '', dots = '';
      trend.forEach((t, i) => {
        const v = getter(t);
        const cx = xOf(i), cy = yOf(v);
        d += (i ? ' L ' : 'M ') + cx.toFixed(1) + ' ' + cy.toFixed(1);
        dots += '<circle cx="' + cx.toFixed(1) + '" cy="' + cy.toFixed(1) + '" r="4" fill="' + color + '"><title>' + t.date + '：' + v + ' 项</title></circle>';
      });
      return (trend.length > 1 ? '<path d="' + d + '" fill="none" stroke="' + color + '" stroke-width="2.2"/>' : '') + dots;
    };
    if (codeFilter && codeFilter !== 'all') {
      svg += draw(t => (t.by_code && t.by_code[codeFilter]) || 0, 'var(--red)');
    } else {
      svg += draw(t => t.tech, 'var(--orange)') + draw(t => t.prod, 'var(--red)') + draw(t => t.qual, 'var(--blue)');
    }
    trend.forEach((t, i) => {
      svg += '<text x="' + xOf(i).toFixed(1) + '" y="' + (H - 6) + '" text-anchor="middle" font-size="9.5" fill="var(--ink-3)">' + esc(t.date) + '</text>';
    });
    return '<svg class="pj-svg" style="height:200px" viewBox="0 0 ' + W + ' ' + H + '">' + svg + '</svg>' +
      (codeFilter === 'all'
        ? '<div style="display:flex;gap:14px;font-size:11px;color:var(--ink-3);justify-content:flex-end"><span style="color:var(--orange)">● 技术异常</span><span style="color:var(--red)">● 生产异常</span><span style="color:var(--blue)">● 质量异常</span></div>'
        : '');
  }

  function openForwardModal(ids, filterObj) {
    if (!canManageProject()) { toast('无「项目规则与异常」权限', true); return; }
    const userOpts = ST.users.map(u => '<option value="' + esc(u.name) + '">').join('');
    const dueDt = new Date();
    dueDt.setDate(dueDt.getDate() + 3);
    const defDue = dueDt.getFullYear() + '-' + String(dueDt.getMonth() + 1).padStart(2, '0') + '-' + String(dueDt.getDate()).padStart(2, '0');
    $('excModalTitle').textContent = ids ? ('转发处理（已勾选 ' + ids.length + ' 项异常）') : '按当前筛选批量转发处理';
    $('excModalBody').innerHTML =
      '<div class="form-grid">' +
        '<div class="field"><label>处理责任人</label><input id="pjFwdAssignee" list="pjUserList" placeholder="输入或选择姓名"><datalist id="pjUserList">' + userOpts + '</datalist></div>' +
        '<div class="field"><label>整改截止日期</label><input id="pjFwdDue" type="date" value="' + defDue + '"></div>' +
        '<div class="field full"><label>转发说明</label><input id="pjFwdNote" type="text" placeholder="如：请技术部优先补齐 DN550/750 零重量管段并重新导出"></div>' +
      '</div>' +
      '<div id="pjFwdResult" style="display:none;margin-top:12px">' +
        '<label style="font-size:12px;font-weight:600;display:block;margin-bottom:4px">企微群转发文案（已生成，可直接复制）：</label>' +
        '<textarea id="pjWecomText" class="pj-wecom-box" readonly></textarea>' +
      '</div>';
    $('excModalFoot').innerHTML =
      '<button class="btn" id="pjFwdCancel">关闭</button>' +
      '<button class="btn" id="pjFwdCopy" style="display:none">一键复制企微文案</button>' +
      '<button class="btn primary" id="pjFwdSubmit">确认转发并生成文案</button>';
    $('pjFwdCancel').onclick = () => EXC.closeModal();
    $('pjFwdCopy').onclick = () => {
      const ta = $('pjWecomText');
      if (ta) { ta.select(); navigator.clipboard && navigator.clipboard.writeText(ta.value); toast('已复制到剪贴板，可直接粘贴至企微群'); }
    };
    $('pjFwdSubmit').onclick = async () => {
      const btn = $('pjFwdSubmit');
      if (!btn || btn.disabled || btn.dataset.busy === '1') return;
      const assignee = ($('pjFwdAssignee').value || '').trim();
      if (!assignee) { toast('请填写处理责任人', true); return; }
      const origText = btn.textContent;
      btn.dataset.busy = '1';
      btn.disabled = true;
      btn.textContent = '转发中…';
      try {
        const res = await apiPost('anomalies/forward', {
          project_no: ST.project, ids: ids, filter: filterObj,
          assignee: assignee, due_date: $('pjFwdDue').value, note: $('pjFwdNote').value,
        });
        toast('已转发 ' + res.updated + ' 项异常给 ' + res.assignee);
        $('pjFwdResult').style.display = 'block';
        $('pjWecomText').value = res.wecom_text || '';
        $('pjFwdCopy').style.display = '';
        btn.style.display = 'none';
        btn.dataset.busy = '';
        btn.disabled = false;
        btn.textContent = origText;
        loadAnomalies();
      } catch (e) {
        btn.dataset.busy = '';
        btn.disabled = false;
        btn.textContent = origText;
        toast('转发失败：' + e.message, true);
      }
    };
    if (window.EXC && EXC.setModalSize) EXC.setModalSize('');
    $('excMask').classList.add('active');
  }

  /* ========================================================================
     视图 4：管段台账 (Spools)
     ======================================================================== */
  function syncSpoolFilterControls() {
    if ($('pjSpArea1')) $('pjSpArea1').value = ST.spArea1;
    if ($('pjSpStage')) $('pjSpStage').value = ST.spStage;
    if ($('pjSpTeam')) $('pjSpTeam').value = ST.spTeam;
    if ($('pjSpMat')) $('pjSpMat').value = ST.spMat;
    if ($('pjSpDn')) $('pjSpDn').value = ST.spDn;
    if ($('pjSpWipOver')) $('pjSpWipOver').value = ST.spWipOver;
    if ($('pjSpExcl')) $('pjSpExcl').value = ST.spExcluded;
    if ($('pjSpSearch')) $('pjSpSearch').value = ST.spQ;
    document.querySelectorAll('[data-sp-mode]').forEach(b => b.classList.toggle('active', b.dataset.spMode === ST.spMode));
  }

  let spReqSeq = 0;
  async function loadSpools() {
    const wrap = $('pjSpoolsTableWrap');
    if (!wrap) return;
    if (!ST.project) { wrap.innerHTML = emptyGuideHtml(); return; }
    const mySeq = ++spReqSeq;
    try {
      const qs = new URLSearchParams({
        project: ST.project, mode: ST.spMode, page: String(ST.spPage), page_size: '50',
        area1: ST.spArea1, block: ST.spBlock, pallet: ST.spPallet, stage: ST.spStage, team: ST.spTeam,
        material: ST.spMat, dn_band: ST.spDn, wip_overdue: ST.spWipOver, excluded: ST.spExcluded, q: ST.spQ,
      });
      const d = await apiGet('spools?' + qs.toString());
      if (mySeq !== spReqSeq) return;
      ST.spData = d;
      renderSpools(d);
    } catch (e) {
      if (mySeq !== spReqSeq) return;
      toast('加载管段台账失败：' + e.message, true);
    }
  }

  function renderSpools(d) {
    const wrap = $('pjSpoolsTableWrap');
    const items = d.items || [];
    const totalPages = Math.max(1, Math.ceil((d.total || 0) / (d.page_size || 50)));
    const palTag = ST.spPallet ? '<span class="pj-pill blue" style="margin-bottom:8px">托盘筛选：' + esc(ST.spPallet) + ' <a href="javascript:void(0)" id="pjClrPal" style="margin-left:4px;color:inherit">✕</a></span>' : '';

    let tbl = '';
    if (d.mode === 'pallet') {
      tbl = '<table class="pj-table"><thead><tr>' +
        '<th>制作托盘号</th><th>区域/分段</th><th class="num">总根数</th><th class="num">总重(t)</th>' +
        '<th class="num">已下料</th><th class="num">已组对</th><th class="num">已焊接</th><th class="num">已放行</th>' +
        '<th class="num">已交接</th><th class="num">剩余</th><th class="num">齐套率</th>' +
      '</tr></thead><tbody>' + (items.map(p =>
        '<tr class="pj-row-click" data-open-pal="' + esc(p.fab_pallet) + '">' +
          '<td><b>' + esc(p.fab_pallet) + '</b></td><td>' + esc(p.area1) + '/' + esc(p.block) + '</td>' +
          '<td class="num">' + p.total + '</td><td class="num">' + fmt(p.wt_t, 2) + '</td>' +
          '<td class="num">' + p.cut + '</td><td class="num">' + p.fit + '</td><td class="num">' + p.weld + '</td>' +
          '<td class="num">' + p.release + '</td><td class="num"><b>' + p.handover + '</b></td>' +
          '<td class="num">' + (p.remaining === 0 ? '<span class="pj-pill ok">齐套</span>' : '<span class="pj-pill warn">差 ' + p.remaining + '</span>') + '</td>' +
          '<td class="num">' + p.handover_pct + '%</td></tr>'
      ).join('') || '<tr><td colspan="11" class="ctr">暂无托盘数据</td></tr>') + '</tbody></table>';
    } else {
      tbl = '<table class="pj-table"><thead><tr>' +
        '<th>管段号</th><th>区域/分段</th><th>制作托盘</th><th>应属班组</th>' +
        '<th>材质/DN</th><th class="num">重量(kg)</th><th>当前阶段</th><th class="num">滞留(天)</th>' +
        '<th>下料</th><th>组对</th><th>焊接</th><th>放行</th><th>交接集配</th>' +
      '</tr></thead><tbody>' + (items.map(s => {
        const dwellHtml = s.dwell_days != null
          ? '<span class="pj-pill ' + (s.dwell_days > 14 ? 'bad' : (s.dwell_days > 7 ? 'warn' : 'muted')) + '">' + s.dwell_days + '天</span>'
          : '—';
        return '<tr>' +
          '<td><b>' + esc(s.spool_no) + '</b>' + (s.is_excluded ? ' <span class="pj-pill muted">' + esc(s.exclude_reason) + '</span>' : '') + '</td>' +
          '<td>' + esc(s.area1) + '/' + esc(s.block) + '</td>' +
          '<td>' + esc(s.fab_pallet) + '</td>' +
          '<td>' + esc(s.assigned_team) + '</td>' +
          '<td>' + esc(s.material) + ' · DN' + fmt(s.dn_mm, 0) + '</td>' +
          '<td class="num">' + fmt(s.weight_kg, 1) + '</td>' +
          '<td><span class="pj-pill ' + (s.current_stage === 'handover' ? 'ok' : (s.current_stage === 'not_started' ? 'muted' : 'blue')) + '">' + esc(s.stage_label) + '</span></td>' +
          '<td class="num">' + dwellHtml + '</td>' +
          '<td>' + esc(s.cut_date || '—') + '</td><td>' + esc(s.fit_date || '—') + '</td>' +
          '<td>' + esc(s.weld_date || '—') + '</td><td>' + esc(s.release_date || '—') + '</td>' +
          '<td>' + esc(s.handover_date || '—') + '</td></tr>';
      }).join('') || '<tr><td colspan="13" class="ctr">暂无匹配管段</td></tr>') + '</tbody></table>';
    }

    wrap.innerHTML = palTag + '<div class="pj-table-wrap">' + tbl + '</div>' +
      '<div class="pj-pager"><span>共 <b>' + fmt(d.total, 0) + '</b> 条（第 ' + d.page + ' / ' + totalPages + ' 页）</span>' +
      '<div style="display:flex;gap:6px"><button type="button" class="btn" id="pjSpPrev"' + (d.page <= 1 ? ' disabled' : '') + '>上一页</button>' +
      '<button type="button" class="btn" id="pjSpNext"' + (d.page >= totalPages ? ' disabled' : '') + '>下一页</button></div></div>';

    if ($('pjClrPal')) $('pjClrPal').onclick = () => { ST.spPallet = ''; ST.spPage = 1; loadSpools(); };
    if ($('pjSpPrev')) $('pjSpPrev').onclick = () => { ST.spPage = Math.max(1, ST.spPage - 1); loadSpools(); };
    if ($('pjSpNext')) $('pjSpNext').onclick = () => { ST.spPage += 1; loadSpools(); };
    wrap.querySelectorAll('[data-open-pal]').forEach(tr => {
      tr.addEventListener('click', () => drillToSpools({ mode: 'spool', pallet: tr.dataset.openPal }));
    });
  }

  /* ========================================================================
     全量导入 2 步安全弹窗 (干跑预览 Diff -> 确认入库)
     ======================================================================== */
  function openImportModal() {
    if (!canImportSpools()) { toast('无「管段状态导入」权限', true); return; }
    let selectedFile = null;
    let previewRes = null;

    $('excModalTitle').textContent = '项目管段清单 · 全量导入（Diff 预览防误覆盖）';
    $('excModalBody').innerHTML =
      '<div class="form-grid">' +
        '<div class="field"><label>项目号</label><input id="pjImpProj" type="text" value="' + esc(ST.project || 'S416-1') + '" placeholder="如 S416-1"></div>' +
        '<div class="field"><label>选择全量管段状态表 (.xlsx)</label><input id="pjImpFile" type="file" accept=".xlsx,.xlsm"></div>' +
      '</div>' +
      '<div id="pjImpPreviewBox" style="margin-top:10px;font-size:12px;color:var(--ink-3)">选择 Excel 文件后点击「第一步：解析并预览变更」，系统将先执行干跑比对（不写库）。</div>';
    $('excModalFoot').innerHTML =
      '<button class="btn" id="pjImpCancel">取消</button>' +
      '<button class="btn primary" id="pjImpPreviewBtn">第一步：解析并预览变更</button>' +
      '<button class="btn primary" id="pjImpCommitBtn" style="display:none">第二步：确认全量入库</button>';

    $('pjImpCancel').onclick = () => EXC.closeModal();
    $('pjImpFile').onchange = e => {
      selectedFile = e.target.files && e.target.files[0];
      previewRes = null;
      $('pjImpCommitBtn').style.display = 'none';
    };

    $('pjImpPreviewBtn').onclick = async () => {
      const proj = ($('pjImpProj').value || '').trim();
      if (!proj) { toast('请输入项目号', true); return; }
      if (!selectedFile) { toast('请选择 Excel 文件', true); return; }
      $('pjImpPreviewBox').innerHTML = '正在解析并执行全量 Diff 预检，请稍候…';
      try {
        const fd = new FormData();
        fd.append('project_no', proj);
        fd.append('file', selectedFile);
        const r = await fetch('/api/project/preview_xlsx', {
          method: 'POST', credentials: 'same-origin', headers: { 'X-APS-Client': '1' }, body: fd,
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || !j.ok) throw new Error(j.error || ('预览失败 ' + r.status));
        previewRes = j;

        const teamLine = Object.entries(j.team_preview || {}).map(([k, v]) => k + ' ' + v + ' 根').join(' / ');
        const ap = j.anomaly_preview || {};
        const cbHtml = j.circuit_breaker
          ? '<div class="pj-danger-box"><b>⚠️ 安全熔断告警：</b>本次全量表相比库中存量缺失 <b>' + j.removed_cnt + '</b> 根（占比 <b>' + j.removed_ratio + '%</b> ≥ 30%），极可能是选错项目号或传了局部筛选表！<br><label style="display:inline-flex;align-items:center;gap:6px;margin-top:6px;cursor:pointer"><input type="checkbox" id="pjForceChk"> 我已核对无误，强制执行全量覆盖</label></div>'
          : '';
        $('pjImpPreviewBox').innerHTML =
          '<div style="color:var(--ink);font-weight:600">文件：' + esc(j.filename) + ' · 基准日：' + esc(j.ref_date) + '</div>' +
          '<div class="pj-diff-grid">' +
            '<div class="pj-diff-box"><div class="v">' + j.effective_rows + '</div><div class="k">有效管段(剔除' + j.excluded_rows + ')</div></div>' +
            '<div class="pj-diff-box"><div class="v" style="color:var(--green)">+' + j.added_cnt + '</div><div class="k">新增管段</div></div>' +
            '<div class="pj-diff-box"><div class="v" style="color:var(--blue)">' + j.progressed_cnt + '</div><div class="k">工序推进</div></div>' +
            '<div class="pj-diff-box"><div class="v">' + j.updated_cnt + '</div><div class="k">属性更新</div></div>' +
            '<div class="pj-diff-box"><div class="v" style="color:var(--red)">-' + j.removed_cnt + '</div><div class="k">本次移出(软删除)</div></div>' +
            '<div class="pj-diff-box"><div class="v" style="color:var(--orange)">' + (ap.total_items || 0) + '</div><div class="k">异常项(技' + (ap.tech || 0) + '/产' + (ap.prod || 0) + '/质' + (ap.qual || 0) + ')</div></div>' +
          '</div>' +
          '<div style="font-size:12px;color:var(--ink-2)"><b>班组规则判定预览：</b>' + esc(teamLine || '—') + (j.team_rule_desc ? '（' + esc(j.team_rule_desc) + '）' : '') + '</div>' +
          cbHtml;
        $('pjImpCommitBtn').style.display = '';
      } catch (e) {
        $('pjImpPreviewBox').innerHTML = '<div class="pj-danger-box">预览失败：' + esc(e.message) + '</div>';
      }
    };

    $('pjImpCommitBtn').onclick = async () => {
      if (!previewRes || !selectedFile) return;
      const force = !!($('pjForceChk') && $('pjForceChk').checked);
      if (previewRes.circuit_breaker && !force) {
        toast('触发 30% 安全熔断，请先勾选强制覆盖确认框', true);
        return;
      }
      $('pjImpCommitBtn').disabled = true;
      $('pjImpCommitBtn').textContent = '正在原子入库…';
      try {
        const fd = new FormData();
        fd.append('project_no', previewRes.project_no);
        fd.append('file', selectedFile);
        if (force) fd.append('force', '1');
        const r = await fetch('/api/project/import_xlsx', {
          method: 'POST', credentials: 'same-origin', headers: { 'X-APS-Client': '1' }, body: fd,
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || !j.ok) throw new Error(j.error || ('入库失败 ' + r.status));
        EXC.closeModal();
        toast('全量导入完成：有效 ' + j.effective_rows + ' 根，推进 ' + j.progressed_cnt + ' 根，自动核销异常 ' + j.auto_closed_anomalies + ' 项');
        ST.project = j.project_no;
        await loadProjects();
        await loadCurrentView();
      } catch (e) {
        toast('入库失败：' + e.message, true);
        $('pjImpCommitBtn').disabled = false;
        $('pjImpCommitBtn').textContent = '第二步：确认全量入库';
      }
    };

    if (window.EXC && EXC.setModalSize) EXC.setModalSize('wide');
    $('excMask').classList.add('active');
  }

  /* ========================================================================
     项目班组规则配置弹窗 & 导入历史弹窗
     ======================================================================== */
  function openConfigModal() {
    if (!canManageProject()) { toast('无「项目规则与异常」权限', true); return; }
    const proj = ST.project || 'S416-1';
    const cur = (ST.ovData && ST.ovData.config) || { project_type: '商船', wip_warn_days: 7, wip_overdue_days: 14, team_rule: { mode: 'cs_dn_threshold', dn_threshold: 100, team_above: '集萃班组', team_other: '惠森班组' } };
    const tr = cur.team_rule || {};
    $('excModalTitle').textContent = proj + ' · 班组判定规则与看板参数';
    $('excModalBody').innerHTML =
      '<div class="form-grid">' +
        '<div class="field"><label>项目类型</label><select id="pjCfgType"><option value="商船"' + (cur.project_type === '商船' ? ' selected' : '') + '>商船(根数+吨位)</option><option value="海工"' + (cur.project_type === '海工' ? ' selected' : '') + '>海工(根数+寸径)</option></select></div>' +
        '<div class="field"><label>班组判定模式</label><select id="pjCfgMode"><option value="cs_dn_threshold"' + (tr.mode !== 'actual_only' ? ' selected' : '') + '>碳钢管径阈值判定(项目独有)</option><option value="actual_only"' + (tr.mode === 'actual_only' ? ' selected' : '') + '>仅按报工班组</option></select></div>' +
        '<div class="field"><label>碳钢管径阈值 (DN mm，4寸=100)</label><input id="pjCfgDn" type="number" value="' + (tr.dn_threshold || 100) + '"></div>' +
        '<div class="field"><label>C.S ≥ 阈值归属班组</label><input id="pjCfgAbove" type="text" value="' + esc(tr.team_above || '集萃班组') + '"></div>' +
        '<div class="field"><label>其余管段归属班组</label><input id="pjCfgOther" type="text" value="' + esc(tr.team_other || '惠森班组') + '"></div>' +
        '<div class="field"><label>WIP 滞留预警 / 超期天数</label><div style="display:flex;gap:6px"><input id="pjCfgWarn" type="number" value="' + (cur.wip_warn_days || 7) + '"><input id="pjCfgOver" type="number" value="' + (cur.wip_overdue_days || 14) + '"></div></div>' +
      '</div>';
    $('excModalFoot').innerHTML = '<button class="btn" id="pjCfgCancel">取消</button><button class="btn primary" id="pjCfgSave">保存并重算班组</button>';
    $('pjCfgCancel').onclick = () => EXC.closeModal();
    $('pjCfgSave').onclick = async () => {
      try {
        const thr = Number($('pjCfgDn').value || 100);
        const ta = $('pjCfgAbove').value.trim() || '集萃班组';
        const to = $('pjCfgOther').value.trim() || '惠森班组';
        await apiPost('config', {
          project_no: proj, project_type: $('pjCfgType').value,
          wip_warn_days: Number($('pjCfgWarn').value || 7), wip_overdue_days: Number($('pjCfgOver').value || 14),
          team_rule: { mode: $('pjCfgMode').value, dn_threshold: thr, team_above: ta, team_other: to, description: '碳钢管(C.S) DN>=' + thr + ' 为' + ta + '，其余为' + to },
        });
        EXC.closeModal();
        toast('项目规则已更新并重算全量班组');
        loadCurrentView();
      } catch (e) { toast('保存失败：' + e.message, true); }
    };
    if (window.EXC && EXC.setModalSize) EXC.setModalSize('');
    $('excMask').classList.add('active');
  }

  async function openBatchesModal() {
    if (!ST.project) return;
    try {
      const res = await apiGet('batches?project=' + encodeURIComponent(ST.project));
      const list = res.batches || [];
      const rows = list.map(b => {
        const fname = b.filename || '—';
        const addCls = b.added_cnt > 0 ? ' pj-delta-add' : '';
        const progCls = b.progressed_cnt > 0 ? ' pj-delta-prog' : '';
        const remCls = b.removed_cnt > 0 ? ' pj-delta-rem' : '';
        return '<tr>' +
          '<td class="pj-batch-id">#' + b.id + '</td>' +
          '<td class="pj-batch-time">' + esc(b.imported_at || '—') + '</td>' +
          '<td class="pj-batch-fname" title="' + esc(fname) + '">' + esc(fname) + '</td>' +
          '<td>' + esc(b.imported_by || '—') + '</td>' +
          '<td class="num"><b>' + fmt(b.effective_rows, 0) + '</b></td>' +
          '<td class="num' + addCls + '">+' + fmt(b.added_cnt, 0) + '</td>' +
          '<td class="num' + progCls + '">' + fmt(b.progressed_cnt, 0) + '</td>' +
          '<td class="num' + remCls + '">-' + fmt(b.removed_cnt, 0) + '</td>' +
          '<td class="num">' + fmt(b.anomaly_cnt, 0) + ' <span class="pj-batch-closed">(核销' + fmt(b.auto_closed_anomalies, 0) + ')</span></td>' +
        '</tr>';
      }).join('');
      $('excModalTitle').textContent = ST.project + ' · 历次全量导入批次记录';
      $('excModalBody').innerHTML =
        '<div class="pj-batch-meta">共 <b>' + list.length + '</b> 次全量导入记录（按时间倒序，鼠标悬停文件名可查看完整名称）</div>' +
        '<div class="pj-table-wrap"><table class="pj-table pj-batch-table"><thead><tr>' +
          '<th>批次</th><th>导入时间</th><th>文件名</th><th>操作人</th>' +
          '<th class="num">有效根数</th><th class="num">新增</th><th class="num">推进</th><th class="num">移出</th><th class="num">异常(核销)</th>' +
        '</tr></thead><tbody>' + (rows || '<tr><td colspan="9" class="ctr">暂无导入记录</td></tr>') + '</tbody></table></div>';
      $('excModalFoot').innerHTML = '<button class="btn primary" id="pjBatchOk">关闭</button>';
      $('pjBatchOk').onclick = () => EXC.closeModal();
      if (window.EXC && EXC.setModalSize) EXC.setModalSize('xl');
      $('excMask').classList.add('active');
    } catch (e) { toast('加载批次历史失败：' + e.message, true); }
  }

  /* ========================================================================
     自挂载侧边栏、主容器与页面切换钩子（位于「首页看板」与「计划管理」之间）
     ======================================================================== */
  function mountDom() {
    if ($('app-project')) return;

    const navHtml =
      '<div class="tree-l1" data-page="project">' +
        '<span class="ni"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7l9-4 9 4-9 4-9-4z"/><path d="M3 12l9 4 9-4"/><path d="M3 17l9 4 9-4"/></svg></span>' +
        '<span>项目看板</span><span class="tree-caret">⌄</span>' +
      '</div>' +
      '<div class="tree-l2" data-owner="project">' +
        '<a class="nav-item" data-project-view="overview"><span class="ni">◈</span><span>项目总览</span></a>' +
        '<a class="nav-item" data-project-view="profile"><span class="ni">▤</span><span>项目特征</span></a>' +
        '<a class="nav-item" data-project-view="anomalies"><span class="ni">⚠</span><span>数据异常</span></a>' +
        '<a class="nav-item" data-project-view="spools"><span class="ni">☰</span><span>管段台账</span></a>' +
      '</div>';

    // 插入到所有侧边栏的「计划管理」之前（首页看板之后）
    document.querySelectorAll('.side-tree .tree-l1[data-page="plan"]').forEach(planEl => {
      if (planEl.parentElement && !planEl.parentElement.querySelector('.tree-l1[data-page="project"]')) {
        planEl.insertAdjacentHTML('beforebegin', navHtml);
      }
    });

    const homeSidebar = document.querySelector('#app-home .sidebar');
    if (!homeSidebar) return;
    const sbClone = homeSidebar.cloneNode(true);
    const navEl = sbClone.querySelector('.side-tree');
    if (navEl) navEl.id = 'projectNav';
    const footEl = sbClone.querySelector('#homeFootBatch');
    if (footEl) footEl.id = 'projectFootBatch';
    sbClone.querySelectorAll('.tree-l1').forEach(x => x.classList.toggle('active', x.dataset.page === 'project'));
    sbClone.querySelectorAll('.tree-l2').forEach(x => x.classList.toggle('active', x.dataset.owner === 'project'));
    sbClone.querySelectorAll('.tree-l2[data-owner="project"] .nav-item').forEach(x => {
      x.classList.toggle('active', x.dataset.projectView === 'overview');
    });

    const appDiv = document.createElement('div');
    appDiv.className = 'app';
    appDiv.id = 'app-project';
    appDiv.appendChild(sbClone);

    const mainEl = document.createElement('main');
    mainEl.className = 'main';
    mainEl.innerHTML =
      '<div class="topbar">' +
        '<div><h1 id="projectViewTitle">项目交付总览</h1><div class="sub" id="projectViewSub">双口径进度（根数 + 吨位）、班组对比、工序漏斗与托盘齐套督办</div></div>' +
        '<div class="top-actions" style="display:flex;gap:8px;align-items:center">' +
          '<select id="pjProjSel" class="pj-select"></select>' +
          '<button type="button" class="btn primary" id="pjBtnImport">全量导入</button>' +
          '<button type="button" class="btn" id="pjBtnConfig">班组规则</button>' +
          '<button type="button" class="btn" id="pjBtnBatches">导入历史</button>' +
          '<button type="button" class="btn" id="pjBtnRefresh">刷新</button>' +
        '</div>' +
      '</div>' +
      '<div class="pj-sync-bar" id="pjSyncBar" style="display:none"></div>' +
      // View 1: 项目总览
      '<section class="view active" id="project-view-overview">' +
        '<div class="pj-toolbar">' +
          '<div class="pj-toolbar-l">' +
            '<div class="pj-seg" id="pjOvTeamSeg">' +
              '<button type="button" class="pj-seg-btn active" data-team="all">全部班组</button>' +
              '<button type="button" class="pj-seg-btn" data-team="集萃班组">集萃班组</button>' +
              '<button type="button" class="pj-seg-btn" data-team="惠森班组">惠森班组</button>' +
            '</div>' +
            '<select id="pjOvMatSel" class="pj-select">' +
              '<option value="all">全部材质</option><option value="C.S">碳钢 (C.S)</option><option value="SS_ALL">不锈钢 (SS/DSS)</option>' +
            '</select>' +
            '<select id="pjOvStageSel" class="pj-select">' +
              '<option value="all">全部作业阶段</option><option value="涂装前B">涂装前B</option><option value="预埋C">预埋C</option>' +
            '</select>' +
          '</div>' +
        '</div>' +
        '<div id="pjOverviewBody"></div>' +
      '</section>' +
      // View 2: 项目特征大数据
      '<section class="view" id="project-view-profile"><div id="pjProfileBody"></div></section>' +
      // View 3: 数据异常闭环
      '<section class="view" id="project-view-anomalies"><div id="pjAnomaliesBody"></div></section>' +
      // View 4: 管段台账
      '<section class="view" id="project-view-spools">' +
        '<div class="pj-panel">' +
          '<div class="pj-toolbar">' +
            '<div class="pj-toolbar-l">' +
              '<div class="pj-seg">' +
                '<button type="button" class="pj-seg-btn active" data-sp-mode="spool">管段明细</button>' +
                '<button type="button" class="pj-seg-btn" data-sp-mode="pallet">托盘聚合</button>' +
              '</div>' +
              '<select id="pjSpArea1" class="pj-select"><option value="all">全部区域</option><option value="H000">H000</option><option value="E000">E000</option><option value="A000">A000</option><option value="F000">F000</option></select>' +
              '<select id="pjSpStage" class="pj-select"><option value="all">全部阶段</option><option value="mat_ready">已材料配齐</option><option value="open">已开料</option><option value="not_started">未开始</option><option value="wip">全部在制(WIP)</option><option value="cut">已下料待组对</option><option value="fit">已组对待焊接</option><option value="weld">已焊接待放行</option><option value="release">已放行待交接</option><option value="handover">已交接集配</option><option value="unfinished">全部未交接</option></select>' +
              '<select id="pjSpTeam" class="pj-select"><option value="all">全部班组</option><option value="集萃班组">集萃班组</option><option value="惠森班组">惠森班组</option></select>' +
              '<select id="pjSpMat" class="pj-select"><option value="all">全部材质</option><option value="C.S">C.S</option><option value="SS_ALL">SS/DSS</option></select>' +
              '<select id="pjSpDn" class="pj-select"><option value="all">全部管径</option><option value="small">小管(≤DN50)</option><option value="medium">中管(DN65-150)</option><option value="large">大管(DN200-300)</option><option value="xlarge">超大管(&gt;DN300)</option></select>' +
              '<select id="pjSpWipOver" class="pj-select"><option value="">不限滞留</option><option value="7">滞留 &gt;7 天</option><option value="14">滞留 &gt;14 天</option></select>' +
              '<select id="pjSpExcl" class="pj-select"><option value="0">仅有效制作件</option><option value="1">仅非制作剔除件</option><option value="all">含非制作件</option></select>' +
              '<input id="pjSpSearch" class="pj-input" placeholder="搜管段/托盘/分段/系统…">' +
            '</div>' +
            '<div class="pj-toolbar-r"><button type="button" class="btn" id="pjBtnExportSpools">导出台账(.xlsx)</button></div>' +
          '</div>' +
          '<div id="pjSpoolsTableWrap"></div>' +
        '</div>' +
      '</section>';

    appDiv.appendChild(mainEl);
    const mask = $('excMask');
    if (mask && mask.parentNode) mask.parentNode.insertBefore(appDiv, mask);
    else document.body.appendChild(appDiv);

    // 绑定克隆侧边栏内已有模块导航
    sbClone.querySelectorAll('.tree-l1').forEach(a => {
      a.addEventListener('click', () => {
        if (window.EXC && window.EXC.switchPage) window.EXC.switchPage(a.dataset.page);
      });
    });
    sbClone.querySelectorAll('.tree-l2[data-owner="plan"] .nav-item').forEach(a => {
      a.addEventListener('click', () => { if (window.EXC) window.EXC.switchPage('plan'); if (window.PLAN) window.PLAN.switchView(a.dataset.planView); });
    });
    sbClone.querySelectorAll('.tree-l2[data-owner="exception"] .nav-item').forEach(a => {
      a.addEventListener('click', () => { if (window.EXC) { window.EXC.switchPage('exception'); window.EXC.switchExcView(a.dataset.excView); } });
    });
    sbClone.querySelectorAll('.tree-l2[data-owner="cutting"] .nav-item').forEach(a => {
      a.addEventListener('click', () => { if (window.EXC) window.EXC.switchPage('cutting'); if (typeof window.switchView === 'function') window.switchView(a.dataset.view); });
    });
    sbClone.querySelectorAll('.tree-l2[data-owner="energy"] .nav-item').forEach(a => {
      a.addEventListener('click', () => { if (window.EXC) window.EXC.switchPage('energy'); if (window.ENERGY) window.ENERGY.switchView(a.dataset.energyView); });
    });

    // 为所有侧边栏中的「项目看板」绑定点击
    document.querySelectorAll('.tree-l1[data-page="project"]').forEach(a => {
      if (!a._pjBound) {
        a._pjBound = true;
        a.addEventListener('click', () => { if (window.EXC && window.EXC.switchPage) window.EXC.switchPage('project'); });
      }
    });
    document.querySelectorAll('.tree-l2[data-owner="project"] .nav-item').forEach(a => {
      if (!a._pjBound) {
        a._pjBound = true;
        a.addEventListener('click', () => {
          if (window.EXC && window.EXC.switchPage) window.EXC.switchPage('project');
          switchView(a.dataset.projectView);
        });
      }
    });
  }

  function wireSwitchPage() {
    if (!window.EXC || typeof window.EXC.switchPage !== 'function' || window.EXC._projectWired) return;
    window.EXC._projectWired = true;
    const orig = window.EXC.switchPage;
    window.EXC.switchPage = function (page) {
      orig(page);
      const el = $('app-project');
      if (el) el.classList.toggle('active', page === 'project');
      if (page === 'project') init();
    };
  }

  function bindOnce() {
    mountDom();
    wireSwitchPage();
    if (ST.inited) return;
    ST.inited = true;

    const on = (id, fn) => { const el = $(id); if (el) el.addEventListener('click', fn); };
    on('pjBtnImport', openImportModal);
    on('pjBtnConfig', openConfigModal);
    on('pjBtnBatches', openBatchesModal);
    on('pjBtnRefresh', () => loadProjects().then(loadCurrentView));

    const syncOverviewFilterControls = () => {
      const seg = $('pjOvTeamSeg');
      if (seg) {
        seg.querySelectorAll('.pj-seg-btn').forEach(x => {
          x.classList.toggle('active', (x.dataset.team || 'all') === ST.ovTeam);
        });
      }
      if ($('pjOvMatSel')) $('pjOvMatSel').value = ST.ovMat;
      if ($('pjOvStageSel')) $('pjOvStageSel').value = ST.ovStage;
    };

    if ($('pjProjSel')) $('pjProjSel').addEventListener('change', e => {
      const nextProj = e.target.value;
      if (nextProj !== ST.project) {
        ST.project = nextProj;
        // 切换项目时重置跨项目失效的筛选条件，防止残留旧项目班组/区域/阶段/托盘导致空数据
        ST.ovTeam = 'all'; ST.ovMat = 'all'; ST.ovStage = 'all'; ST.expandedAreas = {};
        ST.anTeam = 'all'; ST.anCode = 'all'; ST.anPage = 1;
        ST.spArea1 = 'all'; ST.spBlock = ''; ST.spPallet = ''; ST.spTeam = 'all'; ST.spMat = 'all'; ST.spPage = 1;
        syncOverviewFilterControls();
        syncSpoolFilterControls();
      }
      renderSyncBar();
      loadCurrentView();
    });

    const teamSeg = $('pjOvTeamSeg');
    if (teamSeg) {
      // 使用事件委托，确保 project_offshore.js 动态重建班组按钮后点击依然更新 ST.ovTeam
      teamSeg.addEventListener('click', e => {
        const b = e.target && typeof e.target.closest === 'function' ? e.target.closest('.pj-seg-btn') : null;
        if (!b || !teamSeg.contains(b)) return;
        ST.ovTeam = b.dataset.team || 'all';
        teamSeg.querySelectorAll('.pj-seg-btn').forEach(x => x.classList.toggle('active', x === b));
        loadOverview();
      });
    }
    if ($('pjOvMatSel')) $('pjOvMatSel').addEventListener('change', e => { ST.ovMat = e.target.value; loadOverview(); });
    if ($('pjOvStageSel')) $('pjOvStageSel').addEventListener('change', e => { ST.ovStage = e.target.value; loadOverview(); });

    // Spools toolbar
    document.querySelectorAll('[data-sp-mode]').forEach(b => {
      b.addEventListener('click', () => {
        ST.spMode = b.dataset.spMode;
        ST.spPage = 1;
        syncSpoolFilterControls();
        loadSpools();
      });
    });
    const bindSp = (id, key) => {
      const el = $(id);
      if (el) el.addEventListener('change', () => { ST[key] = el.value; ST.spPage = 1; loadSpools(); });
    };
    bindSp('pjSpArea1', 'spArea1'); bindSp('pjSpStage', 'spStage'); bindSp('pjSpTeam', 'spTeam');
    bindSp('pjSpMat', 'spMat'); bindSp('pjSpDn', 'spDn'); bindSp('pjSpWipOver', 'spWipOver'); bindSp('pjSpExcl', 'spExcluded');
    if ($('pjSpSearch')) $('pjSpSearch').addEventListener('keydown', e => {
      if (e.key === 'Enter') { ST.spQ = e.target.value.trim(); ST.spPage = 1; loadSpools(); }
    });
    on('pjBtnExportSpools', () => {
      if (!ST.project) return;
      const qs = new URLSearchParams({
        project: ST.project, area1: ST.spArea1, block: ST.spBlock, pallet: ST.spPallet, stage: ST.spStage,
        team: ST.spTeam, material: ST.spMat, dn_band: ST.spDn, wip_overdue: ST.spWipOver, excluded: ST.spExcluded, q: ST.spQ,
      });
      const a = document.createElement('a');
      a.href = '/api/project/spools/export?' + qs.toString();
      a.download = ST.project + '_管段台账.xlsx';
      a.click();
    });
  }

  function init() {
    bindOnce();
    applyPerm();
    loadCurrentView();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bindOnce);
  else bindOnce();
  window.addEventListener('load', () => { bindOnce(); applyPerm(); });

  return { init, switchView, applyPerm, drillToSpools, openImportModal };
})();
