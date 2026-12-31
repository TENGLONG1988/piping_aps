/* ---------- 计划管理页：2 级（计划看板 + 日计划明细）----------
   接口统一走 /api/plan/*；异常大类/小类/描述与异常管理（/api/exc/rules）同源校验，
   三项填齐保存/导入后自动幂等转入同站「异常明细」闭环管理。 */
const PLAN = (function () {
  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const F2K = {
    '项目号': 'project_no', '管段号': 'pipe_no', '计划完成日期': 'plan_date',
    '实际完成日期': 'actual_date', '主管': 'supervisor',
    '异常大类': 'cat1', '异常小类': 'cat2', '异常描述': 'descr'
  };
  const K2F = Object.fromEntries(Object.entries(F2K).map(([k, v]) => [v, k]));
  const RENDER_CHUNK = 300;
  let _rowsSeq = 0, _weeklySeq = 0;
  const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
  const COLS = [
    { k: '_sel', n: '', ro: true },
    { k: 'seq', n: '序号', ro: true },
    { k: 'project_no', n: '项目号' },
    { k: 'pipe_no', n: '管段号' },
    { k: 'plan_date', n: '计划完成日期', type: 'date' },
    { k: 'actual_date', n: '实际完成日期', type: 'date' },
    { k: 'supervisor', n: '工程师' },
    { k: 'cat1', n: '异常大类', type: 'cat1' },
    { k: 'cat2', n: '异常小类', type: 'cat2' },
    { k: 'descr', n: '异常描述' },
    { k: 'plan_status', n: '履约状态', ro: true },
    { k: 'delay_days', n: '偏差(天)', ro: true },
    { k: 'exc_id', n: '异常联动', ro: true },
    { k: '_op', n: '操作', ro: true }
  ];
  const REQUIRED = ['项目号', '管段号', '计划完成日期', '主管'];
  const STATUS_LIST = ['全部', '逾期未完', '今日到期', '计划中', '按期完成', '延期完成', '已转异常'];

  const ST = {
    rows: [],
    meta: { fields: Object.keys(F2K), required: REQUIRED, cats: [], rules_enabled: false, rules_map: {}, project_rules_enabled: false, project_rules: [], project_types: {} },
    sel: new Set(),
    selCell: null,
    view: 'board',
    cloud: false,
    statusPill: '全部',
    boardProj: '',
    boardSup: '',
    matrixProj: '',
    matrixCycle: 'current',
    boardDays: 7,
    supScope: 'cycle',
    supSort: 'rate',
    colFilter: {},
    report: null,
    audit: null,
    auditSup: '',
    weeklyRows: [],
    weeklySel: new Set(),
    weeklyData: null,
    weeklyStatus: 'all',
    weeklyCycle: 'current',
    weeklyOwner: '',
    weeklyPriority: '',
    weeklyQ: '',
    prioBoard: null,
    prioCycle: 'current',
    prioStage: 'all',
    prioOwner: '',
    prioMatrixProj: '',
    gridLimit: RENDER_CHUNK,
    weeklyLimit: RENDER_CHUNK,
    inited: false
  };

  function toast(msg, bad) {
    if (typeof EXC !== 'undefined' && EXC.toast) EXC.toast(msg, bad);
  }
  function perm(k) {
    return typeof EXC !== 'undefined' && EXC.perm && EXC.perm(k);
  }
  async function api(path, body) {
    const opt = body === undefined ? {} :
      { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
    const r = await fetch('/api/plan/' + path, opt);
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || (j.errs && j.errs.join('、')) || ('接口 ' + path + ' 返回 ' + r.status));
    return j;
  }
  function todayStr() {
    const d = new Date();
    const p = x => String(x).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  }
  function statusTag(v) {
    const map = {
      '按期完成': 'ok', '延期完成': 'warn', '逾期未完': 'err',
      '今日到期': 'info', '计划中': 'plan'
    };
    return '<span class="plan-status ' + (map[v] || 'plan') + '">' + esc(v) + '</span>';
  }
  function delayTag(r) {
    const d = r.delay_days;
    if (d === '' || d == null) return '<span style="color:var(--ink-4)">—</span>';
    const n = Number(d);
    if (r.plan_status === '逾期未完') return '<span class="plan-delay late">+' + n + '天</span>';
    if (n > 0) return '<span class="plan-delay late">+' + n + '天</span>';
    if (n < 0) return '<span class="plan-delay early">' + n + '天</span>';
    return '<span class="plan-delay ontime">0天</span>';
  }

  function switchView(v) {
    ST.view = v || 'board';
    document.querySelectorAll('.tree-l2[data-owner="plan"] .nav-item').forEach(n =>
      n.classList.toggle('active', n.dataset.planView === ST.view));
    document.querySelectorAll('#app-plan .view').forEach(s =>
      s.classList.toggle('active', s.id === 'plan-view-' + ST.view));
    const titles = { board: '计划看板', detail: '日计划明细', weekly: '周计划明细' };
    const title = titles[ST.view] || ST.view;
    const t = $('planViewTitle');
    if (t) t.textContent = title;
    const cr = $('planCrumb');
    if (cr) cr.textContent = '计划管理 / ' + title;
    const bf = $('planBoardFilters');
    if (bf) bf.style.display = ST.view === 'board' ? 'flex' : 'none';
    if (ST.view === 'board') {
      renderBoard();
      if (ST.cloud) Promise.all([loadWeeklyAudit(), loadPriorityBoard()]).then(() => { if (ST.view === 'board') renderBoard(); });
    }
    if (ST.view === 'detail') renderGrid();
    if (ST.view === 'weekly') { loadWeeklyRows().then(renderWeeklyGrid); }
  }

  function applyPerm() {
    const canEdit = perm('plan_edit');
    const canDel = perm('plan_delete');
    ['planBtnNew', 'planBtnUpload', 'planBtnWeeklyUpload', 'planBtnImport', 'planBtnComplete'].forEach(id => {
      const b = $(id);
      if (b) b.style.display = canEdit ? '' : 'none';
    });
    ['planBtnDel', 'planBtnWeeklyDelSel'].forEach(id => {
      const b = $(id);
      if (!b) return;
      b.style.display = '';
      if (!canDel) {
        b.dataset.permLocked = '1';
        b.disabled = true;
        b.title = '无权限：需要「计划删除 (plan_delete)」权限';
      } else {
        delete b.dataset.permLocked;
        b.title = '';
      }
    });
    updateButtons();
    syncWeeklyBatchBtns();
    if (ST.view === 'detail') renderGrid();
    if (ST.view === 'board') renderBoard();
  }

  async function init() {
    try {
      ST.meta = await api('meta');
      ST.cloud = true;
      await Promise.all([loadRows(), loadWeeklyAudit(), loadPriorityBoard()]);
      const sy = $('planSync'); if (sy) sy.textContent = '云端共享 · 异常自动联动';
      const fs = $('planFootStatus'); if (fs) fs.textContent = '共享库 · 异常闭环';
    } catch (e) {
      ST.cloud = false;
      const sy = $('planSync'); if (sy) sy.textContent = '本地演示 · 需带后端应用';
      const fs = $('planFootStatus'); if (fs) fs.textContent = '本地演示';
    }
    applyPerm();
    if (ST.view === 'board') renderBoard();
    else if (ST.view === 'weekly') { await loadWeeklyRows(); renderWeeklyGrid(); }
    else renderGrid();
  }

  async function reloadMeta() {
    if (!ST.cloud) return;
    try { ST.meta = await api('meta'); } catch (e) { /* 忽略 */ }
  }

  async function loadRows() {
    if (!ST.cloud) { ST.rows = []; return; }
    const seq = ++_rowsSeq;
    const q = ($('planQ') && $('planQ').value.trim()) || '';
    const j = await api('list?q=' + encodeURIComponent(q));
    if (seq !== _rowsSeq) return;
    ST.rows = j.rows || [];
    ST.gridLimit = RENDER_CHUNK;
    const alive = new Set(ST.rows.map(r => String(r.id)));
    [...ST.sel].forEach(id => { if (!alive.has(String(id))) ST.sel.delete(id); });
  }

  async function loadWeeklyAudit() {
    if (!ST.cloud) { ST.audit = null; return; }
    try {
      const qs = new URLSearchParams({ cycle: ST.matrixCycle || 'current' });
      ST.audit = await api('weekly_audit?' + qs.toString());
    } catch (e) {
      ST.audit = null;
    }
  }

  async function loadPriorityBoard() {
    if (!ST.cloud) { ST.prioBoard = null; return; }
    try {
      const qs = new URLSearchParams({ cycle: ST.prioCycle || 'current' });
      ST.prioBoard = await api('weekly_priority_board?' + qs.toString());
    } catch (e) {
      ST.prioBoard = null;
    }
  }

  function filteredDetailExcept(excludeKey) {
    return ST.rows.filter(r => {
      if (excludeKey !== '_pill') {
        if (ST.statusPill === '已转异常') { if (!r.exc_id) return false; }
        else if (ST.statusPill !== '全部') { if (r.plan_status !== ST.statusPill) return false; }
      }
      return Object.keys(ST.colFilter).every(k =>
        k === excludeKey || !ST.colFilter[k] || !ST.colFilter[k].size || ST.colFilter[k].has(String(r[k] == null ? '' : r[k])));
    });
  }
  function filteredDetail() {
    return filteredDetailExcept(null);
  }

  /* ---------- 计划看板（从第一性原理设计：达成率、工程师堆积、14天趋势、项目进度、异常归因、逾期焦点） ---------- */
  const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六'];
  const COL_LABELS = {
    project_no: '项目号', pipe_no: '管段号', plan_date: '计划完成日期',
    actual_date: '实际完成日期', supervisor: '工程师', cat1: '异常大类', cat2: '异常小类', descr: '异常描述'
  };

  function drillToDetail(opts) {
    ST.colFilter = {};
    ST.statusPill = (opts && opts.pill) || '全部';
    if (opts && opts.filters) {
      Object.keys(opts.filters).forEach(k => {
        if (opts.filters[k]) ST.colFilter[k] = new Set([String(opts.filters[k])]);
      });
    }
    switchView('detail');
  }

  function renderActiveFilters() {
    const bar = $('planActiveFilters'); if (!bar) return;
    const keys = Object.keys(ST.colFilter).filter(k => ST.colFilter[k] && ST.colFilter[k].size);
    if (!keys.length) { bar.classList.remove('show'); bar.innerHTML = ''; return; }
    bar.classList.add('show');
    bar.innerHTML = '<span>当前下钻筛选：</span>' + keys.map(k =>
      '<span class="af-tag">' + esc(COL_LABELS[k] || k) + '：' + esc([...ST.colFilter[k]].join('、')) + '</span>'
    ).join('') + '<button type="button" class="btn" id="planClearFlt">清除筛选</button>';
    const clr = $('planClearFlt');
    if (clr) clr.addEventListener('click', () => { ST.colFilter = {}; renderGrid(); });
  }

  function buildDateWindow(nDays, includeTomorrow) {
    const days = [];
    const nowD = new Date();
    const p = x => String(x).padStart(2, '0');
    const endI = includeTomorrow ? -1 : 0;
    for (let i = nDays - 1; i >= endI; i--) {
      const d = new Date(nowD);
      d.setDate(d.getDate() - i);
      const iso = d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
      days.push({
        iso, mmdd: iso.slice(5), wd: '周' + WEEKDAYS[d.getDay()],
        isToday: i === 0, isTomorrow: i === -1
      });
    }
    return days;
  }

  function currentFriThuCycle() {
    const nowD = new Date();
    const p = x => String(x).padStart(2, '0');
    const fmt = d => d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
    const daysSinceFri = (nowD.getDay() - 5 + 7) % 7;
    const start = new Date(nowD.getFullYear(), nowD.getMonth(), nowD.getDate() - daysSinceFri);
    const end = new Date(start.getFullYear(), start.getMonth(), start.getDate() + 6);
    return { start: fmt(start), end: fmt(end) };
  }

  function buildCycleDays(cycleStart, cycleEnd) {
    const p = x => String(x).padStart(2, '0');
    const fmt = d => d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
    const nowD = new Date();
    const todayIso = fmt(nowD);
    const tomD = new Date(nowD.getFullYear(), nowD.getMonth(), nowD.getDate() + 1);
    const tomorrowIso = fmt(tomD);
    const [sy, sm, sd] = cycleStart.split('-').map(Number);
    const [ey, em, ed] = cycleEnd.split('-').map(Number);
    const startDt = new Date(sy, sm - 1, sd);
    const endDt = new Date(ey, em - 1, ed);
    const days = [];
    for (let d = new Date(startDt); d <= endDt && days.length < 14; d.setDate(d.getDate() + 1)) {
      const iso = fmt(d);
      days.push({
        iso, mmdd: iso.slice(5), wd: '周' + WEEKDAYS[d.getDay()],
        isToday: iso === todayIso, isTomorrow: iso === tomorrowIso
      });
    }
    return days;
  }

  function renderBoardFilters() {
    const pSel = $('planFilterProj'), sSel = $('planFilterSup');
    if (!pSel || !sSel) return;
    const projs = [...new Set(ST.rows.filter(r => !ST.boardSup || r.supervisor === ST.boardSup).map(r => r.project_no).filter(Boolean))].sort();
    if (ST.boardProj && !projs.includes(ST.boardProj)) projs.push(ST.boardProj);
    const sups = [...new Set(ST.rows.filter(r => !ST.boardProj || r.project_no === ST.boardProj).map(r => r.supervisor).filter(Boolean))].sort((a, b) => a.localeCompare(b, 'zh'));
    if (ST.boardSup && !sups.includes(ST.boardSup)) sups.push(ST.boardSup);
    pSel.innerHTML = '<option value="">全部项目</option>' + projs.map(p =>
      '<option value="' + esc(p) + '"' + (p === ST.boardProj ? ' selected' : '') + '>' + esc(p) + '</option>').join('');
    sSel.innerHTML = '<option value="">全部工程师</option>' + sups.map(s =>
      '<option value="' + esc(s) + '"' + (s === ST.boardSup ? ' selected' : '') + '>' + esc(s) + '</option>').join('');
  }

  function renderBoard() {
    renderBoardFilters();
    const tabs = $('planRangeTabs');
    if (tabs) tabs.querySelectorAll('.seg-tab').forEach(b =>
      b.classList.toggle('active', Number(b.dataset.days) === ST.boardDays));

    const rows = ST.rows.filter(r =>
      (!ST.boardProj || r.project_no === ST.boardProj) &&
      (!ST.boardSup || r.supervisor === ST.boardSup));
    const today = todayStr();
    const cnt = s => rows.filter(r => r.plan_status === s).length;
    const ontime = cnt('按期完成');
    const lateDone = cnt('延期完成');
    const overdue = cnt('逾期未完');
    const doneTotal = ontime + lateDone;
    const dueTodayRows = rows.filter(r => r.plan_date === today);
    const dueTodayDone = dueTodayRows.filter(r => !!r.actual_date).length;
    const todayPct = dueTodayRows.length ? Math.round(dueTodayDone / dueTodayRows.length * 100) + '%' : '无计划';
    const evalBase = ontime + lateDone + overdue;
    const otdNum = evalBase ? (ontime / evalBase * 100) : null;
    const otdPct = otdNum == null ? '—' : otdNum.toFixed(1) + '%';
    const excCount = rows.filter(r => !!r.exc_id).length;

    const otdTone = otdNum == null ? '' : (otdNum >= 95 ? ' ok' : (otdNum >= 85 ? ' warn' : ' danger'));
    const cards = [
      { l: '今日计划达成', v: dueTodayDone + ' / ' + dueTodayRows.length, sub: today + ' · 达成 ' + todayPct, tone: ' accent', act: '今日到期' },
      { l: '按期完成率 (OTD)', v: otdPct, sub: '按期 ' + ontime + ' / 应完成 ' + evalBase, tone: otdTone, act: '按期完成' },
      { l: '逾期未完', v: overdue, sub: overdue ? '点击直达明细处理' : '当前无逾期', tone: overdue > 0 ? ' danger' : ' ok', act: '逾期未完' },
      { l: '延期完成', v: lateDone, sub: '晚于计划完成日', tone: lateDone > 0 ? ' warn' : '', act: '延期完成' },
      { l: '已转入异常', v: excCount, sub: '自动流转至异常明细', tone: excCount > 0 ? ' warn' : '', act: '已转异常' },
      { l: '计划总管段', v: rows.length, sub: '已完成 ' + doneTotal + ' · 未完 ' + (rows.length - doneTotal), tone: '', act: '全部' }
    ];
    $('planCards').innerHTML = cards.map(c =>
      '<div class="kpi clickable' + c.tone + '" data-jump-pill="' + esc(c.act) + '">' +
        '<div class="kpi-label">' + esc(c.l) + '</div>' +
        '<div class="kpi-value">' + esc(c.v) + '</div>' +
        '<div class="kpi-sub">' + esc(c.sub) + '</div>' +
      '</div>').join('');
    $('planCards').querySelectorAll('[data-jump-pill]').forEach(el => el.addEventListener('click', () => {
      drillToDetail({ pill: el.dataset.jumpPill });
    }));

    const days = buildDateWindow(ST.boardDays, false);
    const localCurCyc = currentFriThuCycle();
    const curCycleKey = (ST.audit && ST.audit.current_cycle) || (localCurCyc.start + '~' + localCurCyc.end);
    const mcSel = $('planMatrixCycle');
    if (mcSel) {
      const cycs = (ST.audit && Array.isArray(ST.audit.cycles)) ? ST.audit.cycles
        : ((ST.prioBoard && Array.isArray(ST.prioBoard.cycles)) ? ST.prioBoard.cycles : []);
      let opts = '<option value="current">当前周期（' + esc(curCycleKey.replace('~', ' ~ ')) + '）</option>';
      cycs.forEach(c => {
        const val = c.start + '~' + c.end;
        if (val !== curCycleKey) {
          opts += '<option value="' + esc(val) + '">' + esc(c.label) + '</option>';
        }
      });
      mcSel.innerHTML = opts;
      mcSel.value = (ST.matrixCycle === curCycleKey) ? 'current' : (ST.matrixCycle || 'current');
      if (!mcSel.value) mcSel.value = 'current';
    }
    let cycleStart = localCurCyc.start, cycleEnd = localCurCyc.end;
    if (ST.matrixCycle && ST.matrixCycle !== 'current' && ST.matrixCycle.includes('~')) {
      const parts = ST.matrixCycle.split('~');
      if (parts[0] && parts[1]) { cycleStart = parts[0].trim(); cycleEnd = parts[1].trim(); }
    } else if (ST.audit && ST.audit.cycle_start && ST.audit.cycle_end) {
      cycleStart = ST.audit.cycle_start;
      cycleEnd = ST.audit.cycle_end;
    }
    const matrixDays = buildCycleDays(cycleStart, cycleEnd);
    const matrixDaySet = new Set(matrixDays.map(d => d.iso));

    // 矩阵右上角项目选择器（全部项目合计 / 单项目）
    const mpSel = $('planMatrixProj');
    const availProjs = [...new Set(rows.map(r => r.project_no).filter(Boolean))].sort();
    if (ST.matrixProj && !availProjs.includes(ST.matrixProj)) ST.matrixProj = '';
    const activeMatrixProj = ST.boardProj || ST.matrixProj;
    if (mpSel) {
      if (ST.boardProj) {
        mpSel.innerHTML = '<option value="' + esc(ST.boardProj) + '" selected>' + esc(ST.boardProj) + '（已由顶部筛选）</option>';
        mpSel.disabled = true;
      } else {
        mpSel.disabled = false;
        mpSel.innerHTML = '<option value="">全部项目（合计）</option>' + availProjs.map(p =>
          '<option value="' + esc(p) + '"' + (p === ST.matrixProj ? ' selected' : '') + '>' + esc(p) + '</option>').join('');
      }
    }
    const matrixRows = ST.matrixProj && !ST.boardProj
      ? rows.filter(r => r.project_no === ST.matrixProj)
      : rows;

    // 1. Hero: 每日 × 工程师日计划完成矩阵（含次日列；单项目按海工=寸径/商船=重量展示方案A双指标，无中间细线）
    const isSingleProj = !!activeMatrixProj;
    const projType = isSingleProj ? ((ST.meta.project_types && ST.meta.project_types[activeMatrixProj]) || '海工') : '';
    const isMerchant = projType === '商船';
    const engKey = isMerchant ? 'weight_kg' : 'prefab_inch';
    const engLabel = isMerchant ? '重量' : '寸径';

    const fmtEngPair = (doneVal, planVal) => {
      if (isMerchant) {
        if (planVal >= 1000) {
          return { d: (doneVal / 1000).toFixed(1), p: (planVal / 1000).toFixed(1), u: 't' };
        }
        return { d: Math.round(doneVal), p: Math.round(planVal), u: 'kg' };
      }
      const f = v => v >= 100 ? Math.round(v) : Number(v.toFixed(1));
      return { d: f(doneVal), p: f(planVal), u: 'DI' };
    };
    const toneColor = cls => cls === 'ok' ? 'var(--green)' : (cls === 'warn' ? 'var(--orange)' : (cls === 'err' ? 'var(--red)' : 'var(--blue)'));
    const rateTone = (pct, iso) => (iso >= today)
      ? (pct >= 95 ? 'ok' : 'future')
      : (pct >= 95 ? 'ok' : (pct >= 85 ? 'warn' : 'err'));

    const badgeEl = $('planMatrixTypeBadge');
    if (badgeEl) {
      badgeEl.innerHTML = isSingleProj
        ? '<span class="plan-type-tag ' + (isMerchant ? 'merchant' : 'offshore') + '">' +
          (isMerchant ? '商船 · 数量 + 重量' : '海工 · 数量 + 寸径 (DI)') + '</span>'
        : '';
    }

    const supSet = new Set(matrixRows.filter(r => matrixDaySet.has(r.plan_date)).map(r => r.supervisor || '未指派'));
    const auditCycleKey = cycleStart + '~' + cycleEnd;
    const undMap = {};
    if (ST.audit && Array.isArray(ST.audit.supervisors)) {
      ST.audit.supervisors.forEach(s => {
        const ow = s.supervisor || '未指派';
        if (ST.boardSup && ow !== ST.boardSup) return;
        const miss = Array.isArray(s.missing_items) ? s.missing_items : [];
        const cnt = activeMatrixProj
          ? miss.filter(m => (m.project_no || '').trim() === activeMatrixProj).length
          : (s.missing_count || miss.length || 0);
        if (cnt > 0) {
          undMap[ow] = (undMap[ow] || 0) + cnt;
          supSet.add(ow);
        }
      });
    }
    const blkPipesMap = {};
    matrixRows.forEach(r => {
      if (!matrixDaySet.has(r.plan_date)) return;
      if (r.exc_id && !r.actual_date) {
        const sup = r.supervisor || '未指派';
        if (!blkPipesMap[sup]) blkPipesMap[sup] = new Set();
        if (r.pipe_no) blkPipesMap[sup].add(r.pipe_no);
      }
    });
    const cellMap = {}; // sup -> day -> {plan, done, ontime, overdue, exc, ep, ed, hasEng}
    const supWin = {};  // sup -> {plan, done, duePlan, dueDone, ontime, overdue, exc, ep, ed, hasEng}
    const matrixDayTot = {};  // day -> {plan, done, ep, ed, hasEng}
    matrixDays.forEach(d => { matrixDayTot[d.iso] = { plan: 0, done: 0, ep: 0, ed: 0, hasEng: false }; });
    matrixRows.forEach(r => {
      if (!matrixDaySet.has(r.plan_date)) return;
      const sup = r.supervisor || '未指派';
      const d = r.plan_date;
      const isDue = d < today;
      cellMap[sup] = cellMap[sup] || {};
      const c = cellMap[sup][d] || (cellMap[sup][d] = { plan: 0, done: 0, ontime: 0, overdue: 0, exc: 0, ep: 0, ed: 0, hasEng: false });
      const w = supWin[sup] || (supWin[sup] = { plan: 0, done: 0, duePlan: 0, dueDone: 0, ontime: 0, overdue: 0, exc: 0, ep: 0, ed: 0, hasEng: false });
      c.plan++; w.plan++; matrixDayTot[d].plan++;
      if (isDue) w.duePlan++;
      const ev = r[engKey];
      const hasV = isSingleProj && ev != null && ev !== '' && !isNaN(Number(ev)) && Number(ev) > 0;
      const numV = hasV ? Number(ev) : 0;
      if (hasV) {
        c.ep += numV; w.ep += numV; matrixDayTot[d].ep += numV;
        c.hasEng = true; w.hasEng = true; matrixDayTot[d].hasEng = true;
      }
      if (r.actual_date) {
        c.done++; w.done++; matrixDayTot[d].done++;
        if (isDue) w.dueDone++;
        if (hasV) { c.ed += numV; w.ed += numV; matrixDayTot[d].ed += numV; }
      }
      if (r.plan_status === '按期完成') { c.ontime++; w.ontime++; }
      if (r.plan_status === '逾期未完') { c.overdue++; w.overdue++; }
      if (r.exc_id) { c.exc++; w.exc++; }
    });
    const sumToneCol = (pct, hasPending) => hasPending
      ? (pct >= 95 ? 'var(--green)' : 'var(--blue)')
      : (pct >= 95 ? 'var(--green)' : (pct >= 85 ? 'var(--orange)' : 'var(--red)'));
    const matrixSups = [...supSet].sort((a, b) => {
      const wa = supWin[a] || { overdue: 0, plan: 0 }, wb = supWin[b] || { overdue: 0, plan: 0 };
      const ra = (undMap[a] || 0) + (blkPipesMap[a] ? blkPipesMap[a].size : 0);
      const rb = (undMap[b] || 0) + (blkPipesMap[b] ? blkPipesMap[b].size : 0);
      return wb.overdue - wa.overdue || rb - ra || wb.plan - wa.plan || a.localeCompare(b, 'zh');
    });

    const mSub = $('planMatrixSub');
    if (mSub) {
      const scopeLabel = activeMatrixProj
        ? ('项目 ' + activeMatrixProj + '（' + projType + ' · ' + engLabel + '按管段号匹配周计划）')
        : '全部项目合计';
      mSub.textContent = '周期：' + cycleStart + ' ~ ' + cycleEnd + ' · ' + scopeLabel + ' · 点击任意单元格直达该工程师当日计划明细';
    }

    const matrixEl = $('planDailyMatrix');
    if (matrixEl) {
      if (!matrixSups.length) {
        matrixEl.innerHTML = '<div class="empty">当前周期（' + esc(cycleStart) + ' ~ ' + esc(cycleEnd) + '）暂无日计划或未分解周计划数据</div>';
      } else {
        const colCls = d => d.isToday ? 'dm-today-col' : (d.isTomorrow ? 'dm-tomorrow-col' : '');
        const thead = '<thead><tr><th class="dm-sticky-l">工程师</th>' +
          matrixDays.map(d => '<th class="' + colCls(d) + '">' +
            '<span class="dm-day-main">' + d.mmdd + '</span>' +
            '<span class="dm-day-sub">' + (d.isToday ? '今日' : (d.isTomorrow ? '次日' : d.wd)) + '</span></th>').join('') +
          '<th class="prio-col-risk">未分解</th>' +
          '<th class="prio-col-risk">阻塞</th>' +
          '<th class="dm-sticky-r">周期合计</th></tr></thead>';

        const tbody = '<tbody>' + matrixSups.map(sup => {
          const w = supWin[sup] || { plan: 0, done: 0, duePlan: 0, dueDone: 0, ontime: 0, overdue: 0, exc: 0, ep: 0, ed: 0, hasEng: false };
          const wPct = w.plan ? Math.round(w.done / w.plan * 100) : null;
          const wCol = wPct != null ? sumToneCol(wPct, w.plan > w.duePlan) : 'var(--ink-3)';
          const wEPct = (isSingleProj && w.hasEng && w.ep > 0) ? Math.round(w.ed / w.ep * 100) : null;
          const wEng = (isSingleProj && w.hasEng && w.ep > 0) ? fmtEngPair(w.ed, w.ep) : null;
          const cells = matrixDays.map(d => {
            const c = cellMap[sup] && cellMap[sup][d.iso];
            if (!c || !c.plan) return '<td class="' + colCls(d) + '"><span class="dm-empty">·</span></td>';
            const pct = Math.round(c.done / c.plan * 100);
            const cls = rateTone(pct, d.iso);
            const hasEng = isSingleProj && c.hasEng && c.ep > 0;
            const epct = hasEng ? Math.round(c.ed / c.ep * 100) : null;
            const eCls = epct != null ? rateTone(epct, d.iso) : 'na';
            const engF = hasEng ? fmtEngPair(c.ed, c.ep) : null;
            const tip = sup + (activeMatrixProj ? (' · 项目 ' + activeMatrixProj) : '') + ' · ' + d.iso +
              (d.isTomorrow ? '（次日）' : '') + '：数量 ' + c.done + '/' + c.plan + '（' + pct + '%）' +
              (isSingleProj ? (' | ' + engLabel + ' ' + (hasEng ? (engF.d + '/' + engF.p + engF.u + '（' + epct + '%）') : '周计划未匹配')) : '') +
              (c.overdue ? ' / 逾期 ' + c.overdue : '') + (c.exc ? ' / 异常 ' + c.exc : '') + ' · 点击查看明细';
            if (!isSingleProj) {
              return '<td class="' + colCls(d) + '">' +
                '<div class="dm-cell ' + cls + '" data-dm-sup="' + esc(sup) + '" data-dm-day="' + esc(d.iso) + '" title="' + esc(tip) + '">' +
                  '<span class="dm-cell-frac">' + c.done + '/' + c.plan + '</span>' +
                  '<span class="dm-cell-pct">' + pct + '%</span>' +
                  '<span class="dm-cell-bar"><i style="width:' + pct + '%"></i></span>' +
                '</div></td>';
            }
            const engStr = hasEng
              ? (engF.d + '/' + engF.p + '<span class="dm-a-unit">' + engF.u + '</span>')
              : ('待匹配<span class="dm-a-unit">' + (isMerchant ? 'kg' : 'DI') + '</span>');
            return '<td class="' + colCls(d) + '">' +
              '<div class="dm-cell dual-mode ' + cls + '" data-dm-sup="' + esc(sup) + '" data-dm-day="' + esc(d.iso) + '" title="' + esc(tip) + '">' +
                '<div class="dm-a-row"><span class="dm-a-val">' + c.done + '/' + c.plan + '</span><span class="dm-a-pct">' + pct + '%</span></div>' +
                '<span class="dm-cell-bar"><i style="width:' + pct + '%"></i></span>' +
                '<div class="dm-a-row dm-a-eng eng-' + eCls + '"><span class="dm-a-val">' + engStr + '</span><span class="dm-a-pct">' + (epct != null ? epct + '%' : '—') + '</span></div>' +
                '<span class="dm-eng-bar"><i style="width:' + (epct || 0) + '%;background:' + (epct != null ? toneColor(eCls) : 'var(--ink-4)') + '"></i></span>' +
              '</div></td>';
          }).join('');
          const undCnt = undMap[sup] || 0;
          const blkCnt = blkPipesMap[sup] ? blkPipesMap[sup].size : 0;
          const undTd = '<td>' + (undCnt
            ? '<button type="button" class="prio-risk-btn err" data-dm-und="' + esc(sup) + '" title="本周期尚未分解到日计划，点击直达周计划明细">' + undCnt + '</button>'
            : '<span class="dm-empty">0</span>') + '</td>';
          const blkTd = '<td>' + (blkCnt
            ? '<button type="button" class="prio-risk-btn err" data-dm-blk="' + esc(sup) + '" title="本周期存在未关闭异常阻塞，点击下钻筛选后的异常明细">' + blkCnt + '</button>'
            : '<span class="dm-empty">0</span>') + '</td>';
          return '<tr><td class="dm-sticky-l"><button type="button" class="dm-sup-btn" data-dm-sup="' + esc(sup) + '" title="点击查看 ' + esc(sup) + ' 全部计划">' +
            '<span class="dm-avatar">' + esc(sup.slice(0, 1)) + '</span><span>' + esc(sup) + '</span></button></td>' +
            cells + undTd + blkTd +
            '<td class="dm-sticky-r" title="' + esc(w.plan ? ('周期合计 ' + w.done + '/' + w.plan + '（' + (w.done / w.plan * 100).toFixed(1) + '%）' + (w.duePlan > 0 && w.plan > w.duePlan ? (' · 截至昨日 ' + w.dueDone + '/' + w.duePlan + '（' + Math.round(w.dueDone / w.duePlan * 100) + '%）') : '')) : '本周期无计划') + '"><div class="dm-sum-main">' + w.done + ' / ' + w.plan +
              (wPct != null ? ' <span style="color:' + wCol + '">(' + wPct + '%)</span>' : '') +
            '</div>' +
            (isSingleProj ? ('<div class="dm-sum-eng">' + (wEng ? (wEng.d + '/' + wEng.p + ' ' + wEng.u + ' (' + wEPct + '%)') : (engLabel + '：未匹配')) + '</div>') : '') +
            '<div class="dm-sum-sub">' +
              (w.overdue ? '<span style="color:var(--red)">逾期 ' + w.overdue + '</span>' : '<span>无逾期</span>') +
              (w.exc ? '<span>· 异常 ' + w.exc + '</span>' : '') +
            '</div></td></tr>';
        }).join('') + '</tbody>';

        let allP = 0, allD = 0, allDueP = 0, allDueD = 0, allEP = 0, allED = 0, anyEng = false;
        const allUnd = matrixSups.reduce((s, sup) => s + (undMap[sup] || 0), 0);
        const allBlk = matrixSups.reduce((s, sup) => s + (blkPipesMap[sup] ? blkPipesMap[sup].size : 0), 0);
        const footColsHtml = matrixDays.map(d => {
          const t = matrixDayTot[d.iso]; allP += t.plan; allD += t.done;
          if (d.iso < today) { allDueP += t.plan; allDueD += t.done; }
          if (t.hasEng) { allEP += t.ep; allED += t.ed; anyEng = true; }
          if (!t.plan) return '<td class="' + colCls(d) + '"><span class="dm-empty">—</span></td>';
          const pct = Math.round(t.done / t.plan * 100);
          const col = d.iso >= today ? (pct >= 95 ? 'var(--green)' : 'var(--blue)') : (pct >= 95 ? 'var(--green)' : (pct >= 85 ? 'var(--orange)' : 'var(--red)'));
          let engFoot = '';
          if (isSingleProj) {
            if (t.hasEng && t.ep > 0) {
              const ef = fmtEngPair(t.ed, t.ep);
              const epct = Math.round(t.ed / t.ep * 100);
              engFoot = '<div class="dm-sum-eng">' + ef.d + '/' + ef.p + ef.u + ' ' + epct + '%</div>';
            } else {
              engFoot = '<div class="dm-sum-eng" style="color:var(--ink-4)">—</div>';
            }
          }
          return '<td class="' + colCls(d) + '"><div class="dm-sum-main">' + t.done + '/' + t.plan +
            ' <span style="color:' + col + '">' + pct + '%</span></div>' + engFoot + '</td>';
        }).join('');
        const allPct = allP ? Math.round(allD / allP * 100) : null;
        const allHasPending = allP > allDueP;
        const allCol = allPct != null ? sumToneCol(allPct, allHasPending) : 'var(--ink-3)';
        const allDuePct = allDueP ? Math.round(allDueD / allDueP * 100) : null;
        const allTip = allP
          ? ('周期合计 ' + allD + '/' + allP + '（' + (allD / allP * 100).toFixed(1) + '%）' +
            (allDueP > 0 && allHasPending ? (' · 截至昨日已到期 ' + allDueD + '/' + allDueP + '（' + allDuePct + '%）') : ''))
          : '本周期无计划';
        const tfoot = '<tfoot><tr><td class="dm-sticky-l">' + (activeMatrixProj ? esc(activeMatrixProj) + ' 合计' : '车间日合计') + '</td>' +
          footColsHtml +
          '<td>' + (allUnd ? '<b style="color:var(--red)">' + allUnd + '</b>' : '<span class="dm-empty">0</span>') + '</td>' +
          '<td>' + (allBlk ? '<b style="color:var(--red)">' + allBlk + '</b>' : '<span class="dm-empty">0</span>') + '</td>' +
          '<td class="dm-sticky-r" title="' + esc(allTip) + '"><div class="dm-sum-main">' + allD + ' / ' + allP +
          (allPct != null ? ' <span style="color:' + allCol + '">(' + allPct + '%)</span>' : '') + '</div>' +
          (isSingleProj && anyEng && allEP > 0 ? (function () {
            const ef = fmtEngPair(allED, allEP);
            return '<div class="dm-sum-eng">' + ef.d + '/' + ef.p + ' ' + ef.u + ' (' + Math.round(allED / allEP * 100) + '%)</div>';
          })() : '') +
          '<div class="dm-sum-sub">' + (allP
            ? (allDueP > 0 && allHasPending ? ('截至昨日 ' + allDueD + '/' + allDueP + ' (' + allDuePct + '%)') : ('周期达成 ' + allPct + '%'))
            : '本周期无计划') + '</div></td></tr></tfoot>';

        matrixEl.innerHTML = '<table class="dm-table">' + thead + tbody + tfoot + '</table>';
        matrixEl.querySelectorAll('[data-dm-sup]').forEach(el => el.addEventListener('click', () => {
          const flt = {};
          if (el.dataset.dmSup && el.dataset.dmSup !== '未指派') flt.supervisor = el.dataset.dmSup;
          if (el.dataset.dmDay) flt.plan_date = el.dataset.dmDay;
          if (activeMatrixProj) flt.project_no = activeMatrixProj;
          drillToDetail({ filters: flt });
        }));
        matrixEl.querySelectorAll('[data-dm-und]').forEach(el => el.addEventListener('click', () => {
          const ow = el.dataset.dmUnd;
          openWeekly({ cycle: auditCycleKey, owner: ow === '未指派' ? '' : ow, status: 'missing', priority: '', q: activeMatrixProj || '' });
        }));
        matrixEl.querySelectorAll('[data-dm-blk]').forEach(el => el.addEventListener('click', () => {
          const ow = el.dataset.dmBlk;
          const pipes = blkPipesMap[ow] ? [...blkPipesMap[ow]] : [];
          const flt = { status: ['待处理', '已延期'] };
          if (ow && ow !== '未指派') flt.solver = ow;
          if (activeMatrixProj) flt.project = activeMatrixProj;
          if (pipes.length) flt.pipe_no = pipes;
          if (typeof EXC !== 'undefined' && EXC.jumpToFilter) {
            EXC.jumpToFilter(flt, '已下钻至阻塞异常明细：' + ow + (pipes.length ? '（' + pipes.length + ' 个管段）' : ''));
          } else {
            jumpToExc(pipes[0] || '');
          }
        }));
      }
      const mSum = $('planMatrixSum');
      if (mSum) mSum.textContent = matrixSups.length + ' 位工程师 · ' + matrixDays[0].iso + ' 至 ' + matrixDays[matrixDays.length - 1].iso;
    }

    // 趋势图按全部筛选范围 rows 计算近 N 天（不含次日）
    const daySet = new Set(days.map(d => d.iso));
    const dayTot = {};
    days.forEach(d => { dayTot[d.iso] = { plan: 0, done: 0 }; });
    rows.forEach(r => {
      if (!daySet.has(r.plan_date)) return;
      dayTot[r.plan_date].plan++;
      if (r.actual_date) dayTot[r.plan_date].done++;
    });

    // 2. 日计划达成趋势（同步 7/14/30 天窗口）
    const planned = days.map(d => dayTot[d.iso].plan);
    const doneOnDay = days.map(d => dayTot[d.iso].done);
    const mxD = Math.max(1, ...planned, ...doneOnDay);
    const tTitle = $('planTrendTitle');
    if (tTitle) tTitle.textContent = '近 ' + ST.boardDays + ' 天日计划达成趋势';
    $('planChartTrend').innerHTML = days.map((d, i) => {
      const pct = planned[i] ? Math.round(doneOnDay[i] / planned[i] * 100) + '%' : '';
      return '<div class="exc-bar-col" style="cursor:pointer" data-trend-day="' + esc(d.iso) + '" title="' + d.iso + ' 计划 ' + planned[i] + ' / 已完成 ' + doneOnDay[i] + '（点击查看当日明细）">' +
        '<div class="trend-rate">' + (pct || '·') + '</div>' +
        '<div class="trend-bars">' +
          '<div class="trend-bar" style="height:' + (planned[i] / mxD * 128) + 'px;background:var(--blue)"></div>' +
          '<div class="trend-bar" style="height:' + (doneOnDay[i] / mxD * 128) + 'px;background:var(--green)"></div>' +
        '</div>' +
        '<div class="exc-bar-label">' + d.mmdd + '</div>' +
      '</div>';
    }).join('');
    $('planChartTrend').querySelectorAll('[data-trend-day]').forEach(el => el.addEventListener('click', () => {
      drillToDetail({ filters: { plan_date: el.dataset.trendDay } });
    }));
    $('planRange').textContent = days[0].iso + ' 至 ' + days[days.length - 1].iso;
    const sumP = planned.reduce((a, b) => a + b, 0), sumD = doneOnDay.reduce((a, b) => a + b, 0);
    $('planTrendSum').textContent = ST.boardDays + ' 天计划 ' + sumP + ' / 已完成 ' + sumD + (sumP ? '（' + (sumD / sumP * 100).toFixed(1) + '%）' : '');

    // 3. 各工程师履约排行（支持本周期复盘 / 按月考核 / 全量累计 + 按完成率 / 按逾期风险排序）
    const curMonth = today.slice(0, 7);
    const availMonths = [...new Set([curMonth, ...ST.rows.map(r => (r.plan_date || '').slice(0, 7)).filter(m => /^\d{4}-\d{2}$/.test(m))])].sort().reverse();
    const supScopeSel = $('planSupScope');
    if (supScopeSel) {
      let sOpts = '<option value="cycle">本周期（' + esc(cycleStart.slice(5) + '~' + cycleEnd.slice(5)) + '）</option>';
      availMonths.forEach(m => {
        sOpts += '<option value="month:' + esc(m) + '">' + (m === curMonth ? ('本月（' + esc(m) + '）') : (esc(m) + ' 月')) + '</option>';
      });
      sOpts += '<option value="all">全量累计</option>';
      supScopeSel.innerHTML = sOpts;
      supScopeSel.value = ST.supScope || 'cycle';
      if (!supScopeSel.value) { ST.supScope = 'cycle'; supScopeSel.value = 'cycle'; }
    }
    const supSortTabs = $('planSupSort');
    if (supSortTabs) {
      supSortTabs.querySelectorAll('.seg-tab').forEach(b =>
        b.classList.toggle('active', b.dataset.supSort === (ST.supSort || 'rate')));
    }

    const isCycleScope = (ST.supScope || 'cycle') === 'cycle';
    const isMonthScope = (ST.supScope || '').startsWith('month:');
    const activeMonth = isMonthScope ? ST.supScope.slice(6) : '';
    const supScopeRows = isCycleScope
      ? rows.filter(r => matrixDaySet.has(r.plan_date))
      : (isMonthScope ? rows.filter(r => (r.plan_date || '').startsWith(activeMonth)) : rows);

    const supUndMap = {};
    if (isCycleScope && ST.audit && Array.isArray(ST.audit.supervisors)) {
      ST.audit.supervisors.forEach(s => {
        const ow = s.supervisor || '未指派';
        if (ST.boardSup && ow !== ST.boardSup) return;
        const miss = Array.isArray(s.missing_items) ? s.missing_items : [];
        const cnt = ST.boardProj
          ? miss.filter(m => (m.project_no || '').trim() === ST.boardProj).length
          : (s.missing_count || miss.length || 0);
        if (cnt > 0) supUndMap[ow] = (supUndMap[ow] || 0) + cnt;
      });
    }

    const supIsSingleProj = !!ST.boardProj;
    const supProjType = supIsSingleProj ? ((ST.meta.project_types && ST.meta.project_types[ST.boardProj]) || '海工') : '';
    const supIsMerchant = supProjType === '商船';
    const supEngKey = supIsMerchant ? 'weight_kg' : 'prefab_inch';
    const fmtSupEng = (doneVal, planVal) => {
      if (supIsMerchant) {
        if (planVal >= 1000) return (doneVal / 1000).toFixed(1) + '/' + (planVal / 1000).toFixed(1) + 't';
        return Math.round(doneVal) + '/' + Math.round(planVal) + 'kg';
      }
      const f = v => v >= 100 ? Math.round(v) : Number(v.toFixed(1));
      return f(doneVal) + '/' + f(planVal) + 'DI';
    };

    const bySup = {};
    const ensureSup = k => bySup[k] || (bySup[k] = {
      '按期完成': 0, '延期完成': 0, '今日到期': 0, '计划中': 0, '逾期未完': 0,
      ep: 0, ed: 0, hasEng: false
    });
    supScopeRows.forEach(r => {
      const k = r.supervisor || '未指派';
      const slot = ensureSup(k);
      slot[r.plan_status] = (slot[r.plan_status] || 0) + 1;
      if (supIsSingleProj) {
        const ev = r[supEngKey];
        if (ev != null && ev !== '' && !isNaN(Number(ev)) && Number(ev) > 0) {
          const nv = Number(ev);
          slot.ep += nv;
          slot.hasEng = true;
          if (r.actual_date) slot.ed += nv;
        }
      }
    });
    Object.keys(supUndMap).forEach(k => ensureSup(k));

    const supColors = { '按期完成': 'var(--green)', '延期完成': 'var(--orange)', '今日到期': 'var(--cyan)', '计划中': 'var(--blue)', '逾期未完': 'var(--red)' };
    const segOrder = ['按期完成', '延期完成', '今日到期', '计划中', '逾期未完'];
    const supStats = Object.keys(bySup).map(n => {
      const v = bySup[n];
      const done = v['按期完成'] + v['延期完成'];
      const tot = segOrder.reduce((s, k) => s + (v[k] || 0), 0);
      const base = v['按期完成'] + v['延期完成'] + v['逾期未完'];
      const compRatio = tot ? (done / tot) : -1;
      const compPct = tot ? (done / tot * 100) : null;
      const otdRatio = base ? (v['按期完成'] / base) : -1;
      const otdPct = base ? Math.round(v['按期完成'] / base * 100) : null;
      const und = supUndMap[n] || 0;
      const hasPending = (v['今日到期'] + v['计划中']) > 0;
      return { n, v, done, tot, base, compRatio, compPct, otdRatio, otdPct, und, hasPending, ep: v.ep, ed: v.ed, hasEng: v.hasEng };
    });

    if ((ST.supSort || 'rate') === 'rate') {
      supStats.sort((a, b) =>
        (b.tot > 0 ? 1 : 0) - (a.tot > 0 ? 1 : 0) ||
        b.compRatio - a.compRatio ||
        b.otdRatio - a.otdRatio ||
        b.tot - a.tot ||
        a.und - b.und ||
        a.v['逾期未完'] - b.v['逾期未完'] ||
        a.n.localeCompare(b.n, 'zh'));
    } else {
      supStats.sort((a, b) =>
        b.v['逾期未完'] - a.v['逾期未完'] ||
        b.und - a.und ||
        b.tot - a.tot ||
        a.n.localeCompare(b.n, 'zh'));
    }

    const scopeLabelTxt = isCycleScope ? ('本周期 ' + cycleStart.slice(5) + '~' + cycleEnd.slice(5))
      : (isMonthScope ? (activeMonth + ' 月') : '全量累计');
    const isRateMode = (ST.supSort || 'rate') === 'rate';
    let rankIdx = 0;
    $('planChartSup').innerHTML = supStats.length ? supStats.map(s => {
      const { n, v, done, tot, base, compPct, otdPct, und, hasPending } = s;
      const rankBadge = isRateMode
        ? (tot > 0
          ? (function () {
              rankIdx++;
              const topCls = rankIdx === 1 ? ' top1' : (rankIdx === 2 ? ' top2' : (rankIdx === 3 ? ' top3' : ''));
              return '<span class="rank-no' + topCls + '">' + rankIdx + '</span>';
            })()
          : '<span class="rank-no">—</span>')
        : '';
      const pctCol = compPct == null ? 'var(--ink-4)' : sumToneCol(compPct, hasPending);
      const compTxt = compPct != null
        ? ('<b style="color:' + pctCol + '">' + compPct.toFixed(1) + '%</b> (' + done + '/' + tot + ')')
        : '<span style="color:var(--ink-4)">无日计划</span>';
      const engMeta = (supIsSingleProj && s.hasEng && s.ep > 0) ? (' · ' + fmtSupEng(s.ed, s.ep)) : '';
      const otdTxt = otdPct != null ? (otdPct + '%') : '—';
      const segs = tot > 0
        ? segOrder.filter(k => v[k] > 0).map(k =>
            '<div class="rank-seg" style="width:' + (v[k] / tot * 100).toFixed(2) + '%;background:' + supColors[k] + '" title="' + k + ' ' + v[k] + '"></div>'
          ).join('')
        : '';
      const rowTip = n + ' · ' + scopeLabelTxt +
        (tot ? (' · 完成率 ' + compPct.toFixed(1) + '%（' + done + '/' + tot + '） · OTD ' + otdTxt + '（按期 ' + v['按期完成'] + '/' + base + '）') : ' · 本周期暂无日计划') +
        (v['逾期未完'] ? (' · 逾期 ' + v['逾期未完']) : '') +
        (und ? (' · 未分解 ' + und) : '') + ' · 点击下钻日计划明细';
      return '<div class="rank-row" data-rank-sup="' + esc(n) + '" title="' + esc(rowTip) + '">' +
        '<div class="rank-top">' +
          '<span class="rank-name">' + rankBadge + '<span class="dm-avatar">' + esc(n.slice(0, 1)) + '</span>' + esc(n) +
            (v['逾期未完'] ? ' <span class="plan-status err">逾期 ' + v['逾期未完'] + '</span>' : '') +
            (und ? ' <button type="button" class="plan-status err rank-und-btn" data-rank-und="' + esc(n) + '" title="本周期尚未分解到日计划，点击直达周计划明细">未分解 ' + und + '</button>' : '') +
          '</span>' +
          '<span class="rank-meta">' + compTxt + engMeta + ' · OTD ' + otdTxt + '</span>' +
        '</div>' +
        '<div class="rank-track">' + segs + '</div>' +
      '</div>';
    }).join('') : '<div class="panel-note">' + esc(scopeLabelTxt) + '暂无计划数据</div>';
    $('planChartSup').querySelectorAll('[data-rank-sup]').forEach(el => el.addEventListener('click', () => {
      const flt = {};
      if (el.dataset.rankSup && el.dataset.rankSup !== '未指派') flt.supervisor = el.dataset.rankSup;
      if (ST.boardProj) flt.project_no = ST.boardProj;
      drillToDetail({ filters: flt });
    }));
    $('planChartSup').querySelectorAll('[data-rank-und]').forEach(btn => btn.addEventListener('click', e => {
      e.stopPropagation();
      const ow = btn.dataset.rankUnd;
      openWeekly({ cycle: auditCycleKey, owner: ow === '未指派' ? '' : ow, status: 'missing', priority: '', q: ST.boardProj || '' });
    }));
    const totScopePlan = supStats.reduce((a, s) => a + s.tot, 0);
    const totScopeDone = supStats.reduce((a, s) => a + s.done, 0);
    const scopeAvgTxt = totScopePlan ? (' · 综合完成 ' + (totScopeDone / totScopePlan * 100).toFixed(1) + '% (' + totScopeDone + '/' + totScopePlan + ')') : '';
    $('planLegendSup').innerHTML = segOrder.map(k =>
      '<span><i style="background:' + supColors[k] + '"></i>' + k + '</span>').join('') +
      '<span id="planSupSum" style="margin-left:auto">' + esc(supStats.length + ' 位工程师' + scopeAvgTxt) + '</span>';

    // 4. 各项目号交付进度（支持下钻）
    const byProj = {};
    rows.forEach(r => {
      const k = r.project_no || '未填项目';
      byProj[k] = byProj[k] || { tot: 0, done: 0, overdue: 0, exc: 0 };
      byProj[k].tot++;
      if (r.actual_date) byProj[k].done++;
      if (r.plan_status === '逾期未完') byProj[k].overdue++;
      if (r.exc_id) byProj[k].exc++;
    });
    const projKeys = Object.keys(byProj).sort((a, b) => byProj[b].overdue - byProj[a].overdue || byProj[b].tot - byProj[a].tot);
    $('planProjSum').textContent = projKeys.length + ' 个项目 · 点击下钻';
    $('planChartProj').innerHTML = projKeys.length ? projKeys.map(k => {
      const p = byProj[k], pct = p.tot ? (p.done / p.tot * 100) : 0;
      return '<div class="bar-row clickable" data-proj="' + esc(k) + '"><div class="bar-top"><b>' + esc(k) +
        (p.overdue ? ' <span class="plan-status err">逾期 ' + p.overdue + '</span>' : '') +
        (p.exc ? ' <span class="plan-status warn">异常 ' + p.exc + '</span>' : '') +
        '</b><span>' + p.done + ' / ' + p.tot + ' · ' + pct.toFixed(1) + '%</span></div>' +
        '<div class="bar-track"><div class="bar-fill" style="width:' + pct.toFixed(1) + '%;' + (p.overdue ? 'background:var(--orange)' : 'background:var(--green)') + '"></div></div></div>';
    }).join('') : '<div class="panel-note">暂无项目数据</div>';
    $('planChartProj').querySelectorAll('[data-proj]').forEach(el => el.addEventListener('click', () => {
      drillToDetail({ filters: { project_no: el.dataset.proj } });
    }));

    // 5. 计划受阻异常归因（大类 + 小类，支持下钻）
    const catMap = {}, cat2Map = {};
    rows.filter(r => r.cat1).forEach(r => {
      catMap[r.cat1] = (catMap[r.cat1] || 0) + 1;
      const k2 = r.cat2 || '未填小类';
      cat2Map[k2] = (cat2Map[k2] || 0) + 1;
    });
    const catItems = Object.keys(catMap).map(k => ({ k, v: catMap[k] })).sort((a, b) => b.v - a.v);
    const cat2Items = Object.keys(cat2Map).map(k => ({ k, v: cat2Map[k] })).sort((a, b) => b.v - a.v).slice(0, 6);
    const renderHbar = (items, color, field) => {
      if (!items.length) return '<div class="panel-note">暂无异常归因记录</div>';
      const mx = Math.max(1, ...items.map(i => i.v));
      return items.map(i =>
        '<div class="exc-hbar-row clickable" data-cat-f="' + field + '" data-cat-v="' + esc(i.k) + '">' +
        '<div class="exc-hbar-name" title="' + esc(i.k) + '">' + esc(i.k) + '</div>' +
        '<div class="exc-hbar-track"><div class="exc-hbar-fill" style="width:' + (i.v / mx * 100) + '%;background:' + color + '"></div></div>' +
        '<div class="exc-hbar-val">' + i.v + '</div></div>').join('');
    };
    $('planCatSum').textContent = '涉及异常 ' + rows.filter(r => r.cat1).length + ' 条';
    $('planChartCat').innerHTML =
      '<div class="plan-subhead">按异常大类</div>' + renderHbar(catItems, 'var(--blue)', 'cat1') +
      (cat2Items.length ? '<div class="plan-subhead" style="margin-top:12px">高频异常小类 Top 6</div>' + renderHbar(cat2Items, 'var(--orange)', 'cat2') : '');
    $('planChartCat').querySelectorAll('[data-cat-f]').forEach(el => el.addEventListener('click', () => {
      drillToDetail({ filters: { [el.dataset.catF]: el.dataset.catV } });
    }));

    // 5. 逾期未完 & 今日到期焦点清单（看板仅监控与下钻，写操作收口至计划明细 / 我的工作台）
    const focus = rows.filter(r => r.plan_status === '逾期未完' || r.plan_status === '今日到期')
      .sort((a, b) => (a.plan_date || '').localeCompare(b.plan_date || ''));
    $('planFocusSum').textContent = focus.length ? ('共 ' + focus.length + ' 条需关注') : '全部按期受控';
    const canEdit = perm('plan_edit');
    const mv = (typeof EXC !== 'undefined' && EXC.me && EXC.me()) || null;
    const isAdmin = !!(mv && mv.role === 'admin');
    const myName = ((mv && mv.name) || '').trim();
    const mineOrAdmin = r => isAdmin || (myName && (r.supervisor || '').trim() === myName);
    const focusTop = focus.slice(0, 20);
    $('planFocusList').innerHTML = focusTop.length
      ? '<div class="table-wrap"><table><thead><tr><th>项目号</th><th>管段号</th><th>计划完成日期</th><th>工程师</th><th>状态</th><th>偏差</th><th>异常归因</th><th>操作</th></tr></thead><tbody>' +
        focusTop.map((r, idx) => {
          const canAct = canEdit && mineOrAdmin(r);
          const tip = !canEdit
            ? '跳转到计划明细查看该管段'
            : (canAct ? '跳转到计划明细处理该管段'
              : '该计划工程师是「' + esc(r.supervisor || '空') + '」，跳转到计划明细查看');
          return '<tr>' +
            '<td><b>' + esc(r.project_no) + '</b></td>' +
            '<td>' + esc(r.pipe_no) + '</td>' +
            '<td>' + esc(r.plan_date) + '</td>' +
            '<td>' + esc(r.supervisor) + '</td>' +
            '<td>' + statusTag(r.plan_status) + '</td>' +
            '<td>' + delayTag(r) + '</td>' +
            '<td>' + (r.cat1 ? esc(r.cat1 + ' / ' + r.cat2) + (r.exc_id ? ' <button class="plan-exc-link" data-jump-exc="' + esc(r.pipe_no) + '">异常 #' + r.exc_id + '</button>' : '') : '<span style="color:var(--ink-4)">未填异常</span>') + '</td>' +
            '<td>' + (canAct
              ? '<button class="btn btn-primary" style="padding:2px 8px" data-focus-jump="' + idx + '" title="' + tip + '">去处理 ↗</button>'
              : '<button class="btn" style="padding:2px 8px" data-focus-jump="' + idx + '" title="' + tip + '">查看明细 ↗</button>') + '</td>' +
          '</tr>';
        }).join('') + '</tbody></table></div>'
      : '<div class="empty">当前没有逾期未完或今日到期的待处理管段</div>';

    $('planFocusList').querySelectorAll('[data-focus-jump]').forEach(b => b.addEventListener('click', () => {
      const r = focusTop[Number(b.dataset.focusJump)];
      if (!r) return;
      const filters = {};
      if (r.project_no) filters.project_no = r.project_no;
      if (r.pipe_no) filters.pipe_no = r.pipe_no;
      if (r.plan_date) filters.plan_date = r.plan_date;
      drillToDetail({ pill: r.plan_status || '全部', filters });
    }));
    $('planFocusList').querySelectorAll('[data-jump-exc]').forEach(b => b.addEventListener('click', () => jumpToExc(b.dataset.jumpExc)));
    renderPriorityBoard();
  }

  function renderPriorityBoard() {
    const bodyEl = $('planPrioBody');
    const badgeEl = $('planPrioBadge');
    const subEl = $('planPrioSub');
    const cSel = $('planPrioCycle');
    if (!bodyEl) return;
    const pb = ST.prioBoard;
    if (!pb) {
      if (badgeEl) badgeEl.innerHTML = '';
      bodyEl.innerHTML = '<div class="empty">加载高优先级重点推进看板中…</div>';
      return;
    }
    if (cSel) {
      const cycs = pb.cycles || [];
      let opts = '<option value="current">当前周期（' + esc((pb.current_cycle || '').replace('~', ' ~ ')) + '）</option>';
      cycs.forEach(c => {
        const val = c.start + '~' + c.end;
        if (val !== pb.current_cycle) {
          opts += '<option value="' + esc(val) + '">' + esc(c.label) + '</option>';
        }
      });
      opts += '<option value="all">全部周期</option>';
      cSel.innerHTML = opts;
      cSel.value = (ST.prioCycle === pb.current_cycle) ? 'current' : (ST.prioCycle || 'current');
      if (!cSel.value) cSel.value = 'current';
    }
    // 联动顶部项目 / 工程师筛选
    const items = (pb.items || []).filter(r =>
      (!ST.boardProj || r.project_no === ST.boardProj) &&
      (!ST.boardSup || r.owner === ST.boardSup));
    if (ST.prioOwner && !items.some(r => r.owner === ST.prioOwner)) ST.prioOwner = '';

    const total = items.length;
    const doneCnt = items.filter(r => r.stage === 'done').length;
    const undCnt = items.filter(r => r.stage === 'undecomposed').length;
    const blkCnt = items.filter(r => r.stage === 'blocked').length;
    const urgCnt = items.filter(r => r.stage === 'overdue' || r.stage === 'due_today').length;
    const progCnt = items.filter(r => r.stage === 'in_progress').length;
    const decompCnt = items.filter(r => r.decomposed).length;
    const riskCnt = undCnt + blkCnt + urgCnt;
    const doneRate = total ? Math.round(doneCnt / total * 100) : 0;
    const decompRate = total ? Math.round(decompCnt / total * 100) : 0;

    if (badgeEl) {
      badgeEl.innerHTML = total
        ? '<span class="prio-tag">高优 ' + total + ' 项</span>' +
          (riskCnt > 0 ? ' <span class="plan-status err">待推进风险 ' + riskCnt + '</span>' : ' <span class="plan-status ok">全部受控</span>')
        : '';
    }
    if (subEl) {
      const cycTxt = pb.active_cycle === 'all' ? '全部周期' : (pb.active_cycle || '').replace('~', ' ~ ');
      subEl.textContent = '周期：' + cycTxt + ' · 周计划优先级为「高」的重点管段 · 按「未分解 → 异常阻塞 → 逾期/今日到期 → 推进中 → 已完工」实时推进闭环';
    }

    if (!total) {
      const otherHint = (pb.total_high_all > 0 && ST.prioCycle !== 'all')
        ? '（其他周期共有 <b>' + pb.total_high_all + '</b> 项高优先级管段，<a href="javascript:void(0)" id="planPrioSwitchAll" style="color:var(--blue);font-weight:600">点击查看全部周期</a>）'
        : '（在周计划明细 Excel 的「优先级」列填写「高」并导入后，将自动进入本重点看板）';
      bodyEl.innerHTML = '<div class="empty" style="padding:18px 12px">当前筛选范围内暂无高优先级重点管段 ' + otherHint + '</div>';
      const sw = $('planPrioSwitchAll');
      if (sw) sw.addEventListener('click', () => {
        ST.prioCycle = 'all';
        loadPriorityBoard().then(renderPriorityBoard);
      });
      return;
    }

    // 1. 总推进进度条
    const pDone = (doneCnt / total * 100).toFixed(1);
    const pActive = (progCnt / total * 100).toFixed(1);
    const pRisk = (riskCnt / total * 100).toFixed(1);
    const progHtml =
      '<div class="prio-progress-bar">' +
        '<div class="prio-progress-track" title="已完工 ' + doneCnt + ' / 推进中 ' + progCnt + ' / 风险待推进 ' + riskCnt + '">' +
          '<div class="prio-prog-done" style="width:' + pDone + '%"></div>' +
          '<div class="prio-prog-active" style="width:' + pActive + '%"></div>' +
          '<div class="prio-prog-risk" style="width:' + pRisk + '%"></div>' +
        '</div>' +
        '<div class="prio-progress-meta">' +
          '<span>完工率 <b>' + doneCnt + '/' + total + ' (' + doneRate + '%)</b></span>' +
          '<span>日计划分解率 <b>' + decompCnt + '/' + total + ' (' + decompRate + '%)</b></span>' +
        '</div>' +
      '</div>';

    // 2. 六段推进漏斗筛选条
    const stages = [
      { k: 'all', l: '全部高优', n: total, sub: '点击查看全部', tone: '' },
      { k: 'undecomposed', l: '未分解', n: undCnt, sub: '未拆入日计划', tone: undCnt ? 'tone-danger' : '' },
      { k: 'blocked', l: '异常阻塞', n: blkCnt, sub: '存在未关异常', tone: blkCnt ? 'tone-danger' : '' },
      { k: 'urgent', l: '逾期 / 今日到期', n: urgCnt, sub: '临期/超期未完', tone: urgCnt ? 'tone-warn' : '' },
      { k: 'in_progress', l: '推进中', n: progCnt, sub: '已排日计划', tone: 'tone-info' },
      { k: 'done', l: '已完工', n: doneCnt, sub: '日计划已闭环', tone: 'tone-ok' },
    ];
    const funnelHtml = '<div class="prio-funnel">' + stages.map(s =>
      '<button type="button" class="prio-stage-btn ' + s.tone + (ST.prioStage === s.k ? ' active' : '') + '" data-prio-stage="' + s.k + '">' +
        '<span class="prio-stage-lbl">' + esc(s.l) + '</span>' +
        '<span class="prio-stage-num">' + s.n + '</span>' +
        '<span class="prio-stage-sub">' + esc(s.sub) + '</span>' +
      '</button>'
    ).join('') + '</div>';

    // 3. 各主管高优先级日计划完成矩阵（支持独立项目筛选 + 海工寸径/商船重量双指标，联动顶部筛选与漏斗）
    const availPrioProjs = [...new Set(items.map(r => r.project_no).filter(Boolean))].sort();
    if (ST.prioMatrixProj && !availPrioProjs.includes(ST.prioMatrixProj)) ST.prioMatrixProj = '';
    const activePrioProj = ST.boardProj || ST.prioMatrixProj;
    const matrixItems = (ST.prioMatrixProj && !ST.boardProj)
      ? items.filter(r => r.project_no === ST.prioMatrixProj)
      : items;

    const isSingleProj = !!activePrioProj;
    const projType = isSingleProj ? ((ST.meta.project_types && ST.meta.project_types[activePrioProj]) || '海工') : '';
    const isMerchant = projType === '商船';
    const engKey = isMerchant ? 'weight_kg' : 'prefab_inch';
    const engLabel = isMerchant ? '重量' : '寸径';

    const fmtEngPair = (doneVal, planVal) => {
      if (isMerchant) {
        if (planVal >= 1000) {
          return { d: (doneVal / 1000).toFixed(1), p: (planVal / 1000).toFixed(1), u: 't' };
        }
        return { d: Math.round(doneVal), p: Math.round(planVal), u: 'kg' };
      }
      const f = v => v >= 100 ? Math.round(v) : Number(v.toFixed(1));
      return { d: f(doneVal), p: f(planVal), u: 'DI' };
    };
    const toneColor = cls => cls === 'ok' ? 'var(--green)' : (cls === 'warn' ? 'var(--orange)' : (cls === 'err' ? 'var(--red)' : 'var(--blue)'));

    const shown = matrixItems.filter(r => {
      if (ST.prioStage === 'all') return true;
      if (ST.prioStage === 'urgent') return r.stage === 'overdue' || r.stage === 'due_today';
      return r.stage === ST.prioStage;
    });

    const dmMeta = pb.daily_matrix || {};
    const todayStr = pb.today || '';
    const tomorrowDate = todayStr ? new Date(todayStr + 'T00:00:00') : null;
    if (tomorrowDate) tomorrowDate.setDate(tomorrowDate.getDate() + 1);
    const tomorrowStr = tomorrowDate
      ? (tomorrowDate.getFullYear() + '-' + String(tomorrowDate.getMonth() + 1).padStart(2, '0') + '-' + String(tomorrowDate.getDate()).padStart(2, '0'))
      : '';

    let dates = Array.isArray(dmMeta.dates) ? dmMeta.dates.slice() : [];
    if (dmMeta.mode === 'recent' && isSingleProj) {
      const pDates = new Set();
      shown.forEach(r => (r.day_entries || []).forEach(e => { if (e.plan_date) pDates.add(e.plan_date); }));
      if (pDates.size) dates = [...pDates].sort().slice(-14);
    }
    if (!dates.length) {
      const dset = new Set();
      shown.forEach(r => (r.day_entries || []).forEach(e => { if (e.plan_date) dset.add(e.plan_date); }));
      dates = [...dset].sort().slice(-14);
    }
    const dateSet = new Set(dates);
    const wkNames = ['日', '一', '二', '三', '四', '五', '六'];
    const fmtDayHdr = d => {
      const dt = new Date(d + 'T00:00:00');
      const wk = isNaN(dt.getTime()) ? '' : ('周' + wkNames[dt.getDay()]);
      const tag = d === todayStr ? ' · 今天' : (d === tomorrowStr ? ' · 明天' : '');
      return '<span class="dm-day-main">' + esc(d.slice(5)) + '</span><span class="dm-day-sub">' + esc(wk + tag) + '</span>';
    };

    const rowMap = {};
    const colTotals = {};
    dates.forEach(d => { colTotals[d] = { total: 0, done: 0, blocked: 0, ep: 0, ed: 0, hasEng: false }; });
    let grandTotal = 0, grandDone = 0, grandUnd = 0, grandBlk = 0;
    let grandSchedTotal = 0, grandSchedDone = 0, grandHasPending = false;
    let grandEP = 0, grandED = 0, grandHasEng = false;

    shown.forEach(r => {
      const ow = r.owner || '未指派';
      const slot = rowMap[ow] || (rowMap[ow] = {
        owner: ow, total: 0, done: 0, schedTotal: 0, schedDone: 0, hasPending: false,
        undecomposed: 0, blocked: 0, urgent: 0, risk: 0,
        blockedPipes: [], ep: 0, ed: 0, hasEng: false, cells: {},
      });
      slot.total++;
      grandTotal++;
      if (r.stage === 'done') { slot.done++; grandDone++; }
      else if (r.stage === 'undecomposed') { slot.undecomposed++; slot.risk++; grandUnd++; }
      else if (r.stage === 'blocked') { slot.blocked++; slot.risk++; grandBlk++; if (r.pipe_no && !slot.blockedPipes.includes(r.pipe_no)) slot.blockedPipes.push(r.pipe_no); }
      else if (r.stage === 'overdue' || r.stage === 'due_today') { slot.urgent++; slot.risk++; }
      if (r.stage !== 'done' && !r.is_overdue) {
        slot.hasPending = true;
        grandHasPending = true;
      }

      const ev = r[engKey];
      const hasV = isSingleProj && ev != null && ev !== '' && !isNaN(Number(ev)) && Number(ev) > 0;
      const numV = hasV ? Number(ev) : 0;
      if (hasV) {
        slot.ep += numV; slot.hasEng = true;
        grandEP += numV; grandHasEng = true;
        if (r.stage === 'done') { slot.ed += numV; grandED += numV; }
      }

      (r.day_entries || []).forEach(e => {
        const dt = e.plan_date;
        if (!dt || !dateSet.has(dt)) return;
        const cell = slot.cells[dt] || (slot.cells[dt] = { total: 0, done: 0, blocked: 0, ep: 0, ed: 0, hasEng: false });
        cell.total++;
        slot.schedTotal++;
        grandSchedTotal++;
        colTotals[dt].total++;
        if (hasV) {
          cell.ep += numV; colTotals[dt].ep += numV;
          cell.hasEng = true; colTotals[dt].hasEng = true;
        }
        if (e.done) {
          cell.done++;
          slot.schedDone++;
          grandSchedDone++;
          colTotals[dt].done++;
          if (hasV) { cell.ed += numV; colTotals[dt].ed += numV; }
        } else if (r.has_blocker) {
          cell.blocked++;
          colTotals[dt].blocked++;
        }
      });
    });

    const matrixRows = Object.values(rowMap).sort((a, b) => b.risk - a.risk || b.total - a.total || a.owner.localeCompare(b.owner, 'zh'));
    // 与日计划完成矩阵及大屏保持同一完成率着色规则（≥95% 绿 / 85–94% 橙 / <85% 红，当日及未来未达标呈蓝）
    const rateTone = (pct, d) => (todayStr && d >= todayStr)
      ? (pct >= 95 ? 'ok' : 'future')
      : (pct >= 95 ? 'ok' : (pct >= 85 ? 'warn' : 'err'));

    const modeHint = (dmMeta.mode === 'recent')
      ? '全部周期模式 · 仅展示最近有高优日计划的 ' + dates.length + ' 天'
      : ('当前周期共 ' + dates.length + ' 天');
    const typeBadgeHtml = isSingleProj
      ? '<span class="plan-type-tag ' + (isMerchant ? 'merchant' : 'offshore') + '">' +
        (isMerchant ? '商船 · 数量 + 重量' : '海工 · 数量 + 寸径 (DI)') + '</span>'
      : '';
    const projSelectHtml = ST.boardProj
      ? '<select class="board-select" id="planPrioMatrixProj" disabled title="已由顶部项目筛选锁定">' +
          '<option value="' + esc(ST.boardProj) + '" selected>' + esc(ST.boardProj) + '（已由顶部筛选）</option></select>'
      : '<select class="board-select" id="planPrioMatrixProj" title="按项目筛选高优先级矩阵或查看全部项目合计">' +
          '<option value="">全部项目（合计）</option>' +
          availPrioProjs.map(p => '<option value="' + esc(p) + '"' + (p === ST.prioMatrixProj ? ' selected' : '') + '>' + esc(p) + '</option>').join('') +
        '</select>';

    const matrixBarHtml =
      '<div class="prio-matrix-bar">' +
        '<div class="prio-matrix-head-l">' +
          '<span class="prio-matrix-title">各主管高优先级日计划完成矩阵</span>' +
          typeBadgeHtml +
          '<span class="prio-matrix-hint">' + esc(modeHint) + ' · 点击格子下钻日计划明细，点击主管/未分解直达高优周计划</span>' +
        '</div>' +
        '<div class="prio-matrix-head-r">' + projSelectHtml + '</div>' +
      '</div>';

    const matrixHtml = matrixRows.length
      ? matrixBarHtml +
        '<div class="table-wrap"><table class="dm-table prio-dm-table"><thead><tr>' +
          '<th class="dm-sticky-l">主管</th>' +
          dates.map(d => {
            const cls = d === todayStr ? 'dm-today-col' : (d === tomorrowStr ? 'dm-tomorrow-col' : '');
            return '<th class="' + cls + '">' + fmtDayHdr(d) + '</th>';
          }).join('') +
          '<th class="prio-col-risk">未分解</th>' +
          '<th class="prio-col-risk">阻塞</th>' +
          '<th class="dm-sticky-r">合计完成</th>' +
        '</tr></thead><tbody>' +
        matrixRows.map(row => {
          const rate = row.total ? Math.round(row.done / row.total * 100) : 0;
          const rHasEng = isSingleProj && row.hasEng && row.ep > 0;
          const rEPct = rHasEng ? Math.round(row.ed / row.ep * 100) : null;
          const rEng = rHasEng ? fmtEngPair(row.ed, row.ep) : null;
          const dateCells = dates.map(d => {
            const cell = row.cells[d];
            const tdCls = d === tomorrowStr ? 'dm-tomorrow-col' : '';
            if (!cell || !cell.total) {
              return '<td class="' + tdCls + '"><span class="dm-empty">—</span></td>';
            }
            const pct = Math.round(cell.done / cell.total * 100);
            const cls = rateTone(pct, d);
            const hasEng = isSingleProj && cell.hasEng && cell.ep > 0;
            const epct = hasEng ? Math.round(cell.ed / cell.ep * 100) : null;
            const eCls = epct != null ? rateTone(epct, d) : 'na';
            const engF = hasEng ? fmtEngPair(cell.ed, cell.ep) : null;
            const tip = row.owner + (activePrioProj ? (' · 项目 ' + activePrioProj) : '') + ' · ' + d +
              '：数量 ' + cell.done + '/' + cell.total + '（' + pct + '%）' +
              (isSingleProj ? (' | ' + engLabel + ' ' + (hasEng ? (engF.d + '/' + engF.p + engF.u + '（' + epct + '%）') : '未填写')) : '') +
              (cell.blocked ? ' / 阻' + cell.blocked : '') + ' · 点击下钻';
            if (!isSingleProj) {
              return '<td class="' + tdCls + '">' +
                '<button type="button" class="dm-cell ' + cls + '" data-prio-mcell="1" data-prio-sup="' + esc(row.owner) + '" data-prio-date="' + esc(d) + '" title="' + esc(tip) + '">' +
                  '<span class="dm-cell-frac">' + cell.done + '/' + cell.total + '</span>' +
                  '<span class="dm-cell-pct">' + pct + '%</span>' +
                  '<span class="dm-cell-bar"><i style="width:' + pct + '%"></i></span>' +
                '</button>' +
              '</td>';
            }
            const engStr = hasEng
              ? (engF.d + '/' + engF.p + '<span class="dm-a-unit">' + engF.u + '</span>')
              : ('待补录<span class="dm-a-unit">' + (isMerchant ? 'kg' : 'DI') + '</span>');
            return '<td class="' + tdCls + '">' +
              '<button type="button" class="dm-cell dual-mode ' + cls + '" data-prio-mcell="1" data-prio-sup="' + esc(row.owner) + '" data-prio-date="' + esc(d) + '" title="' + esc(tip) + '">' +
                '<div class="dm-a-row"><span class="dm-a-val">' + cell.done + '/' + cell.total + '</span><span class="dm-a-pct">' + pct + '%</span></div>' +
                '<span class="dm-cell-bar"><i style="width:' + pct + '%"></i></span>' +
                '<div class="dm-a-row dm-a-eng eng-' + eCls + '"><span class="dm-a-val">' + engStr + '</span><span class="dm-a-pct">' + (epct != null ? epct + '%' : '—') + '</span></div>' +
                '<span class="dm-eng-bar"><i style="width:' + (epct || 0) + '%;background:' + (epct != null ? toneColor(eCls) : 'var(--ink-4)') + '"></i></span>' +
              '</button>' +
            '</td>';
          }).join('');
          const undCell = row.undecomposed
            ? '<button type="button" class="prio-risk-btn err" data-prio-wk="' + esc(row.owner) + '" title="点击查看并分解未排入日计划的高优管段">' + row.undecomposed + '</button>'
            : '<span class="dm-empty">0</span>';
          const blkCell = row.blocked
            ? '<button type="button" class="prio-risk-btn err" data-prio-blk="' + esc(row.owner) + '" title="存在未关闭异常阻塞，点击下钻筛选后的异常明细">' + row.blocked + '</button>'
            : '<span class="dm-empty">0</span>';
          return '<tr>' +
            '<td class="dm-sticky-l">' +
              '<button type="button" class="dm-sup-btn" data-prio-wk-all="' + esc(row.owner) + '" title="查看 ' + esc(row.owner) + ' 的高优先级周计划明细">' +
                '<span class="dm-avatar">' + esc(row.owner.slice(0, 1)) + '</span>' +
                '<span>' + esc(row.owner) + '</span>' +
              '</button>' +
            '</td>' +
            dateCells +
            '<td>' + undCell + '</td>' +
            '<td>' + blkCell + '</td>' +
            '<td class="dm-sticky-r" title="' + esc(row.owner + ' 合计：总计 ' + row.done + '/' + row.total + '（' + rate + '%） · 日期列已排 ' + row.schedDone + '/' + row.schedTotal + (row.undecomposed ? (' · 未分解 ' + row.undecomposed) : '')) + '">' +
              '<div class="dm-sum-main">' + row.done + ' / ' + row.total + ' <span style="color:' + toneColor(row.hasPending ? (rate >= 95 ? 'ok' : 'future') : (rate >= 95 ? 'ok' : (rate >= 85 ? 'warn' : 'err'))) + '">(' + rate + '%)</span></div>' +
              (isSingleProj ? ('<div class="dm-sum-eng">' + (rEng ? (rEng.d + '/' + rEng.p + ' ' + rEng.u + ' (' + rEPct + '%)') : (engLabel + '：未填写')) + '</div>') : '') +
              '<div class="dm-sum-sub">' + (row.urgent ? '<b style="color:var(--orange)">急' + row.urgent + '</b>' : (row.undecomposed ? ('含未分解 ' + row.undecomposed) : '已全分解')) + '</div>' +
            '</td>' +
          '</tr>';
        }).join('') +
        '</tbody><tfoot><tr>' +
          '<td class="dm-sticky-l">' + (activePrioProj ? esc(activePrioProj) + ' 合计' : '合计') + '</td>' +
          dates.map(d => {
            const ct = colTotals[d];
            const tdCls = d === tomorrowStr ? 'dm-tomorrow-col' : '';
            if (!ct || !ct.total) return '<td class="' + tdCls + '"><span class="dm-empty">—</span></td>';
            const pct = Math.round(ct.done / ct.total * 100);
            const col = toneColor(rateTone(pct, d));
            let engFoot = '';
            if (isSingleProj) {
              if (ct.hasEng && ct.ep > 0) {
                const ef = fmtEngPair(ct.ed, ct.ep);
                const epct = Math.round(ct.ed / ct.ep * 100);
                engFoot = '<div class="dm-sum-eng">' + ef.d + '/' + ef.p + ef.u + ' ' + epct + '%</div>';
              } else {
                engFoot = '<div class="dm-sum-eng" style="color:var(--ink-4)">—</div>';
              }
            }
            return '<td class="' + tdCls + '"><div class="dm-sum-main">' + ct.done + '/' + ct.total + ' <span style="color:' + col + '">' + pct + '%</span></div>' + engFoot + '</td>';
          }).join('') +
          '<td>' + (grandUnd ? '<b style="color:var(--red)">' + grandUnd + '</b>' : '<span class="dm-empty">0</span>') + '</td>' +
          '<td>' + (grandBlk ? '<b style="color:var(--red)">' + grandBlk + '</b>' : '<span class="dm-empty">0</span>') + '</td>' +
          (function () {
            const gPct = grandTotal ? Math.round(grandDone / grandTotal * 100) : 0;
            const gCol = grandTotal ? toneColor(grandHasPending ? (gPct >= 95 ? 'ok' : 'future') : (gPct >= 95 ? 'ok' : (gPct >= 85 ? 'warn' : 'err'))) : 'var(--ink-3)';
            const gTip = '合计完成：总计 ' + grandDone + '/' + grandTotal + '（' + (grandTotal ? (grandDone / grandTotal * 100).toFixed(1) : '0.0') + '%） · 日期列已排 ' + grandSchedDone + '/' + grandSchedTotal + (grandUnd ? (' · 未分解 ' + grandUnd) : '');
            return '<td class="dm-sticky-r" title="' + esc(gTip) + '">' +
              '<div class="dm-sum-main">' + grandDone + ' / ' + grandTotal + ' <span style="color:' + gCol + '">(' + gPct + '%)</span></div>' +
              (isSingleProj && grandHasEng && grandEP > 0 ? (function () {
                const ef = fmtEngPair(grandED, grandEP);
                return '<div class="dm-sum-eng">' + ef.d + '/' + ef.p + ' ' + ef.u + ' (' + Math.round(grandED / grandEP * 100) + '%)</div>';
              })() : '') +
              '<div class="dm-sum-sub">' + (grandUnd ? ('已排 ' + grandSchedDone + '/' + grandSchedTotal + ' · 未分解 ' + grandUnd) : ('已排 ' + grandSchedDone + '/' + grandSchedTotal)) + '</div>' +
            '</td>';
          })() +
        '</tr></tfoot></table></div>' +
        (ST.prioStage === 'undecomposed' ? '<div class="exc-foot">当前仅筛选「未分解」高优管段，尚未落到具体日期列；请点击「未分解」列数字前往周计划明细补排日计划。</div>' : '')
      : matrixBarHtml + '<div class="empty" style="padding:16px">当前筛选状态下无高优先级管段</div>';

    bodyEl.innerHTML = progHtml + funnelHtml + matrixHtml;
    const pmSel = $('planPrioMatrixProj');
    if (pmSel && !ST.boardProj) {
      pmSel.addEventListener('change', () => {
        ST.prioMatrixProj = pmSel.value;
        renderPriorityBoard();
      });
    }
    bodyEl.querySelectorAll('[data-prio-stage]').forEach(b => b.addEventListener('click', () => {
      ST.prioStage = b.dataset.prioStage;
      renderPriorityBoard();
    }));
    bodyEl.querySelectorAll('[data-prio-mcell]').forEach(b => b.addEventListener('click', () => {
      const flt = { plan_date: b.dataset.prioDate };
      if (b.dataset.prioSup && b.dataset.prioSup !== '未指派') flt.supervisor = b.dataset.prioSup;
      if (activePrioProj) flt.project_no = activePrioProj;
      drillToDetail({ filters: flt });
    }));
    bodyEl.querySelectorAll('[data-prio-wk]').forEach(b => b.addEventListener('click', () => {
      openWeekly({ cycle: ST.prioCycle, owner: b.dataset.prioWk === '未指派' ? '' : b.dataset.prioWk, status: 'missing', priority: 'high' });
    }));
    bodyEl.querySelectorAll('[data-prio-blk]').forEach(b => b.addEventListener('click', () => {
      const ow = b.dataset.prioBlk;
      const rSlot = rowMap[ow];
      const pipes = (rSlot && rSlot.blockedPipes) ? rSlot.blockedPipes : [];
      const flt = { status: ['待处理', '已延期'] };
      if (ow && ow !== '未指派') flt.solver = ow;
      if (activePrioProj) flt.project = activePrioProj;
      if (pipes.length) flt.pipe_no = pipes;
      if (typeof EXC !== 'undefined' && EXC.jumpToFilter) {
        EXC.jumpToFilter(flt, '已下钻至高优阻塞异常明细：' + ow + (pipes.length ? '（' + pipes.length + ' 个管段）' : ''));
      } else {
        jumpToExc(pipes[0] || '');
      }
    }));
    bodyEl.querySelectorAll('[data-prio-wk-all]').forEach(b => b.addEventListener('click', () => {
      openWeekly({ cycle: ST.prioCycle, owner: b.dataset.prioWkAll === '未指派' ? '' : b.dataset.prioWkAll, status: 'all', priority: 'high' });
    }));
  }

  /* ---------- 周计划明细（导入入口 + 周期/工程师/遗漏筛选） ---------- */
  function openWeekly(opts) {
    const o = opts || {};
    if (o.cycle !== undefined) ST.weeklyCycle = o.cycle || 'current';
    if (o.owner !== undefined) ST.weeklyOwner = o.owner || '';
    if (o.status !== undefined) ST.weeklyStatus = o.status || 'all';
    if (o.priority !== undefined) ST.weeklyPriority = o.priority || '';
    if (o.q !== undefined) {
      ST.weeklyQ = o.q || '';
      const qi = $('planWeeklyQ');
      if (qi) qi.value = ST.weeklyQ;
    }
    if (typeof EXC !== 'undefined' && EXC.switchPage) EXC.switchPage('plan');
    switchView('weekly');
  }

  async function loadWeeklyRows() {
    if (!ST.cloud) {
      ST.weeklyData = { rows: [], total: 0, decomposed_count: 0, missing_count: 0, cycles: [], owners: [], active_cycle: 'current' };
      ST.weeklyRows = [];
      return;
    }
    const qs = new URLSearchParams({
      q: ST.weeklyQ || '',
      cycle: ST.weeklyCycle || 'current',
      status: ST.weeklyStatus || 'all',
      owner: ST.weeklyOwner || '',
      priority: ST.weeklyPriority || '',
    });
    const seq = ++_weeklySeq;
    try {
      const j = await api('weekly_list?' + qs.toString());
      if (seq !== _weeklySeq) return;
      ST.weeklyData = j;
      ST.weeklyRows = j.rows || [];
      ST.weeklyLimit = RENDER_CHUNK;
      const alive = new Set(ST.weeklyRows.map(r => String(r.id)));
      [...ST.weeklySel].forEach(id => { if (!alive.has(id)) ST.weeklySel.delete(id); });
    } catch (e) {
      toast('加载周计划明细失败：' + e.message, true);
    }
  }

  function renderWeeklyGrid() {
    const d = ST.weeklyData || { rows: [], total: 0, decomposed_count: 0, missing_count: 0, cycles: [], owners: [] };
    // 状态胶囊
    const pillHost = $('planWeeklyStatusPills');
    if (pillHost) {
      const pills = [
        { k: 'all', n: '全部', c: d.total || 0 },
        { k: 'missing', n: '漏分解', c: d.missing_count || 0 },
        { k: 'decomposed', n: '已分解', c: d.decomposed_count || 0 },
      ];
      pillHost.innerHTML = pills.map(x =>
        '<button type="button" class="gantt-pill' + (ST.weeklyStatus === x.k ? ' active' : '') + '" data-wpill="' + x.k + '">' +
        esc(x.n) + ' <span class="pill-cnt">' + x.c + '</span></button>'
      ).join('');
      pillHost.querySelectorAll('[data-wpill]').forEach(b => b.addEventListener('click', () => {
        ST.weeklyStatus = b.dataset.wpill;
        loadWeeklyRows().then(renderWeeklyGrid);
      }));
    }
    // 周期下拉
    const cSel = $('planWeeklyCycle');
    if (cSel) {
      const cycs = d.cycles || [];
      let opts = '<option value="current">当前周期（' + esc((d.current_cycle || '').replace('~', ' ~ ')) + '）</option>';
      cycs.forEach(c => {
        const val = c.start + '~' + c.end;
        if (val !== d.current_cycle) {
          opts += '<option value="' + esc(val) + '">' + esc(c.label) + '</option>';
        }
      });
      opts += '<option value="all">全部周期</option>';
      cSel.innerHTML = opts;
      cSel.value = (ST.weeklyCycle === d.current_cycle) ? 'current' : ST.weeklyCycle;
      if (!cSel.value) cSel.value = 'current';
    }
    // 工程师下拉
    const oSel = $('planWeeklyOwner');
    if (oSel) {
      const owners = d.owners || [];
      oSel.innerHTML = '<option value="">全部工程师</option>' + owners.map(o =>
        '<option value="' + esc(o) + '">' + esc(o) + '</option>'
      ).join('');
      oSel.value = ST.weeklyOwner || '';
    }
    // 优先级下拉
    const prSel = $('planWeeklyPriority');
    if (prSel) {
      const hc = d.high_priority_count || 0;
      prSel.innerHTML = '<option value="">全部优先级</option><option value="high">仅高优先级' + (hc ? '（' + hc + '）' : '') + '</option>';
      prSel.value = ST.weeklyPriority || '';
    }
    // 当前筛选条（下钻可见，支持一键清空）
    const fBar = $('planWeeklyActiveFilters');
    if (fBar) {
      const chips = [];
      if (ST.weeklyStatus === 'missing') chips.push('<span class="af-chip">分解状态：漏分解 <button type="button" data-wclr="status">×</button></span>');
      if (ST.weeklyStatus === 'decomposed') chips.push('<span class="af-chip">分解状态：已分解 <button type="button" data-wclr="status">×</button></span>');
      if (ST.weeklyOwner) chips.push('<span class="af-chip">工程师：' + esc(ST.weeklyOwner) + ' <button type="button" data-wclr="owner">×</button></span>');
      if (ST.weeklyPriority === 'high') chips.push('<span class="af-chip">优先级：高 <button type="button" data-wclr="priority">×</button></span>');
      if (ST.weeklyQ) chips.push('<span class="af-chip">关键词：' + esc(ST.weeklyQ) + ' <button type="button" data-wclr="q">×</button></span>');
      if (chips.length) {
        fBar.style.display = 'flex';
        fBar.innerHTML = '<span style="font-size:12px;color:var(--ink-3)">当前筛选：</span>' + chips.join('') +
          '<button type="button" class="btn" style="padding:2px 8px;font-size:12px;margin-left:auto" id="planWeeklyClrAll">清除筛选</button>';
        fBar.querySelectorAll('[data-wclr]').forEach(btn => btn.addEventListener('click', () => {
          const k = btn.dataset.wclr;
          if (k === 'status') ST.weeklyStatus = 'all';
          if (k === 'owner') ST.weeklyOwner = '';
          if (k === 'priority') ST.weeklyPriority = '';
          if (k === 'q') { ST.weeklyQ = ''; const qi = $('planWeeklyQ'); if (qi) qi.value = ''; }
          loadWeeklyRows().then(renderWeeklyGrid);
        }));
        const clr = $('planWeeklyClrAll');
        if (clr) clr.addEventListener('click', () => {
          ST.weeklyStatus = 'all'; ST.weeklyOwner = ''; ST.weeklyPriority = ''; ST.weeklyQ = '';
          const qi = $('planWeeklyQ'); if (qi) qi.value = '';
          loadWeeklyRows().then(renderWeeklyGrid);
        });
      } else {
        fBar.style.display = 'none';
        fBar.innerHTML = '';
      }
    }
    // 表格
    const tbl = $('planWeeklyGrid');
    if (tbl) {
      const WCOLS = [
        { k: '_chk', n: '' },
        { k: 'seq', n: '序号' },
        { k: 'decomp_status', n: '分解状态' },
        { k: 'project_no', n: '项目号' },
        { k: 'pipe_no', n: '管段号' },
        { k: 'task_item', n: '任务项' },
        { k: 'owner', n: '工程师' },
        { k: 'plan_date', n: '计划完成时间' },
        { k: 'day_plan_date', n: '日计划日期' },
        { k: 'day_actual_date', n: '日计划完成日期' },
        { k: 'prefab_inch', n: '预制寸径' },
        { k: 'weight_kg', n: '重量KG' },
        { k: 'pipe_dia', n: '管径' },
        { k: 'block_no', n: '分段号/模块号' },
        { k: 'tray_no', n: '预制托盘号' },
        { k: 'cut_date', n: '开料日期' },
        { k: 'field_need_date', n: '外场需求日期' },
        { k: 'material', n: '材质类别' },
        { k: 'work_stage', n: '作业阶段' },
        { k: 'note', n: '备注' },
        { k: 'priority', n: '优先级' },
      ];
      const rows = ST.weeklyRows || [];
      const shownRows = rows.length > ST.weeklyLimit ? rows.slice(0, ST.weeklyLimit) : rows;
      const allChecked = rows.length > 0 && rows.every(r => ST.weeklySel.has(String(r.id)));
      const thead = '<thead><tr>' + WCOLS.map(c => {
        if (c.k === '_chk') return '<th style="width:34px;text-align:center"><input type="checkbox" id="planWeeklySelAll"' + (allChecked ? ' checked' : '') + ' title="全选当前筛选结果"></th>';
        return '<th>' + esc(c.n) + '</th>';
      }).join('') + '</tr></thead>';
      const moreRow = rows.length > shownRows.length
        ? '<tr><td colspan="' + WCOLS.length + '" style="text-align:center;padding:10px;background:var(--bg-soft,#f8fafc)"><button type="button" class="btn" data-weekly-more="1">已快速展示前 ' + shownRows.length + ' / ' + rows.length + ' 条 · 点击加载全部</button></td></tr>'
        : '';
      const tbody = '<tbody>' + (shownRows.length ? shownRows.map((r, idx) => '<tr' + (ST.weeklySel.has(String(r.id)) ? ' class="sel"' : '') + '>' + WCOLS.map(c => {
        if (c.k === '_chk') return '<td style="text-align:center"><input type="checkbox" class="weekly-pick" data-wid="' + r.id + '"' + (ST.weeklySel.has(String(r.id)) ? ' checked' : '') + '></td>';
        if (c.k === 'seq') return '<td style="text-align:center;color:var(--ink-3)">' + (idx + 1) + '</td>';
        if (c.k === 'decomp_status') {
          return '<td><span class="plan-status ' + (r.decomposed ? 'ok' : 'err') + '">' + esc(r.decomp_status) + '</span></td>';
        }
        if (c.k === 'priority') {
          return r.priority === '高'
            ? '<td style="text-align:center"><span class="prio-tag">高</span></td>'
            : '<td style="text-align:center;color:var(--ink-4)">—</td>';
        }
        const v = r[c.k];
        if (v == null || v === '') return '<td style="color:var(--ink-4)">—</td>';
        return '<td>' + esc(v) + '</td>';
      }).join('') + '</tr>').join('') + moreRow : '<tr><td colspan="' + WCOLS.length + '" class="empty">暂无符合条件的周计划明细，点击右上角「导入周计划」上传 Excel（通常由车间主管或管理员导入）</td></tr>') + '</tbody>';
      tbl.innerHTML = thead + tbody;
      if (!tbl._delegated) {
        tbl._delegated = true;
        tbl.addEventListener('change', e => {
          const t = e.target;
          const curRows = ST.weeklyRows || [];
          if (t && t.id === 'planWeeklySelAll') {
            if (t.checked) curRows.forEach(r => ST.weeklySel.add(String(r.id)));
            else curRows.forEach(r => ST.weeklySel.delete(String(r.id)));
            tbl.querySelectorAll('.weekly-pick').forEach(cb => {
              cb.checked = t.checked;
              const tr = cb.closest('tr');
              if (tr) tr.classList.toggle('sel', t.checked);
            });
            syncWeeklyBatchBtns();
            return;
          }
          if (t && t.classList && t.classList.contains('weekly-pick')) {
            const wid = String(t.dataset.wid);
            if (t.checked) ST.weeklySel.add(wid); else ST.weeklySel.delete(wid);
            const tr = t.closest('tr');
            if (tr) tr.classList.toggle('sel', t.checked);
            const sa = $('planWeeklySelAll');
            if (sa) sa.checked = curRows.length > 0 && curRows.every(r => ST.weeklySel.has(String(r.id)));
            syncWeeklyBatchBtns();
          }
        });
        tbl.addEventListener('click', e => {
          const btn = e.target && e.target.closest && e.target.closest('[data-weekly-more]');
          if (btn) { ST.weeklyLimit = Infinity; renderWeeklyGrid(); }
        });
      }
    }
    const cntEl = $('planWeeklyCount');
    if (cntEl) {
      const selTxt = ST.weeklySel.size ? (' · 已勾选 ' + ST.weeklySel.size + ' 条') : '';
      cntEl.textContent = '共 ' + (ST.weeklyRows || []).length + ' 条周计划明细（已分解 ' + (d.decomposed_count || 0) + ' / 漏分解 ' + (d.missing_count || 0) + (d.high_priority_count ? (' / 高优先级 ' + d.high_priority_count) : '') + '）' + selTxt;
    }
    syncWeeklyBatchBtns();
  }

  function syncWeeklyBatchBtns() {
    const canDel = perm('plan_delete');
    const selN = ST.weeklySel.size;
    const rows = ST.weeklyRows || [];
    const shownN = Math.min(rows.length, ST.weeklyLimit);
    const bSel = $('planBtnWeeklyDelSel');
    if (bSel) {
      bSel.textContent = selN ? ('删除所选 (' + selN + ')') : '删除所选';
      const locked = !canDel || !!bSel.dataset.permLocked;
      bSel.disabled = locked || selN === 0;
      if (!canDel || bSel.dataset.permLocked) {
        bSel.title = '无权限：需要「计划删除 (plan_delete)」权限';
      } else if (selN > shownN) {
        bSel.title = '已勾选 ' + selN + ' 条（含未展开渲染的隐藏记录）';
      } else {
        bSel.title = selN === 0 ? '请先勾选要删除的记录（表头全选可覆盖当前筛选全部结果）' : '';
      }
    }
  }

  function openWeeklyDelModal() {
    if (!ST.cloud) { toast('本地演示模式不支持删除周计划', true); return; }
    if (!perm('plan_delete')) { toast('当前账号无计划删除权限', true); return; }
    const d = ST.weeklyData || {};
    const allRows = ST.weeklyRows || [];
    const aliveMap = new Map(allRows.map(r => [String(r.id), r]));
    // 防呆：打开弹窗时再次剔除已不在当前结果集中的陈旧 ID
    [...ST.weeklySel].forEach(id => { if (!aliveMap.has(String(id))) ST.weeklySel.delete(id); });
    const count = ST.weeklySel.size;
    if (!count) { toast('请先勾选要删除的周计划明细', true); return; }

    const shownN = Math.min(allRows.length, ST.weeklyLimit);
    const allFiltered = allRows.length > 0 && count === allRows.length;
    const hasHiddenRows = count > shownN;
    const statusLabel = ST.weeklyStatus === 'missing' ? '漏分解' : (ST.weeklyStatus === 'decomposed' ? '已分解' : '全部状态');
    const cycLabel = ST.weeklyCycle === 'all'
      ? '全部周期'
      : (ST.weeklyCycle === 'current' ? ('当前周期（' + (d.current_cycle || '').replace('~', ' ~ ') + '）') : ST.weeklyCycle.replace('~', ' ~ '));
    const prioLabel = ST.weeklyPriority === 'high' ? '仅高优先级' : '全部优先级';

    // 非管理员预检：在弹窗内提前提示他人归属记录
    const mv = (typeof EXC !== 'undefined' && EXC.me && EXC.me()) || null;
    const isAdmin = !!(mv && mv.role === 'admin');
    const myName = ((mv && mv.name) || '').trim();
    let otherOwnerN = 0;
    const otherNames = {};
    if (!isAdmin) {
      ST.weeklySel.forEach(id => {
        const r = aliveMap.get(String(id));
        if (!r) return;
        const ow = String(r.owner || '').trim();
        if (!myName || ow !== myName) {
          otherOwnerN += 1;
          const lbl = ow || '（空）';
          otherNames[lbl] = (otherNames[lbl] || 0) + 1;
        }
      });
    }
    const needExtraConfirm = count > 100 || (ST.weeklyCycle === 'all' && allFiltered && !ST.weeklyQ && !ST.weeklyOwner && !ST.weeklyPriority);
    const showFilterBox = allFiltered || count > 100 || ST.weeklyCycle === 'all';

    let bodyHtml = '<div class="lead" style="margin-bottom:10px">确认永久删除勾选的 <strong style="color:var(--bad)">' + count + '</strong> 条周计划明细？</div>';
    if (hasHiddenRows) {
      bodyHtml += '<div style="background:#fff7ed;border:1px solid #fed7aa;color:#9a3412;border-radius:8px;padding:8px 12px;margin-bottom:10px;font-size:13px">提示：表格当前仅展开前 <b>' + shownN + '</b> 条，本次所选 <b>' + count + '</b> 条<b>包含未展开渲染的隐藏记录</b>。</div>';
    }
    if (otherOwnerN > 0) {
      const topOwners = Object.entries(otherNames).sort((a, b) => b[1] - a[1]).slice(0, 5).map(([k, v]) => esc(k) + '×' + v).join('、');
      bodyHtml += '<div style="background:#fef2f2;border:1px solid #fecaca;color:#991b1b;border-radius:8px;padding:8px 12px;margin-bottom:10px;font-size:13px">归属预检：其中 <b>' + otherOwnerN + '</b> 条属于其他工程师（' + topOwners + '），非管理员提交后将被服务端整批拦截，请先取消勾选或联系管理员处理。</div>';
    }
    if (showFilterBox) {
      bodyHtml +=
        '<div style="background:var(--bg-soft, #f6f8fa);border:1px solid var(--line);border-radius:8px;padding:10px 12px;margin-bottom:10px;font-size:13px;line-height:1.7">' +
          '<div style="font-weight:600;margin-bottom:4px">当前筛选范围' + (allFiltered ? '（已全选该筛选全部结果）' : '') + '</div>' +
          '<div><b>周期：</b>' + esc(cycLabel) + '</div>' +
          '<div><b>分解状态：</b>' + esc(statusLabel) + '</div>' +
          '<div><b>工程师：</b>' + esc(ST.weeklyOwner || '全部工程师') + '</div>' +
          '<div><b>优先级：</b>' + esc(prioLabel) + '</div>' +
          '<div><b>关键词：</b>' + esc(ST.weeklyQ || '无') + '</div>' +
        '</div>';
    }
    if (needExtraConfirm) {
      bodyHtml +=
        '<label style="display:flex;align-items:center;gap:8px;padding:8px 10px;border:1px solid #fca5a5;border-radius:8px;background:#fef2f2;font-size:13px;margin-bottom:10px;cursor:pointer">' +
          '<input type="checkbox" id="planWeeklyDelSafeChk"> <span>我已核对删除范围，确认永久删除上述 <b>' + count + '</b> 条周计划明细</span>' +
        '</label>';
    }
    bodyHtml += '<div class="panel-note">仅删除周计划明细记录，不会删除已分解的日计划明细；删除后自动刷新漏分解校验与重点推进看板，且不可恢复。</div>';

    $('excModalTitle').textContent = allFiltered && count > 1 ? '确认批量删除当前筛选的全部周计划明细' : '确认删除勾选的周计划明细';
    $('excModalBody').innerHTML = bodyHtml;
    $('excModalFoot').innerHTML =
      '<button class="btn" onclick="EXC.closeModal()">取消</button>' +
      '<button class="btn btn-danger" id="planWeeklyDelGo"' + (needExtraConfirm ? ' disabled' : '') + '>确认删除 ' + count + ' 条周计划</button>';
    if (needExtraConfirm) {
      const chk = $('planWeeklyDelSafeChk');
      const goBtn = $('planWeeklyDelGo');
      if (chk && goBtn) chk.onchange = () => { goBtn.disabled = !chk.checked; };
    }
    $('planWeeklyDelGo').onclick = async () => {
      const btn = $('planWeeklyDelGo');
      if (btn) { btn.disabled = true; btn.textContent = '删除中…'; }
      try {
        const res = await api('weekly_delete', { ids: [...ST.weeklySel].map(Number) });
        ST.weeklySel.clear();
        EXC.closeModal();
        await Promise.all([loadWeeklyRows(), loadWeeklyAudit(), loadPriorityBoard()]);
        renderWeeklyGrid();
        renderPriorityBoard();
        const skipMsg = res.skipped_missing ? ('（跳过 ' + res.skipped_missing + ' 条已不存在的记录）') : '';
        toast('已删除 ' + (res.deleted || 0) + ' 条周计划明细' + skipMsg);
      } catch (e) {
        toast('删除失败：' + e.message, true);
        if (btn) { btn.disabled = false; btn.textContent = '确认删除 ' + count + ' 条周计划'; }
      }
    };
    $('excMask').classList.add('active');
  }

  /* ---------- 日计划明细（类 Excel 高效交互 + 异常规范级联 + 自动转异常明细） ---------- */
  function renderStatusPills() {
    const host = $('planStatusPills'); if (!host) return;
    const base = filteredDetailExcept('_pill');
    const counts = { '全部': base.length, '已转异常': base.filter(r => !!r.exc_id).length };
    ['逾期未完', '今日到期', '计划中', '按期完成', '延期完成'].forEach(s => {
      counts[s] = base.filter(r => r.plan_status === s).length;
    });
    host.innerHTML = STATUS_LIST.map(s =>
      '<button type="button" class="gantt-pill' + (ST.statusPill === s ? ' active' : '') + '" data-pill="' + esc(s) + '">' +
      esc(s) + ' <span class="pill-cnt">' + (counts[s] || 0) + '</span></button>').join('');
    host.querySelectorAll('[data-pill]').forEach(b => b.addEventListener('click', () => {
      ST.statusPill = b.dataset.pill;
      renderGrid();
    }));
  }

  function fitGridHeight() {
    const wrap = document.querySelector('#app-plan .exc-grid-wrap'); if (!wrap) return;
    const r = wrap.getBoundingClientRect();
    if (r.height === 0 && r.top === 0) return;
    wrap.style.maxHeight = Math.max(180, window.innerHeight - r.top - 60) + 'px';
  }
  window.addEventListener('resize', fitGridHeight);

  function renderGrid() {
    renderStatusPills();
    renderActiveFilters();
    const el = $('planGrid'); if (!el) return;
    const rows = filteredDetail();
    const canEdit = perm('plan_edit');
    // 完工是「处理待办」，服务端按工程师归属裁决；非管理员在他人行上不给完成按钮，
    // 否则点了才发现 403（编辑/删除是另一类权限，不受此限）
    const mvG = (typeof EXC !== 'undefined' && EXC.me && EXC.me()) || null;
    const isAdminG = !!(mvG && mvG.role === 'admin');
    const myNameG = ((mvG && mvG.name) || '').trim();
    const canCompleteRow = r => isAdminG || (myNameG && (r.supervisor || '').trim() === myNameG);
    const fltMark = k => ST.colFilter[k] && ST.colFilter[k].size
      ? ' <span class="exc-flt on">▼</span>' : ' <span class="exc-flt">▽</span>';
    const head = '<thead><tr>' + COLS.map(c =>
      c.k === '_sel' ? '<th style="min-width:26px"><input type="checkbox" id="planSelAll" title="全选本页"></th>'
        : '<th data-k="' + c.k + '" title="点击筛选">' + esc(c.n) + (c.k === 'seq' || c.k === '_op' ? '' : fltMark(c.k)) + '</th>'
    ).join('') + '</tr></thead>';

    const shown = rows.length > ST.gridLimit ? rows.slice(0, ST.gridLimit) : rows;
    const moreTr = rows.length > shown.length
      ? '<tr><td colspan="' + COLS.length + '" style="text-align:center;padding:10px;background:var(--bg-soft,#f8fafc)"><button type="button" class="btn" data-plan-more="1">已快速展示前 ' + shown.length + ' / ' + rows.length + ' 条 · 点击加载全部</button></td></tr>'
      : '';
    const body = '<tbody>' + (shown.length ? shown.map(r => '<tr data-id="' + esc(r.id) + '">' +
      COLS.map(c => {
        if (c.k === '_sel') return '<td class="ro"><input type="checkbox" class="plan-pick" data-id="' + esc(r.id) + '"' + (ST.sel.has(String(r.id)) ? ' checked' : '') + '></td>';
        if (c.k === 'plan_status') return '<td class="ro">' + statusTag(r.plan_status) + '</td>';
        if (c.k === 'delay_days') return '<td class="ro">' + delayTag(r) + '</td>';
        if (c.k === 'exc_id') {
          if (r.exc_id) return '<td class="ro"><button class="plan-exc-link" data-jump-exc="' + esc(r.pipe_no) + '" title="点击跳转到异常明细查看">已转异常 #' + esc(r.exc_id) + '</button></td>';
          if (r.cat1 || r.cat2 || r.descr) return '<td class="ro"><span class="plan-pending-exc" title="补齐异常大类、小类、描述后自动转入异常明细">待补齐</span></td>';
          return '<td class="ro" style="color:var(--ink-4)">—</td>';
        }
        if (c.k === '_op') {
          if (!canEdit) return '<td class="ro"><span class="ro-tag">只读</span></td>';
          return '<td class="ro">' +
            (!r.actual_date ? (canCompleteRow(r)
              ? '<button class="btn btn-primary" data-act="done" style="padding:2px 7px;margin-right:4px" title="标记今日完工">完工</button>'
              : '<button class="btn" disabled style="padding:2px 7px;margin-right:4px" title="该计划工程师是「' +
                esc(r.supervisor || '空') + '」，不是你；由本人处理或管理员代处理">他人待办</button>') : '') +
            '<button class="btn" data-act="edit" style="padding:2px 7px">编辑</button></td>';
        }
        if (c.ro) return '<td class="ro">' + esc(r[c.k]) + '</td>';
        const fname = K2F[c.k] || '';
        return '<td data-k="' + c.k + '" data-f="' + esc(fname) + '" title="' + (canEdit ? '双击编辑' : '') + '">' + esc(r[c.k]) + '</td>';
      }).join('') + '</tr>').join('') + moreTr : '<tr><td colspan="' + COLS.length + '" class="empty">暂无日计划明细，点击「＋ 新增计划」或「导入 Excel」开始</td></tr>') + '</tbody>';

    el.innerHTML = head + body;
    $('planCount').textContent = '共 ' + rows.length + ' 条计划' +
      (ST.cloud ? ' · 异常大类/小类/描述与异常管理规则一致，填齐后自动转入异常明细' : ' · 本地演示需带后端应用');
    bindGrid();
    fitGridHeight();
    updateButtons();
  }

  function syncPlanSelAll() {
    const el = $('planGrid'), box = $('planSelAll');
    if (!el || !box) return;
    const rows = filteredDetail();
    box.checked = rows.length > 0 && rows.every(r => ST.sel.has(String(r.id)));
    box.indeterminate = !box.checked && rows.some(r => ST.sel.has(String(r.id)));
  }

  function bindGrid() {
    const el = $('planGrid'); if (!el) return;
    syncPlanSelAll();
    if (el._delegated) return;
    el._delegated = true;
    el.addEventListener('click', e => {
      const more = e.target.closest('[data-plan-more]');
      if (more) { ST.gridLimit = Infinity; renderGrid(); return; }
      const jmp = e.target.closest('[data-jump-exc]');
      if (jmp) { jumpToExc(jmp.dataset.jumpExc); return; }
      const actBtn = e.target.closest('button[data-act]');
      if (actBtn) {
        const id = actBtn.closest('tr').dataset.id;
        if (actBtn.dataset.act === 'edit') openForm(ST.rows.find(r => String(r.id) === id), true);
        else if (actBtn.dataset.act === 'done') quickComplete([Number(id)]);
        return;
      }
      const th = e.target.closest('th[data-k]');
      if (th) {
        if (e.target.closest('.exc-flt-panel')) return;
        const k = th.dataset.k;
        if (k === 'seq' || k === '_op') return;
        openColFilter(th, k);
        return;
      }
      const td = e.target.closest('tbody td[data-k]');
      if (td) {
        if (ST.selCell) ST.selCell.classList.remove('sel');
        td.classList.add('sel'); ST.selCell = td;
      }
    });
    el.addEventListener('dblclick', e => {
      const td = e.target.closest('tbody td[data-k]');
      if (td) beginEdit(td);
    });
    el.addEventListener('change', e => {
      const t = e.target;
      if (t && t.id === 'planSelAll') {
        const allRows = filteredDetail();
        allRows.forEach(r => { const id = String(r.id); t.checked ? ST.sel.add(id) : ST.sel.delete(id); });
        el.querySelectorAll('input.plan-pick').forEach(cb => { cb.checked = t.checked; });
        updateButtons(); syncPlanSelAll();
        return;
      }
      if (t && t.classList && t.classList.contains('plan-pick')) {
        const tr = t.closest('tr'), id = tr.dataset.id;
        t.checked ? ST.sel.add(id) : ST.sel.delete(id);
        updateButtons(); syncPlanSelAll();
      }
    });
  }

  function openColFilter(th, k) {
    const col = COLS.find(c => c.k === k);
    const label = col ? col.n : k;
    let panel = $('planFltPanel');
    if (!panel) {
      panel = document.createElement('div');
      panel.id = 'planFltPanel';
      panel.className = 'exc-flt-panel';
      document.body.appendChild(panel);
    }
    if (panel._hide) panel._hide();
    const baseRows = filteredDetailExcept(k);
    const vals = [...new Set(baseRows.map(r => String(r[k] == null ? '' : r[k])))].sort((a, b) => a.localeCompare(b, 'zh'));
    const cur = ST.colFilter[k];
    const disp = v => v === '' ? '(空白)' : v;
    const listHtml = vals.length
      ? vals.map(v => '<label><input type="checkbox" value="' + esc(v) + '"' + (!cur || cur.has(v) ? ' checked' : '') + '> ' + esc(disp(v)) + '</label>').join('')
      : '<div style="padding:8px 0;color:var(--ink-4);text-align:center">当前筛选条件下无可选值</div>';
    panel.innerHTML = '<div class="flt-title">筛选：' + esc(label) + '（' + vals.length + '）</div>' +
      '<div class="flt-ops"><button class="btn" data-op="all">全选</button><button class="btn" data-op="none">清空</button></div>' +
      '<div class="flt-list">' + listHtml + '</div>' +
      '<div class="flt-foot"><button class="btn btn-primary" data-op="ok">确定</button><button class="btn" data-op="clear">清除筛选</button></div>';
    const rect = th.getBoundingClientRect();
    panel.style.display = 'block';
    const pw = 232, ph = Math.min(panel.offsetHeight, 320);
    panel.style.left = Math.min(rect.left, window.innerWidth - pw - 8) + 'px';
    panel.style.top = (rect.bottom + 4 + window.scrollY <= window.innerHeight + window.scrollY - ph
      ? rect.bottom + 4 : rect.top - ph - 4) + window.scrollY + 'px';
    const boxes = [...panel.querySelectorAll('.flt-list input')];
    panel.onclick = e => {
      const op = e.target.dataset && e.target.dataset.op;
      if (op === 'all') return boxes.forEach(b => b.checked = true);
      if (op === 'none') return boxes.forEach(b => b.checked = false);
      if (op === 'ok') {
        const picked = boxes.filter(b => b.checked).map(b => b.value);
        if (!vals.length || picked.length === vals.length || !picked.length) delete ST.colFilter[k];
        else ST.colFilter[k] = new Set(picked);
        hide(); renderGrid();
      } else if (op === 'clear') {
        delete ST.colFilter[k]; hide(); renderGrid();
      }
    };
    setTimeout(() => document.addEventListener('click', outside), 0);
    function outside(e) { if (!panel.contains(e.target) && !th.contains(e.target)) hide(); }
    function hide() { panel.style.display = 'none'; document.removeEventListener('click', outside); }
    panel._hide = hide;
  }

  function beginEdit(td) {
    if (!perm('plan_edit')) return;
    const f = td.dataset.f, k = td.dataset.k;
    const id = td.closest('tr').dataset.id;
    const row = ST.rows.find(r => String(r.id) === id);
    const old = td.textContent;
    if (k === 'project_no' && ST.meta.project_rules_enabled && (ST.meta.project_rules || []).length) {
      const opts = ST.meta.project_rules.slice();
      if (old && opts.indexOf(old) < 0) opts.push(old);
      td.innerHTML = '<select>' + opts.map(o => '<option value="' + esc(o) + '"' + (o === old ? ' selected' : '') + '>' + esc(o) + '</option>').join('') + '</select>';
    } else if (k === 'cat1') {
      const opts = [''].concat(ST.meta.cats || []);
      td.innerHTML = '<select>' + opts.map(o => '<option value="' + esc(o) + '"' + (o === old ? ' selected' : '') + '>' + esc(o || '（无异常）') + '</option>').join('') + '</select>';
    } else if (k === 'cat2' && ST.meta.rules_enabled && row && row.cat1 && (ST.meta.rules_map[row.cat1] || []).length) {
      const opts = [''].concat(ST.meta.rules_map[row.cat1]);
      td.innerHTML = '<select>' + opts.map(o => '<option value="' + esc(o) + '"' + (o === old ? ' selected' : '') + '>' + esc(o || '（空）') + '</option>').join('') + '</select>';
    } else if (k === 'plan_date' || k === 'actual_date') {
      td.innerHTML = '<input type="date" value="' + esc(old) + '">';
    } else {
      td.innerHTML = '<input value="' + esc(old) + '">';
    }
    const inp = td.firstChild; inp.focus();
    const done = async () => {
      const v = inp.value.trim();
      if (v !== old) {
        try {
          const j = await api('update', { id: Number(id), patch: { [f]: v }, inline: true });
          await Promise.all([loadRows(), loadWeeklyAudit(), loadPriorityBoard()]);
          if (j.exc_sync === 'created') toast('已保存 ' + f + '，并自动转入异常明细 #' + j.row.exc_id);
          else if (j.exc_sync === 'updated') toast('已保存 ' + f + '，并同步更新异常明细 #' + j.row.exc_id);
          else toast('已保存 ' + f);
        } catch (e) { toast('保存失败：' + e.message, true); }
      }
      renderGrid();
    };
    inp.addEventListener('blur', done, { once: true });
    inp.addEventListener('keydown', e => {
      if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); inp.blur(); }
      if (e.key === 'Escape') renderGrid();
    });
  }

  function updateButtons() {
    ['planBtnComplete', 'planBtnDel'].forEach(id => {
      const b = $(id); if (b) b.disabled = ST.sel.size === 0 || !!b.dataset.permLocked;
    });
  }

  async function quickComplete(ids) {
    if (!ids.length) return;
    // 归属：非管理员选中了他人计划时，先在本地剔除并如实告知，不让整批被服务端 403 掉
    const mv = (typeof EXC !== 'undefined' && EXC.me && EXC.me()) || null;
    const isAdmin = !!(mv && mv.role === 'admin');
    const myName = ((mv && mv.name) || '').trim();
    let skipped = 0;
    if (!isAdmin) {
      ids = ids.filter(id => {
        const r = (ST.rows || []).find(x => String(x.id) === String(id));
        const own = !!r && myName && (r.supervisor || '').trim() === myName;
        if (!own) skipped++;
        return own;
      });
      if (!ids.length) {
        toast('选中的都不是你的待办：需工程师本人处理，或由管理员代处理', true);
        return;
      }
    }
    try {
      const j = await api('complete', { ids: ids, actual_date: todayStr() });
      ST.sel.clear();
      await Promise.all([loadRows(), loadWeeklyAudit(), loadPriorityBoard()]);
      if (ST.view === 'board') renderBoard();
      else renderGrid();
      toast('已标记 ' + j.completed + ' 条今日完工（' + j.actual_date + '）' +
        (skipped ? '，跳过 ' + skipped + ' 条他人待办' : ''));
    } catch (e) { toast('操作失败：' + e.message, true); }
  }

  function jumpToExc(pipeNo) {
    if (typeof EXC !== 'undefined' && EXC.jumpToPipe) {
      EXC.jumpToPipe(pipeNo);
    } else if (typeof EXC !== 'undefined') {
      EXC.switchPage('exception');
      EXC.switchExcView('detail');
    }
  }

  /* ---------- 弹窗：新增 / 编辑（支持异常大类→异常小类规范级联） ---------- */
  function openForm(rec, edit) {
    $('excModalTitle').textContent = edit ? '编辑日计划' : '新增日计划';
    const vOf = k => rec ? (rec[F2K[k]] || '') : (k === '计划完成日期' ? todayStr() : '');
    const cat1Opts = [''].concat(ST.meta.cats || []);
    const buildCat2Control = (c1, curVal) => {
      const allowed = ST.meta.rules_enabled && c1 ? (ST.meta.rules_map[c1] || []) : [];
      if (allowed.length) {
        const list = [''].concat(allowed);
        if (curVal && list.indexOf(curVal) < 0) list.push(curVal);
        return '<select data-f="异常小类" id="planFormCat2">' +
          list.map(o => '<option value="' + esc(o) + '"' + (o === curVal ? ' selected' : '') + '>' + esc(o || '（请选择小类）') + '</option>').join('') + '</select>';
      }
      return '<input data-f="异常小类" id="planFormCat2" value="' + esc(curVal) + '" placeholder="与异常管理小类口径一致">';
    };
    const curC1 = vOf('异常大类'), curC2 = vOf('异常小类'), curProj = vOf('项目号');
    const buildProjControl = val => {
      const allowed = ST.meta.project_rules_enabled ? (ST.meta.project_rules || []) : [];
      if (allowed.length) {
        const list = [''].concat(allowed);
        if (val && list.indexOf(val) < 0) list.push(val);
        return '<select data-f="项目号">' +
          list.map(o => '<option value="' + esc(o) + '"' + (o === val ? ' selected' : '') + '>' + esc(o || '（请选择项目号）') + '</option>').join('') + '</select>';
      }
      return '<input data-f="项目号" value="' + esc(val) + '" placeholder="如 F502">';
    };
    $('excModalBody').innerHTML =
      '<label>项目号 *' + buildProjControl(curProj) + '</label>' +
      '<label>管段号 *<input data-f="管段号" value="' + esc(vOf('管段号')) + '" placeholder="如 E201-01"></label>' +
      '<label>计划完成日期 *<input data-f="计划完成日期" type="date" value="' + esc(vOf('计划完成日期')) + '"></label>' +
      '<label>实际完成日期<input data-f="实际完成日期" type="date" value="' + esc(vOf('实际完成日期')) + '"></label>' +
      '<label>工程师 *<input data-f="主管" value="' + esc(vOf('主管')) + '" placeholder="责任工程师姓名"></label>' +
      '<label>异常大类<select data-f="异常大类" id="planFormCat1">' +
        cat1Opts.map(o => '<option value="' + esc(o) + '"' + (o === curC1 ? ' selected' : '') + '>' + esc(o || '（无异常）') + '</option>').join('') +
      '</select></label>' +
      '<label>异常小类<span id="planFormCat2Wrap">' + buildCat2Control(curC1, curC2) + '</span></label>' +
      '<label class="full">异常描述<textarea data-f="异常描述" placeholder="填写异常大类、小类、描述后，保存将自动转入同站「异常明细」管理">' + esc(vOf('异常描述')) + '</textarea></label>' +
      '<div class="exc-form-note">项目号与异常大类/小类/描述遵循「填写设置」的统一约束规则。三项填齐保存后，系统将自动转入（或同步更新）同站「异常明细」中闭环跟踪。</div>';

    const c1El = $('planFormCat1');
    if (c1El) c1El.addEventListener('change', () => {
      const wrap = $('planFormCat2Wrap');
      if (wrap) wrap.innerHTML = buildCat2Control(c1El.value, '');
    });

    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button>' +
      '<button class="btn btn-primary" id="planSaveBtn">' + (edit ? '保存' : '新增') + '</button>';
    $('planSaveBtn').onclick = async () => {
      const rec2 = {};
      $('excModalBody').querySelectorAll('[data-f]').forEach(x => rec2[x.dataset.f] = x.value.trim());
      const miss = REQUIRED.filter(k => !rec2[k]);
      if (miss.length) { toast('缺少必填：' + miss.join('、'), true); return; }
      try {
        const j = await api(edit ? 'update' : 'create', edit ? { id: rec.id, patch: rec2, inline: false } : { rec: rec2 });
        EXC.closeModal();
        await Promise.all([loadRows(), loadWeeklyAudit(), loadPriorityBoard()]);
        renderGrid();
        if (ST.view === 'board') renderBoard();
        if (j.exc_sync === 'created') toast((edit ? '已保存' : '已新增') + '，并自动转入异常明细 #' + j.row.exc_id);
        else if (j.exc_sync === 'updated') toast((edit ? '已保存' : '已新增') + '，并同步更新异常明细 #' + j.row.exc_id);
        else toast(edit ? '已保存' : '已新增计划');
      } catch (e) { toast('操作失败：' + e.message, true); }
    };
    $('excMask').classList.add('active');
  }

  /* ---------- 导入 Excel / 粘贴导入 / 报错详表 ---------- */
  function showImportResult(j) {
    ST.report = j.report || null;
    const fails = j.failed || [];
    let html = '<div>新增 <b>' + (j.added || 0) + '</b> 行；更新 <b>' + (j.updated || 0) + '</b> 行；' + ((j.skipped || 0) ? ('跳过他人未改动 <b>' + j.skipped + '</b> 行；') : '') + '自动转入异常 <b>' + (j.synced_exc || 0) + '</b> 条；失败 <b>' + fails.length + '</b> 行。</div>';
    if (fails.length) {
      html += '<div class="exc-fail-list">' + fails.map(f =>
        '<div>第 ' + f.row + ' 行 ' + esc(f.pipe_no || '') + '：' + esc((f.errs || []).join('、')) + '</div>').join('') + '</div>';
    }
    if (ST.report && (ST.report.rows || []).length) {
      html += '<div class="exc-report-bar"><button class="btn" id="planReportBtn">导出报错详表</button></div>';
    }
    $('excFail').innerHTML = html;
    const btn = $('planReportBtn');
    if (btn) btn.onclick = downloadReport;
    toast('导入完成' + ((j.synced_exc || 0) ? ('，自动转异常 ' + j.synced_exc + ' 条') : ''));
  }

  async function downloadReport() {
    if (!ST.report) { toast('暂无报错详表', true); return; }
    try {
      const r = await fetch('/api/plan/report_xlsx', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ report: ST.report })
      });
      if (!r.ok) { const j = await r.json().catch(() => ({})); throw new Error(j.error || ('HTTP ' + r.status)); }
      const blob = await r.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a'); a.href = url; a.download = '计划导入报错详表.xlsx'; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast('已导出报错详表');
    } catch (e) { toast('导出失败：' + e.message, true); }
  }

  function openUpload() {
    $('excModalTitle').textContent = '导入计划 Excel';
    $('excModalBody').innerHTML =
      '<div class="lead" style="margin-bottom:10px">先点「下载导入模板」，按 8 列标准表头填好后上传。异常大类/小类/描述填齐的行将自动转入同站「异常明细」。</div>' +
      '<label class="full">选择 xlsx 文件<input type="file" id="planFile" accept=".xlsx"></label><div class="exc-fail" id="excFail"></div>';
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="planUploadGo">上传并导入</button>';
    $('planUploadGo').onclick = async () => {
      const f = $('planFile').files[0];
      if (!f) { toast('请先选择 xlsx 文件', true); return; }
      $('excFail').innerHTML = '<div>正在解析并导入…</div>';
      const fd = new FormData(); fd.append('file', f);
      try {
        const r = await fetch('/api/plan/import_xlsx', { method: 'POST', body: fd });
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
        await Promise.all([loadRows(), loadWeeklyAudit(), loadPriorityBoard()]); renderGrid(); renderBoard();
        showImportResult(j);
      } catch (e) {
        $('excFail').innerHTML = '<div class="exc-fail-list">导入失败：' + esc(e.message) + '</div>';
        toast('导入失败', true);
      }
    };
    $('excMask').classList.add('active');
  }

  function openWeeklyUpload() {
    $('excModalTitle').textContent = '导入车间周滚动计划 Excel';
    $('excModalBody').innerHTML =
      '<div class="lead" style="margin-bottom:10px">支持标准 19 列周滚动计划表头（含「备注」列后的「优先级」列，重点推进管段填「高」），自动兼容 Excel 日期序列号。导入后自动匹配单项目寸径/重量、更新高优先级重点推进看板，并触发本周期日计划分解遗漏校验。</div>' +
      '<label class="full">选择周计划 xlsx 文件<input type="file" id="planWeeklyFile" accept=".xlsx"></label><div class="exc-fail" id="excFail"></div>';
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="planWeeklyUploadGo">上传并校验</button>';
    $('planWeeklyUploadGo').onclick = async () => {
      const f = $('planWeeklyFile').files[0];
      if (!f) { toast('请先选择周计划 xlsx 文件', true); return; }
      $('excFail').innerHTML = '<div>正在解析导入并执行日计划分解校验…</div>';
      const fd = new FormData(); fd.append('file', f);
      try {
        const r = await fetch('/api/plan/weekly_import_xlsx', { method: 'POST', body: fd });
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
        await Promise.all([loadRows(), loadWeeklyAudit(), loadWeeklyRows(), loadPriorityBoard()]);
        renderGrid(); renderBoard(); renderWeeklyGrid();
        const cycText = (j.cycles || []).map(c => c.start + '~' + c.end).join('、') || '无';
        const aud = j.audit || {};
        $('excFail').innerHTML =
          '<div>导入完成：新增 <b>' + (j.added || 0) + '</b> 条，更新 <b>' + (j.updated || 0) + '</b> 条，其中高优先级 <b style="color:var(--red)">' + (j.high_priority_count || 0) + '</b> 条，失败 <b>' + (j.failed_count || 0) + '</b> 条。</div>' +
          '<div style="margin-top:4px;color:var(--ink-2)">覆盖周期：' + esc(cycText) + ' · 缺寸径 ' + (j.missing_inch || 0) + ' 行 · 缺重量 ' + (j.missing_weight || 0) + ' 行</div>' +
          '<div style="margin-top:4px">本周期校验（' + esc(aud.cycle_start || '') + ' ~ ' + esc(aud.cycle_end || '') + '）：应分解 <b>' + (aud.total_weekly || 0) + '</b> 条，漏分解 <b style="color:var(--red)">' + (aud.total_missing || 0) + '</b> 条。</div>';
        toast('周计划导入成功，已完成日计划分解校验');
      } catch (e) {
        $('excFail').innerHTML = '<div class="exc-fail-list">导入失败：' + esc(e.message) + '</div>';
        toast('周计划导入失败', true);
      }
    };
    $('excMask').classList.add('active');
  }

  async function openWeeklyExport() {
    if (!ST.cloud) { toast('本地演示模式不支持导出', true); return; }
    if (!ST.weeklyData) await loadWeeklyRows();
    const d = ST.weeklyData || { cycles: [], current_cycle: '' };
    const cycs = d.cycles || [];
    let opts = '<option value="current">当前周期（' + esc((d.current_cycle || '').replace('~', ' ~ ')) + '）</option>';
    cycs.forEach(c => {
      const val = c.start + '~' + c.end;
      if (val !== d.current_cycle) {
        opts += '<option value="' + esc(val) + '">' + esc(c.label) + '</option>';
      }
    });
    opts += '<option value="all">全部周期</option>';
    const curSel = (ST.weeklyCycle === d.current_cycle) ? 'current' : (ST.weeklyCycle || 'current');
    const hasExtraFilter = !!(ST.weeklyOwner || ST.weeklyPriority || ST.weeklyQ || (ST.weeklyStatus && ST.weeklyStatus !== 'all'));
    const extraDesc = [];
    if (ST.weeklyStatus === 'missing') extraDesc.push('漏分解');
    else if (ST.weeklyStatus === 'decomposed') extraDesc.push('已分解');
    if (ST.weeklyOwner) extraDesc.push('工程师：' + ST.weeklyOwner);
    if (ST.weeklyPriority === 'high') extraDesc.push('仅高优先级');
    if (ST.weeklyQ) extraDesc.push('关键词：' + ST.weeklyQ);

    $('excModalTitle').textContent = '导出周计划明细 Excel';
    $('excModalBody').innerHTML =
      '<div class="lead" style="margin-bottom:10px">选择要导出的周计划周期（含分解状态、日计划日期与日计划完成日期）。</div>' +
      '<label class="full">导出周期<select id="planWeeklyExportCycle">' + opts + '</select></label>' +
      (hasExtraFilter
        ? '<label class="full" style="flex-direction:row;align-items:center;gap:8px;margin-top:6px"><input type="checkbox" id="planWeeklyExportKeepFilter" style="width:auto"><span>同时应用当前筛选条件（' + esc(extraDesc.join(' · ')) + '）</span></label>'
        : '');
    const selEl = $('planWeeklyExportCycle');
    if (selEl) {
      selEl.value = curSel;
      if (!selEl.value) selEl.value = 'current';
    }
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="planWeeklyExportGo">确认导出</button>';
    $('planWeeklyExportGo').onclick = () => {
      const cyc = (selEl && selEl.value) || 'current';
      const keep = !!($('planWeeklyExportKeepFilter') && $('planWeeklyExportKeepFilter').checked);
      const qs = new URLSearchParams({ cycle: cyc });
      if (keep) {
        if (ST.weeklyStatus && ST.weeklyStatus !== 'all') qs.set('status', ST.weeklyStatus);
        if (ST.weeklyOwner) qs.set('owner', ST.weeklyOwner);
        if (ST.weeklyPriority) qs.set('priority', ST.weeklyPriority);
        if (ST.weeklyQ) qs.set('q', ST.weeklyQ);
      }
      const a = document.createElement('a');
      a.href = '/api/plan/weekly_export?' + qs.toString();
      a.click();
      EXC.closeModal();
      toast('正在导出周计划明细…');
    };
    $('excMask').classList.add('active');
  }

  function openImport() {
    $('excModalTitle').textContent = '粘贴 Excel 批量导入计划';
    $('excModalBody').innerHTML =
      '<div class="lead" style="margin-bottom:8px">从 Excel 复制含表头的区域粘贴到下方（制表符分隔）。表头支持：项目号、管段号、计划完成日期、实际完成日期、工程师、异常大类、异常小类、异常描述。</div>' +
      '<div class="panel-note" style="margin-bottom:8px">同一「管段号 + 工程师 + 计划完成日期」重复导入会更新该行其他列（空单元格保留原值）；计划完成日期不同时管段号可重复；非管理员仅可新增/更新工程师为本人的计划，未改动的他人行自动跳过。</div>' +
      '<label class="full">粘贴区域<textarea id="planPaste" style="min-height:180px"></textarea></label><div class="exc-fail" id="excFail"></div>';
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="planImportGo">导入</button>';
    $('planImportGo').onclick = async () => {
      const txt = $('planPaste').value.replace(/\r/g, '').trim();
      if (!txt) { toast('请先粘贴数据', true); return; }
      const lines = txt.split('\n').filter(Boolean).map(l => l.split('\t'));
      const head = lines.shift().map(x => x.trim());
      const rows = lines.map(l => head.map((_, i) => (l[i] || '').trim()));
      const recs = rows.map(cells => { const o = {}; head.forEach((h, i) => { const nk = (h === '工程师' || h === '责任人') ? '主管' : h; if (F2K[nk]) o[nk] = cells[i]; }); return o; });
      try {
        const j = await api('import', { recs, head, rows });
        await Promise.all([loadRows(), loadWeeklyAudit(), loadPriorityBoard()]); renderGrid(); renderBoard();
        showImportResult(j);
      } catch (e) { toast('导入失败：' + e.message, true); }
    };
    $('excMask').classList.add('active');
  }

  function bind() {
    const on = (id, fn) => { const e = $(id); if (e) e.addEventListener('click', fn); };
    document.querySelectorAll('.tree-l2[data-owner="plan"] .nav-item').forEach(a => a.addEventListener('click', () => {
      if (typeof EXC !== 'undefined') EXC.switchPage('plan');
      switchView(a.dataset.planView);
    }));
    on('planBtnNew', () => openForm(null, false));
    on('planBtnUpload', openUpload);
    on('planBtnWeeklyUpload', openWeeklyUpload);
    on('planBtnWeeklyExport', openWeeklyExport);
    on('planBtnWeeklyDelSel', () => openWeeklyDelModal());
    on('planBtnImport', openImport);
    on('planBtnComplete', () => quickComplete([...ST.sel].map(Number)));
    on('planBtnDel', async () => {
      if (!confirm('确认删除选中的 ' + ST.sel.size + ' 条计划记录？删除后不可恢复。')) return;
      try {
        await api('delete', { ids: [...ST.sel].map(Number) });
        ST.sel.clear();
        await Promise.all([loadRows(), loadWeeklyAudit(), loadPriorityBoard()]); renderGrid(); renderBoard();
        toast('已删除');
      } catch (e) { toast('删除失败：' + e.message, true); }
    });
    const dl = (path, name) => { const a = document.createElement('a'); a.href = '/api/plan/' + path; a.download = name; a.click(); };
    on('planBtnExport', () => dl('export', '日计划明细.xlsx'));
    on('planBtnTemplate', () => dl('template', '日计划明细导入模板.xlsx'));
    on('planBtnWeeklyTemplate', () => dl('weekly_template', '周计划明细导入模板.xlsx'));
    on('planBtnPrioWeekly', () => openWeekly({
      cycle: ST.prioCycle || 'current',
      priority: 'high',
      owner: ST.boardSup || ST.prioOwner || '',
      status: 'all',
    }));

    const q = $('planQ');
    if (q) {
      q.addEventListener('input', debounce(() => loadRows().then(() => { renderGrid(); }), 180));
      q.addEventListener('keydown', e => { if (e.key === 'Escape') { q.value = ''; loadRows().then(renderGrid); } });
    }
    const pSel = $('planFilterProj'), sSel = $('planFilterSup'), mpSel = $('planMatrixProj'), mcSel = $('planMatrixCycle');
    if (pSel) pSel.addEventListener('change', () => { ST.boardProj = pSel.value; renderBoard(); });
    if (sSel) sSel.addEventListener('change', () => { ST.boardSup = sSel.value; renderBoard(); });
    if (mpSel) mpSel.addEventListener('change', () => { ST.matrixProj = mpSel.value; renderBoard(); });
    if (mcSel) mcSel.addEventListener('change', () => {
      ST.matrixCycle = mcSel.value || 'current';
      // 主矩阵切换周期时默认联动高优先级看板
      ST.prioCycle = ST.matrixCycle;
      ST.prioStage = 'all';
      ST.prioOwner = '';
      Promise.all([loadWeeklyAudit(), loadPriorityBoard()]).then(() => renderBoard());
    });
    const wq = $('planWeeklyQ');
    if (wq) {
      wq.addEventListener('input', debounce(() => { ST.weeklyQ = wq.value.trim(); loadWeeklyRows().then(renderWeeklyGrid); }, 180));
      wq.addEventListener('keydown', e => { if (e.key === 'Escape') { wq.value = ''; ST.weeklyQ = ''; loadWeeklyRows().then(renderWeeklyGrid); } });
    }
    const wcSel = $('planWeeklyCycle');
    if (wcSel) wcSel.addEventListener('change', () => { ST.weeklyCycle = wcSel.value; loadWeeklyRows().then(renderWeeklyGrid); });
    const woSel = $('planWeeklyOwner');
    if (woSel) woSel.addEventListener('change', () => { ST.weeklyOwner = woSel.value; loadWeeklyRows().then(renderWeeklyGrid); });
    const wprSel = $('planWeeklyPriority');
    if (wprSel) wprSel.addEventListener('change', () => { ST.weeklyPriority = wprSel.value; loadWeeklyRows().then(renderWeeklyGrid); });
    const pcSel = $('planPrioCycle');
    if (pcSel) pcSel.addEventListener('change', () => { ST.prioCycle = pcSel.value; ST.prioStage = 'all'; ST.prioOwner = ''; loadPriorityBoard().then(renderPriorityBoard); });
    const rTabs = $('planRangeTabs');
    if (rTabs) rTabs.querySelectorAll('.seg-tab').forEach(b => b.addEventListener('click', () => {
      ST.boardDays = Number(b.dataset.days) || 7;
      renderBoard();
    }));
    const supScopeSel = $('planSupScope');
    if (supScopeSel) supScopeSel.addEventListener('change', () => {
      ST.supScope = supScopeSel.value || 'cycle';
      renderBoard();
    });
    const supSortTabs = $('planSupSort');
    if (supSortTabs) supSortTabs.querySelectorAll('.seg-tab').forEach(b => b.addEventListener('click', () => {
      ST.supSort = b.dataset.supSort || 'rate';
      renderBoard();
    }));
  }

  return { bind, init, reloadMeta, switchView, applyPerm, renderBoard, renderGrid, openWeekly };
})();

window.PLAN = PLAN;
document.addEventListener('DOMContentLoaded', function () {
  PLAN.bind();
});
