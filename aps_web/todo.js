/* 我的待办：按登录人汇总异常（解决人=我，未完成）+ 计划（主管=我，未完成）。
   数据口径由 server/todo.py 单一实现在服务端裁定，前端只做展示与处理动作。
   写操作仍走 /api/exc/close、/api/plan/complete，归属校验由服务端裁决（非管理员只能处理自己的）。 */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const ST = {items: [], counts: null, scope: 'mine', kind: '', ready: false, scopeChosen: false};
  const KIND_NAME = {exc: '异常', plan: '计划'};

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
  function perm(k) {
    return excApi() ? EXC.perm(k) : false;
  }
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
  function dueText(it) {
    if (!it.due) return '无截止日期';
    const n = dayDiff(today(), it.due);
    if (n === null) return '截止 ' + it.due;
    if (n < 0) return '截止 ' + it.due + '（逾期 ' + (-n) + ' 天）';
    if (n === 0) return '今天到期';
    if (n === 1) return '明天到期';
    return '还剩 ' + n + ' 天';
  }

  /* ---------- 数据 ---------- */
  async function fetchList() {
    // 显式传 scope：服务端「不传=按角色默认」，不传会让管理员回落到全部
    const r = await fetch('/api/todo/list?scope=' + encodeURIComponent(ST.scope || 'mine'),
      {headers: {'X-APS-Client': '1'}});
    if (!r.ok) throw new Error(r.status === 401 ? '请先登录后查看待办' : ('待办接口返回 ' + r.status));
    const j = await r.json();
    ST.items = j.items || [];
    ST.counts = j.counts || {total: 0};
    ST.scope = j.scope || 'mine';
    ST.ready = true;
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

  /* ---------- 渲染 ---------- */
  function renderSummary() {
    const el = $('todoSum'); if (!el) return;
    const c = ST.counts || {total: 0, exc: 0, plan: 0, overdue: 0};
    el.innerHTML =
      '<span class="todo-kpi">待办合计 <b>' + c.total + '</b></span>' +
      '<span class="todo-kpi">异常 <b>' + (c.exc || 0) + '</b></span>' +
      '<span class="todo-kpi">计划 <b>' + (c.plan || 0) + '</b></span>' +
      '<span class="todo-kpi' + (c.overdue ? ' bad' : '') + '">已逾期 <b>' + (c.overdue || 0) + '</b></span>' +
      '<span class="todo-kpi-note">' + (ST.scope === 'all' ? '当前显示：全部人员' : '当前显示：仅本人') + '</span>';
  }
  function card(it) {
    const late = it.due && it.due < today();
    const kindBtn = it.kind === 'exc'
      ? (perm('close') ? '关闭' : '')
      : (perm('plan_edit') ? '完成' : '');
    const statusCls = it.status === '已关闭' ? 'closed' : (late ? 'late' : 'wait');
    return '<div class="todo-card' + (late ? ' late' : '') + '" data-kind="' + esc(it.kind) + '">' +
      '<div class="todo-main">' +
        '<div class="todo-top">' +
          '<span class="todo-kind ' + esc(it.kind) + '">' + (KIND_NAME[it.kind] || '') + '</span>' +
          '<span class="todo-title">' + esc(it.title || '（无描述）') + '</span>' +
          '<span class="exc-status ' + statusCls + '">' + esc(it.status || '') + '</span>' +
        '</div>' +
        '<div class="todo-meta">' +
          (it.project ? '<span>' + esc(it.project) + '</span>' : '') +
          (it.pipe_no ? '<span>管段 ' + esc(it.pipe_no) + '</span>' : '') +
          (it.cat ? '<span>' + esc(it.cat) + '</span>' : '') +
          (it.owner ? '<span>负责人 ' + esc(it.owner) + '</span>' : '') +
          '<span class="todo-due' + (late ? ' bad' : '') + '">' + esc(dueText(it)) + '</span>' +
        '</div>' +
        (it.progress || it.note
          ? '<div class="todo-sub">' + esc(it.progress || '') + (it.note ? '｜' + esc(it.note) : '') + '</div>'
          : '') +
      '</div>' +
      '<div class="todo-ops">' +
        (kindBtn ? '<button class="btn btn-primary todo-done" data-id="' + esc(it.id) + '" data-kind="' +
          esc(it.kind) + '">' + kindBtn + '</button>' : '') +
        '<button class="btn todo-open" data-kind="' + esc(it.kind) + '" data-pipe="' +
          esc(it.pipe_no) + '">明细</button>' +
      '</div>' +
    '</div>';
  }
  function render() {
    const box = $('todoList'); if (!box) return;
    const kind = ST.kind;
    const list = ST.items.filter(it => !kind || it.kind === kind);
    renderSummary();
    if (!ST.ready) { box.innerHTML = '<div class="todo-empty">加载中…</div>'; return; }
    if (!list.length) {
      box.innerHTML = '<div class="todo-empty">' +
        (ST.scope === 'all' ? '当前没有待办' : '你名下暂无待办（异常看解决人、计划看主管）') + '</div>';
      return;
    }
    box.innerHTML = list.map(card).join('');
    box.querySelectorAll('.todo-done').forEach(b =>
      b.addEventListener('click', () => done(b.dataset.kind, b.dataset.id, b)));
    box.querySelectorAll('.todo-open').forEach(b =>
      b.addEventListener('click', () => openDetail(b.dataset.kind, b.dataset.pipe)));
  }

  /* ---------- 处理动作 ---------- */
  async function done(kind, id, btn) {
    const label = kind === 'exc' ? '关闭这条异常' : '把这条计划标记为完成';
    if (!confirm('确认' + label + '？')) return;
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = '处理中…';
    try {
      if (kind === 'exc') await api('exc/close', {ids: [Number(id)], done_date: today()});
      else await api('plan/complete', {ids: [Number(id)], actual_date: today()});
      toast(kind === 'exc' ? '已关闭' : '已完成');
      await fetchList();
      render();
      refreshBadge();
      syncModules(kind);
    } catch (e) {
      toast('处理失败：' + e.message, true);
      btn.disabled = false; btn.textContent = old;
    }
  }
  function syncModules(kind) {
    // 处理完把异常/计划模块里的数据也刷一遍，避免切过去还是旧数据
    try {
      if (kind === 'exc' && excApi() && EXC.switchPage) {
        // 明细页每次进入会重新 loadRows，无需强制刷新
      }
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

  /* ---------- 初始化 ---------- */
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
    const box = $('todoList');
    if (box && !ST.ready) box.innerHTML = '<div class="todo-empty">加载中…</div>';
    try {
      await fetchList();
      render();
      refreshBadge();
    } catch (e) {
      ST.ready = true;
      renderSummary();
      if (box) box.innerHTML = '<div class="todo-empty">' + esc(e.message) + '</div>';
    }
  }
  function bind() {
    const k = $('todoKind');
    if (k) k.addEventListener('change', () => { ST.kind = k.value; render(); });
    const s = $('todoScope');
    if (s) s.addEventListener('change', async () => {
      ST.scope = s.value === 'all' ? 'all' : 'mine';
      ST.scopeChosen = true;
      await enter();
    });
    const r = $('todoRefresh');
    if (r) r.addEventListener('click', enter);
  }
  window.TODO = {bind, enter, render, refreshBadge, reload: enter, isReady: () => ST.ready};
  document.addEventListener('DOMContentLoaded', bind);
  // 切回窗口时刷新角标，避免别处处理完待办后角标停在旧数字
  window.addEventListener('focus', function () { if (EXC.me && EXC.me()) refreshBadge(); });
})();
