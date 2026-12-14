/* ---------- 计划管理页：2 级（计划看板 + 计划明细）----------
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
  const COLS = [
    { k: '_sel', n: '', ro: true },
    { k: 'seq', n: '序号', ro: true },
    { k: 'project_no', n: '项目号' },
    { k: 'pipe_no', n: '管段号' },
    { k: 'plan_date', n: '计划完成日期', type: 'date' },
    { k: 'actual_date', n: '实际完成日期', type: 'date' },
    { k: 'supervisor', n: '主管' },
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
    meta: { fields: Object.keys(F2K), required: REQUIRED, cats: [], rules_enabled: false, rules_map: {} },
    sel: new Set(),
    selCell: null,
    view: 'board',
    cloud: false,
    statusPill: '全部',
    boardProj: '',
    boardSup: '',
    boardDays: 7,
    colFilter: {},
    report: null,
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
    const titles = { board: '计划看板', detail: '计划明细' };
    const title = titles[ST.view] || ST.view;
    const t = $('planViewTitle');
    if (t) t.textContent = title;
    const cr = $('planCrumb');
    if (cr) cr.textContent = '计划管理 / ' + title;
    const bf = $('planBoardFilters');
    if (bf) bf.style.display = ST.view === 'board' ? 'flex' : 'none';
    if (ST.view === 'board') renderBoard();
    if (ST.view === 'detail') renderGrid();
  }

  function applyPerm() {
    const canEdit = perm('plan_edit');
    const canDel = perm('plan_delete');
    ['planBtnNew', 'planBtnUpload', 'planBtnImport', 'planBtnComplete'].forEach(id => {
      const b = $(id);
      if (b) b.style.display = canEdit ? '' : 'none';
    });
    const del = $('planBtnDel');
    if (del) del.style.display = canDel ? '' : 'none';
    if (ST.view === 'detail') renderGrid();
    if (ST.view === 'board') renderBoard();
  }

  async function init() {
    try {
      ST.meta = await api('meta');
      ST.cloud = true;
      await loadRows();
      const sy = $('planSync'); if (sy) sy.textContent = '云端共享 · 异常自动联动';
      const fs = $('planFootStatus'); if (fs) fs.textContent = '共享库 · 异常闭环';
    } catch (e) {
      ST.cloud = false;
      const sy = $('planSync'); if (sy) sy.textContent = '本地演示 · 需带后端应用';
      const fs = $('planFootStatus'); if (fs) fs.textContent = '本地演示';
    }
    applyPerm();
    if (ST.view === 'board') renderBoard();
    else renderGrid();
  }

  async function loadRows() {
    if (!ST.cloud) { ST.rows = []; return; }
    const q = ($('planQ') && $('planQ').value.trim()) || '';
    const j = await api('list?q=' + encodeURIComponent(q));
    ST.rows = j.rows || [];
  }

  function filteredDetail() {
    return ST.rows.filter(r => {
      if (ST.statusPill === '已转异常') { if (!r.exc_id) return false; }
      else if (ST.statusPill !== '全部') { if (r.plan_status !== ST.statusPill) return false; }
      return Object.keys(ST.colFilter).every(k =>
        !ST.colFilter[k] || !ST.colFilter[k].size || ST.colFilter[k].has(String(r[k] == null ? '' : r[k])));
    });
  }

  /* ---------- 计划看板（从第一性原理设计：达成率、主管堆积、14天趋势、项目进度、异常归因、逾期焦点） ---------- */
  const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六'];
  const COL_LABELS = {
    project_no: '项目号', pipe_no: '管段号', plan_date: '计划完成日期',
    actual_date: '实际完成日期', supervisor: '主管', cat1: '异常大类', cat2: '异常小类', descr: '异常描述'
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

  function buildDateWindow(nDays) {
    const days = [];
    const nowD = new Date();
    const p = x => String(x).padStart(2, '0');
    for (let i = nDays - 1; i >= 0; i--) {
      const d = new Date(nowD);
      d.setDate(d.getDate() - i);
      const iso = d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
      days.push({ iso, mmdd: iso.slice(5), wd: '周' + WEEKDAYS[d.getDay()], isToday: i === 0 });
    }
    return days;
  }

  function renderBoardFilters() {
    const pSel = $('planFilterProj'), sSel = $('planFilterSup');
    if (!pSel || !sSel) return;
    const projs = [...new Set(ST.rows.map(r => r.project_no).filter(Boolean))].sort();
    const sups = [...new Set(ST.rows.map(r => r.supervisor).filter(Boolean))].sort((a, b) => a.localeCompare(b, 'zh'));
    pSel.innerHTML = '<option value="">全部项目</option>' + projs.map(p =>
      '<option value="' + esc(p) + '"' + (p === ST.boardProj ? ' selected' : '') + '>' + esc(p) + '</option>').join('');
    sSel.innerHTML = '<option value="">全部主管</option>' + sups.map(s =>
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

    const otdTone = otdNum == null ? '' : (otdNum >= 90 ? ' ok' : (otdNum >= 75 ? ' warn' : ' danger'));
    const cards = [
      { l: '今日计划达成', v: dueTodayDone + ' / ' + dueTodayRows.length, sub: today + ' · 达成 ' + todayPct, tone: ' accent', act: '今日到期' },
      { l: '按期完成率 (OTD)', v: otdPct, sub: '按期 ' + ontime + ' / 应评 ' + evalBase, tone: otdTone, act: '按期完成' },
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

    const days = buildDateWindow(ST.boardDays);
    const daySet = new Set(days.map(d => d.iso));

    // 1. Hero: 每日 × 主管日计划完成矩阵
    const supSet = new Set(rows.map(r => r.supervisor || '未指派'));
    const cellMap = {}; // sup -> day -> {plan, done, ontime, overdue, exc}
    const supWin = {};  // sup -> {plan, done, ontime, overdue, exc}
    const dayTot = {};  // day -> {plan, done}
    days.forEach(d => { dayTot[d.iso] = { plan: 0, done: 0 }; });
    rows.forEach(r => {
      if (!daySet.has(r.plan_date)) return;
      const sup = r.supervisor || '未指派';
      const d = r.plan_date;
      cellMap[sup] = cellMap[sup] || {};
      const c = cellMap[sup][d] || (cellMap[sup][d] = { plan: 0, done: 0, ontime: 0, overdue: 0, exc: 0 });
      const w = supWin[sup] || (supWin[sup] = { plan: 0, done: 0, ontime: 0, overdue: 0, exc: 0 });
      c.plan++; w.plan++; dayTot[d].plan++;
      if (r.actual_date) { c.done++; w.done++; dayTot[d].done++; }
      if (r.plan_status === '按期完成') { c.ontime++; w.ontime++; }
      if (r.plan_status === '逾期未完') { c.overdue++; w.overdue++; }
      if (r.exc_id) { c.exc++; w.exc++; }
    });
    const matrixSups = [...supSet].sort((a, b) => {
      const wa = supWin[a] || { overdue: 0, plan: 0 }, wb = supWin[b] || { overdue: 0, plan: 0 };
      return wb.overdue - wa.overdue || wb.plan - wa.plan || a.localeCompare(b, 'zh');
    });

    const matrixEl = $('planDailyMatrix');
    if (matrixEl) {
      if (!matrixSups.length) {
        matrixEl.innerHTML = '<div class="empty">暂无计划数据，可在「计划明细」新增或导入 Excel</div>';
      } else {
        const thead = '<thead><tr><th class="dm-sticky-l">主管</th>' +
          days.map(d => '<th class="' + (d.isToday ? 'dm-today-col' : '') + '">' +
            '<span class="dm-day-main">' + d.mmdd + '</span>' +
            '<span class="dm-day-sub">' + (d.isToday ? '今日' : d.wd) + '</span></th>').join('') +
          '<th class="dm-sticky-r">区间合计</th></tr></thead>';

        const tbody = '<tbody>' + matrixSups.map(sup => {
          const w = supWin[sup] || { plan: 0, done: 0, ontime: 0, overdue: 0, exc: 0 };
          const wPct = w.plan ? Math.round(w.done / w.plan * 100) : null;
          const cells = days.map(d => {
            const c = cellMap[sup] && cellMap[sup][d.iso];
            if (!c || !c.plan) return '<td class="' + (d.isToday ? 'dm-today-col' : '') + '"><span class="dm-empty">·</span></td>';
            const pct = Math.round(c.done / c.plan * 100);
            let cls = 'ok';
            if (d.iso >= today) {
              cls = pct >= 95 ? 'ok' : (pct >= 80 ? 'warn' : 'future');
            } else {
              cls = pct >= 95 ? 'ok' : (pct >= 80 ? 'warn' : 'err');
            }
            const tip = sup + ' · ' + d.iso + '：计划 ' + c.plan + ' / 完成 ' + c.done + '（' + pct + '%）' +
              (c.overdue ? ' / 逾期 ' + c.overdue : '') + (c.exc ? ' / 异常 ' + c.exc : '') + ' · 点击查看明细';
            return '<td class="' + (d.isToday ? 'dm-today-col' : '') + '">' +
              '<div class="dm-cell ' + cls + '" data-dm-sup="' + esc(sup) + '" data-dm-day="' + esc(d.iso) + '" title="' + esc(tip) + '">' +
                '<span class="dm-cell-frac">' + c.done + '/' + c.plan + '</span>' +
                '<span class="dm-cell-pct">' + pct + '%</span>' +
                '<span class="dm-cell-bar"><i style="width:' + pct + '%"></i></span>' +
              '</div></td>';
          }).join('');
          return '<tr><td class="dm-sticky-l"><button type="button" class="dm-sup-btn" data-dm-sup="' + esc(sup) + '" title="点击查看 ' + esc(sup) + ' 全部计划">' +
            '<span class="dm-avatar">' + esc(sup.slice(0, 1)) + '</span><span>' + esc(sup) + '</span></button></td>' +
            cells +
            '<td class="dm-sticky-r"><div class="dm-sum-main">' + w.done + ' / ' + w.plan +
              (wPct != null ? ' <span style="color:' + (wPct >= 95 ? 'var(--green)' : (wPct >= 80 ? 'var(--orange)' : 'var(--red)')) + '">(' + wPct + '%)</span>' : '') +
            '</div><div class="dm-sum-sub">' +
              (w.overdue ? '<span style="color:var(--red)">逾期 ' + w.overdue + '</span>' : '<span>无逾期</span>') +
              (w.exc ? '<span>· 异常 ' + w.exc + '</span>' : '') +
            '</div></td></tr>';
        }).join('') + '</tbody>';

        let allP = 0, allD = 0;
        const tfoot = '<tfoot><tr><td class="dm-sticky-l">车间日合计</td>' +
          days.map(d => {
            const t = dayTot[d.iso]; allP += t.plan; allD += t.done;
            if (!t.plan) return '<td><span class="dm-empty">—</span></td>';
            const pct = Math.round(t.done / t.plan * 100);
            const col = pct >= 95 ? 'var(--green)' : (pct >= 80 ? 'var(--orange)' : (d.iso >= today ? 'var(--blue)' : 'var(--red)'));
            return '<td><div class="dm-sum-main">' + t.done + '/' + t.plan + '</div>' +
              '<div class="dm-cell-pct" style="color:' + col + '">' + pct + '%</div></td>';
          }).join('') +
          '<td class="dm-sticky-r"><div class="dm-sum-main">' + allD + ' / ' + allP + '</div>' +
          '<div class="dm-sum-sub">' + (allP ? '区间达成 ' + (allD / allP * 100).toFixed(1) + '%' : '区间无计划') + '</div></td></tr></tfoot>';

        matrixEl.innerHTML = '<table class="dm-table">' + thead + tbody + tfoot + '</table>';
        matrixEl.querySelectorAll('[data-dm-sup]').forEach(el => el.addEventListener('click', () => {
          const flt = { supervisor: el.dataset.dmSup };
          if (el.dataset.dmDay) flt.plan_date = el.dataset.dmDay;
          drillToDetail({ filters: flt });
        }));
      }
      const mSum = $('planMatrixSum');
      if (mSum) mSum.textContent = matrixSups.length + ' 位主管 · ' + days[0].iso + ' 至 ' + days[days.length - 1].iso;
    }

    // 1b. 项目 × 主管执行情况矩阵（支持单元格/项目/主管三维下钻）
    const projMatrixEl = $('planProjMatrix');
    if (projMatrixEl) {
      const pmCell = {};    // sup -> proj -> {plan, done, ontime, overdue, exc}
      const pmSupTot = {};  // sup -> {plan, done, overdue, exc}
      const pmProjTot = {}; // proj -> {plan, done, overdue, exc}
      rows.forEach(r => {
        const sup = r.supervisor || '未指派';
        const proj = r.project_no || '未填项目';
        pmCell[sup] = pmCell[sup] || {};
        const c = pmCell[sup][proj] || (pmCell[sup][proj] = { plan: 0, done: 0, ontime: 0, overdue: 0, exc: 0 });
        const st = pmSupTot[sup] || (pmSupTot[sup] = { plan: 0, done: 0, overdue: 0, exc: 0 });
        const pt = pmProjTot[proj] || (pmProjTot[proj] = { plan: 0, done: 0, overdue: 0, exc: 0 });
        c.plan++; st.plan++; pt.plan++;
        if (r.actual_date) { c.done++; st.done++; pt.done++; }
        if (r.plan_status === '按期完成') c.ontime++;
        if (r.plan_status === '逾期未完') { c.overdue++; st.overdue++; pt.overdue++; }
        if (r.exc_id) { c.exc++; st.exc++; pt.exc++; }
      });
      const pmProjs = Object.keys(pmProjTot).sort((a, b) =>
        pmProjTot[b].overdue - pmProjTot[a].overdue || pmProjTot[b].plan - pmProjTot[a].plan || a.localeCompare(b, 'zh'));
      const pmSups = Object.keys(pmSupTot).sort((a, b) =>
        pmSupTot[b].overdue - pmSupTot[a].overdue || pmSupTot[b].plan - pmSupTot[a].plan || a.localeCompare(b, 'zh'));

      if (!pmSups.length || !pmProjs.length) {
        projMatrixEl.innerHTML = '<div class="empty">暂无项目维度计划数据</div>';
      } else {
        const thead = '<thead><tr><th class="dm-sticky-l">主管</th>' +
          pmProjs.map(proj => {
            const pt = pmProjTot[proj];
            return '<th><button type="button" class="dm-proj-btn" data-pm-proj="' + esc(proj) + '" title="点击查看项目 ' + esc(proj) + ' 全部计划">' +
              '<span class="dm-day-main">' + esc(proj) + '</span>' +
              '<span class="dm-day-sub">' + (pt.overdue ? '<span style="color:var(--red)">逾期 ' + pt.overdue + '</span>' : (pt.plan + ' 管段')) + '</span>' +
            '</button></th>';
          }).join('') +
          '<th class="dm-sticky-r">主管合计</th></tr></thead>';

        const tbody = '<tbody>' + pmSups.map(sup => {
          const st = pmSupTot[sup];
          const sPct = st.plan ? Math.round(st.done / st.plan * 100) : null;
          const cells = pmProjs.map(proj => {
            const c = pmCell[sup] && pmCell[sup][proj];
            if (!c || !c.plan) return '<td><span class="dm-empty">·</span></td>';
            const pct = Math.round(c.done / c.plan * 100);
            let cls = 'ok';
            if (c.overdue > 0) {
              cls = pct < 80 ? 'err' : 'warn';
            } else {
              cls = pct >= 95 ? 'ok' : (pct >= 80 ? 'warn' : 'future');
            }
            const tip = sup + ' · 项目 ' + proj + '：计划 ' + c.plan + ' / 完成 ' + c.done + '（' + pct + '%）' +
              (c.overdue ? ' / 逾期 ' + c.overdue : '') + (c.exc ? ' / 异常 ' + c.exc : '') + ' · 点击查看明细';
            return '<td><div class="dm-cell ' + cls + '" data-pm-sup="' + esc(sup) + '" data-pm-proj="' + esc(proj) + '" title="' + esc(tip) + '">' +
              '<span class="dm-cell-frac">' + c.done + '/' + c.plan + '</span>' +
              '<span class="dm-cell-pct">' + pct + '%' + (c.overdue ? ' · 逾' + c.overdue : '') + '</span>' +
              '<span class="dm-cell-bar"><i style="width:' + pct + '%"></i></span>' +
            '</div></td>';
          }).join('');
          return '<tr><td class="dm-sticky-l"><button type="button" class="dm-sup-btn" data-pm-sup="' + esc(sup) + '" title="点击查看 ' + esc(sup) + ' 全部计划">' +
            '<span class="dm-avatar">' + esc(sup.slice(0, 1)) + '</span><span>' + esc(sup) + '</span></button></td>' +
            cells +
            '<td class="dm-sticky-r"><div class="dm-sum-main">' + st.done + ' / ' + st.plan +
              (sPct != null ? ' <span style="color:' + (sPct >= 95 ? 'var(--green)' : (sPct >= 80 ? 'var(--orange)' : 'var(--red)')) + '">(' + sPct + '%)</span>' : '') +
            '</div><div class="dm-sum-sub">' +
              (st.overdue ? '<span style="color:var(--red)">逾期 ' + st.overdue + '</span>' : '<span>无逾期</span>') +
              (st.exc ? '<span>· 异常 ' + st.exc + '</span>' : '') +
            '</div></td></tr>';
        }).join('') + '</tbody>';

        let allP = 0, allD = 0, allO = 0;
        const tfoot = '<tfoot><tr><td class="dm-sticky-l">项目合计</td>' +
          pmProjs.map(proj => {
            const pt = pmProjTot[proj]; allP += pt.plan; allD += pt.done; allO += pt.overdue;
            const pct = pt.plan ? Math.round(pt.done / pt.plan * 100) : 0;
            const col = pct >= 95 && !pt.overdue ? 'var(--green)' : (pct >= 80 ? 'var(--orange)' : (pt.overdue ? 'var(--red)' : 'var(--blue)'));
            return '<td><div class="dm-sum-main">' + pt.done + '/' + pt.plan + '</div>' +
              '<div class="dm-cell-pct" style="color:' + col + '">' + pct + '%' + (pt.overdue ? ' · 逾' + pt.overdue : '') + '</div></td>';
          }).join('') +
          '<td class="dm-sticky-r"><div class="dm-sum-main">' + allD + ' / ' + allP + '</div>' +
          '<div class="dm-sum-sub">' + (allP ? '总达成 ' + (allD / allP * 100).toFixed(1) + '%' : '暂无计划') +
          (allO ? ' · <span style="color:var(--red)">逾 ' + allO + '</span>' : '') + '</div></td></tr></tfoot>';

        projMatrixEl.innerHTML = '<table class="dm-table">' + thead + tbody + tfoot + '</table>';
        projMatrixEl.querySelectorAll('[data-pm-sup], [data-pm-proj]').forEach(el => el.addEventListener('click', () => {
          const flt = {};
          if (el.dataset.pmSup && el.dataset.pmSup !== '未指派') flt.supervisor = el.dataset.pmSup;
          if (el.dataset.pmProj && el.dataset.pmProj !== '未填项目') flt.project_no = el.dataset.pmProj;
          drillToDetail({ filters: flt });
        }));
      }
      const pmSum = $('planProjMatrixSum');
      if (pmSum) pmSum.textContent = pmSups.length + ' 位主管 × ' + pmProjs.length + ' 个项目';
    }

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

    // 3. 各主管履约负荷排行（统一横向堆积条）
    const bySup = {};
    rows.forEach(r => {
      const k = r.supervisor || '未指派';
      bySup[k] = bySup[k] || { '按期完成': 0, '延期完成': 0, '今日到期': 0, '计划中': 0, '逾期未完': 0 };
      bySup[k][r.plan_status] = (bySup[k][r.plan_status] || 0) + 1;
    });
    const totSup = n => Object.values(bySup[n]).reduce((a, b) => a + b, 0);
    const sups = Object.keys(bySup).sort((a, b) => bySup[b]['逾期未完'] - bySup[a]['逾期未完'] || totSup(b) - totSup(a) || a.localeCompare(b, 'zh'));
    const supColors = { '按期完成': 'var(--green)', '延期完成': 'var(--orange)', '今日到期': 'var(--cyan)', '计划中': 'var(--blue)', '逾期未完': 'var(--red)' };
    const segOrder = ['按期完成', '延期完成', '今日到期', '计划中', '逾期未完'];
    $('planChartSup').innerHTML = sups.length ? sups.map(n => {
      const v = bySup[n], tot = totSup(n);
      const base = v['按期完成'] + v['延期完成'] + v['逾期未完'];
      const rate = base ? Math.round(v['按期完成'] / base * 100) + '%' : '—';
      const segs = segOrder.filter(k => v[k] > 0).map(k =>
        '<div class="rank-seg" style="width:' + (v[k] / tot * 100).toFixed(2) + '%;background:' + supColors[k] + '" title="' + k + ' ' + v[k] + '"></div>'
      ).join('');
      return '<div class="rank-row" data-rank-sup="' + esc(n) + '" title="点击查看 ' + esc(n) + ' 明细">' +
        '<div class="rank-top">' +
          '<span class="rank-name"><span class="dm-avatar">' + esc(n.slice(0, 1)) + '</span>' + esc(n) +
            (v['逾期未完'] ? ' <span class="plan-status err">逾期 ' + v['逾期未完'] + '</span>' : '') +
          '</span>' +
          '<span class="rank-meta"><b>' + tot + '</b> 管段 · OTD ' + rate + '</span>' +
        '</div>' +
        '<div class="rank-track">' + segs + '</div>' +
      '</div>';
    }).join('') : '<div class="panel-note">暂无计划数据</div>';
    $('planChartSup').querySelectorAll('[data-rank-sup]').forEach(el => el.addEventListener('click', () => {
      drillToDetail({ filters: { supervisor: el.dataset.rankSup } });
    }));
    $('planLegendSup').innerHTML = segOrder.map(k =>
      '<span><i style="background:' + supColors[k] + '"></i>' + k + '</span>').join('');
    $('planSupSum').textContent = sups.length + ' 位主管 · 点击行下钻明细';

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

    // 5. 逾期未完 & 今日到期焦点清单
    const focus = rows.filter(r => r.plan_status === '逾期未完' || r.plan_status === '今日到期')
      .sort((a, b) => (a.plan_date || '').localeCompare(b.plan_date || ''));
    $('planFocusSum').textContent = focus.length ? ('共 ' + focus.length + ' 条需关注') : '全部按期受控';
    const canEdit = perm('plan_edit');
    // 归属：非管理员只能在他人行上「看」——按钮点了也只会被服务端 403，
    // 所以在源头就不给按钮（异常页的批量关闭口径同理，避免点了才发现不行）。
    const mv = (typeof EXC !== 'undefined' && EXC.me && EXC.me()) || null;
    const isAdmin = !!(mv && mv.role === 'admin');
    const myName = ((mv && mv.name) || '').trim();
    const mineOrAdmin = r => isAdmin || (myName && (r.supervisor || '').trim() === myName);
    $('planFocusList').innerHTML = focus.length
      ? '<div class="table-wrap"><table><thead><tr><th>项目号</th><th>管段号</th><th>计划完成日期</th><th>主管</th><th>状态</th><th>偏差</th><th>异常归因</th><th>操作</th></tr></thead><tbody>' +
        focus.slice(0, 20).map(r => '<tr>' +
          '<td><b>' + esc(r.project_no) + '</b></td>' +
          '<td>' + esc(r.pipe_no) + '</td>' +
          '<td>' + esc(r.plan_date) + '</td>' +
          '<td>' + esc(r.supervisor) + '</td>' +
          '<td>' + statusTag(r.plan_status) + '</td>' +
          '<td>' + delayTag(r) + '</td>' +
          '<td>' + (r.cat1 ? esc(r.cat1 + ' / ' + r.cat2) + (r.exc_id ? ' <button class="plan-exc-link" data-jump-exc="' + esc(r.pipe_no) + '">异常 #' + r.exc_id + '</button>' : '') : '<span style="color:var(--ink-4)">未填异常</span>') + '</td>' +
          '<td>' + (!canEdit ? '<span class="ro-tag">只读</span>'
            : (mineOrAdmin(r) ? '<button class="btn btn-primary" style="padding:2px 8px" data-quick-done="' + r.id + '">✓ 今日完工</button>'
              : '<span class="ro-tag" title="该计划主管是「' + esc(r.supervisor || '空') + '」，不是你；由本人处理或管理员代处理">他人待办</span>')) + '</td>' +
        '</tr>').join('') + '</tbody></table></div>'
      : '<div class="empty">当前没有逾期未完或今日到期的待处理管段</div>';

    $('planFocusList').querySelectorAll('[data-quick-done]').forEach(b => b.addEventListener('click', () => quickComplete([Number(b.dataset.quickDone)])));
    $('planFocusList').querySelectorAll('[data-jump-exc]').forEach(b => b.addEventListener('click', () => jumpToExc(b.dataset.jumpExc)));
  }

  /* ---------- 计划明细（类 Excel 高效交互 + 异常规范级联 + 自动转异常明细） ---------- */
  function renderStatusPills() {
    const host = $('planStatusPills'); if (!host) return;
    const counts = { '全部': ST.rows.length, '已转异常': ST.rows.filter(r => !!r.exc_id).length };
    ['逾期未完', '今日到期', '计划中', '按期完成', '延期完成'].forEach(s => {
      counts[s] = ST.rows.filter(r => r.plan_status === s).length;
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
    // 完工是「处理待办」，服务端按主管归属裁决；非管理员在他人行上不给完成按钮，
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

    const body = '<tbody>' + (rows.length ? rows.map(r => '<tr data-id="' + esc(r.id) + '">' +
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
              : '<button class="btn" disabled style="padding:2px 7px;margin-right:4px" title="该计划主管是「' +
                esc(r.supervisor || '空') + '」，不是你；由本人处理或管理员代处理">他人待办</button>') : '') +
            '<button class="btn" data-act="edit" style="padding:2px 7px">编辑</button></td>';
        }
        if (c.ro) return '<td class="ro">' + esc(r[c.k]) + '</td>';
        const fname = Object.keys(F2K).find(x => F2K[x] === c.k) || '';
        return '<td data-k="' + c.k + '" data-f="' + esc(fname) + '" title="' + (canEdit ? '双击编辑' : '') + '">' + esc(r[c.k]) + '</td>';
      }).join('') + '</tr>').join('') : '<tr><td colspan="' + COLS.length + '" class="empty">暂无计划明细，点击「＋ 新增计划」或「导入 Excel」开始</td></tr>') + '</tbody>';

    el.innerHTML = head + body;
    $('planCount').textContent = '共 ' + rows.length + ' 条计划' +
      (ST.cloud ? ' · 异常大类/小类/描述与异常管理规则一致，填齐后自动转入异常明细' : ' · 本地演示需带后端应用');
    bindGrid();
    fitGridHeight();
    updateButtons();
  }

  function bindGrid() {
    const el = $('planGrid'); if (!el) return;
    el.querySelectorAll('tbody td[data-k]').forEach(td => {
      td.addEventListener('click', () => {
        el.querySelectorAll('td.sel').forEach(x => x.classList.remove('sel'));
        td.classList.add('sel'); ST.selCell = td;
      });
      td.addEventListener('dblclick', () => beginEdit(td));
    });
    const syncSelAll = () => {
      const box = $('planSelAll'); if (!box) return;
      const rows = [...el.querySelectorAll('tr[data-id]')];
      box.checked = rows.length > 0 && rows.every(r => ST.sel.has(r.dataset.id));
      box.indeterminate = !box.checked && rows.some(r => ST.sel.has(r.dataset.id));
    };
    el.querySelectorAll('input.plan-pick').forEach(cb => cb.addEventListener('change', () => {
      const tr = cb.closest('tr'), id = tr.dataset.id;
      cb.checked ? ST.sel.add(id) : ST.sel.delete(id);
      updateButtons(); syncSelAll();
    }));
    const selAll = $('planSelAll');
    if (selAll) selAll.addEventListener('change', () => {
      el.querySelectorAll('tr[data-id]').forEach(tr => {
        const id = tr.dataset.id;
        selAll.checked ? ST.sel.add(id) : ST.sel.delete(id);
        const cb = tr.querySelector('input.plan-pick'); if (cb) cb.checked = selAll.checked;
      });
      updateButtons(); syncSelAll();
    });
    syncSelAll();
    el.querySelectorAll('button[data-act="edit"]').forEach(b => b.addEventListener('click', () => {
      const id = b.closest('tr').dataset.id;
      openForm(ST.rows.find(r => String(r.id) === id), true);
    }));
    el.querySelectorAll('button[data-act="done"]').forEach(b => b.addEventListener('click', () => {
      quickComplete([Number(b.closest('tr').dataset.id)]);
    }));
    el.querySelectorAll('[data-jump-exc]').forEach(b => b.addEventListener('click', () => jumpToExc(b.dataset.jumpExc)));
    el.querySelectorAll('th[data-k]').forEach(th => th.addEventListener('click', e => {
      if (e.target.closest('.exc-flt-panel')) return;
      const k = th.dataset.k;
      if (k === 'seq' || k === '_op') return;
      openColFilter(th, k);
    }));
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
    const vals = [...new Set(ST.rows.map(r => String(r[k] == null ? '' : r[k])))].sort();
    const cur = ST.colFilter[k];
    const disp = v => v === '' ? '(空白)' : v;
    panel.innerHTML = '<div class="flt-title">筛选：' + esc(label) + '</div>' +
      '<div class="flt-ops"><button class="btn" data-op="all">全选</button><button class="btn" data-op="none">清空</button></div>' +
      '<div class="flt-list">' + vals.map(v =>
        '<label><input type="checkbox" value="' + esc(v) + '"' + (!cur || cur.has(v) ? ' checked' : '') + '> ' + esc(disp(v)) + '</label>').join('') + '</div>' +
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
        if (picked.length === vals.length || !picked.length) delete ST.colFilter[k];
        else ST.colFilter[k] = new Set(picked);
        hide(); renderGrid();
      } else if (op === 'clear') {
        delete ST.colFilter[k]; hide(); renderGrid();
      }
    };
    setTimeout(() => document.addEventListener('click', outside), 0);
    function outside(e) { if (!panel.contains(e.target) && !th.contains(e.target)) hide(); }
    function hide() { panel.style.display = 'none'; document.removeEventListener('click', outside); }
  }

  function beginEdit(td) {
    if (!perm('plan_edit')) return;
    const f = td.dataset.f, k = td.dataset.k;
    const id = td.closest('tr').dataset.id;
    const row = ST.rows.find(r => String(r.id) === id);
    const old = td.textContent;
    if (k === 'cat1') {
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
          await loadRows();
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
      const b = $(id); if (b) b.disabled = ST.sel.size === 0;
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
        toast('选中的都不是你的待办：需主管本人处理，或由管理员代处理', true);
        return;
      }
    }
    try {
      const j = await api('complete', { ids: ids, actual_date: todayStr() });
      ST.sel.clear();
      await loadRows();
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
    const curC1 = vOf('异常大类'), curC2 = vOf('异常小类');
    $('excModalBody').innerHTML =
      '<label>项目号 *<input data-f="项目号" value="' + esc(vOf('项目号')) + '" placeholder="如 F502"></label>' +
      '<label>管段号 *<input data-f="管段号" value="' + esc(vOf('管段号')) + '" placeholder="如 E201-01"></label>' +
      '<label>计划完成日期 *<input data-f="计划完成日期" type="date" value="' + esc(vOf('计划完成日期')) + '"></label>' +
      '<label>实际完成日期<input data-f="实际完成日期" type="date" value="' + esc(vOf('实际完成日期')) + '"></label>' +
      '<label>主管 *<input data-f="主管" value="' + esc(vOf('主管')) + '" placeholder="责任主管姓名"></label>' +
      '<label>异常大类<select data-f="异常大类" id="planFormCat1">' +
        cat1Opts.map(o => '<option value="' + esc(o) + '"' + (o === curC1 ? ' selected' : '') + '>' + esc(o || '（无异常）') + '</option>').join('') +
      '</select></label>' +
      '<label>异常小类<span id="planFormCat2Wrap">' + buildCat2Control(curC1, curC2) + '</span></label>' +
      '<label class="full">异常描述<textarea data-f="异常描述" placeholder="填写异常大类、小类、描述后，保存将自动转入同站「异常明细」管理">' + esc(vOf('异常描述')) + '</textarea></label>' +
      '<div class="exc-form-note">异常大类/小类/描述遵循「异常管理 → 填写设置」的统一约束规则。三项填齐保存后，系统将自动转入（或同步更新）同站「异常明细」中闭环跟踪。</div>';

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
        await loadRows();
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
    let html = '<div>新增 <b>' + (j.added || 0) + '</b> 行；更新 <b>' + (j.updated || 0) + '</b> 行；自动转入异常 <b>' + (j.synced_exc || 0) + '</b> 条；失败 <b>' + fails.length + '</b> 行。</div>';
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
        await loadRows(); renderGrid(); renderBoard();
        showImportResult(j);
      } catch (e) {
        $('excFail').innerHTML = '<div class="exc-fail-list">导入失败：' + esc(e.message) + '</div>';
        toast('导入失败', true);
      }
    };
    $('excMask').classList.add('active');
  }

  function openImport() {
    $('excModalTitle').textContent = '粘贴 Excel 批量导入计划';
    $('excModalBody').innerHTML =
      '<div class="lead" style="margin-bottom:8px">从 Excel 复制含表头的区域粘贴到下方（制表符分隔）。表头支持：项目号、管段号、计划完成日期、实际完成日期、主管、异常大类、异常小类、异常描述。</div>' +
      '<div class="panel-note" style="margin-bottom:8px">同一「管段号 + 主管」重复导入会更新该行其他列（空单元格保留原值），同批次内重复将报错。</div>' +
      '<label class="full">粘贴区域<textarea id="planPaste" style="min-height:180px"></textarea></label><div class="exc-fail" id="excFail"></div>';
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="planImportGo">导入</button>';
    $('planImportGo').onclick = async () => {
      const txt = $('planPaste').value.replace(/\r/g, '').trim();
      if (!txt) { toast('请先粘贴数据', true); return; }
      const lines = txt.split('\n').filter(Boolean).map(l => l.split('\t'));
      const head = lines.shift().map(x => x.trim());
      const rows = lines.map(l => head.map((_, i) => (l[i] || '').trim()));
      const recs = rows.map(cells => { const o = {}; head.forEach((h, i) => { if (F2K[h]) o[h] = cells[i]; }); return o; });
      try {
        const j = await api('import', { recs, head, rows });
        await loadRows(); renderGrid(); renderBoard();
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
    on('planBtnImport', openImport);
    on('planBtnComplete', () => quickComplete([...ST.sel].map(Number)));
    on('planBtnDel', async () => {
      if (!confirm('确认删除选中的 ' + ST.sel.size + ' 条计划记录？删除后不可恢复。')) return;
      try {
        await api('delete', { ids: [...ST.sel].map(Number) });
        ST.sel.clear();
        await loadRows(); renderGrid(); renderBoard();
        toast('已删除');
      } catch (e) { toast('删除失败：' + e.message, true); }
    });
    const dl = (path, name) => { const a = document.createElement('a'); a.href = '/api/plan/' + path; a.download = name; a.click(); };
    on('planBtnExport', () => dl('export', '计划明细.xlsx'));
    on('planBtnTemplate', () => dl('template', '计划明细导入模板.xlsx'));

    const q = $('planQ');
    if (q) {
      q.addEventListener('input', () => loadRows().then(() => { renderGrid(); }));
      q.addEventListener('keydown', e => { if (e.key === 'Escape') { q.value = ''; loadRows().then(renderGrid); } });
    }
    const pSel = $('planFilterProj'), sSel = $('planFilterSup');
    if (pSel) pSel.addEventListener('change', () => { ST.boardProj = pSel.value; renderBoard(); });
    if (sSel) sSel.addEventListener('change', () => { ST.boardSup = sSel.value; renderBoard(); });
    const rTabs = $('planRangeTabs');
    if (rTabs) rTabs.querySelectorAll('.seg-tab').forEach(b => b.addEventListener('click', () => {
      ST.boardDays = Number(b.dataset.days) || 7;
      renderBoard();
    }));
  }

  return { bind, init, switchView, applyPerm, renderBoard, renderGrid };
})();

document.addEventListener('DOMContentLoaded', function () {
  PLAN.bind();
});
