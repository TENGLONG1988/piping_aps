/* 我的待办工作台：按登录人汇总异常（解决人=我，未完成）+ 计划（工程师=我，未完成）。
   数据口径由 server/todo.py 单一实现在服务端裁定；字段映射也由服务端下发（item.keys），
   前端只是「按服务端给的列名写回」，不自己猜哪条来源对应哪个列。
   写操作：
   - 行内编辑（截止/进展/备注）= 覆盖这一格，走各自模块的 update 接口；
   - 批量动作 = /api/todo/batch 逐条独立裁决，成功计数 + 逐条失败原因；
   - 批量「写进展/备注」是追加（多人续写不能互相覆盖），行内编辑是覆盖。
   权限与归属一律服务端裁决，前端只按权限显隐按钮。 */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const ST = {items: [], counts: null, scope: 'mine', kind: '', q: '', lateOnly: false,
              ready: false, scopeChosen: false, sel: new Set(), busy: false,
              keyFields: [], rules: {cats: [], enabled: false, map: {}}};
  const KIND_NAME = {exc: '异常', plan: '计划'};
  // 动作 → 需要的权限类目（与 server/todo.py ACTION_PERM 同口径，仅用于按钮显隐）
  const NEED = {complete: {exc: 'close', plan: 'plan_edit'},
                edit: {exc: 'edit', plan: 'plan_edit'},
                owner: {exc: 'users', plan: 'users'}};

  async function api(path, body) {
    const opt = body === undefined ? {} :
      {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)};
    const r = await fetch('/api/' + path, opt);
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || (j.errs && j.errs.length && j.errs.join('、')) ||
      ('接口 ' + path + ' 返回 ' + r.status));
    return j;
  }
  // EXC/PLAN 是脚本顶层 const，挂在全局词法作用域上而不是 window 属性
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
  function dayDiff(a, b) { // b - a，单位天
    if (!a || !b) return null;
    const d1 = new Date(a + 'T00:00:00'), d2 = new Date(b + 'T00:00:00');
    if (isNaN(d1) || isNaN(d2)) return null;
    return Math.round((d2 - d1) / 86400000);
  }
  const keyOf = it => it.kind + ':' + it.id;
  // 批量只作用于「当前筛选下可见且已勾选」的项：切到只看异常后，计划里的旧勾选不应被静默处理
  const selItems = () => visible().filter(it => ST.sel.has(keyOf(it)));

  /* ---------- 数据 ---------- */
  async function fetchList() {
    // 显式传 scope：服务端「不传=按角色默认」，不传会让管理员回落到全部
    const r = await fetch('/api/todo/list?scope=' + encodeURIComponent(ST.scope || 'mine'),
      {headers: {'X-APS-Client': '1'}});
    if (!r.ok) throw new Error(r.status === 401 ? '请先登录后查看待办' : ('待办接口返回 ' + r.status));
    const j = await r.json();
    ST.items = j.items || [];
    ST.counts = j.counts || {total: 0};
    ST.keyFields = j.key_fields || [];            // 定位键：唯一键的两半，页面只读
    ST.rules = j.rules || {cats: [], enabled: false, map: {}};  // 填写规范：级联下拉用
    ST.scope = j.scope || 'mine';
    ST.ready = true;
    // 选中的记录若已不在列表（被别人关了/被自己处理了）→ 清理，避免批量写成幽灵 id
    const alive = new Set(ST.items.map(keyOf));
    Array.from(ST.sel).forEach(k => { if (!alive.has(k)) ST.sel.delete(k); });
    return j;
  }

  /* ---------- 顶栏角标 ---------- */
  async function refreshBadge() {
    const el = $('todoBadge'); if (!el) return;
    let j;
    try {
      const r = await fetch('/api/todo/list', {headers: {'X-APS-Client': '1'}});
      if (!r.ok) { el.innerHTML = ''; return; }  // 未登录不显示
      j = await r.json();
    } catch (e) { el.innerHTML = ''; return; }
    const n = (j.counts && j.counts.total) || 0;
    if (!n) { el.innerHTML = ''; return; }
    const od = (j.counts && j.counts.overdue) || 0;
    el.innerHTML = '<button class="chip chip-todo" id="todoBtn" title="' +
      ('我的待办 ' + n + ' 项' + (od ? '，其中逾期 ' + od + ' 项' : '')) + '">' +
      '<span class="todo-dot' + (od ? ' bad' : '') + '"></span>待办 <b>' + n + '</b></button>';
    const b = $('todoBtn');
    if (b) b.addEventListener('click', () => goTodo());
  }
  function goTodo() {
    if (excApi() && EXC.switchPage) EXC.switchPage('todo');
    render();
  }

  /* ---------- 汇总 ---------- */
  function renderSummary() {
    const el = $('todoSum'); if (!el) return;
    const c = ST.counts || {total: 0, exc: 0, plan: 0, overdue: 0};
    // 概览标签即筛选入口：点「异常 / 计划」只看该分类，点「待办合计」回到全部。
    // 与顶部 #todoKind 下拉共用 ST.kind，单一口径，不另存状态。
    const kpi = (kind, label, n) =>
      '<button type="button" class="todo-kpi kpi-btn' + (ST.kind === kind ? ' is-on' : '') +
      '" data-kpi-kind="' + kind + '" title="只看' + (kind ? label : '全部待办') + '">' +
      label + ' <b>' + n + '</b></button>';
    el.innerHTML =
      kpi('', '待办合计', c.total) +
      kpi('exc', '异常', c.exc || 0) +
      kpi('plan', '计划', c.plan || 0) +
      '<span class="todo-kpi' + (c.overdue ? ' bad' : '') + '">已逾期 <b>' + (c.overdue || 0) + '</b></span>' +
      '<span class="todo-kpi-note">' + (ST.scope === 'all' ? '当前显示：全部人员' : '当前显示：仅本人') + '</span>';
  }

  /* ---------- 筛选 ---------- */
  function visible() {
    const q = (ST.q || '').trim().toLowerCase();
    return ST.items.filter(it => {
      if (ST.kind && it.kind !== ST.kind) return false;
      if (ST.lateOnly && !(it.due && it.due < today())) return false;
      if (!q) return true;
      return [it.pipe_no, it.title, it.owner, it.project, it.cat]
        .some(v => String(v || '').toLowerCase().indexOf(q) >= 0);
    });
  }

  /* ---------- 表格 ---------- */
  const COLS = [
    {k: '_sel', n: '', w: 34},
    {k: 'seq', n: '序号', w: 46},
    {k: 'kind', n: '来源', w: 56},
    {k: 'project', n: '项目号', w: 92},
    {k: 'pipe_no', n: '管段号', w: 118},
    {k: 'title', n: '异常描述', w: 210},
    {k: 'cat', n: '异常分类', w: 150},
    {k: 'owner', n: '负责人', w: 78},
    {k: 'due', n: '截止日期', w: 116},
    {k: 'late', n: '逾期', w: 74},
    {k: 'progress', n: '进展（仅异常）', w: 160},
    {k: 'note', n: '备注（仅异常）', w: 130},
    {k: 'ops', n: '操作', w: 112},
  ];
  // 定位键：服务端下发（管段号 + 负责人），改动它等于换一条记录，所以只读
  const isKey = f => ST.keyFields.indexOf(f) >= 0;

  // 行内单元格：服务端给了列名 + 有编辑权限 + 非定位键 → 真输入框，否则如实只读
  function cellInput(it, field, type) {
    const col = (it.keys || {})[field];
    const val = it[field] || '';
    if (!col) return '<span class="todo-na" title="该来源没有这一列">—</span>';
    if (isKey(field)) {
      return '<span class="todo-key" title="定位键（管段号 + 负责人）：改动等于换一条记录，' +
        '请到明细页处理">' + esc(val || '—') + '</span>';
    }
    if (!perm(NEED.edit[it.kind])) {
      return val ? '<span class="todo-ro" title="无「' + (it.kind === 'exc' ? '编辑明细' : '计划编辑') +
        '」权限，只读">' + esc(val) + '</span>' : '<span class="todo-na">—</span>';
    }
    if (field === 'project' && ST.rules && ST.rules.project_enabled && (ST.rules.projects || []).length) {
      const opts = (it.kind === 'exc' ? [''] : []).concat(ST.rules.projects);
      if (val && opts.indexOf(val) < 0) opts.push(val);
      return '<select class="todo-cell" data-kind="' + esc(it.kind) +
        '" data-id="' + esc(it.id) + '" data-field="project" title="按项目号填写规范选择">' +
        opts.map(o => '<option value="' + esc(o) + '"' + (o === val ? ' selected' : '') + '>' + esc(o || '（空）') + '</option>').join('') + '</select>';
    }
    return '<input class="todo-cell" type="' + type + '" data-kind="' + esc(it.kind) +
      '" data-id="' + esc(it.id) + '" data-field="' + esc(field) + '" value="' + esc(val) + '"' +
      (type === 'date' ? '' : ' placeholder="点此填写"') + ' title="改完回车或点别处保存">';
  }

  // 异常大类 + 小类是同一个约束的两半，必须一起改：点开弹窗按规范级联选择
  function catCell(it) {
    if (!(it.keys || {}).cat1) return '<span class="todo-na">—</span>';
    const txt = [it.cat1, it.cat2].filter(Boolean).join(' / ');
    if (!perm(NEED.edit[it.kind])) {
      return txt ? '<span class="todo-ro">' + esc(txt) + '</span>' : '<span class="todo-na">—</span>';
    }
    return '<button type="button" class="todo-catbtn" data-kind="' + esc(it.kind) +
      '" data-id="' + esc(it.id) + '" title="点击选择异常大类与小类（按填写规范级联）">' +
      (txt ? esc(txt) : '<span class="todo-na">未填</span>') + '</button>';
  }

  function row(it, seq) {
    const late = it.due && it.due < today();
    const nd = late ? dayDiff(it.due, today()) : null;
    const canDone = perm(NEED.complete[it.kind]);
    return '<tr class="' + (late ? 'late' : '') + '" data-key="' + esc(keyOf(it)) + '">' +
      '<td class="c-sel"><input type="checkbox" class="todo-cb" data-key="' + esc(keyOf(it)) + '"' +
        (ST.sel.has(keyOf(it)) ? ' checked' : '') + '></td>' +
      '<td class="c-seq">' + seq + '</td>' +
      '<td><span class="todo-kind ' + esc(it.kind) + '">' + (KIND_NAME[it.kind] || '') + '</span></td>' +
      '<td class="c-proj">' + cellInput(it, 'project', 'text') + '</td>' +
      '<td class="c-pipe">' + cellInput(it, 'pipe_no', 'text') + '</td>' +
      '<td class="c-title">' + cellInput(it, 'title', 'text') + '</td>' +
      '<td class="c-cat">' + catCell(it) + '</td>' +
      '<td>' + esc(it.owner || '—') + '</td>' +
      '<td>' + cellInput(it, 'due', 'date') + '</td>' +
      '<td class="c-late">' + (nd !== null ? '<span class="todo-late">逾期 ' + nd + ' 天</span>' : '<span class="todo-na">—</span>') + '</td>' +
      '<td class="c-prog">' + cellInput(it, 'progress', 'text') + '</td>' +
      '<td class="c-note">' + cellInput(it, 'note', 'text') + '</td>' +
      '<td class="c-ops">' +
        (canDone ? '<button class="btn btn-primary todo-done" data-kind="' + esc(it.kind) +
          '" data-id="' + esc(it.id) + '" style="padding:2px 8px">' +
          (it.kind === 'exc' ? '关闭' : '完成') + '</button>' : '<span class="ro-tag">只读</span>') +
        '<button class="btn todo-open" data-kind="' + esc(it.kind) + '" data-pipe="' +
          esc(it.pipe_no) + '" style="padding:2px 6px">明细</button>' +
      '</td></tr>';
  }

  function render() {
    renderSummary();
    const box = $('todoGrid'); if (!box) return;
    if (!ST.ready) { box.innerHTML = '<tbody><tr><td class="todo-empty">加载中…</td></tr></tbody>'; return; }
    const list = visible();
    if (!list.length) {
      const why = ST.items.length ? '当前筛选条件下没有待办' :
        (ST.scope === 'all' ? '当前没有待办' : '你名下暂无待办（异常与计划均按工程师汇总）');
      box.innerHTML = '<tbody><tr><td class="todo-empty">' + why + '</td></tr></tbody>';
      renderBatchBar();
      return;
    }
    box.innerHTML = '<thead><tr>' + COLS.map(c =>
        '<th' + (c.w ? ' style="width:' + c.w + 'px"' : '') + '>' + c.n + '</th>').join('') +
      '</tr></thead><tbody>' + list.map((it, i) => row(it, i + 1)).join('') + '</tbody>';
    bindRows(box);
    renderBatchBar();
  }

  function bindRows(box) {
    box.querySelectorAll('.todo-cb').forEach(cb => cb.addEventListener('change', () => {
      const k = cb.dataset.key;
      if (cb.checked) ST.sel.add(k); else ST.sel.delete(k);
      renderBatchBar();
      syncSelAll();
    }));
    box.querySelectorAll('.todo-done').forEach(b => b.addEventListener('click', () => {
      done(b.dataset.kind, b.dataset.id, b);
    }));
    box.querySelectorAll('.todo-open').forEach(b => b.addEventListener('click', () => {
      openDetail(b.dataset.kind, b.dataset.pipe);
    }));
    box.querySelectorAll('.todo-catbtn').forEach(b => b.addEventListener('click', () => {
      const it = findItem(b.dataset.kind, Number(b.dataset.id));
      if (it) openCatModal(it);
    }));
    box.querySelectorAll('.todo-cell').forEach(inp => {
      const old = inp.value;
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

  /* ---------- 行内编辑（覆盖这些格） ---------- */
  function findItem(kind, id) {
    return ST.items.find(x => x.kind === kind && x.id === id) || null;
  }
  // 写回统一入口：异常走 /api/exc/update、计划走 /api/plan/update，
  // 校验与填写规范由服务端单一实现裁决（前端只是把列名照抄回去）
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

  /* ---------- 异常分类弹窗（大类 + 小类一起改，按规范级联） ---------- */
  function openCatModal(it) {
    const cats = (ST.rules && ST.rules.cats) || [];
    const map = (ST.rules && ST.rules.map) || {};
    const on = !!(ST.rules && ST.rules.enabled);
    const cur1 = it.cat1 || '', cur2 = it.cat2 || '';
    // 小类控件：规范启用且已选大类 → 下拉（只列规范内的小类）；否则文本框
    const cat2Control = (c1, cur) => {
      const list = on && c1 ? (map[c1] || []) : null;
      if (list) {
        const opts = [''].concat(list.slice());
        if (cur && opts.indexOf(cur) < 0) opts.push(cur);  // 存量不合规值先留着，保存时会被规范拦下并提示
        return '<select id="cat2Sel">' + opts.map(o =>
          '<option value="' + esc(o) + '"' + (o === cur ? ' selected' : '') + '>' +
          esc(o || '（请选择小类）') + '</option>').join('') + '</select>';
      }
      return '<input id="cat2Sel" value="' + esc(cur) + '"' +
        (on && !c1 ? ' disabled placeholder="先选大类"' : ' placeholder="与异常管理口径一致"') + '>';
    };
    $('excModalTitle').textContent = '异常分类 · ' + (it.pipe_no || '');
    $('excModalBody').innerHTML =
      '<label class="full">异常大类<select id="cat1Sel">' + [''].concat(cats).map(o =>
        '<option value="' + esc(o) + '"' + (o === cur1 ? ' selected' : '') + '>' +
        esc(o || '（无异常）') + '</option>').join('') + '</select></label>' +
      '<label class="full">异常小类<span id="cat2Wrap">' + cat2Control(cur1, cur2) + '</span></label>' +
      (on
        ? '<div class="exc-form-note">小类必须属于大类，按「异常管理 → 填写设置」的规范校验；保存时服务端会再复核一次。</div>'
        : '<div class="exc-form-note">填写规范尚未启用，小类可自由填写；保存时服务端按当前规范复核。</div>');
    const c1 = $('cat1Sel');
    c1.onchange = () => { $('cat2Wrap').innerHTML = cat2Control(c1.value, ''); };
    $('excModalFoot').innerHTML = '<button class="btn" id="catCancel">取消</button>' +
      '<button class="btn btn-primary" id="catGo">保存</button>';
    $('catCancel').onclick = closeModal;
    $('catGo').onclick = async () => {
      const v1 = c1.value;
      const el2 = $('cat2Sel');
      const v2 = (el2 && el2.value || '').trim();
      // 大类小类是一个整体：选了大类就必须选小类，不让人把分类改成半截
      if (v1 && !v2) { toast('请选择异常小类（选了大类就必须选小类）', true); return; }
      const patch = {};
      patch[it.keys.cat1] = v1;
      if (it.keys.cat2) patch[it.keys.cat2] = v1 ? v2 : '';  // 清空大类就一起清小类
      closeModal();
      try {
        await savePatch(it.kind, it.id, patch);
        toast('已保存异常分类');
        await reload();
      } catch (e) { toast('保存失败：' + e.message, true); }
    };
    $('excMask').classList.add('active');
  }

  /* ---------- 批量操作条 ---------- */
  function renderBatchBar() {
    const info = $('todoSelInfo'); if (!info) return;
    const n = selItems().length;   // 与 selItems 同口径：只算当前筛选下可见且已选
    info.textContent = n ? ('已选 ' + n + ' 项') : '未选择（勾选左侧方框后可批量处理）';
    const dis = n === 0 || ST.busy;
    const canDone = perm(NEED.complete.exc) || perm(NEED.complete.plan);
    const canEdit = perm(NEED.edit.exc) || perm(NEED.edit.plan);
    [['todoBatchDone', canDone], ['todoBatchEdit', canEdit]].forEach(p => {
      const b = $(p[0]); if (!b) return;
      b.disabled = dis || !p[1];
      b.title = !p[1] ? '无对应修改权限，请联系管理员开通' : (n === 0 ? '先勾选待办' : '');
    });
    const clr = $('todoBatchClear'); if (clr) clr.disabled = n === 0;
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
    const bad = (j.failed || []).filter(f => f.id);  // id=0 是汇总性提示，单独展示
    const notes = (j.failed || []).filter(f => !f.id);
    let msg = label + '：成功 ' + ok + ' 条';
    if (bad.length) msg += '，失败 ' + bad.length + ' 条';
    const el = $('todoBatchMsg');
    if (el) {
      const detail = bad.slice(0, 5).map(f =>
        (KIND_NAME[f.kind] || '') + ' #' + f.id + (f.owner ? '（' + f.owner + '）' : '') + '：' + f.error);
      el.innerHTML = esc(msg) + (detail.length ? '<span class="todo-bmsg-detail">' +
        detail.map(esc).join('；') + (bad.length > 5 ? '；…另 ' + (bad.length - 5) + ' 条' : '') + '</span>' : '') +
        notes.map(f => '<span class="todo-bmsg-detail">' + esc(f.error) + '</span>').join('');
    }
    toast(msg, bad.length > 0);
  }

  async function runBatch(action, value, label) {
    const items = selItems().map(it => ({kind: it.kind, id: it.id}));
    if (!items.length) { toast('先勾选待办', true); return; }
    ST.busy = true; renderBatchBar();
    const btnIds = ['todoBatchDone', 'todoBatchEdit', 'todoBatchClear'];
    btnIds.forEach(id => { const b = $(id); if (b) b.disabled = true; });
    try {
      const j = await api('todo/batch', {action: action, items: items, value: value});
      reportBatch(j, label);
      ST.sel.clear();
      await reload();
      refreshBadge();
    } catch (e) {
      toast(label + '失败：' + e.message, true);
    } finally {
      ST.busy = false;
      renderBatchBar();
    }
  }

  /* ---------- 批量编辑弹窗（改期 / 追加进展 / 追加备注 / 转派） ---------- */
  const BATCH_ACTIONS = [
    {v: 'due', n: '改截止日期（覆盖）', hint: '两条来源都改：异常改「要求完成日期」，计划改「计划完成日期」', type: 'date'},
    {v: 'progress', n: '追加进展（不动原文）', hint: '仅异常侧有「进展」列；追加到末尾，多人续写不会互相覆盖，计划行会如实跳过', type: 'text'},
    {v: 'note', n: '追加备注（不动原文）', hint: '仅异常侧有「备注」列；追加到末尾，计划行会如实跳过', type: 'text'},
    {v: 'owner', n: '转派负责人', hint: '统一修改「工程师」；需用户管理权限，撞唯一键会被拒', type: 'text', need: 'owner'},
  ];
  function openBatchModal() {
    const n = selItems().length;
    if (!n) { toast('先勾选待办', true); return; }
    const acts = BATCH_ACTIONS.filter(a => !a.need || perm(NEED[a.need].exc));
    if (!acts.length) { toast('没有可用的批量动作权限', true); return; }
    $('excModalTitle').textContent = '批量编辑 · 已选 ' + n + ' 项';
    $('excModalBody').innerHTML =
      '<div class="exc-form-note">批量「改截止日期」是覆盖；「追加进展/备注」是在原文后面续写，不覆盖已有内容。' +
      '每条独立裁决，失败会逐条列出原因。</div>' +
      '<label class="full">动作<select id="batchAct">' + acts.map(a =>
        '<option value="' + a.v + '">' + esc(a.n) + '</option>').join('') + '</select></label>' +
      '<label class="full" id="batchValWrap">内容<input id="batchVal" type="' + acts[0].type + '"' +
        (acts[0].type === 'date' ? ' value="' + today() + '"' : ' placeholder="填要写入的内容"') + '></label>' +
      '<div class="exc-form-note" id="batchHint">' + esc(acts[0].hint) + '</div>';
    $('excModalFoot').innerHTML = '<button class="btn" id="batchCancel">取消</button>' +
      '<button class="btn btn-primary" id="batchGo">执行</button>';
    const sel = $('batchAct'), val = $('batchVal');
    sel.onchange = () => {
      const a = acts.find(x => x.v === sel.value) || acts[0];
      val.type = a.type;
      if (a.type === 'date') { if (!val.value) val.value = today(); }
      else { val.value = ''; val.placeholder = '填要写入的内容'; }
      $('batchHint').textContent = a.hint;
    };
    $('batchCancel').onclick = closeModal;
    $('batchGo').onclick = async () => {
      const a = acts.find(x => x.v === sel.value) || acts[0];
      const v = (val.value || '').trim();
      if (!v) { toast('内容不能为空', true); return; }
      closeModal();
      await runBatch(a.v, v, a.n.replace(/（.*?）/g, ''));
      if (a.v === 'owner') refreshSelfName();
    };
    $('excMask').classList.add('active');
    setTimeout(() => { try { val.focus(); } catch (e) {} }, 30);
  }
  function closeModal() {
    if (excApi() && EXC.closeModal) return EXC.closeModal();
    const m = $('excMask'); if (m) m.classList.remove('active');
  }
  function refreshSelfName() {
    // 转派走的是改「解决人/工程师」，自己名下的待办会随之变化，重载即可
    reload();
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
      syncModules(kind);
    } catch (e) {
      toast('处理失败：' + e.message, true);
      btn.disabled = false; btn.textContent = old;
    }
  }
  function syncModules(kind) {
    try {
      if (kind === 'plan' && planApi() && PLAN.init) PLAN.init();
    } catch (e) { /* 刷新失败不影响待办页 */ }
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

  /* ---------- 导出 ---------- */
  function exportXlsx() {
    const q = '?scope=' + encodeURIComponent(ST.scope || 'mine') + (ST.kind ? '&kind=' + ST.kind : '');
    window.location.href = '/api/todo/export' + q;
    toast('正在导出当前待办清单');
  }

  /* ---------- 初始化 ---------- */
  async function reload() {
    await fetchList();
    render();
  }
  async function enter() {
    renderSummary();
    const sc = $('todoScope');
    const mv = excApi() ? EXC.me() : null;
    const isAdmin = !!(mv && mv.role === 'admin');
    if (sc) {
      sc.style.display = isAdmin ? '' : 'none';
      if (!isAdmin) { sc.value = 'mine'; ST.scope = 'mine'; }
      else if (!ST.scopeChosen) { sc.value = 'all'; ST.scope = 'all'; } // 管理员默认全局视角
    }
    const box = $('todoGrid');
    if (box && !ST.ready) box.innerHTML = '<tbody><tr><td class="todo-empty">加载中…</td></tr></tbody>';
    try {
      await fetchList();
      render();
      refreshBadge();
    } catch (e) {
      ST.ready = true;
      renderSummary();
      if (box) box.innerHTML = '<tbody><tr><td class="todo-empty">' + esc(e.message) + '</td></tr></tbody>';
    }
  }
  function bind() {
    const k = $('todoKind');
    if (k) k.addEventListener('change', () => { ST.kind = k.value; ST.sel.clear(); render(); });
    // 概览标签点选：异常 / 计划 / 合计，与 #todoKind 共用 ST.kind（事件委托，标签每次重渲染都有效）
    const sum = $('todoSum');
    if (sum) sum.addEventListener('click', e => {
      const b = e.target.closest('[data-kpi-kind]'); if (!b) return;
      ST.kind = b.getAttribute('data-kpi-kind') || '';
      if (k) k.value = ST.kind;   // 下拉与胶囊双向同步，避免两处状态漂移
      ST.sel.clear();
      render();
    });
    const s = $('todoScope');
    if (s) s.addEventListener('change', async () => {
      ST.scope = s.value === 'all' ? 'all' : 'mine';
      ST.scopeChosen = true;
      ST.sel.clear();
      await enter();
    });
    const r = $('todoRefresh');
    if (r) r.addEventListener('click', enter);
    const q = $('todoQ');
    if (q) q.addEventListener('input', () => { ST.q = q.value; render(); });
    const lo = $('todoLateOnly');
    if (lo) lo.addEventListener('change', () => { ST.lateOnly = lo.checked; render(); });
    const all = $('todoSelAll');
    if (all) all.addEventListener('change', () => {
      const list = visible();
      if (all.checked) list.forEach(it => ST.sel.add(keyOf(it)));
      else list.forEach(it => ST.sel.delete(keyOf(it)));
      render();
    });
    const bd = $('todoBatchDone');
    if (bd) bd.addEventListener('click', () => {
      const dd = $('todoDoneDate');
      const v = (dd && dd.value) || today();
      if (!confirm('把选中的 ' + selItems().length + ' 项标记为完成（日期 ' + v + '）？')) return;
      runBatch('complete', v, '批量完成');
    });
    const be = $('todoBatchEdit');
    if (be) be.addEventListener('click', openBatchModal);
    const bc = $('todoBatchClear');
    if (bc) bc.addEventListener('click', () => { ST.sel.clear(); render(); });
    const ex = $('todoExport');
    if (ex) ex.addEventListener('click', exportXlsx);
    const dd = $('todoDoneDate');
    if (dd) dd.value = today();
  }
  window.TODO = {bind, enter, render, refreshBadge, reload: enter, isReady: () => ST.ready};
  document.addEventListener('DOMContentLoaded', bind);
  // 切回窗口时刷新角标，避免别处处理完待办后角标停在旧数字
  window.addEventListener('focus', function () { if (EXC.me && EXC.me()) refreshBadge(); });
})();
