/* 我的待办工作台（已并入「首页看板 → 我的工作台」）：
   按登录人汇总异常（解决人=我，未完成）+ 日计划（工程师=我，未完成）。
   支持：
   - 全维度多列联动筛选（来源 / 项目号 / 异常大类 / 异常小类 / 负责人 / 逾期与到期状态 / 进展状态 / 截止日期区间 / 关键词）；
   - 丰富的批量操作（批量完工/关闭、顺延或改截止日期、改异常分类、改项目号、追加进展/备注/改描述、转派负责人、批量删除）；
   - 行内逐格编辑 + 导出 Excel。
   数据口径与写校验由 server/todo.py 单一实现裁定。 */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const EMPTY_TOKEN = '__EMPTY__';
  const ST = {
    host: null,
    onChanged: null,
    items: [],
    counts: null,
    scope: 'mine',
    scopeChosen: false,
    ready: false,
    busy: false,
    sel: new Set(),
    keyFields: [],
    rules: {cats: [], enabled: false, map: {}, project_enabled: false, projects: []},
    // 多列联动筛选状态
    f: {
      kind: '',
      project: '',
      cat1: '',
      cat2: '',
      owner: '',
      dueState: '',   // '' | 'overdue' | 'today' | 'soon3' | 'future' | 'nodue'
      progState: '',  // '' | 'has' | 'none'
      dueFrom: '',
      dueTo: '',
      q: ''
    },
    lastBatchHtml: ''
  };

  const KIND_NAME = {exc: '异常', plan: '日计划'};
  const NEED = {
    complete: {exc: 'close', plan: 'plan_edit'},
    edit: {exc: 'edit', plan: 'plan_edit'},
    owner: {exc: 'users', plan: 'users'},
    delete: {exc: 'delete', plan: 'plan_delete'}
  };

  async function api(path, body) {
    const opt = body === undefined ? {} :
      {method: 'POST', headers: {'Content-Type': 'application/json', 'X-APS-Client': '1'}, body: JSON.stringify(body)};
    const r = await fetch('/api/' + path, opt);
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || (j.errs && j.errs.length && j.errs.join('、')) ||
      ('接口 ' + path + ' 返回 ' + r.status));
    return j;
  }

  const excApi = () => (typeof EXC !== 'undefined' && EXC) || null;
  const planApi = () => (typeof PLAN !== 'undefined' && PLAN) || null;
  function toast(msg, bad) {
    if (excApi() && EXC.toast) return EXC.toast(msg, bad);
    const t = $('toast'); if (!t) return;
    t.textContent = msg; t.className = 'toast show' + (bad ? ' bad' : '');
    setTimeout(() => t.className = 'toast', 2600);
  }
  function perm(k) { return excApi() ? EXC.perm(k) : false; }
  const today = () => {
    const d = new Date(), p = x => String(x).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  };
  function addDays(iso, n) {
    const d = new Date(iso + 'T00:00:00');
    if (isNaN(d.getTime())) return iso;
    d.setDate(d.getDate() + n);
    const p = x => String(x).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  }
  function dayDiff(a, b) {
    if (!a || !b) return null;
    const d1 = new Date(a + 'T00:00:00'), d2 = new Date(b + 'T00:00:00');
    if (isNaN(d1) || isNaN(d2)) return null;
    return Math.round((d2 - d1) / 86400000);
  }
  const keyOf = it => it.kind + ':' + it.id;

  /* ---------- 多列联动筛选 ---------- */
  function matchField(it, key, val, td, soon3) {
    if (!val) return true;
    if (key === 'kind') return it.kind === val;
    if (key === 'project') return val === EMPTY_TOKEN ? !it.project : it.project === val;
    if (key === 'cat1') return val === EMPTY_TOKEN ? !it.cat1 : it.cat1 === val;
    if (key === 'cat2') return val === EMPTY_TOKEN ? !it.cat2 : it.cat2 === val;
    if (key === 'owner') return val === EMPTY_TOKEN ? !it.owner : it.owner === val;
    if (key === 'dueState') {
      const d = it.due || '';
      if (val === 'overdue') return !!d && d < td;
      if (val === 'today') return d === td;
      if (val === 'soon3') return !!d && d >= td && d <= soon3;
      if (val === 'future') return !!d && d > td;
      if (val === 'nodue') return !d;
      return true;
    }
    if (key === 'progState') {
      const has = !!(it.progress && String(it.progress).trim());
      return val === 'has' ? has : !has;
    }
    if (key === 'dueFrom') return !!(it.due && it.due >= val);
    if (key === 'dueTo') return !!(it.due && it.due <= val);
    if (key === 'q') {
      const q = val.trim().toLowerCase();
      if (!q) return true;
      return [it.pipe_no, it.title, it.owner, it.project, it.cat, it.progress, it.note, it.raiser]
        .some(v => String(v || '').toLowerCase().indexOf(q) >= 0);
    }
    return true;
  }

  function filterItems(excludeKey) {
    const td = today();
    const soon3 = addDays(td, 3);
    const f = ST.f;
    return ST.items.filter(it => {
      for (const k of Object.keys(f)) {
        if (k === excludeKey) continue;
        if (f[k] && !matchField(it, k, f[k], td, soon3)) return false;
      }
      return true;
    });
  }

  function visible() { return filterItems(null); }
  const selItems = () => visible().filter(it => ST.sel.has(keyOf(it)));

  function activeFilterCount() {
    let n = 0;
    Object.keys(ST.f).forEach(k => { if (ST.f[k] && String(ST.f[k]).trim()) n++; });
    return n;
  }

  function resetFilters() {
    Object.keys(ST.f).forEach(k => { ST.f[k] = ''; });
    render();
  }

  function distinctOpts(colKey, labelAll) {
    const pool = filterItems(colKey);
    const set = new Set();
    let hasEmpty = false;
    pool.forEach(it => {
      const v = String(it[colKey] || '').trim();
      if (v) set.add(v);
      else hasEmpty = true;
    });
    const cur = ST.f[colKey];
    const arr = Array.from(set).sort((a, b) => a.localeCompare(b, 'zh'));
    let html = '<option value="">' + esc(labelAll) + '</option>';
    arr.forEach(v => {
      html += '<option value="' + esc(v) + '"' + (cur === v ? ' selected' : '') + '>' + esc(v) + '</option>';
    });
    if (hasEmpty || cur === EMPTY_TOKEN) {
      html += '<option value="' + EMPTY_TOKEN + '"' + (cur === EMPTY_TOKEN ? ' selected' : '') + '>（空）</option>';
    }
    if (cur && cur !== EMPTY_TOKEN && !set.has(cur)) {
      html += '<option value="' + esc(cur) + '" selected>' + esc(cur) + ' (0)</option>';
    }
    return html;
  }

  /* ---------- 数据拉取 ---------- */
  async function fetchList() {
    const r = await fetch('/api/todo/list?scope=' + encodeURIComponent(ST.scope || 'mine'),
      {headers: {'X-APS-Client': '1'}, credentials: 'same-origin'});
    if (!r.ok) throw new Error(r.status === 401 ? '请先登录后查看待办' : ('待办接口返回 ' + r.status));
    const j = await r.json();
    ST.items = j.items || [];
    ST.counts = j.counts || {total: 0};
    ST.keyFields = j.key_fields || [];
    ST.rules = j.rules || {cats: [], enabled: false, map: {}, project_enabled: false, projects: []};
    ST.scope = j.scope || 'mine';
    ST.ready = true;
    const alive = new Set(ST.items.map(keyOf));
    Array.from(ST.sel).forEach(k => { if (!alive.has(k)) ST.sel.delete(k); });
    return j;
  }

  /* ---------- 顶栏角标（直达「首页看板 → 我的工作台」） ---------- */
  async function refreshBadge() {
    const el = $('todoBadge'); if (!el) return;
    let j;
    try {
      const r = await fetch('/api/todo/list', {headers: {'X-APS-Client': '1'}, credentials: 'same-origin'});
      if (!r.ok) { el.innerHTML = ''; return; }
      j = await r.json();
    } catch (e) { el.innerHTML = ''; return; }
    const n = (j.counts && j.counts.total) || 0;
    if (!n) { el.innerHTML = ''; return; }
    const od = (j.counts && j.counts.overdue) || 0;
    el.innerHTML = '<button class="chip chip-todo" id="todoBtn" title="' +
      ('我的待办 ' + n + ' 项' + (od ? '，其中逾期 ' + od + ' 项' : '') + '（点击进入我的工作台）') + '">' +
      '<span class="todo-dot' + (od ? ' bad' : '') + '"></span>待办 <b>' + n + '</b></button>';
    const b = $('todoBtn');
    if (b) b.addEventListener('click', () => goTodo());
  }

  function goTodo() {
    if (excApi() && EXC.switchPage) EXC.switchPage('home');
    if (window.HOME && typeof window.HOME.setTier === 'function') {
      window.HOME.setTier('front');
    }
  }

  /* ---------- 宿主骨架渲染（挂载到首页「我的工作台」内） ---------- */
  function ensureShell() {
    const host = ST.host;
    if (!host) return false;
    if (host.dataset.todoMounted === '1' && $('todoGrid')) return true;
    host.dataset.todoMounted = '1';
    const mv = excApi() ? EXC.me() : null;
    const isAdmin = !!(mv && mv.role === 'admin');
    host.innerHTML =
      '<div class="panel">' +
        '<div class="panel-head">' +
          '<h2>个人待办与批量处理台账</h2>' +
          '<div class="panel-head-r">' +
            (isAdmin
              ? '<label class="board-select"><span>范围</span><select id="todoScope">' +
                  '<option value="mine"' + (ST.scope === 'mine' ? ' selected' : '') + '>仅本人</option>' +
                  '<option value="all"' + (ST.scope === 'all' ? ' selected' : '') + '>全部人员</option>' +
                '</select></label>'
              : '') +
            '<button class="btn" type="button" id="todoExport">导出 Excel</button>' +
            '<button class="btn" type="button" id="todoRefresh">刷新</button>' +
          '</div>' +
        '</div>' +
        '<div class="panel-body">' +
          '<div class="todo-sum" id="todoSum" style="margin-bottom:12px"></div>' +
          '<div class="todo-filters-grid" id="todoFilterBar">' +
            '<label class="board-select"><span>来源</span><select id="tfKind">' +
              '<option value="">全部来源</option><option value="exc">异常</option><option value="plan">日计划</option>' +
            '</select></label>' +
            '<label class="board-select"><span>项目</span><select id="tfProject"><option value="">全部项目</option></select></label>' +
            '<label class="board-select"><span>大类</span><select id="tfCat1"><option value="">全部大类</option></select></label>' +
            '<label class="board-select"><span>小类</span><select id="tfCat2"><option value="">全部小类</option></select></label>' +
            '<label class="board-select"><span>负责人</span><select id="tfOwner"><option value="">全部负责人</option></select></label>' +
            '<label class="board-select"><span>到期</span><select id="tfDueState">' +
              '<option value="">全部状态</option>' +
              '<option value="overdue">已逾期</option>' +
              '<option value="today">今日到期</option>' +
              '<option value="soon3">近3天到期</option>' +
              '<option value="future">未来计划</option>' +
              '<option value="nodue">无截止日期</option>' +
            '</select></label>' +
            '<label class="board-select"><span>进展</span><select id="tfProgState">' +
              '<option value="">全部</option><option value="has">有进展</option><option value="none">无进展</option>' +
            '</select></label>' +
            '<label class="board-select"><span>截止起</span><input type="date" id="tfDueFrom" class="todo-date-in"></label>' +
            '<label class="board-select"><span>截止止</span><input type="date" id="tfDueTo" class="todo-date-in"></label>' +
            '<input type="search" id="tfQ" class="todo-q-in" placeholder="搜管段号 / 描述 / 进展 / 备注 / 提出人…">' +
            '<button class="btn" type="button" id="tfReset">重置筛选</button>' +
          '</div>' +
          '<div class="todo-batch-bar" id="todoBatchBar">' +
            '<div class="todo-batch-sel">' +
              '<span id="todoSelInfo" class="todo-sel-info">未选择</span>' +
              '<button class="btn btn-xs" type="button" id="todoSelAllBtn">全选当前筛选</button>' +
              '<button class="btn btn-xs" type="button" id="todoSelInvBtn">反选</button>' +
              '<button class="btn btn-xs" type="button" id="todoBatchClear">清空</button>' +
            '</div>' +
            '<div class="todo-batch-ops">' +
              '<label class="todo-date-wrap" title="批量完工/关闭日期"><span>完成日</span><input type="date" id="todoDoneDate"></label>' +
              '<button class="btn btn-primary" type="button" id="todoBatchDone">✓ 批量完工/关闭</button>' +
              '<button class="btn" type="button" id="todoBatchShift">顺延/改期</button>' +
              '<button class="btn" type="button" id="todoBatchCat">改分类</button>' +
              '<button class="btn" type="button" id="todoBatchProj">改项目</button>' +
              '<button class="btn" type="button" id="todoBatchText">写进展/备注/描述</button>' +
              '<button class="btn" type="button" id="todoBatchOwner">转派</button>' +
              '<button class="btn btn-danger-soft" type="button" id="todoBatchDel">批量删除</button>' +
            '</div>' +
          '</div>' +
          '<div class="todo-bmsg" id="todoBatchMsg"></div>' +
          '<div class="table-wrap todo-table-wrap"><table class="todo-grid" id="todoGrid"></table></div>' +
        '</div>' +
      '</div>';
    bindShell();
    return true;
  }

  /* ---------- 汇总 KPI ---------- */
  function renderSummary() {
    const el = $('todoSum'); if (!el) return;
    const c = ST.counts || {total: 0, exc: 0, plan: 0, overdue: 0, due_today: 0};
    const vis = visible().length;
    const kpi = (attr, val, label, n, extraCls) => {
      const on = (attr === 'kind' && ST.f.kind === val && !ST.f.dueState) ||
                 (attr === 'due' && ST.f.dueState === val) ||
                 (attr === 'all' && !ST.f.kind && !ST.f.dueState);
      return '<button type="button" class="todo-kpi kpi-btn' + (on ? ' is-on' : '') + (extraCls ? ' ' + extraCls : '') +
        '" data-tkpi="' + attr + ':' + val + '">' + label + ' <b>' + n + '</b></button>';
    };
    el.innerHTML =
      kpi('all', '', '待办合计', c.total || 0, '') +
      kpi('kind', 'exc', '异常', c.exc || 0, '') +
      kpi('kind', 'plan', '日计划', c.plan || 0, '') +
      kpi('due', 'overdue', '已逾期', c.overdue || 0, c.overdue ? 'bad' : '') +
      kpi('due', 'today', '今日到期', c.due_today || 0, '') +
      '<span class="todo-kpi-note">当前筛选命中 <b>' + vis + '</b> / ' + ST.items.length + ' 项 · ' +
        (ST.scope === 'all' ? '全部人员' : '仅本人') + '</span>';
  }

  function syncFilterControls() {
    const setVal = (id, v) => { const e = $(id); if (e && e.value !== v) e.value = v; };
    setVal('tfKind', ST.f.kind);
    const pEl = $('tfProject'); if (pEl) pEl.innerHTML = distinctOpts('project', '全部项目');
    const c1El = $('tfCat1'); if (c1El) c1El.innerHTML = distinctOpts('cat1', '全部大类');
    const c2El = $('tfCat2'); if (c2El) c2El.innerHTML = distinctOpts('cat2', '全部小类');
    const oEl = $('tfOwner'); if (oEl) oEl.innerHTML = distinctOpts('owner', '全部负责人');
    setVal('tfDueState', ST.f.dueState);
    setVal('tfProgState', ST.f.progState);
    setVal('tfDueFrom', ST.f.dueFrom);
    setVal('tfDueTo', ST.f.dueTo);
    setVal('tfQ', ST.f.q);
    const cnt = activeFilterCount();
    const rst = $('tfReset');
    if (rst) {
      rst.textContent = cnt ? ('重置筛选 (' + cnt + ')') : '重置筛选';
      rst.disabled = cnt === 0;
    }
  }

  /* ---------- 表格渲染 & 行内编辑 ---------- */
  const COLS = [
    {k: '_sel', n: '', w: 34},
    {k: 'seq', n: '序号', w: 46},
    {k: 'kind', n: '来源', w: 62},
    {k: 'project', n: '项目号', w: 94},
    {k: 'pipe_no', n: '管段号', w: 120},
    {k: 'title', n: '异常描述', w: 200},
    {k: 'cat', n: '异常分类', w: 150},
    {k: 'owner', n: '负责人', w: 78},
    {k: 'due', n: '截止日期', w: 116},
    {k: 'late', n: '逾期', w: 72},
    {k: 'progress', n: '进展（仅异常）', w: 155},
    {k: 'note', n: '备注（仅异常）', w: 125},
    {k: 'ops', n: '操作', w: 116},
  ];
  const isKey = f => ST.keyFields.indexOf(f) >= 0;

  function cellInput(it, field, type) {
    const col = (it.keys || {})[field];
    const val = it[field] || '';
    if (!col) return '<span class="todo-na" title="该来源没有这一列">—</span>';
    if (isKey(field)) {
      return '<span class="todo-key" title="定位键（管段号 + 负责人）：请到明细页处理">' + esc(val || '—') + '</span>';
    }
    if (!perm(NEED.edit[it.kind])) {
      return val ? '<span class="todo-ro" title="无编辑权限，只读">' + esc(val) + '</span>' : '<span class="todo-na">—</span>';
    }
    if (field === 'project' && ST.rules && ST.rules.project_enabled && (ST.rules.projects || []).length) {
      const opts = [''].concat(ST.rules.projects);
      if (val && opts.indexOf(val) < 0) opts.push(val);
      return '<select class="todo-in" data-kind="' + it.kind + '" data-id="' + it.id + '" data-field="project" data-old="' + esc(val) + '">' +
        opts.map(o => '<option value="' + esc(o) + '"' + (o === val ? ' selected' : '') + '>' + esc(o || '—') + '</option>').join('') +
        '</select>';
    }
    return '<input class="todo-in" type="' + (type || 'text') + '" data-kind="' + it.kind +
      '" data-id="' + it.id + '" data-field="' + field + '" data-old="' + esc(val) +
      '" value="' + esc(val) + '" placeholder="点击填写">';
  }

  function catCell(it) {
    const canEdit = perm(NEED.edit[it.kind]) && (it.keys || {}).cat1;
    const text = it.cat || '';
    if (!canEdit) return text ? '<span class="todo-ro">' + esc(text) + '</span>' : '<span class="todo-na">—</span>';
    return '<button type="button" class="todo-cat-btn' + (text ? '' : ' is-empty') +
      '" data-cat-kind="' + it.kind + '" data-cat-id="' + it.id + '" title="点击修改异常分类">' +
      esc(text || '选择分类') + '</button>';
  }

  function row(it, i) {
    const k = keyOf(it);
    const td = today();
    const diff = it.due ? dayDiff(it.due, td) : null;
    const late = diff !== null && diff > 0;
    const dueToday = it.due === td;
    const lateTag = late
      ? '<span class="todo-late">逾期 ' + diff + '天</span>'
      : (dueToday ? '<span class="todo-today">今日到期</span>'
         : (diff !== null ? '<span class="todo-ok">剩 ' + (-diff) + '天</span>' : '<span class="todo-na">—</span>'));
    const canDone = perm(NEED.complete[it.kind]);
    const doneLabel = it.kind === 'exc' ? '关闭' : '完工';
    const doneTitle = canDone ? (doneLabel + '这条待办') : ('无权限：需要「' + (it.kind === 'exc' ? '关闭异常' : '计划编辑') + '」权限');
    return '<tr class="' + (late ? 'is-late' : '') + (ST.sel.has(k) ? ' is-sel' : '') + '">' +
      '<td class="c"><input type="checkbox" class="todo-ck" data-k="' + esc(k) + '"' + (ST.sel.has(k) ? ' checked' : '') + '></td>' +
      '<td class="c">' + (i + 1) + '</td>' +
      '<td class="c"><span class="todo-kind k-' + it.kind + '">' + KIND_NAME[it.kind] + '</span></td>' +
      '<td>' + cellInput(it, 'project', 'text') + '</td>' +
      '<td><button type="button" class="todo-link" data-jump-kind="' + it.kind + '" data-jump-pipe="' + esc(it.pipe_no) + '" title="定位到明细页">' + esc(it.pipe_no || '—') + '</button></td>' +
      '<td>' + cellInput(it, 'title', 'text') + '</td>' +
      '<td>' + catCell(it) + '</td>' +
      '<td>' + cellInput(it, 'owner', 'text') + '</td>' +
      '<td>' + cellInput(it, 'due', 'date') + '</td>' +
      '<td class="c">' + lateTag + '</td>' +
      '<td>' + cellInput(it, 'progress', 'text') + '</td>' +
      '<td>' + cellInput(it, 'note', 'text') + '</td>' +
      '<td class="c"><div class="todo-ops">' +
        '<button type="button" class="btn btn-xs btn-primary' + (canDone ? '' : ' perm-locked') + '" data-done-kind="' + it.kind +
          '" data-done-id="' + it.id + '"' + (canDone ? '' : ' disabled') + ' title="' + esc(doneTitle) + '">' + doneLabel + '</button>' +
        '<button type="button" class="btn btn-xs" data-jump-kind="' + it.kind + '" data-jump-pipe="' + esc(it.pipe_no) + '" title="打开明细页">定位</button>' +
      '</div></td>' +
    '</tr>';
  }

  function render() {
    if (!ensureShell()) return;
    renderSummary();
    syncFilterControls();
    const tbl = $('todoGrid'); if (!tbl) return;
    const list = visible();
    const head = '<thead><tr>' + COLS.map(c => {
      if (c.k === '_sel') {
        return '<th class="c" style="width:' + c.w + 'px"><input type="checkbox" id="todoSelAll" title="全选当前筛选结果"></th>';
      }
      return '<th style="min-width:' + c.w + 'px">' + esc(c.n) + '</th>';
    }).join('') + '</tr></thead>';
    const body = list.length
      ? '<tbody>' + list.map((it, i) => row(it, i)).join('') + '</tbody>'
      : '<tbody><tr><td colspan="' + COLS.length + '" class="todo-empty">' +
          (ST.ready ? (ST.items.length ? '当前筛选条件下暂无匹配待办，可点击「重置筛选」查看全部' : '太好了，当前没有未完成的待办！') : '加载中…') +
        '</td></tr></tbody>';
    tbl.innerHTML = head + body;
    const msgEl = $('todoBatchMsg');
    if (msgEl && ST.lastBatchHtml) msgEl.innerHTML = ST.lastBatchHtml;
    bindGrid();
    renderBatchBar();
  }

  function bindGrid() {
    const tbl = $('todoGrid'); if (!tbl) return;
    const all = $('todoSelAll');
    if (all) {
      all.addEventListener('change', () => {
        const list = visible();
        if (all.checked) list.forEach(it => ST.sel.add(keyOf(it)));
        else list.forEach(it => ST.sel.delete(keyOf(it)));
        render();
      });
    }
    tbl.querySelectorAll('.todo-ck').forEach(ck => ck.addEventListener('change', () => {
      if (ck.checked) ST.sel.add(ck.dataset.k);
      else ST.sel.delete(ck.dataset.k);
      ck.closest('tr').classList.toggle('is-sel', ck.checked);
      renderBatchBar();
    }));
    tbl.querySelectorAll('[data-done-id]').forEach(b => b.addEventListener('click', () => {
      if (b.disabled) return;
      done(b.dataset.doneKind, Number(b.dataset.doneId), b);
    }));
    tbl.querySelectorAll('[data-jump-pipe]').forEach(b => b.addEventListener('click', () => {
      openDetail(b.dataset.jumpKind, b.dataset.jumpPipe);
    }));
    tbl.querySelectorAll('[data-cat-id]').forEach(b => b.addEventListener('click', () => {
      const it = findItem(b.dataset.catKind, Number(b.dataset.catId));
      if (it) openCatModal(it);
    }));
    tbl.querySelectorAll('.todo-in').forEach(inp => {
      const old = inp.dataset.old || '';
      const restore = () => { inp.value = old; };
      inp.addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); inp.blur(); }
        else if (e.key === 'Escape') { restore(); inp.blur(); }
      });
      inp.addEventListener('change', async () => {
        const v = (inp.value || '').trim();
        if (v === (old || '').trim()) { restore(); return; }
        inp.disabled = true;
        try {
          await saveCell(inp.dataset.kind, Number(inp.dataset.id), inp.dataset.field, v);
          toast('已保存');
          await reload();
        } catch (e) {
          restore(); inp.disabled = false;
          toast('保存失败：' + e.message, true);
        }
      });
    });
  }

  /* ---------- 行内编辑 ---------- */
  function findItem(kind, id) {
    return ST.items.find(x => x.kind === kind && x.id === id) || null;
  }
  async function savePatch(kind, id, patch) {
    if (kind === 'exc') await api('exc/update', {id: id, patch: patch});
    else await api('plan/update', {id: id, patch: patch, inline: true});
  }
  async function saveCell(kind, id, field, value) {
    const it = findItem(kind, id);
    if (!it) throw new Error('记录已不存在');
    const col = (it.keys || {})[field];
    if (!col) throw new Error('该来源没有这一列');
    if (isKey(field)) throw new Error('定位键不允许在待办页修改');
    const patch = {}; patch[col] = value;
    await savePatch(kind, id, patch);
  }

  function openCatModal(it) {
    const cats = (ST.rules && ST.rules.cats) || [];
    const map = (ST.rules && ST.rules.map) || {};
    const on = !!(ST.rules && ST.rules.enabled);
    const cur1 = it.cat1 || '', cur2 = it.cat2 || '';
    const cat2Control = (c1, cur) => {
      const list = on && c1 ? (map[c1] || []) : null;
      if (list) {
        const opts = [''].concat(list.slice());
        if (cur && opts.indexOf(cur) < 0) opts.push(cur);
        return '<select id="cat2Sel">' + opts.map(o =>
          '<option value="' + esc(o) + '"' + (o === cur ? ' selected' : '') + '>' + esc(o || '（请选择小类）') + '</option>').join('') + '</select>';
      }
      return '<input id="cat2Sel" value="' + esc(cur) + '"' +
        (on && !c1 ? ' disabled placeholder="先选大类"' : ' placeholder="与异常管理口径一致"') + '>';
    };
    $('excModalTitle').textContent = '异常分类 · ' + (it.pipe_no || '');
    $('excModalBody').innerHTML =
      '<label class="full">异常大类<select id="cat1Sel">' + [''].concat(cats).map(o =>
        '<option value="' + esc(o) + '"' + (o === cur1 ? ' selected' : '') + '>' + esc(o || '（无异常）') + '</option>').join('') + '</select></label>' +
      '<label class="full">异常小类<span id="cat2Wrap">' + cat2Control(cur1, cur2) + '</span></label>';
    const c1 = $('cat1Sel');
    c1.onchange = () => { $('cat2Wrap').innerHTML = cat2Control(c1.value, ''); };
    $('excModalFoot').innerHTML = '<button class="btn" id="catCancel">取消</button><button class="btn btn-primary" id="catGo">保存</button>';
    $('catCancel').onclick = closeModal;
    $('catGo').onclick = async () => {
      const v1 = c1.value;
      const el2 = $('cat2Sel');
      const v2 = (el2 && el2.value || '').trim();
      if (v1 && !v2) { toast('请选择异常小类', true); return; }
      const patch = {};
      patch[it.keys.cat1] = v1;
      if (it.keys.cat2) patch[it.keys.cat2] = v1 ? v2 : '';
      closeModal();
      try {
        await savePatch(it.kind, it.id, patch);
        toast('已保存异常分类');
        await reload();
      } catch (e) { toast('保存失败：' + e.message, true); }
    };
    $('excMask').classList.add('active');
  }

  /* ---------- 批量操作栏 ---------- */
  function renderBatchBar() {
    const info = $('todoSelInfo'); if (!info) return;
    const vis = visible();
    const n = selItems().length;
    info.innerHTML = n
      ? ('已选 <b>' + n + '</b> / ' + vis.length + ' 项')
      : ('未选择（当前筛选共 ' + vis.length + ' 项）');
    const dis = n === 0 || ST.busy;
    const canDone = perm(NEED.complete.exc) || perm(NEED.complete.plan);
    const canEdit = perm(NEED.edit.exc) || perm(NEED.edit.plan);
    const canOwner = perm(NEED.owner.exc);
    const canDel = perm(NEED.delete.exc) || perm(NEED.delete.plan);

    const setBtn = (id, allowed, permLabel) => {
      const b = $(id); if (!b) return;
      b.classList.toggle('perm-locked', !allowed);
      b.disabled = dis || !allowed;
      b.title = !allowed ? ('无权限：需要「' + permLabel + '」权限') : (n === 0 ? '请先勾选待办项' : '');
    };
    setBtn('todoBatchDone', canDone, '计划编辑 / 关闭异常');
    setBtn('todoBatchShift', canEdit, '计划编辑 / 编辑明细');
    setBtn('todoBatchCat', canEdit, '计划编辑 / 编辑明细');
    setBtn('todoBatchProj', canEdit, '计划编辑 / 编辑明细');
    setBtn('todoBatchText', canEdit, '计划编辑 / 编辑明细');
    setBtn('todoBatchOwner', canOwner, '用户管理');
    setBtn('todoBatchDel', canDel, '计划删除 / 删除异常');

    const clr = $('todoBatchClear'); if (clr) clr.disabled = n === 0;
    const sa = $('todoSelAllBtn'); if (sa) sa.disabled = vis.length === 0;
    const si = $('todoSelInvBtn'); if (si) si.disabled = vis.length === 0;
    const dd = $('todoDoneDate'); if (dd && !dd.value) dd.value = today();
    syncSelAll();
  }

  function syncSelAll() {
    const all = $('todoSelAll'); if (!all) return;
    const list = visible();
    const on = list.filter(it => ST.sel.has(keyOf(it))).length;
    all.checked = !!list.length && on === list.length;
    all.indeterminate = on > 0 && on < list.length;
    all.disabled = !list.length;
  }

  function reportBatch(j, label) {
    const ok = j.ok || 0;
    const bad = (j.failed || []).filter(f => f.id);
    const notes = (j.failed || []).filter(f => !f.id);
    let msg = label + '：成功 ' + ok + ' 条';
    if (bad.length) msg += '，失败 ' + bad.length + ' 条';
    const detail = bad.slice(0, 5).map(f =>
      (KIND_NAME[f.kind] || '') + ' #' + f.id + (f.owner ? '（' + f.owner + '）' : '') + '：' + f.error);
    ST.lastBatchHtml = esc(msg) + (detail.length ? '<span class="todo-bmsg-detail">' +
      detail.map(esc).join('；') + (bad.length > 5 ? '；…另 ' + (bad.length - 5) + ' 条' : '') + '</span>' : '') +
      notes.map(f => '<span class="todo-bmsg-detail">' + esc(f.error) + '</span>').join('');
    const el = $('todoBatchMsg');
    if (el) el.innerHTML = ST.lastBatchHtml;
    toast(msg, bad.length > 0);
  }

  async function runBatch(action, value, label) {
    const items = selItems().map(it => ({kind: it.kind, id: it.id}));
    if (!items.length) { toast('先勾选待办', true); return; }
    ST.busy = true; renderBatchBar();
    try {
      const j = await api('todo/batch', {action: action, items: items, value: value});
      reportBatch(j, label);
      ST.sel.clear();
      await reload();
      refreshBadge();
      if (typeof ST.onChanged === 'function') ST.onChanged();
    } catch (e) {
      toast(label + '失败：' + e.message, true);
    } finally {
      ST.busy = false;
      renderBatchBar();
    }
  }

  /* ---------- 丰富的专用批量弹窗 ---------- */
  function openShiftModal() {
    const n = selItems().length;
    if (!n) { toast('先勾选待办', true); return; }
    $('excModalTitle').textContent = '批量顺延 / 修改截止日期 · 已选 ' + n + ' 项';
    $('excModalBody').innerHTML =
      '<div class="exc-form-note">支持两种方式：按原截止日期统一顺延/提前天数，或直接统一覆盖为指定日期。</div>' +
      '<label class="full">快捷顺延/提前' +
        '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">' +
          '<button type="button" class="btn btn-xs" data-qshift="1">+1 天</button>' +
          '<button type="button" class="btn btn-xs" data-qshift="2">+2 天</button>' +
          '<button type="button" class="btn btn-xs" data-qshift="3">+3 天</button>' +
          '<button type="button" class="btn btn-xs" data-qshift="7">+7 天</button>' +
          '<button type="button" class="btn btn-xs" data-qshift="-1">提前 1 天</button>' +
        '</div>' +
      '</label>' +
      '<label class="full">或自定义顺延天数（正数顺延、负数提前）<input id="bShiftDays" type="number" placeholder="如 3 或 -2"></label>' +
      '<label class="full">或直接覆盖为指定日期<input id="bExactDue" type="date" value="' + today() + '"></label>';
    $('excModalFoot').innerHTML =
      '<button class="btn" id="bCancel">取消</button>' +
      '<button class="btn" id="bGoShift">按天数顺延</button>' +
      '<button class="btn btn-primary" id="bGoExact">覆盖为指定日期</button>';
    $('excModalBody').querySelectorAll('[data-qshift]').forEach(btn => {
      btn.addEventListener('click', () => {
        const d = Number(btn.dataset.qshift);
        closeModal();
        runBatch('due_shift', d, '批量' + (d > 0 ? ('顺延 +' + d + '天') : ('提前 ' + (-d) + '天')));
      });
    });
    $('bCancel').onclick = closeModal;
    $('bGoShift').onclick = () => {
      const d = Number(($('bShiftDays').value || '').trim());
      if (!d || isNaN(d)) { toast('请输入非 0 整数天数', true); return; }
      closeModal();
      runBatch('due_shift', d, '批量顺延/提前');
    };
    $('bGoExact').onclick = () => {
      const v = ($('bExactDue').value || '').trim();
      if (!v) { toast('请选择日期', true); return; }
      closeModal();
      runBatch('due', v, '批量改截止日期');
    };
    $('excMask').classList.add('active');
  }

  function openBatchCatModal() {
    const n = selItems().length;
    if (!n) { toast('先勾选待办', true); return; }
    const cats = (ST.rules && ST.rules.cats) || [];
    const map = (ST.rules && ST.rules.map) || {};
    const on = !!(ST.rules && ST.rules.enabled);
    const cat2Ctrl = (c1) => {
      const list = on && c1 ? (map[c1] || []) : null;
      if (list) {
        return '<select id="bCat2">' + [''].concat(list).map(o =>
          '<option value="' + esc(o) + '">' + esc(o || '（请选择小类）') + '</option>').join('') + '</select>';
      }
      return '<input id="bCat2" placeholder="' + (on && !c1 ? '先选大类' : '填写异常小类') + '"' + (on && !c1 ? ' disabled' : '') + '>';
    };
    $('excModalTitle').textContent = '批量改异常分类 · 已选 ' + n + ' 项';
    $('excModalBody').innerHTML =
      '<div class="exc-form-note">异常与日计划两条来源均支持修改分类；选大类时必须同时选小类，清空大类则清空分类。</div>' +
      '<label class="full">异常大类<select id="bCat1">' + [''].concat(cats).map(o =>
        '<option value="' + esc(o) + '">' + esc(o || '（清空分类）') + '</option>').join('') + '</select></label>' +
      '<label class="full">异常小类<span id="bCat2Wrap">' + cat2Ctrl('') + '</span></label>';
    $('bCat1').onchange = () => { $('bCat2Wrap').innerHTML = cat2Ctrl($('bCat1').value); };
    $('excModalFoot').innerHTML = '<button class="btn" id="bCancel">取消</button><button class="btn btn-primary" id="bGo">执行修改</button>';
    $('bCancel').onclick = closeModal;
    $('bGo').onclick = () => {
      const c1 = $('bCat1').value;
      const c2 = ($('bCat2') && $('bCat2').value || '').trim();
      if (c1 && !c2) { toast('请选择或填写异常小类', true); return; }
      closeModal();
      runBatch('cat', {cat1: c1, cat2: c1 ? c2 : ''}, '批量改分类');
    };
    $('excMask').classList.add('active');
  }

  function openBatchProjModal() {
    const n = selItems().length;
    if (!n) { toast('先勾选待办', true); return; }
    const projs = (ST.rules && ST.rules.projects) || [];
    const useSel = !!(ST.rules && ST.rules.project_enabled && projs.length);
    $('excModalTitle').textContent = '批量改项目号 · 已选 ' + n + ' 项';
    $('excModalBody').innerHTML =
      '<label class="full">目标项目号' +
      (useSel
        ? '<select id="bProjVal">' + projs.map(p => '<option value="' + esc(p) + '">' + esc(p) + '</option>').join('') + '</select>'
        : '<input id="bProjVal" placeholder="输入项目号，如 F502">') +
      '</label>';
    $('excModalFoot').innerHTML = '<button class="btn" id="bCancel">取消</button><button class="btn btn-primary" id="bGo">执行修改</button>';
    $('bCancel').onclick = closeModal;
    $('bGo').onclick = () => {
      const v = ($('bProjVal').value || '').trim();
      if (!v) { toast('项目号不能为空', true); return; }
      closeModal();
      runBatch('project', v, '批量改项目号');
    };
    $('excMask').classList.add('active');
  }

  function openBatchTextModal() {
    const n = selItems().length;
    if (!n) { toast('先勾选待办', true); return; }
    $('excModalTitle').textContent = '批量写进展 / 备注 / 描述 · 已选 ' + n + ' 项';
    $('excModalBody').innerHTML =
      '<label class="full">目标字段<select id="bTextAct">' +
        '<option value="progress">追加进展（仅异常，不覆盖原文）</option>' +
        '<option value="note">追加备注（仅异常，不覆盖原文）</option>' +
        '<option value="title">覆盖异常描述（异常与日计划均生效）</option>' +
      '</select></label>' +
      '<label class="full">内容<input id="bTextVal" placeholder="填写要写入的内容"></label>';
    $('excModalFoot').innerHTML = '<button class="btn" id="bCancel">取消</button><button class="btn btn-primary" id="bGo">执行写入</button>';
    $('bCancel').onclick = closeModal;
    $('bGo').onclick = () => {
      const act = $('bTextAct').value;
      const v = ($('bTextVal').value || '').trim();
      if (!v) { toast('内容不能为空', true); return; }
      const names = {progress: '批量追加进展', note: '批量追加备注', title: '批量改描述'};
      closeModal();
      runBatch(act, v, names[act] || '批量写入');
    };
    $('excMask').classList.add('active');
    setTimeout(() => { try { $('bTextVal').focus(); } catch (e) {} }, 20);
  }

  function openBatchOwnerModal() {
    const n = selItems().length;
    if (!n) { toast('先勾选待办', true); return; }
    const owners = Array.from(new Set(ST.items.map(x => x.owner).filter(Boolean))).sort((a, b) => a.localeCompare(b, 'zh'));
    $('excModalTitle').textContent = '批量转派负责人 · 已选 ' + n + ' 项';
    $('excModalBody').innerHTML =
      '<div class="exc-form-note">统一修改「负责人/工程师」；如与目标人已有同管段记录冲突会被自动跳过并提示。</div>' +
      '<label class="full">新负责人姓名<input id="bOwnerVal" list="bOwnerDatalist" placeholder="输入或选择负责人姓名"></label>' +
      '<datalist id="bOwnerDatalist">' + owners.map(o => '<option value="' + esc(o) + '">').join('') + '</datalist>';
    $('excModalFoot').innerHTML = '<button class="btn" id="bCancel">取消</button><button class="btn btn-primary" id="bGo">确认转派</button>';
    $('bCancel').onclick = closeModal;
    $('bGo').onclick = () => {
      const v = ($('bOwnerVal').value || '').trim();
      if (!v) { toast('请输入负责人姓名', true); return; }
      closeModal();
      runBatch('owner', v, '批量转派');
    };
    $('excMask').classList.add('active');
    setTimeout(() => { try { $('bOwnerVal').focus(); } catch (e) {} }, 20);
  }

  function closeModal() {
    if (excApi() && EXC.closeModal) return EXC.closeModal();
    const m = $('excMask'); if (m) m.classList.remove('active');
  }

  /* ---------- 单条处理 ---------- */
  async function done(kind, id, btn) {
    const label = kind === 'exc' ? '关闭这条异常' : '把这条计划标记为完成';
    if (!confirm('确认' + label + '（完成日期 ' + today() + '）？')) return;
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = '处理中…';
    try {
      if (kind === 'exc') await api('exc/close', {ids: [Number(id)], done_date: today()});
      else await api('plan/complete', {ids: [Number(id)], actual_date: today()});
      toast(kind === 'exc' ? '已关闭' : '已完成');
      await reload();
      refreshBadge();
      if (typeof ST.onChanged === 'function') ST.onChanged();
    } catch (e) {
      toast('处理失败：' + e.message, true);
      btn.disabled = false; btn.textContent = old;
    }
  }

  function openDetail(kind, pipe) {
    if (!pipe) { toast('该记录没有管段号，无法定位'); return; }
    if (kind === 'exc' && excApi() && EXC.jumpToPipe) EXC.jumpToPipe(pipe);
    else if (kind === 'plan') {
      EXC.switchPage('plan');
      if (planApi() && PLAN.switchView) PLAN.switchView('detail');
      const q = $('planQ');
      if (q) { q.value = pipe; }
      if (planApi() && PLAN.init) PLAN.init();
    }
  }

  function exportXlsx() {
    const q = '?scope=' + encodeURIComponent(ST.scope || 'mine') + (ST.f.kind ? '&kind=' + ST.f.kind : '');
    window.location.href = '/api/todo/export' + q;
    toast('正在导出当前待办清单');
  }

  /* ---------- 绑定事件 ---------- */
  function bindShell() {
    const sum = $('todoSum');
    if (sum) sum.addEventListener('click', e => {
      const b = e.target.closest('[data-tkpi]'); if (!b) return;
      const [attr, val] = (b.getAttribute('data-tkpi') || '').split(':');
      if (attr === 'all') { ST.f.kind = ''; ST.f.dueState = ''; }
      else if (attr === 'kind') { ST.f.kind = val; ST.f.dueState = ''; }
      else if (attr === 'due') { ST.f.dueState = ST.f.dueState === val ? '' : val; }
      render();
    });

    const bindSel = (id, key, isInput) => {
      const el = $(id); if (!el) return;
      el.addEventListener(isInput ? 'input' : 'change', () => {
        ST.f[key] = el.value;
        render();
      });
    };
    bindSel('tfKind', 'kind');
    bindSel('tfProject', 'project');
    bindSel('tfCat1', 'cat1');
    bindSel('tfCat2', 'cat2');
    bindSel('tfOwner', 'owner');
    bindSel('tfDueState', 'dueState');
    bindSel('tfProgState', 'progState');
    bindSel('tfDueFrom', 'dueFrom');
    bindSel('tfDueTo', 'dueTo');
    bindSel('tfQ', 'q', true);

    const rst = $('tfReset');
    if (rst) rst.addEventListener('click', resetFilters);

    const sc = $('todoScope');
    if (sc) sc.addEventListener('change', async () => {
      ST.scope = sc.value === 'all' ? 'all' : 'mine';
      ST.scopeChosen = true;
      ST.sel.clear();
      await reload();
    });
    const ref = $('todoRefresh');
    if (ref) ref.addEventListener('click', reload);
    const exp = $('todoExport');
    if (exp) exp.addEventListener('click', exportXlsx);

    const sa = $('todoSelAllBtn');
    if (sa) sa.addEventListener('click', () => {
      visible().forEach(it => ST.sel.add(keyOf(it)));
      render();
    });
    const si = $('todoSelInvBtn');
    if (si) si.addEventListener('click', () => {
      visible().forEach(it => {
        const k = keyOf(it);
        if (ST.sel.has(k)) ST.sel.delete(k);
        else ST.sel.add(k);
      });
      render();
    });
    const clr = $('todoBatchClear');
    if (clr) clr.addEventListener('click', () => { ST.sel.clear(); render(); });

    const bd = $('todoBatchDone');
    if (bd) bd.addEventListener('click', () => {
      const dd = $('todoDoneDate');
      const v = (dd && dd.value) || today();
      if (!confirm('把选中的 ' + selItems().length + ' 项标记为完工/关闭（日期 ' + v + '）？')) return;
      runBatch('complete', v, '批量完工/关闭');
    });
    const bs = $('todoBatchShift'); if (bs) bs.addEventListener('click', openShiftModal);
    const bc = $('todoBatchCat'); if (bc) bc.addEventListener('click', openBatchCatModal);
    const bp = $('todoBatchProj'); if (bp) bp.addEventListener('click', openBatchProjModal);
    const bt = $('todoBatchText'); if (bt) bt.addEventListener('click', openBatchTextModal);
    const bo = $('todoBatchOwner'); if (bo) bo.addEventListener('click', openBatchOwnerModal);
    const bdel = $('todoBatchDel');
    if (bdel) bdel.addEventListener('click', () => {
      const n = selItems().length;
      if (!n) return;
      if (!confirm('确认永久删除选中的 ' + n + ' 条待办记录？（删除后无法恢复）')) return;
      runBatch('delete', '', '批量删除');
    });
    const dd = $('todoDoneDate');
    if (dd) dd.value = today();
  }

  /* ---------- 挂载 & 入口 ---------- */
  async function reload() {
    try {
      await fetchList();
      render();
      refreshBadge();
    } catch (e) {
      ST.ready = true;
      render();
      const tbl = $('todoGrid');
      if (tbl) tbl.innerHTML = '<tbody><tr><td class="todo-empty">' + esc(e.message) + '</td></tr></tbody>';
    }
  }

  async function mount(containerEl, opts) {
    if (!containerEl) return;
    ST.host = containerEl;
    ST.onChanged = (opts && opts.onChanged) || null;
    const mv = excApi() ? EXC.me() : null;
    const isAdmin = !!(mv && mv.role === 'admin');
    if (!isAdmin) {
      ST.scope = 'mine';
    } else if (!ST.scopeChosen) {
      ST.scope = 'all';
    }
    if (opts && opts.ownerFilter !== undefined && isAdmin) {
      ST.f.owner = opts.ownerFilter || '';
    }
    ensureShell();
    await reload();
  }

  window.TODO = {
    mount,
    enter: () => goTodo(),
    render,
    refreshBadge,
    reload,
    refreshPerm: () => { if (ST.host) render(); },
    isReady: () => ST.ready
  };

  window.addEventListener('focus', function () {
    if (excApi() && EXC.me && EXC.me()) refreshBadge();
  });
})();
