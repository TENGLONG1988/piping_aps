/* ---------- 异常管理页：顶部页签切换 + 数据层 ----------
   接口统一走 /api/exc/*，契约见 spec/cloud-contract.json。
   仅有后端时可用；本地静态演示显示提示，不伪造数据。 */
const EXC = (function () {
  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const F2K = {'项目':'project','提出日期':'raise_date','提出人':'raiser','管段号':'pipe_no','异常大类':'cat1',
    '异常小类':'cat2','异常描述':'descr','主管':'solver','要求完成日期':'due_date',
    '处理状态':'status','实际完成日期':'done_date','解决天数':'solve_days','进展':'progress','备注':'note'};
  /* 列显示名用短名控制列宽(标题长度决定列宽); 编辑表单/导入匹配/导出仍用后端全名, 互不影响 */
  const COLS = [
    {k:'_sel',n:'',w:34,ro:true},
    {k:'seq',n:'序号',w:56,ro:true},
    {k:'project',n:'项目',w:120},
    {k:'raise_date',n:'提出',w:110},
    {k:'raiser',n:'提出人',w:90},
    {k:'pipe_no',n:'管段号',w:110},
    {k:'cat1',n:'大类',w:90,type:'cats'},
    {k:'cat2',n:'小类',w:110},
    {k:'descr',n:'描述',w:240},
    {k:'solver',n:'工程师',w:100},
    {k:'due_date',n:'应完成',w:118},
    {k:'status',n:'状态',w:96,ro:true},
    {k:'done_date',n:'实完成',w:118},
    {k:'solve_days',n:'周期',w:88,ro:true},
    {k:'progress',n:'进展',w:220},
    {k:'note',n:'备注',w:160},
    {k:'_op',n:'操作',w:100,ro:true}
  ];
  const EDITABLE = ['项目','提出日期','提出人','管段号','异常大类','异常小类','异常描述',
    '主管','要求完成日期','实际完成日期','进展','备注'];
  const REQUIRED = ['提出日期','提出人','管段号','异常大类','异常小类','异常描述','主管','要求完成日期'];
  const ST = {rows:[],meta:{fields:[],cats:[],statuses:[]},sel:new Set(),selCell:null,
    view:'overview',cloud:false,who:'',timer:null,report:null,colFilter:{},user:null,
    boardCat1:'',boardSolver:'',boardDays:14};
  const ROLE_NAMES = {admin:'管理员',editor:'编辑',viewer:'只读',pending:'待审批'};

  async function api(path, body) {
    const opt = body === undefined ? {} :
      {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};
    const r = await fetch('/api/exc/' + path, opt);
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || (j.errs && j.errs.length && j.errs.join('、')) ||
      ('接口 ' + path + ' 返回 ' + r.status));
    return j;
  }
  async function authApi(path, body) {
    const opt = body === undefined ? {} :
      {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};
    const r = await fetch('/api/auth/' + path, opt);
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || (j.errs && j.errs.length && j.errs.join('、')) ||
      ('接口 ' + path + ' 返回 ' + r.status));
    return j;
  }
  function perm(k) {
    // 细粒度判权: 以服务端下发的 perms 字典为准(与后端 EXC_WRITE_PERM 同源)
    return ST.cloud && ST.user && ST.user.perms && !!ST.user.perms[k];
  }
  const PERM_LIST = [
    'cut_import','cut_run','cut_report','cut_params',
    'plan_edit','plan_delete',
    'energy_edit',
    'project_import','project_demand_import','project_manage',
    'add','import','edit','close','delete','revert','rules',
    'users'
  ];
  const PERM_NAMES = {
    cut_import:'导入原始表',cut_run:'执行排程',cut_report:'工人报工',cut_params:'排程参数',
    plan_edit:'计划编辑',plan_delete:'计划删除',
    energy_edit:'能源管理',
    project_import:'管段状态导入',project_demand_import:'需求计划导入',project_manage:'项目规则与异常',
    add:'登记异常',import:'导入Excel',edit:'编辑明细',close:'关闭异常',
    delete:'删除异常',revert:'改动回退',rules:'修改规范',
    users:'用户管理'
  };
  const PERM_GROUPS = [
    {title:'下料作业', keys:['cut_import','cut_run','cut_report','cut_params']},
    {title:'计划管理', keys:['plan_edit','plan_delete']},
    {title:'能源管理', keys:['energy_edit']},
    {title:'项目看板', keys:['project_import','project_demand_import','project_manage']},
    {title:'异常管理', keys:['add','import','edit','close','delete','revert','rules']},
    {title:'系统管理', keys:['users']}
  ];
  function toast(msg, bad) {
    const t = $('toast'); if (!t) return;
    t.textContent = msg; t.className = 'toast show' + (bad ? ' bad' : '');
    setTimeout(() => t.className = 'toast', 2600);
  }
  function who() {
    ST.who = ($('excWho') && $('excWho').value.trim()) || (ST.user && ST.user.name) || localStorage.getItem('aps_exc_who') || '未署名';
    return ST.who;
  }
  function statusTag(v) {
    const cls = v === '已关闭' ? 'closed' : (v === '已延期' ? 'late' : 'wait');
    return '<span class="exc-status ' + cls + '">' + esc(v) + '</span>';
  }

  /* ---------- 页签切换 ---------- */
  let _curSettingsTab = 'biz';
  function openSettingsTab(tab) {
    const canUsers = perm('users');
    let t = (tab === 'workshops' || tab === 'auth') ? (canUsers ? tab : 'biz') : 'biz';
    _curSettingsTab = t;
    const tw = $('setTabWorkshops'); if (tw) tw.style.display = canUsers ? '' : 'none';
    const ta = $('setTabAuth'); if (ta) ta.style.display = canUsers ? '' : 'none';
    document.querySelectorAll('#settingsTabs .set-tab').forEach(b => {
      b.classList.toggle('active', b.dataset.setTab === t);
    });
    document.querySelectorAll('#app-rules .set-pane').forEach(p => {
      p.classList.toggle('active', p.dataset.setPane === t);
    });
    if (t === 'biz') {
      if (!ST.cloud) init().then(() => renderRules());
      else renderRules();
    } else if (t === 'auth' || t === 'workshops') {
      if (canUsers) renderAdminPanel();
    }
  }
  function switchPage(page) {
    if (page === 'perms') {
      if (!perm('users')) { toast('无「用户管理」权限', true); return; }
      switchPage('rules');
      openSettingsTab('auth');
      return;
    }
    // 一级节点高亮，只展开当前网页的二级条目
    document.querySelectorAll('.tree-l1').forEach(a => a.classList.toggle('active', a.dataset.page === page));
    document.querySelectorAll('.tree-l2').forEach(g => g.classList.toggle('active', g.dataset.owner === page));
    ['home','cutting','plan','exception','rules','perms','todo'].forEach(k => {
      const el = $('app-' + k); if (el) el.classList.toggle('active', k === page);
    });
    if (page === 'home' && window.HOME && window.HOME.enter) window.HOME.enter();
    if (page === 'exception') { init(); startTimer(); }
    else stopTimer();
    if (page === 'rules') {
      openSettingsTab(_curSettingsTab);
    }
    if (page === 'plan' && typeof PLAN !== 'undefined' && PLAN.init) PLAN.init();
    if (page === 'todo') {
      document.querySelectorAll('#app-todo .view').forEach(s => s.classList.add('active'));
      if (window.TODO) TODO.enter();
    } else {
      document.querySelectorAll('#app-todo .view').forEach(s => s.classList.remove('active'));
    }
    if (window.TODO) TODO.refreshBadge();
  }
  function switchExcView(v) {
    if (v === 'rules') { switchPage('rules'); return; }
    ST.view = v;
    document.querySelectorAll('.tree-l2[data-owner="exception"] .nav-item').forEach(n => n.classList.toggle('active', n.dataset.excView === v));
    document.querySelectorAll('#app-exception .view').forEach(s => s.classList.toggle('active', s.id === 'exc-view-' + v));
    const titles = {overview:'异常看板',detail:'异常明细',rules:'填写设置'};
    const title = titles[v] || v;
    if ($('excViewTitle')) $('excViewTitle').textContent = title;
    if ($('excCrumb')) $('excCrumb').textContent = '异常管理 / ' + title;
    const bf = $('excBoardFilters');
    if (bf) bf.style.display = v === 'overview' ? 'inline-flex' : 'none';
    if (v === 'overview') renderOverview();
    if (v === 'detail') renderGrid();
    if (v === 'rules') renderRules();
  }

  /* ---------- 认证（全局顶栏，整站生效） ---------- */
  function on(id, fn) { const e = $(id); if (e) e.addEventListener('click', fn); }
  function renderAuth() {
    const el = $('siteAuth'); if (!el) return;
    if (ST.user) {
      el.innerHTML = '<span id="todoBadge"></span>' +
        '<span id="pendingBadge"></span>' +
        '<span class="chip chip-blue">' + esc(ST.user.name) + '（' + (ROLE_NAMES[ST.user.role] || ST.user.role) + '）</span>' +
        '<button class="btn" id="siteBtnPwd">改密</button>' +
        '<button class="btn" id="siteBtnLogout">退出</button>';
      on('siteBtnPwd', openChangePwd);
      on('siteBtnLogout', async () => {
        try { await authApi('logout', {}); } catch (e) { /* 会话可能已过期 */ }
        ST.user = null; renderAuth(); applyPerm(); toast('已退出，当前为游客只读');
        if (document.querySelector('#app-perms.active') || document.querySelector('#app-todo.active')) switchPage($('app-home') ? 'home' : 'cutting');
      });
    } else {
      el.innerHTML = '<button class="btn btn-primary" id="siteBtnLogin">登录 / 注册</button>';
      on('siteBtnLogin', () => openAuth(false));
    }
    // 权限管理一级入口按 users 权限显隐
    document.querySelectorAll('.tree-l1[data-page="perms"]').forEach(n => n.style.display = 'none');
    const _tw = $('setTabWorkshops'); if (_tw) _tw.style.display = perm('users') ? '' : 'none';
    const _ta = $('setTabAuth'); if (_ta) _ta.style.display = perm('users') ? '' : 'none';
    // 待办入口只对登录用户显示（游客没有待办）
    document.querySelectorAll('.tree-l1[data-page="todo"]').forEach(n => n.style.display = ST.user ? '' : 'none');
    renderPendingBadge();
    if (window.TODO) TODO.refreshBadge();
  }
  /* 待审批角标: 有用户管理权限的人在任意页面都能看到注册申请, 点击直达审批面板 */
  async function renderPendingBadge() {
    const el = $('pendingBadge'); if (!el) return;
    if (!perm('users')) { el.innerHTML = ''; return; }
    let pend = 0;
    try {
      const j = await fetch('/api/auth/users');
      if (j.ok) pend = ((await j.json()).rows || []).filter(u => u.role === 'pending').length;
    } catch (e) { return; }
    const tabB = $('setTabPendBadge');
    if (tabB) { tabB.textContent = String(pend); tabB.style.display = pend ? '' : 'none'; }
    if (!pend) { el.innerHTML = ''; return; }
    el.innerHTML = '<button class="chip chip-pending" id="pendBtn" title="有新的注册申请待审批">' + pend + ' 个注册待审批</button>';
    on('pendBtn', () => { switchPage('rules'); openSettingsTab('auth'); });
  }
  async function bootAuth() {
    // 页面加载即取登录态：登录/注册在顶部右侧，对全站生效，不限于异常管理页
    try {
      const me = await authApi('me');
      ST.user = me.user || null;
      ST.cloud = true;
      const cc = $('chipCloud'); // 能取到登录态 = 云端后端在,「本地演示」提示不再适用
      if (cc) cc.style.display = 'none';
    } catch (e) { ST.user = null; ST.cloud = false; }
    renderAuth();
    applyPerm();
  }
  function openChangePwd() {
    $('excModalTitle').textContent = '修改密码';
    $('excModalBody').innerHTML =
      '<label class="full">当前密码<input id="pwdOld" type="password" placeholder="输入原密码"></label>' +
      '<label class="full">新密码<input id="pwdNew" type="password" placeholder="至少 8 位"></label>';
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="pwdSave">确认修改</button>';
    $('pwdSave').onclick = async () => {
      try {
        await authApi('password', {old_password:$('pwdOld').value, new_password:$('pwdNew').value});
        closeModal();
        toast('密码已更新');
      } catch (e) { toast(e.message, true); }
    };
    $('excMask').classList.add('active');
  }
  function openAuth(register) {
    $('excModalTitle').textContent = register ? '注册（仅 @wison.com）' : '登录';
    $('excModalBody').innerHTML =
      (register ? '<label class="full">姓名<input id="authName" placeholder="显示名，可留空"></label>' : '') +
      '<label class="full">邮箱<input id="authEmail" type="email" placeholder="name@wison.com"></label>' +
      '<label class="full">密码<input id="authPwd" type="password" placeholder="至少 8 位"></label>' +
      (register ? '<div class="exc-form-note">仅限 @wison.com 邮箱。注册后为待审批状态，只能浏览；管理员批准后才能编辑。</div>' : '');
    $('excModalFoot').innerHTML =
      '<button class="btn" id="authToggle">' + (register ? '已有账号？去登录' : '没有账号？注册') + '</button>' +
      '<button class="btn btn-primary" id="authGo">' + (register ? '注册并登录' : '登录') + '</button>';
    $('authToggle').onclick = () => openAuth(!register);
    $('authGo').onclick = async () => {
      try {
        const body = {email:$('authEmail').value.trim(), password:$('authPwd').value};
        if (register) body.name = $('authName').value.trim();
        const j = await authApi(register ? 'register' : 'login', body);
        ST.user = j.user; closeModal(); renderAuth(); applyPerm();
        if (ST.user && $('excWho') && !$('excWho').value.trim()) $('excWho').value = ST.user.name;
        toast(ST.user.role === 'pending' ? '注册成功，等待管理员审批，审批前只能浏览' : '已登录：' + ST.user.name);
        if (ST.view === 'rules') renderRules();
      } catch (e) { toast(e.message, true); }
    };
    $('excMask').classList.add('active');
  }
  function applyPerm() {
    // 按权限类目隐藏对应入口；服务端同样有权限闸兜底
    const btnPerm = {excBtnNew:'add', excBtnImport:'import', excBtnUpload:'import',
      excBtnClose:'close', excBtnDel:'delete'};
    Object.keys(btnPerm).forEach(id => {
      const b = $(id); if (b) b.style.display = perm(btnPerm[id]) ? '' : 'none';
    });
    if (ST.view === 'detail') renderGrid();
    if (ST.view === 'rules') renderRules();
    if (typeof window.applyCuttingPerm === 'function') window.applyCuttingPerm();
    if (typeof PLAN !== 'undefined' && PLAN.applyPerm) PLAN.applyPerm();
    if (typeof ENERGY !== 'undefined' && ENERGY.applyPerm) ENERGY.applyPerm();
    if (typeof PROJECT !== 'undefined' && PROJECT.applyPerm) PROJECT.applyPerm();
    if (typeof window.UI_PRO !== 'undefined' && window.UI_PRO.applyPermFreeze) window.UI_PRO.applyPermFreeze();
  }

  /* ---------- 数据 ---------- */
  async function init() {
    const w = $('excWho');
    if (w) { w.value = localStorage.getItem('aps_exc_who') || ''; w.addEventListener('change', e => localStorage.setItem('aps_exc_who', e.target.value.trim())); }
    try {
      ST.meta = await api('meta');
      ST.cloud = true;
      try { const me = await authApi('me'); ST.user = me.user || null;
        if (ST.user && w && !w.value.trim()) w.value = ST.user.name;
      } catch (e) { ST.user = null; }
      renderAuth();
      await loadRows();
      renderOverview(); renderRules();
      $('excSync').textContent = '云端共享';
      applyPerm();
    } catch (e) {
      ST.cloud = false;
      $('excSync').textContent = '本地演示 · 需带后端应用';
      $('excFootStatus').textContent = '本地演示（数据仅存本浏览器）';
      renderOverview(); renderRules();
    }
  }
  async function loadRows() {
    if (!ST.cloud) { ST.rows = []; return; }
    const q = ($('excQ') && $('excQ').value.trim()) || '';
    const j = await api('list?q=' + encodeURIComponent(q));
    ST.rows = j.rows || [];
    const alive = new Set(ST.rows.map(r => String(r.id)));
    [...ST.sel].forEach(id => { if (!alive.has(String(id))) ST.sel.delete(id); });
    if (typeof updateButtons === 'function') updateButtons();
  }
  function filteredExcept(excludeKey) {
    // Excel 式多列联动筛选：排除当前列 excludeKey，仅保留受其他已选列约束后的行
    return ST.rows.filter(r => Object.keys(ST.colFilter).every(k =>
      k === excludeKey || !ST.colFilter[k] || !ST.colFilter[k].size || ST.colFilter[k].has(String(r[k] == null ? '' : r[k]))));
  }
  function filtered() {
    return filteredExcept(null);
  }

  /* ---------- 异常看板（与计划看板统一视觉语言与交互下钻） ---------- */
  const EXC_COL_LABELS = {
    raise_date:'提出日期', raiser:'提出人', pipe_no:'管段号', cat1:'异常大类',
    project:'项目', cat2:'异常小类', descr:'异常描述', solver:'工程师', due_date:'要求完成日期',
    status:'处理状态', done_date:'实际完成日期'
  };

  function drillToDetail(filters) {
    ST.colFilter = {};
    if (filters) {
      Object.keys(filters).forEach(k => {
        const v = filters[k];
        if (Array.isArray(v)) {
          const vals = v.filter(Boolean).map(String);
          if (vals.length) ST.colFilter[k] = new Set(vals);
        } else if (v) {
          ST.colFilter[k] = new Set([String(v)]);
        }
      });
    }
    switchExcView('detail');
  }

  function renderActiveFilters() {
    const bar = $('excActiveFilters'); if (!bar) return;
    const keys = Object.keys(ST.colFilter).filter(k => ST.colFilter[k] && ST.colFilter[k].size);
    if (!keys.length) { bar.classList.remove('show'); bar.innerHTML = ''; return; }
    bar.classList.add('show');
    bar.innerHTML = '<span>当前下钻筛选：</span>' + keys.map(k =>
      '<span class="af-tag">' + esc(EXC_COL_LABELS[k] || k) + '：' + esc([...ST.colFilter[k]].join('、')) + '</span>'
    ).join('') + '<button type="button" class="btn" id="excClearFlt">清除筛选</button>';
    const clr = $('excClearFlt');
    if (clr) clr.addEventListener('click', () => { ST.colFilter = {}; renderGrid(); });
  }

  function renderBoardFilters() {
    const cSel = $('excFilterCat1'), sSel = $('excFilterSolver');
    if (!cSel || !sSel) return;
    const all = ST.cloud ? ST.rows : [];
    const cats = [...new Set(all.filter(r => !ST.boardSolver || (r.solver || '').trim() === ST.boardSolver).map(r => (r.cat1 || '').trim()).filter(Boolean))].sort((a,b) => a.localeCompare(b, 'zh'));
    if (ST.boardCat1 && !cats.includes(ST.boardCat1)) cats.push(ST.boardCat1);
    const solvers = [...new Set(all.filter(r => !ST.boardCat1 || (r.cat1 || '').trim() === ST.boardCat1).map(r => (r.solver || '').trim()).filter(Boolean))].sort((a,b) => a.localeCompare(b, 'zh'));
    if (ST.boardSolver && !solvers.includes(ST.boardSolver)) solvers.push(ST.boardSolver);
    cSel.innerHTML = '<option value="">全部大类</option>' + cats.map(c =>
      '<option value="' + esc(c) + '"' + (c === ST.boardCat1 ? ' selected' : '') + '>' + esc(c) + '</option>').join('');
    sSel.innerHTML = '<option value="">全部工程师</option>' + solvers.map(sv =>
      '<option value="' + esc(sv) + '"' + (sv === ST.boardSolver ? ' selected' : '') + '>' + esc(sv) + '</option>').join('');
  }

  function renderOverview() {
    renderBoardFilters();
    const tabs = $('excRangeTabs');
    if (tabs) tabs.querySelectorAll('.seg-tab').forEach(b =>
      b.classList.toggle('active', Number(b.dataset.days) === ST.boardDays));

    const allRows = ST.cloud ? ST.rows : [];
    const rows = allRows.filter(r =>
      (!ST.boardCat1 || (r.cat1 || '').trim() === ST.boardCat1) &&
      (!ST.boardSolver || (r.solver || '').trim() === ST.boardSolver));

    const cnt = st => rows.filter(r => r.status === st).length;
    const waitCnt = cnt('待处理'), lateCnt = cnt('已延期'), closedCnt = cnt('已关闭');
    const closePct = rows.length ? (closedCnt / rows.length * 100).toFixed(1) + '%' : '—';
    const closedDays = rows.filter(r => r.status === '已关闭' && r.solve_days !== '' && r.solve_days != null && !isNaN(Number(r.solve_days)))
      .map(r => Number(r.solve_days));
    const avgDays = closedDays.length ? (closedDays.reduce((a,b) => a+b, 0) / closedDays.length).toFixed(1) + ' 天' : '—';

    const openCnt = waitCnt + lateCnt;
    const cards = [
      {l:'剩余未闭环', v:openCnt, sub:'待处理 ' + waitCnt + ' · 已延期 ' + lateCnt, tone:lateCnt > 0 ? ' danger' : (waitCnt > 0 ? ' warn' : ' ok'), flt:{status:['待处理','已延期']}},
      {l:'已延期', v:lateCnt, sub:lateCnt ? '超时未闭环需督办' : '当前无延期', tone:lateCnt > 0 ? ' danger' : ' ok', flt:{status:'已延期'}},
      {l:'待处理', v:waitCnt, sub:'点击直达待处理明细', tone:' accent', flt:{status:'待处理'}},
      {l:'已关闭', v:closedCnt, sub:'闭环率 ' + closePct, tone:' ok', flt:{status:'已关闭'}},
      {l:'平均解决周期', v:avgDays, sub:'基于 ' + closedDays.length + ' 条已关闭记录', tone:'', flt:{status:'已关闭'}},
      {l:'异常总数', v:rows.length, sub:'当前筛选范围', tone:'', flt:null}
    ];
    $('excCards').innerHTML = cards.map((c, idx) =>
      '<div class="kpi clickable' + c.tone + '" data-exc-kpi="' + idx + '">' +
        '<div class="kpi-label">' + esc(c.l) + '</div>' +
        '<div class="kpi-value">' + esc(c.v) + '</div>' +
        '<div class="kpi-sub">' + esc(c.sub) + '</div>' +
      '</div>').join('');
    $('excCards').querySelectorAll('[data-exc-kpi]').forEach(el => el.addEventListener('click', () => {
      const c = cards[Number(el.dataset.excKpi)];
      drillToDetail(c && c.flt ? c.flt : null);
    }));

    // 0. Hero: 各工程师剩余任务（待处理 + 已延期）
    const blEl = $('excBacklogMatrix');
    if (blEl) {
      const nowD = new Date();
      const todayMs = Date.UTC(nowD.getFullYear(), nowD.getMonth(), nowD.getDate());
      const bySup = {};
      rows.forEach(r => {
        const k = (r.solver || '').trim() || '未指派';
        const o = bySup[k] || (bySup[k] = { wait: 0, late: 0, closed: 0, tot: 0, maxLate: 0 });
        o.tot++;
        if (r.status === '已关闭') o.closed++;
        else if (r.status === '已延期') {
          o.late++;
          const due = (r.due_date || '').slice(0, 10);
          const m2 = /^(\d{4})-(\d{2})-(\d{2})$/.exec(due);
          if (m2) {
            const diff = Math.floor((todayMs - Date.UTC(+m2[1], +m2[2] - 1, +m2[3])) / 86400000);
            if (diff > o.maxLate) o.maxLate = diff;
          }
        } else {
          o.wait++;
        }
      });
      const openSups = Object.keys(bySup)
        .filter(k => (bySup[k].wait + bySup[k].late) > 0)
        .sort((a, b) => bySup[b].late - bySup[a].late
          || (bySup[b].wait + bySup[b].late) - (bySup[a].wait + bySup[a].late)
          || a.localeCompare(b, 'zh'));
      const maxRem = Math.max(1, ...openSups.map(k => bySup[k].wait + bySup[k].late));

      if (!openSups.length) {
        blEl.innerHTML = '<div class="empty">当前无未闭环异常（待处理 0 · 已延期 0）</div>';
      } else {
        const thead = '<thead><tr>' +
          '<th class="dm-sticky-l">工程师</th>' +
          '<th style="width:100px">剩余合计</th>' +
          '<th style="width:92px">已延期</th>' +
          '<th style="width:92px">待处理</th>' +
          '<th style="min-width:190px;text-align:left;padding-left:12px">剩余构成</th>' +
          '<th style="width:96px">最长超期</th>' +
          '<th class="dm-sticky-r">历史闭环率</th>' +
        '</tr></thead>';

        const tbody = '<tbody>' + openSups.map(sv => {
          const o = bySup[sv];
          const rem = o.wait + o.late;
          const latePct = (o.late / maxRem * 100).toFixed(1);
          const waitPct = (o.wait / maxRem * 100).toFixed(1);
          const closeRate = o.tot ? Math.round(o.closed / o.tot * 100) : 0;
          const rateCol = closeRate >= 85 ? 'var(--green)' : (closeRate >= 60 ? 'var(--orange)' : 'var(--red)');
          return '<tr>' +
            '<td class="dm-sticky-l"><button type="button" class="dm-sup-btn" data-bl-sup="' + esc(sv) + '" data-bl-st="open" title="点击查看 ' + esc(sv) + ' 全部未闭环异常">' +
              '<span class="dm-avatar">' + esc(sv.slice(0, 1)) + '</span><span>' + esc(sv) + '</span></button></td>' +
            '<td><button type="button" class="bl-chip total" data-bl-sup="' + esc(sv) + '" data-bl-st="open" title="查看 ' + esc(sv) + ' 剩余 ' + rem + ' 条未闭环异常">' + rem + '</button></td>' +
            '<td>' + (o.late
              ? '<button type="button" class="bl-chip late" data-bl-sup="' + esc(sv) + '" data-bl-st="已延期" title="查看 ' + esc(sv) + ' 已延期 ' + o.late + ' 条">' + o.late + '</button>'
              : '<span class="dm-empty">0</span>') + '</td>' +
            '<td>' + (o.wait
              ? '<button type="button" class="bl-chip wait" data-bl-sup="' + esc(sv) + '" data-bl-st="待处理" title="查看 ' + esc(sv) + ' 待处理 ' + o.wait + ' 条">' + o.wait + '</button>'
              : '<span class="dm-empty">0</span>') + '</td>' +
            '<td style="text-align:left;padding:8px 12px"><div class="bl-bar-track" title="已延期 ' + o.late + ' / 待处理 ' + o.wait + '">' +
              (o.late ? '<div class="bl-bar-seg late" style="width:' + latePct + '%"></div>' : '') +
              (o.wait ? '<div class="bl-bar-seg wait" style="width:' + waitPct + '%"></div>' : '') +
            '</div></td>' +
            '<td>' + (o.maxLate > 0 ? '<span class="plan-delay late">+' + o.maxLate + '天</span>' : '<span class="dm-empty">—</span>') + '</td>' +
            '<td class="dm-sticky-r"><div class="dm-sum-main" style="color:' + rateCol + '">' + closeRate + '%</div>' +
              '<div class="dm-sum-sub">' + o.closed + ' / ' + o.tot + '</div></td>' +
          '</tr>';
        }).join('') + '</tbody>';

        const openSupsClosed = openSups.reduce((acc, sv) => acc + (bySup[sv].closed || 0), 0);
        const openSupsTot = openSups.reduce((acc, sv) => acc + (bySup[sv].tot || 0), 0);
        const openSupsRate = openSupsTot ? Math.round(openSupsClosed / openSupsTot * 100) + '%' : '0%';
        const tfoot = '<tfoot><tr>' +
          '<td class="dm-sticky-l">合计（' + openSups.length + ' 位工程师）</td>' +
          '<td><span class="dm-sum-main">' + openCnt + '</span></td>' +
          '<td><span class="dm-sum-main" style="color:' + (lateCnt ? 'var(--red)' : 'var(--ink-3)') + '">' + lateCnt + '</span></td>' +
          '<td><span class="dm-sum-main" style="color:var(--blue)">' + waitCnt + '</span></td>' +
          '<td style="text-align:left;padding:8px 12px;color:var(--ink-3);font-weight:500">已延期占比 ' + (openCnt ? Math.round(lateCnt / openCnt * 100) + '%' : '0%') + '</td>' +
          '<td>—</td>' +
          '<td class="dm-sticky-r" title="表内 ' + openSups.length + ' 位工程师历史闭环率；全员历史闭环率 ' + esc(closePct) + '（' + closedCnt + '/' + rows.length + '）"><div class="dm-sum-main">' + openSupsRate + '</div><div class="dm-sum-sub">' + openSupsClosed + ' / ' + openSupsTot + '</div></td>' +
        '</tr></tfoot>';

        blEl.innerHTML = '<table class="dm-table">' + thead + tbody + tfoot + '</table>';
        blEl.querySelectorAll('[data-bl-sup]').forEach(el => el.addEventListener('click', () => {
          const sv = el.dataset.blSup;
          const st = el.dataset.blSt;
          const flt = {};
          if (sv && sv !== '未指派') flt.solver = sv;
          flt.status = st === 'open' ? ['待处理', '已延期'] : st;
          drillToDetail(flt);
        }));
      }
      const blSum = $('excBacklogSum');
      if (blSum) blSum.textContent = openSups.length + ' 位工程师有剩余 · 共 ' + openCnt + ' 条（已延期 ' + lateCnt + ' / 待处理 ' + waitCnt + '）';
    }

    // 1. 近 N 天提出与关闭趋势（与计划看板同款）
    const days = [];
    const today = new Date();
    const pad = x => String(x).padStart(2, '0');
    for (let i = ST.boardDays - 1; i >= 0; i--) {
      const d = new Date(today); d.setDate(d.getDate() - i);
      days.push(d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()));
    }
    const news = days.map(d => rows.filter(r => (r.raise_date || '').slice(0, 10) === d).length);
    const closes = days.map(d => rows.filter(r => (r.done_date || '').slice(0, 10) === d).length);
    const m = Math.max(1, ...news, ...closes);
    const tTitle = $('excTrendTitle');
    if (tTitle) tTitle.textContent = '近 ' + ST.boardDays + ' 天异常提出与关闭趋势';
    $('excChartTrend').innerHTML = days.map((d, i) =>
      '<div class="exc-bar-col" style="cursor:pointer" data-exc-day="' + esc(d) + '" title="' + d + ' 提出 ' + news[i] + ' / 关闭 ' + closes[i] + '（点击查看当日提出明细）">' +
        '<div class="trend-rate">' + (news[i] || closes[i] ? (news[i] + '/' + closes[i]) : '·') + '</div>' +
        '<div class="trend-bars">' +
          '<div class="trend-bar" style="height:' + (news[i] / m * 128) + 'px;background:var(--blue)"></div>' +
          '<div class="trend-bar" style="height:' + (closes[i] / m * 128) + 'px;background:var(--green)"></div>' +
        '</div>' +
        '<div class="exc-bar-label">' + d.slice(5) + '</div>' +
      '</div>').join('');
    $('excChartTrend').querySelectorAll('[data-exc-day]').forEach(el => el.addEventListener('click', () => {
      drillToDetail({ raise_date: el.dataset.excDay });
    }));
    $('excRange').textContent = days[0] + ' 至 ' + days[days.length - 1];
    $('excChartSum').textContent = ST.boardDays + ' 天提出 ' + news.reduce((a,b)=>a+b,0) + ' / 关闭 ' + closes.reduce((a,b)=>a+b,0);

    // 2. 各解决人处理负载排行（与计划看板各工程师排行同款横向堆积条）
    const by = {};
    rows.forEach(r => {
      const k = (r.solver || '').trim() || '未指派';
      by[k] = by[k] || {'已关闭':0,'待处理':0,'已延期':0};
      by[k][r.status] = (by[k][r.status] || 0) + 1;
    });
    const totOf = n => Object.values(by[n]).reduce((a,b) => a+b, 0);
    const names = Object.keys(by).sort((a,b) => by[b]['已延期'] - by[a]['已延期'] || totOf(b) - totOf(a) || a.localeCompare(b, 'zh'));
    const colors = {'已关闭':'var(--green)','待处理':'var(--blue)','已延期':'var(--orange)'};
    const segOrder = ['已关闭','待处理','已延期'];
    $('excChartSolver').innerHTML = names.length ? names.map(n => {
      const v = by[n], tot = totOf(n);
      const rate = tot ? Math.round(v['已关闭'] / tot * 100) + '%' : '—';
      const segs = segOrder.filter(k => v[k] > 0).map(k =>
        '<div class="rank-seg" style="width:' + (v[k] / tot * 100).toFixed(2) + '%;background:' + colors[k] + '" title="' + k + ' ' + v[k] + '"></div>'
      ).join('');
      return '<div class="rank-row" data-rank-solver="' + esc(n) + '" title="点击查看 ' + esc(n) + ' 明细">' +
        '<div class="rank-top">' +
          '<span class="rank-name"><span class="dm-avatar">' + esc(n.slice(0, 1)) + '</span>' + esc(n) +
            (v['已延期'] ? ' <span class="exc-status late">延期 ' + v['已延期'] + '</span>' : '') +
          '</span>' +
          '<span class="rank-meta"><b>' + tot + '</b> 条 · 闭环 ' + rate + '</span>' +
        '</div>' +
        '<div class="rank-track">' + segs + '</div>' +
      '</div>';
    }).join('') : '<div class="panel-note">暂无异常数据</div>';
    $('excChartSolver').querySelectorAll('[data-rank-solver]').forEach(el => el.addEventListener('click', () => {
      const sv = el.dataset.rankSolver;
      drillToDetail(sv === '未指派' ? null : { solver: sv });
    }));
    $('excLegendSolver').innerHTML = segOrder.map(k =>
      '<span><i style="background:' + colors[k] + '"></i>' + k + '</span>').join('');
    $('excSolverSum').textContent = names.length + ' 位工程师 · 点击行下钻明细';

    // 3. 分布图: 大类 / 小类 / 高频描述 Top 10（统一色板 + 点击下钻）
    const hbar = (el, items, color, sumEl, field, limit) => {
      const list = limit ? items.slice(0, limit) : items;
      const mx = Math.max(1, ...list.map(i => i.v));
      $(el).innerHTML = list.length ? list.map(i =>
        '<div class="exc-hbar-row clickable" data-hb-f="' + field + '" data-hb-v="' + esc(i.k) + '">' +
        '<div class="exc-hbar-name" title="' + esc(i.k) + '">' + esc(i.k) + '</div>' +
        '<div class="exc-hbar-track"><div class="exc-hbar-fill" style="width:' + (i.v / mx * 100) + '%;background:' + color + '"></div></div>' +
        '<div class="exc-hbar-val">' + i.v + '</div></div>').join('') : '<div class="panel-note">暂无数据</div>';
      $(el).querySelectorAll('[data-hb-f]').forEach(row => row.addEventListener('click', () => {
        const val = row.dataset.hbV;
        if (val && val !== '（空）') drillToDetail({ [row.dataset.hbF]: val });
      }));
      if (sumEl && $(sumEl)) $(sumEl).textContent = items.length + ' 类 · 共 ' + items.reduce((a,b)=>a+b.v,0) + ' 条';
    };
    const dist = key => {
      const mp = {};
      rows.forEach(r => { const k = (r[key] || '').trim() || '（空）'; mp[k] = (mp[k] || 0) + 1; });
      return Object.keys(mp).map(k => ({k, v:mp[k]})).sort((a,b) => b.v - a.v);
    };
    hbar('excChartCat1', dist('cat1'), 'var(--blue)', 'excCat1Sum', 'cat1');
    hbar('excChartCat2', dist('cat2'), 'var(--cyan)', 'excCat2Sum', 'cat2');
    hbar('excChartDescr', dist('descr'), 'var(--orange)', 'excDescrSum', 'descr', 10);
  }
  async function renderAdminPanel() {
    const el = $('authAdmin'); if (!el) return;
    if (!perm('users')) { el.innerHTML = ''; return; }
    let rows = [];
    try { const j = await fetch('/api/auth/users'); rows = j.ok ? (await j.json()).rows || [] : []; } catch (e) { /* 忽略 */ }
    const pend = rows.filter(u => u.role === 'pending').length;
    const permSum = u => {
      const parts = PERM_GROUPS.map(g => {
        const hit = g.keys.filter(k => u.perms && u.perms[k]).map(k => PERM_NAMES[k]);
        return hit.length ? g.title + '：' + hit.join('、') : '';
      }).filter(Boolean);
      return parts.join(' ｜ ') || '（无修改权限）';
    };
    el.innerHTML = rows.length
      ? '<div class="lead" style="margin-bottom:8px">' + (pend
          ? '<b style="color:#FF7D00">' + pend + ' 个账号待审批</b>：点「批准」给编辑权限，或用下拉设为其他角色。'
          : '没有待审批账号。') +
        '姓名直接在表格里改（回车保存、Esc 放弃）：姓名是待办归属的唯一依据，改名会同步迁移该账号名下的「异常工程师」与「计划工程师」；提出人属历史记录不改。姓名不可与其他账号重复。' + '</div>' +
        '<div class="table-wrap"><table><thead><tr><th>邮箱</th><th style="width:150px">姓名（可直接改）</th><th style="width:130px">角色</th><th>修改权限（点「权限」逐项勾选）</th><th style="width:150px">操作</th><th>注册时间</th></tr></thead><tbody>' +
        rows.map(u => '<tr' + (u.role === 'pending' ? ' class="auth-row-pending"' : '') + '><td>' + esc(u.email) + '</td>' +
          '<td><input class="nameEdit" data-email="' + esc(u.email) + '" data-old="' + esc(u.name || '') +
          '" value="' + esc(u.name || '') + '" maxlength="20" title="改完按回车保存（Esc 放弃）"></td>' +
          '<td><select data-email="' + esc(u.email) + '" class="roleSel">' +
          ['pending','editor','viewer','admin'].map(r => '<option' + (u.role === r ? ' selected' : '') + ' value="' + r + '">' + ROLE_NAMES[r] + '</option>').join('') +
          '</select></td>' +
          '<td style="font-size:12px;color:var(--ink-2)">' + esc(permSum(u)) + '</td>' +
          '<td style="white-space:nowrap">' + (u.role === 'pending'
            ? '<button class="btn btn-primary" data-approve="' + esc(u.email) + '">批准</button>' +
              '<button class="btn btn-danger-ghost" data-reject="' + esc(u.email) + '">拒绝</button> '
            : '') +
          '<button class="btn" data-permsbtn="' + esc(u.email) + '" data-permshave=\'' + esc(JSON.stringify(u.perms || {})) + '\'>权限</button></td>' +
          '<td>' + esc(u.created_at) + '</td></tr>').join('') +
        '</tbody></table></div><div id="authMsg" style="font-size:12px;color:var(--ink-2);margin-top:8px"></div>'
      : '<div class="lead">用户列表读取失败。</div>';
    el.querySelectorAll('input.nameEdit').forEach(inp => {
      const restore = () => { inp.value = inp.dataset.old || ''; };
      inp.addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); inp.blur(); }
        else if (e.key === 'Escape') { restore(); inp.blur(); }
      });
      inp.addEventListener('change', async () => {
        const old = (inp.dataset.old || '').trim();
        const val = (inp.value || '').trim();
        if (val === old) { restore(); return; }
        if (!val) { restore(); toast('姓名不能为空', true); return; }
        inp.disabled = true;
        try {
          // 姓名是跨模块身份键（异常解决人/计划工程师），服务端会同步迁移归属
          const j = await authApi('name', {email: inp.dataset.email, name: val});
          toast('已改名为 ' + j.name);
          // 面板重渲染会清空 #authMsg，提示必须写在重渲染之后，否则等于没提示
          await reloadAdminPanel('已改名：' + (j.old || '（空）') + ' → ' + j.name +
            '；同步迁移异常工程师 ' + (j.exc || 0) + ' 条、计划工程师 ' + (j.plan || 0) + ' 条');
          if (inp.dataset.email === ST.user.email) {
            await refreshSelf();
            if (typeof TODO !== 'undefined' && TODO.refreshBadge) TODO.refreshBadge();
          }
        } catch (e) {
          restore(); inp.disabled = false;
          $('authMsg').textContent = '改名失败：' + e.message;
          toast('改名失败：' + e.message, true);
        }
      });
    });
    el.querySelectorAll('button[data-permsbtn]').forEach(btn => btn.addEventListener('click', () => {
      let have = {};
      try { have = JSON.parse(btn.dataset.permshave) || {}; } catch (e) { /* 按空处理 */ }
      openPermModal(btn.dataset.permsbtn, have);
    }));
    el.querySelectorAll('button[data-approve]').forEach(btn => btn.addEventListener('click', async () => {
      try {
        await authApi('role', {email: btn.dataset.approve, role: 'editor'});
        toast('已批准 ' + btn.dataset.approve + ' 为编辑');
        await reloadAdminPanel('已批准 ' + btn.dataset.approve + ' 为编辑');
      } catch (e) { $('authMsg').textContent = '批准失败：' + e.message; toast('批准失败', true); }
    }));
    el.querySelectorAll('button[data-reject]').forEach(btn => btn.addEventListener('click', async () => {
      const email = btn.dataset.reject;
      if (!confirm('确认拒绝并删除待审批账号「' + email + '」？删除后对方需重新注册。')) return;
      try {
        await authApi('reject', {email});
        toast('已拒绝 ' + email);
        await reloadAdminPanel('已拒绝并删除待审批账号 ' + email);
      } catch (e) { $('authMsg').textContent = '拒绝失败：' + e.message; toast('拒绝失败', true); }
    }));
    el.querySelectorAll('select.roleSel').forEach(sel => sel.addEventListener('change', async () => {
      try {
        await authApi('role', {email: sel.dataset.email, role: sel.value});
        toast('权限已更新');
        await reloadAdminPanel('已把 ' + sel.dataset.email + ' 设为 ' + ROLE_NAMES[sel.value] + '（权限已套用该角色预设）');
        if (sel.dataset.email === ST.user.email) await refreshSelf();
      } catch (e) { $('authMsg').textContent = '设置失败：' + e.message; toast('设置失败', true); }
    }));
    renderTvWorkshopsAdmin(rows);
  }

  async function renderTvWorkshopsAdmin(userRows) {
    const el = $('tvWorkshopsAdmin'); if (!el) return;
    if (!perm('users')) { el.innerHTML = ''; return; }
    let workshops = [], updatedAt = null, updatedBy = null, projList = [];
    try {
      const [r, pr] = await Promise.all([
        fetch('/api/tv/workshops', { credentials: 'same-origin', cache: 'no-store' }),
        fetch('/api/home/overview', { credentials: 'same-origin', cache: 'no-store' }).catch(() => null),
      ]);
      const j = r && r.ok ? await r.json() : null;
      if (j && j.ok && Array.isArray(j.workshops)) {
        workshops = j.workshops.map(w => Object.assign({}, w, {
          engineer_stages: (w.engineer_stages && typeof w.engineer_stages === 'object') ? Object.assign({}, w.engineer_stages) : {},
          foremen: Array.isArray(w.foremen) ? w.foremen.map(f => Object.assign({}, f)) : [],
        }));
        updatedAt = j.updated_at || null;
        updatedBy = j.updated_by || null;
      }
      if (pr && pr.ok) {
        const pj = await pr.json();
        const ps = (pj && pj.meta && Array.isArray(pj.meta.projects)) ? pj.meta.projects : [];
        projList = ps.map(p => (p && p.project_no ? String(p.project_no).trim() : '')).filter(Boolean);
      }
    } catch (e) { /* 忽略 */ }

    const userNames = (userRows || []).map(u => (u.name || '').trim()).filter(Boolean);
    const allStagePresets = ['领料～组对', '焊前～焊后', '试压～交接'];
    const dlHtml =
      '<datalist id="tvWsUserNames">' + Array.from(new Set(userNames)).map(n => '<option value="' + esc(n) + '"></option>').join('') + '</datalist>' +
      '<datalist id="tvWsProjList">' + Array.from(new Set(projList)).map(p => '<option value="' + esc(p) + '"></option>').join('') + '</datalist>' +
      '<datalist id="tvWsStageList">' + allStagePresets.map(s => '<option value="' + esc(s) + '"></option>').join('') + '</datalist>';

    const readWorkshops = () => {
      const trs = Array.from(el.querySelectorAll('#tvWsTbody tr'));
      const stageMapByWs = {};
      el.querySelectorAll('#tvStageGrid input[data-st-ws]').forEach(inp => {
        const widx = Number(inp.dataset.stWs);
        const eng = inp.dataset.stEng;
        const val = (inp.value || '').trim();
        if (!stageMapByWs[widx]) stageMapByWs[widx] = {};
        if (val) stageMapByWs[widx][eng] = val;
      });
      const fmByWs = {};
      el.querySelectorAll('#tvFmTbody tr').forEach(tr => {
        const wid = (tr.querySelector('.tvFmWs').value || '').trim().toLowerCase();
        const pno = (tr.querySelector('.tvFmProj').value || '').trim();
        const eng = (tr.querySelector('.tvFmEng').value || '').trim();
        const fname = (tr.querySelector('.tvFmName').value || '').trim();
        if (!wid) return;
        if (!fmByWs[wid]) fmByWs[wid] = [];
        if (pno || eng || fname) {
          fmByWs[wid].push({ project_no: pno, engineer: eng, foreman: fname });
        }
      });
      return trs.map((tr, idx) => {
        const wid = (tr.querySelector('.tvWsId').value || '').trim().toLowerCase();
        const engs = (tr.querySelector('.tvWsEng').value || '').split(/[，,、;；\n]+/).map(s => s.trim()).filter(Boolean);
        return {
          id: wid,
          name: (tr.querySelector('.tvWsName').value || '').trim(),
          short: (tr.querySelector('.tvWsShort').value || '').trim(),
          supervisor: (tr.querySelector('.tvWsSup').value || '').trim(),
          engineers: engs,
          engineer_stages: stageMapByWs[idx] || (workshops[idx] && workshops[idx].engineer_stages) || {},
          foremen: fmByWs[wid] || [],
        };
      });
    };

    const draw = () => {
      const metaTip = updatedAt
        ? ('最近更新：' + esc(updatedAt) + (updatedBy ? (' · ' + esc(updatedBy)) : ''))
        : '尚未在服务端保存花名册（当前为空模板），填写后点击「保存全部配置」立即对电视大屏生效。';

      const stageItems = [];
      workshops.forEach((w, widx) => {
        const engs = Array.isArray(w.engineers) ? w.engineers : [];
        const stMap = w.engineer_stages || {};
        engs.forEach(eng => {
          stageItems.push(
            '<div style="display:flex;align-items:center;gap:6px;padding:4px 8px;border:1px solid var(--line);border-radius:6px;background:var(--surface)">' +
              '<span style="font-size:12px;color:var(--ink-2)">' + esc(w.short || w.name || w.id || ('车间' + (widx + 1))) + '</span>' +
              '<strong style="font-size:12px">' + esc(eng) + '</strong>' +
              '<input class="nameEdit" style="width:120px" list="tvWsStageList" data-st-ws="' + widx + '" data-st-eng="' + esc(eng) + '" value="' + esc(stMap[eng] || '') + '" placeholder="领料～组对" maxlength="30">' +
            '</div>'
          );
        });
      });

      const allFmRows = [];
      workshops.forEach(w => {
        const stMap = w.engineer_stages || {};
        (Array.isArray(w.foremen) ? w.foremen : []).forEach(f => {
          allFmRows.push({
            wid: w.id || '',
            project_no: f.project_no || '',
            engineer: f.engineer || '',
            stage: stMap[f.engineer] || '',
            foreman: f.foreman || '',
          });
        });
      });

      const wsOptions = workshops.map(w =>
        '<option value="' + esc(w.id || '') + '">' + esc(w.short || w.name || w.id || '') + '</option>'
      ).join('');
      const allEngNames = Array.from(new Set(workshops.flatMap(w => w.engineers || [])));
      const engDl = '<datalist id="tvWsEngNames">' + allEngNames.map(n => '<option value="' + esc(n) + '"></option>').join('') + '</datalist>';

      el.innerHTML = dlHtml + engDl +
        '<div class="lead" style="margin-bottom:8px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">' +
          '<span>' + metaTip + ' 工程师姓名用逗号或顿号分隔；大屏直达链接为 <code>/tv.html?workshop=标识&amp;kiosk=1</code>。</span>' +
          '<span style="display:flex;gap:8px">' +
            '<button type="button" class="btn" id="tvWsAddBtn">+ 新增车间</button>' +
            '<button type="button" class="btn btn-primary" id="tvWsSaveBtn">保存全部配置</button>' +
          '</span>' +
        '</div>' +
        '<div class="table-wrap"><table><thead><tr>' +
          '<th style="width:120px">标识 (URL)</th>' +
          '<th style="width:150px">车间名称</th>' +
          '<th style="width:110px">简称</th>' +
          '<th style="width:120px">主管</th>' +
          '<th>工程师（逗号/顿号分隔）</th>' +
          '<th style="width:130px">操作</th>' +
        '</tr></thead><tbody id="tvWsTbody">' +
        workshops.map((w, idx) =>
          '<tr data-ws-idx="' + idx + '">' +
            '<td><input class="nameEdit tvWsId" value="' + esc(w.id || '') + '" placeholder="carbon" maxlength="32"></td>' +
            '<td><input class="nameEdit tvWsName" value="' + esc(w.name || '') + '" placeholder="碳钢管车间" maxlength="40"></td>' +
            '<td><input class="nameEdit tvWsShort" value="' + esc(w.short || '') + '" placeholder="碳钢管" maxlength="16"></td>' +
            '<td><input class="nameEdit tvWsSup" list="tvWsUserNames" value="' + esc(w.supervisor || '') + '" placeholder="主管姓名" maxlength="20"></td>' +
            '<td><input class="nameEdit tvWsEng" style="width:100%" value="' + esc((w.engineers || []).join('、')) + '" placeholder="姓名1、姓名2、姓名3"></td>' +
            '<td style="white-space:nowrap">' +
              (w.id ? '<a class="btn" style="text-decoration:none;margin-right:4px" target="_blank" href="/tv.html?workshop=' + encodeURIComponent(w.id) + '&kiosk=1">大屏</a>' : '') +
              '<button type="button" class="btn" data-ws-del="' + idx + '">删除</button>' +
            '</td>' +
          '</tr>'
        ).join('') +
        '</tbody></table></div>' +
        '<div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--line)">' +
          '<div style="font-size:13px;font-weight:600;margin-bottom:6px">工程师负责工序（跨项目固定一段工序）</div>' +
          (stageItems.length
            ? '<div id="tvStageGrid" style="display:flex;flex-wrap:wrap;gap:8px">' + stageItems.join('') + '</div>'
            : '<div style="font-size:12px;color:var(--ink-2)">先在上方填写车间与工程师并点「新增/保存」，这里会列出对应工序输入框。</div>') +
        '</div>' +
        '<div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--line)">' +
          '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;gap:8px;flex-wrap:wrap">' +
            '<div><span style="font-size:13px;font-weight:600">项目班长配置</span> <span style="font-size:12px;color:var(--ink-2)">以（项目号 + 工程师）为定位键，重复组合保存时自动覆盖更新</span></div>' +
            '<button type="button" class="btn" id="tvFmAddBtn">+ 新增班长映射</button>' +
          '</div>' +
          '<div class="table-wrap"><table><thead><tr>' +
            '<th style="width:120px">车间</th>' +
            '<th style="width:150px">项目号（定位键）</th>' +
            '<th style="width:130px">工程师（定位键）</th>' +
            '<th style="width:120px">负责工序</th>' +
            '<th style="width:130px">班长</th>' +
            '<th style="width:80px">操作</th>' +
          '</tr></thead><tbody id="tvFmTbody">' +
          allFmRows.map((row, idx) =>
            '<tr data-fm-idx="' + idx + '">' +
              '<td><select class="nameEdit tvFmWs" style="width:100%">' +
                workshops.map(w => '<option value="' + esc(w.id || '') + '"' + (w.id === row.wid ? ' selected' : '') + '>' + esc(w.short || w.name || w.id || '') + '</option>').join('') +
              '</select></td>' +
              '<td><input class="nameEdit tvFmProj" list="tvWsProjList" value="' + esc(row.project_no) + '" placeholder="项目号" maxlength="40"></td>' +
              '<td><input class="nameEdit tvFmEng" list="tvWsEngNames" value="' + esc(row.engineer) + '" placeholder="工程师姓名" maxlength="20"></td>' +
              '<td class="tvFmStage" style="font-size:12px;color:var(--ink-2)">' + esc(row.stage || '—') + '</td>' +
              '<td><input class="nameEdit tvFmName" list="tvWsUserNames" value="' + esc(row.foreman) + '" placeholder="班长姓名" maxlength="20"></td>' +
              '<td><button type="button" class="btn" data-fm-del="' + idx + '">删除</button></td>' +
            '</tr>'
          ).join('') +
          '</tbody></table></div>' +
        '</div>' +
        '<div id="tvWsMsg" style="font-size:12px;color:var(--ink-2);margin-top:8px"></div>';

      const addBtn = $('tvWsAddBtn');
      if (addBtn) addBtn.onclick = () => {
        workshops = readWorkshops();
        workshops.push({ id: '', name: '', short: '', supervisor: '', engineers: [], engineer_stages: {}, foremen: [] });
        draw();
      };
      el.querySelectorAll('button[data-ws-del]').forEach(btn => {
        btn.onclick = () => {
          workshops = readWorkshops();
          workshops.splice(Number(btn.dataset.wsDel), 1);
          draw();
        };
      });
      const fmAddBtn = $('tvFmAddBtn');
      if (fmAddBtn) fmAddBtn.onclick = () => {
        workshops = readWorkshops();
        if (!workshops.length || !workshops[0].id) {
          toast('请先填写车间标识后再新增班长映射', true);
          return;
        }
        workshops[0].foremen = workshops[0].foremen || [];
        workshops[0].foremen.push({ project_no: '', engineer: '', foreman: '' });
        draw();
      };
      el.querySelectorAll('button[data-fm-del]').forEach(btn => {
        btn.onclick = () => {
          const tr = btn.closest('tr');
          if (tr) tr.remove();
          workshops = readWorkshops();
        };
      });
      el.querySelectorAll('.tvFmEng').forEach(inp => {
        inp.addEventListener('change', () => {
          const tr = inp.closest('tr');
          if (!tr) return;
          const wid = (tr.querySelector('.tvFmWs').value || '').trim().toLowerCase();
          const eng = (inp.value || '').trim();
          const w = workshops.find(x => (x.id || '').toLowerCase() === wid);
          const td = tr.querySelector('.tvFmStage');
          if (td) td.textContent = (w && w.engineer_stages && w.engineer_stages[eng]) || '—';
        });
      });

      const saveBtn = $('tvWsSaveBtn');
      if (saveBtn) saveBtn.onclick = async () => {
        const payload = readWorkshops();
        // 保存前过滤掉未填完整的班长空行，服务端会按 (project_no, engineer) 自动去重覆盖
        payload.forEach(w => {
          w.foremen = (w.foremen || []).filter(f => f.project_no && f.engineer && f.foreman);
        });
        saveBtn.disabled = true;
        try {
          const r = await fetch('/api/tv/workshops', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ workshops: payload }),
          });
          const j = await r.json();
          if (!r.ok || !j.ok) throw new Error((j && j.error) || ('HTTP ' + r.status));
          workshops = (j.workshops || payload).map(w => Object.assign({}, w, {
            engineer_stages: (w.engineer_stages && typeof w.engineer_stages === 'object') ? Object.assign({}, w.engineer_stages) : {},
            foremen: Array.isArray(w.foremen) ? w.foremen.map(f => Object.assign({}, f)) : [],
          }));
          updatedAt = j.updated_at || null;
          updatedBy = j.updated_by || null;
          toast('车间花名册与班长配置已保存');
          draw();
          const m = $('tvWsMsg');
          const fmCnt = workshops.reduce((s, w) => s + (w.foremen || []).length, 0);
          if (m) m.textContent = '已保存 ' + workshops.length + ' 个车间、' + fmCnt + ' 条项目班长映射，电视大屏将在 30 秒内自动更新。';
        } catch (e) {
          saveBtn.disabled = false;
          const m = $('tvWsMsg');
          if (m) m.textContent = '保存失败：' + e.message;
          toast('保存失败：' + e.message, true);
        }
      };
    };
    draw();
  }

  // 面板重渲染后补写提示：innerHTML 重写会把旧的 #authMsg 一起冲掉
  async function reloadAdminPanel(msg) {
    await renderAdminPanel();
    const m = $('authMsg'); if (m && msg) m.textContent = msg;
    renderPendingBadge();
  }

  /* 权限分类勾选弹窗: 按全站模块(下料作业/异常管理/系统管理)逐项授权, 保存后 perms 成为唯一判权依据 */
  function openPermModal(email, have) {
    $('excModalTitle').textContent = '修改全站权限 · ' + email;
    const HINT = {
      cut_import:'原始表上传与导入（套料清单/托盘需求）',
      cut_run:'交付表输出「执行本阶段」（列准备/DIN/APS/派工单）',
      cut_report:'工人报工提交与余料入库编号登记',
      cut_params:'排程参数编辑/恢复默认、新增车间/设备',
      plan_edit:'新增/编辑/导入日计划明细、标记完工及触发异常联动',
      plan_delete:'删除日计划明细记录',
      energy_edit:'新增/编辑/删除/导入能源单耗台账',
      project_import:'项目管段状态表全量导入与 Diff 预览',
      project_demand_import:'管段需求计划表导入与安装需求日期关联',
      project_manage:'班组判定规则参数修改、项目数据异常转发与闭环',
      add:'异常登记表单', import:'导入Excel/粘贴导入', edit:'明细表编辑与单条修改',
      close:'批量/单条关闭', delete:'删除明细', revert:'改动记录回退', rules:'填写规范设置',
      users:'用户与权限面板、审批注册'
    };
    $('excModalBody').innerHTML = '<div class="exc-form-note">权限覆盖全站（下料作业 + 计划管理 + 能源管理 + 项目看板 + 异常管理 + 系统管理）。改角色会整体套用预设；逐项勾选可精确控制每类操作。</div>' +
      PERM_GROUPS.map(g =>
        '<div class="full perm-group">' +
          '<div class="perm-group-h">' + esc(g.title) + '</div>' +
          g.keys.map(k => '<label class="perm-item">' +
            '<input type="checkbox" class="permChk" value="' + k + '"' + (have[k] ? ' checked' : '') + '>' +
            '<b>' + PERM_NAMES[k] + '</b><span class="perm-hint">（' + HINT[k] + '）</span></label>').join('') +
        '</div>'
      ).join('');
    $('excModalFoot').innerHTML = '<button class="btn" id="permCancel">取消</button>' +
      '<button class="btn btn-primary" id="permSave">保存权限</button>';
    $('permCancel').onclick = closeModal;
    $('permSave').onclick = async () => {
      const perms = Array.from(document.querySelectorAll('.permChk:checked')).map(c => c.value);
      try {
        await authApi('perms', {email: email, perms: perms});
        toast('已保存 ' + email + ' 的权限');
        closeModal();
        renderAdminPanel(); renderPendingBadge();
        if (email === ST.user.email) await refreshSelf();
      } catch (e) { toast('保存失败：' + e.message, true); }
    };
    $('excMask').classList.add('active');
  }
  async function refreshSelf() {
    // 改了自己的权限后同步本地登录态, 让按钮/面板立即按新权限显隐
    try { const me = await authApi('me'); ST.user = me.user || null; } catch (e) { /* 会话失效按游客 */ }
    renderAuth(); applyPerm();
    if (ST.view === 'detail') renderGrid();
  }

  async function renderRules() {
    const el = $('excRules'); if (!el) return;
    const f = ST.meta.fields || Object.keys(F2K);
    let html = '<div class="lead" style="margin-bottom:12px">处理状态由日期自动推导：有实际完成日期为已关闭；要求完成日期严格早于服务端当天且无实际完成日期为已延期；其余待处理。解决天数 = 实际完成日期 − 提出日期。导入必填 8 列：' + esc(REQUIRED.join(' / ')) + '。</div>' +
      '<div class="table-wrap"><table><thead><tr><th>字段</th><th>说明</th></tr></thead><tbody>' +
      f.map(k => '<tr><td>' + esc(k) + '</td><td>' + (['处理状态','解决天数'].indexOf(k)>=0 ? '自动推导 / 计算，只读' : (k === '异常大类' ? '枚举：' + esc((ST.meta.cats||[]).join(' / ')) : (REQUIRED.indexOf(k)>=0 ? '导入必填' : '可编辑'))) + '</td></tr>').join('') +
      '</tbody></table></div>';
    if (ST.cloud) {
      let cur = {rules: [], enabled: false, projects: [], project_enabled: false, project_types: {}, project_items: []};
      try { const r = await fetch('/api/exc/rules'); if (r.ok) cur = await r.json(); } catch (e) { /* 读不到按未设置处理 */ }
      const projList = cur.projects || [];
      const projTypes = cur.project_types || {};
      const projItems = (cur.project_items && cur.project_items.length)
        ? cur.project_items
        : projList.map(x => ({project_no: x, project_type: projTypes[x] || '海工'}));
      const projText = projItems.map(x => x.project_no + '\t' + (x.project_type || '海工')).join('\n');
      const canEditRules = perm('rules');
      const projTableHtml = projItems.length
        ? '<div class="table-wrap"><table><thead><tr><th style="width:180px">项目号</th><th style="width:180px">项目类型（海工 / 商船）</th><th>单项目看板工程量元素</th></tr></thead><tbody>' +
          projItems.map(it => {
            const isOff = (it.project_type || '海工') !== '商船';
            const typeCtrl = canEditRules
              ? '<div class="rule-type-switch">' +
                  '<button type="button" class="rule-type-btn offshore' + (isOff ? ' active' : '') + '" data-proj-no="' + esc(it.project_no) + '" data-proj-type="海工">海工</button>' +
                  '<button type="button" class="rule-type-btn merchant' + (!isOff ? ' active' : '') + '" data-proj-no="' + esc(it.project_no) + '" data-proj-type="商船">商船</button>' +
                '</div>'
              : '<span class="plan-type-tag ' + (isOff ? 'offshore' : 'merchant') + '">' + (isOff ? '海工' : '商船') + '</span>';
            return '<tr><td><b>' + esc(it.project_no) + '</b></td><td>' + typeCtrl + '</td><td style="color:var(--ink-2)">' +
              (isOff ? '预制寸径 (DI) · 自动匹配周计划「预制寸径」' : '重量 (KG/t) · 自动匹配周计划「重量KG」') + '</td></tr>';
          }).join('') + '</tbody></table></div>'
        : '<div class="rule-proj-empty">未设置项目号规范，计划与异常明细均不限制项目号；配置后可为各项目指定「海工（寸径）」或「商船（重量）」。</div>';
      html += '<h3 style="margin:20px 0 8px">项目号填写规范与类型设置（计划管理与异常管理共用）</h3>' +
        '<div class="lead" style="margin-bottom:8px">' +
        (cur.project_enabled
          ? '<b style="color:var(--red,#f53f3f)">已启用（' + projItems.length + ' 个）</b>：日计划明细与异常明细须在以下项目号范围内；单项目计划看板按「海工→寸径 / 商船→重量」展示工程量。'
          : '未设置：日计划明细与异常明细均不限制项目号。设置后立即对双明细、导入模板及单项目看板工程量生效。') + '</div>' +
        projTableHtml;
      if (canEditRules) {
        html += '<div class="lead" style="margin:10px 0 6px">每行填写 <code>项目号 + Tab + 海工/商船</code>（省略类型默认海工，可直接从 Excel 粘贴两列），保存后全量替换：</div>' +
          '<textarea id="projRuleTsv" placeholder="如：\nF502HULL\t海工\nS416-1\t商船" style="width:100%;min-height:96px;font-family:var(--font-mono);font-size:12px;border:1px solid var(--line);border-radius:6px;padding:8px">' + esc(projText) + '</textarea>' +
          '<div style="margin-top:8px;display:flex;gap:10px;align-items:center">' +
          '<button class="btn btn-primary" id="projRuleSave">保存项目号设置</button>' +
          '<button class="btn" id="projRuleClear">清空项目号规范（关闭校验）</button>' +
          '<span id="projRuleMsg" style="font-size:12px;color:var(--ink-2)"></span></div>';
      }

      const tsv = (cur.rules || []).map(p => p[0] + '\t' + p[1]).join('\n');
      const rowsHtml = (cur.rules || []).map(p =>
        '<tr><td>' + esc(p[0]) + '</td><td>' + esc(p[1]) + '</td></tr>').join('') ||
        '<tr><td colspan="2" style="color:var(--ink-3)">未设置规范，导入不限制小类</td></tr>';
      html += '<h3 style="margin:24px 0 8px">分类填写规范（异常大类 → 允许的异常小类）</h3>' +
        '<div class="lead" style="margin-bottom:8px">' +
        (cur.enabled
          ? '<b style="color:var(--red,#f53f3f)">已启用</b>：新导入与编辑必须遵循，组合不在规范内的行报错并提示联系管理员在此添加；管段号+工程师组合不允许重复导入。'
          : '未设置：导入不限制小类。设置后即启用。') + '</div>' +
        '<div class="table-wrap"><table><thead><tr><th style="width:140px">异常大类</th><th>异常小类</th></tr></thead><tbody>' +
        rowsHtml + '</tbody></table></div>';
      if (perm('rules')) {
        html += '<div class="lead" style="margin:12px 0 6px">直接在下方编辑或从 Excel 粘贴两列（每行：大类 + Tab + 小类），保存后全量替换：</div>' +
          '<textarea id="ruleTsv" style="width:100%;min-height:130px;font-family:var(--font-mono);font-size:12px;border:1px solid var(--line);border-radius:6px;padding:8px">' + esc(tsv) + '</textarea>' +
          '<div style="margin-top:8px;display:flex;gap:10px;align-items:center">' +
          '<button class="btn btn-primary" id="ruleSave">保存分类规范</button>' +
          '<button class="btn" id="ruleClear">清空分类规范（关闭校验）</button>' +
          '<span id="ruleMsg" style="font-size:12px;color:var(--ink-2)"></span></div>';
      } else {
        html += '<div class="lead" style="margin-top:8px">当前为只读身份，规范由编辑或管理员账号修改。</div>';
      }
    }
    el.innerHTML = html;
    if (!ST.cloud || !perm('rules')) return;
    const syncMeta = async () => {
      try { ST.meta = await api('meta'); } catch (e) { /* 忽略 */ }
      if (typeof PLAN !== 'undefined' && PLAN.reloadMeta) {
        try { await PLAN.reloadMeta(); } catch (e) { /* 忽略 */ }
      }
    };
    const parseProjects = t => {
      const out = [];
      const seen = new Set();
      t.replace(/\r/g, '').split('\n').forEach(line => {
        const s = line.trim();
        if (!s) return;
        const parts = s.split(/[\t,，;；\s]+/).map(x => x.trim()).filter(Boolean);
        if (!parts.length || parts[0] === '项目号' || parts[0] === '项目') return;
        const pno = parts[0];
        if (seen.has(pno)) return;
        seen.add(pno);
        const ptype = (parts[1] === '商船' || (parts[1] || '').toLowerCase() === 'merchant') ? '商船' : (parts[1] ? '海工' : '');
        out.push(ptype ? {project_no: pno, project_type: ptype} : {project_no: pno});
      });
      return out;
    };
    el.querySelectorAll('.rule-type-btn').forEach(btn => btn.addEventListener('click', async () => {
      const pno = btn.dataset.projNo, ptype = btn.dataset.projType;
      const curList = parseProjects($('projRuleTsv') ? $('projRuleTsv').value : '');
      const updated = curList.map(it => it.project_no === pno ? {project_no: pno, project_type: ptype} : it);
      if (!updated.some(it => it.project_no === pno)) updated.push({project_no: pno, project_type: ptype});
      try {
        const r = await fetch('/api/exc/rules', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({projects: updated})});
        if (!r.ok) throw new Error('HTTP ' + r.status);
        await syncMeta();
        toast('已将 ' + pno + ' 设为「' + ptype + '」');
        await renderRules();
      } catch (e) { toast('切换失败：' + e.message, true); }
    }));
    $('projRuleSave').onclick = async () => {
      const projects = parseProjects($('projRuleTsv').value);
      if (!projects.length) { $('projRuleMsg').textContent = '没有可保存的项目号（每行填写一个项目号，可选 Tab 后填海工/商船）'; return; }
      try {
        const r = await fetch('/api/exc/rules', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({projects})});
        const j = await r.json();
        if (!r.ok) throw new Error((j.errs || [j.error || 'HTTP ' + r.status]).join('、'));
        await syncMeta();
        toast('项目号规范已保存');
        await renderRules();
        if ($('projRuleMsg')) $('projRuleMsg').textContent = j.note || '已保存';
      } catch (e) { $('projRuleMsg').textContent = '保存失败：' + e.message; toast('保存失败', true); }
    };
    $('projRuleClear').onclick = async () => {
      $('projRuleTsv').value = '';
      try {
        const r = await fetch('/api/exc/rules', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({projects: []})});
        const j = await r.json();
        await syncMeta();
        toast('项目号规范已清空');
        await renderRules();
        if ($('projRuleMsg')) $('projRuleMsg').textContent = j.note || '已清空';
      } catch (e) { $('projRuleMsg').textContent = '清空失败：' + e.message; }
    };
    const parseTsv = t => t.split('\n').map(l => l.replace(/\r/g, '').trim()).filter(Boolean).map(l => {
      const seg = l.split('\t').map(x => x.trim()).filter(Boolean);
      if (seg.length >= 2) return [seg[0], seg.slice(1).join(' ')];
      const m = l.split(/\s+/);
      return m.length >= 2 ? [m[0], m.slice(1).join(' ')] : null;
    }).filter(Boolean).filter(p => p[0] !== '异常大类');
    $('ruleSave').onclick = async () => {
      const rules = parseTsv($('ruleTsv').value);
      if (!rules.length) { $('ruleMsg').textContent = '没有可保存的规范行（每行：大类+Tab+小类）'; return; }
      try {
        const r = await fetch('/api/exc/rules', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({rules})});
        const j = await r.json();
        if (!r.ok) throw new Error((j.errs || [j.error || 'HTTP ' + r.status]).join('、'));
        await syncMeta();
        toast('分类规范已保存');
        await renderRules();
        if ($('ruleMsg')) $('ruleMsg').textContent = j.note || '已保存';
      } catch (e) { $('ruleMsg').textContent = '保存失败：' + e.message; toast('保存失败', true); }
    };
    $('ruleClear').onclick = async () => {
      $('ruleTsv').value = '';
      try {
        const r = await fetch('/api/exc/rules', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({rules: []})});
        const j = await r.json();
        await syncMeta();
        toast('分类规范已清空');
        await renderRules();
        if ($('ruleMsg')) $('ruleMsg').textContent = j.note || '已清空';
      } catch (e) { $('ruleMsg').textContent = '清空失败：' + e.message; }
    };
  }

  /* ---------- 明细表 ---------- */
  /* 容器高度动态贴合视口: 保证右侧/底部滚动条永远落在窗口内, 不随页面滚动出界 */
  function fitGridHeight() {
    const wrap = document.querySelector('.exc-grid-wrap'); if (!wrap) return;
    const r = wrap.getBoundingClientRect();
    if (r.height === 0 && r.top === 0) return; // 视图未显示, 略过
    const h = window.innerHeight - r.top - 60; // 60 = 计数行 + 面板/视图底部留白(已收紧)
    wrap.style.maxHeight = Math.max(160, h) + 'px';
  }
  window.addEventListener('resize', fitGridHeight);
  function renderGrid() {
    renderActiveFilters();
    const el = $('excGrid'); if (!el) return;
    const rows = filtered();
    const fltMark = k => ST.colFilter[k] && ST.colFilter[k].size
      ? ' <span class="exc-flt on">▼</span>' : ' <span class="exc-flt">▽</span>';
    const head = '<thead><tr>' + COLS.map(c =>
      c.k === '_sel' ? '<th style="min-width:26px"><input type="checkbox" id="excSelAll" title="全选本页"></th>'
        : '<th data-k="' + c.k + '" title="点击筛选">' + esc(c.n) + fltMark(c.k) + '</th>').join('') + '</tr></thead>';
    const K2F_E = ST._k2f || (ST._k2f = Object.fromEntries(Object.entries(F2K).map(([k, v]) => [v, k])));
    const lim = ST.gridLimit || 300;
    const shown = rows.length > lim ? rows.slice(0, lim) : rows;
    const moreTr = rows.length > shown.length
      ? '<tr><td colspan="' + COLS.length + '" style="text-align:center;padding:10px;background:var(--bg-soft,#f8fafc)"><button type="button" class="btn" data-exc-more="1">已快速展示前 ' + shown.length + ' / ' + rows.length + ' 条 · 点击加载全部</button></td></tr>'
      : '';
    const body = '<tbody>' + shown.map((r,i) => '<tr data-id="' + esc(r.id) + '">' +
      COLS.map(c => {
        if (c.k === '_sel') return '<td class="ro"><input type="checkbox" class="exc-pick" data-id="' + esc(r.id) + '"' + (ST.sel.has(String(r.id)) ? ' checked' : '') + '></td>';
        if (c.k === '_op') return '<td class="ro">' + (perm('edit') ? '<button class="btn" data-act="edit" style="padding:2px 7px">编辑</button>' : '') + '</td>';
        if (c.k === 'status') return '<td class="ro">' + statusTag(r.status) + '</td>';
        if (c.ro) return '<td class="ro">' + esc(r[c.k]) + '</td>';
        return '<td data-k="' + c.k + '" data-f="' + esc(K2F_E[c.k] || '') + '">' + esc(r[c.k]) + '</td>';
      }).join('') + '</tr>').join('') + moreTr + '</tbody>';
    el.innerHTML = head + body;
    $('excCount').textContent = '共 ' + rows.length + ' 条' + (ST.cloud ? '' : ' · 本地演示需部署到带后端的应用');
    bindGrid();
    fitGridHeight();
    updateButtons();
  }
  function syncExcSelAll() {
    const box = $('excSelAll'); if (!box) return;
    const rows = filtered();
    box.checked = rows.length > 0 && rows.every(r => ST.sel.has(String(r.id)));
    box.indeterminate = !box.checked && rows.some(r => ST.sel.has(String(r.id)));
  }
  function bindGrid() {
    const el = $('excGrid'); if (!el) return;
    syncExcSelAll();
    if (el._delegated) return;
    el._delegated = true;
    el.addEventListener('click', e => {
      const more = e.target.closest('[data-exc-more]');
      if (more) { ST.gridLimit = Infinity; renderGrid(); return; }
      const editBtn = e.target.closest('button[data-act="edit"]');
      if (editBtn) {
        const id = editBtn.closest('tr').dataset.id;
        openForm(ST.rows.find(r => String(r.id) === id), true);
        return;
      }
      const th = e.target.closest('th[data-k]');
      if (th) {
        if (e.target.closest('.exc-flt-panel')) return;
        const k = th.dataset.k; if (k === 'seq' || k === '_op') return;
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
      if (t && t.id === 'excSelAll') {
        const rows = filtered();
        rows.forEach(r => { const id = String(r.id); t.checked ? ST.sel.add(id) : ST.sel.delete(id); });
        el.querySelectorAll('tr[data-id]').forEach(tr => {
          const cb = tr.querySelector('input.exc-pick'); if (cb) cb.checked = t.checked;
          tr.style.background = t.checked ? '#E8F3FF' : '';
        });
        updateButtons(); syncExcSelAll();
        return;
      }
      if (t && t.classList && t.classList.contains('exc-pick')) {
        const tr = t.closest('tr'), id = tr.dataset.id;
        t.checked ? ST.sel.add(id) : ST.sel.delete(id);
        tr.style.background = t.checked ? '#E8F3FF' : '';
        updateButtons(); syncExcSelAll();
      }
    });
  }
  function openColFilter(th, k) {
    const f = EXC_COL_LABELS[k] || Object.keys(F2K).find(x => F2K[x] === k) || k;
    let panel = $('excFltPanel');
    if (!panel) {
      panel = document.createElement('div');
      panel.id = 'excFltPanel';
      panel.className = 'exc-flt-panel';
      document.body.appendChild(panel);
    }
    if (panel._hide) panel._hide();
    const baseRows = filteredExcept(k);
    const vals = [...new Set(baseRows.map(r => String(r[k] == null ? '' : r[k])))].sort((a, b) => a.localeCompare(b, 'zh'));
    const cur = ST.colFilter[k];
    const disp = v => v === '' ? '(空白)' : v;
    const listHtml = vals.length
      ? vals.map(v => '<label><input type="checkbox" value="' + esc(v) + '"' + (!cur || cur.has(v) ? ' checked' : '') + '> ' + esc(disp(v)) + '</label>').join('')
      : '<div style="padding:8px 0;color:var(--ink-4);text-align:center">当前筛选条件下无可选值</div>';
    panel.innerHTML = '<div class="flt-title">筛选：' + esc(f) + '（' + vals.length + '）</div>' +
      '<div class="flt-ops"><button class="btn" data-op="all">全选</button><button class="btn" data-op="none">清空</button></div>' +
      '<div class="flt-list">' + listHtml + '</div>' +
      '<div class="flt-foot"><button class="btn btn-primary" data-op="ok">确定</button><button class="btn" data-op="clear">清除筛选</button></div>';
    const rect = th.getBoundingClientRect();
    panel.style.display = 'block';
    const pw = 220, ph = Math.min(panel.offsetHeight, 320);
    panel.style.left = Math.min(rect.left, window.innerWidth - pw - 8) + 'px';
    panel.style.top = (rect.bottom + 4 + window.scrollY <= window.innerHeight + window.scrollY - ph
      ? rect.bottom + 4 : rect.top - ph - 4) + window.scrollY + 'px';
    const boxes = [...panel.querySelectorAll('.flt-list input')];
    const ops = { all: () => boxes.forEach(b => b.checked = true),
      none: () => boxes.forEach(b => b.checked = false) };
    panel.onclick = e => {
      const op = e.target.dataset && e.target.dataset.op;
      if (op in ops) return ops[op]();
      if (op === 'ok') {
        const picked = boxes.filter(b => b.checked).map(b => b.value);
        if (!vals.length || picked.length === vals.length || !picked.length) delete ST.colFilter[k];
        else ST.colFilter[k] = new Set(picked);
        hideColFilter(); renderGrid();
      } else if (op === 'clear') {
        delete ST.colFilter[k]; hideColFilter(); renderGrid();
      }
    };
    setTimeout(() => document.addEventListener('click', outsideClose), 0);
    function outsideClose(e) {
      if (!panel.contains(e.target) && !th.contains(e.target)) hideColFilter();
    }
    function hideColFilter() {
      panel.style.display = 'none';
      document.removeEventListener('click', outsideClose);
    }
    panel._hide = hideColFilter;
  }
  function beginEdit(td) {
    if (!perm('edit')) return;
    const f = td.dataset.f, k = td.dataset.k;
    const old = td.textContent;
    const row = ST.rows.find(r => String(r.id) === td.closest('tr').dataset.id);
    const opts = ST.meta.cats || [];
    const projs = ST.meta.project_rules_enabled ? (ST.meta.project_rules || []) : [];
    const cat2Opts = (ST.meta.rules_enabled && row && row.cat1 && ST.meta.rules_map) ? (ST.meta.rules_map[row.cat1] || []) : [];
    if (f === '异常大类') {
      td.innerHTML = '<select>' + opts.map(o => '<option' + (o===old?' selected':'') + '>' + esc(o) + '</option>').join('') + '</select>';
    } else if (f === '异常小类' && cat2Opts.length) {
      const list = [''].concat(cat2Opts);
      if (old && list.indexOf(old) < 0) list.push(old);
      td.innerHTML = '<select>' + list.map(o => '<option value="' + esc(o) + '"' + (o===old?' selected':'') + '>' + esc(o || '（空）') + '</option>').join('') + '</select>';
    } else if (f === '项目' && projs.length) {
      const list = [''].concat(projs);
      if (old && list.indexOf(old) < 0) list.push(old);
      td.innerHTML = '<select>' + list.map(o => '<option value="' + esc(o) + '"' + (o===old?' selected':'') + '>' + esc(o || '（空）') + '</option>').join('') + '</select>';
    } else {
      td.innerHTML = '<input value="' + esc(old) + '">';
    }
    const inp = td.firstChild; inp.focus();
    const done = async () => {
      const v = inp.value;
      if (v !== old) {
        try { await api('update', {id: td.closest('tr').dataset.id, patch: {[f]: v}}); await loadRows(); toast('已保存 ' + f); }
        catch (e) { toast('保存失败：' + e.message, true); }
      }
      renderGrid();
    };
    inp.addEventListener('blur', done, {once:true});
    inp.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); inp.blur(); } if (e.key === 'Escape') renderGrid(); });
  }
  function updateButtons() {
    ['excBtnClose','excBtnDel'].forEach(id => { const b = $(id); if (b) b.disabled = ST.sel.size === 0 || !!b.dataset.permLocked; });
  }

  /* ---------- 弹窗 ---------- */
  function setModalSize(size) {
    const box = document.querySelector('#excMask .exc-modal');
    if (!box) return;
    box.classList.remove('exc-modal-wide', 'exc-modal-xl', 'pj-dp-modal-wide');
    if (size === 'wide') box.classList.add('exc-modal-wide');
    else if (size === 'xl') box.classList.add('exc-modal-xl');
  }
  function closeModal() {
    $('excMask').classList.remove('active');
    setModalSize('');
  }
  function localToday() {
    const d = new Date(), p = x => String(x).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  }
  function openForm(rec, edit) {
    const f = (ST.meta.fields || Object.keys(F2K)).filter(k => k !== '处理状态' && k !== '解决天数');
    $('excModalTitle').textContent = edit ? '编辑异常' : '登记异常';
    $('excModalBody').innerHTML = f.map(k => {
      const v = rec ? (rec[F2K[k]] || '') : (k === '提出日期' ? localToday() : (k === '提出人' ? who() : ''));
      const req = REQUIRED.indexOf(k) >= 0;
      const lab = k + (req ? ' *' : '');
      if (k === '项目' && ST.meta.project_rules_enabled && (ST.meta.project_rules || []).length) {
        const list = [''].concat(ST.meta.project_rules);
        if (v && list.indexOf(v) < 0) list.push(v);
        return '<label>' + lab + '<select data-f="' + esc(k) + '">' + list.map(o => '<option value="' + esc(o) + '"' + (o===v?' selected':'') + '>' + esc(o || '（请选择项目号）') + '</option>').join('') + '</select></label>';
      }
      if (k === '异常大类') return '<label>' + lab + '<select data-f="' + esc(k) + '">' + (ST.meta.cats||[]).map(o => '<option' + (o===v?' selected':'') + '>' + esc(o) + '</option>').join('') + '</select></label>';
      if (k === '异常描述' || k === '进展' || k === '备注') return '<label class="full">' + lab + '<textarea data-f="' + esc(k) + '">' + esc(v) + '</textarea></label>';
      return '<label>' + lab + '<input data-f="' + esc(k) + '" value="' + esc(v) + '"' + (k === '提出日期' || k === '要求完成日期' || k === '实际完成日期' ? ' type="date"' : '') + '></label>';
    }).join('') + '<div class="exc-form-note">处理状态、解决天数由提出/完成日期自动推导，无需填写。</div>';
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="excSaveBtn">' + (edit?'保存':'登记') + '</button>';
    $('excSaveBtn').onclick = async () => {
      const rec2 = {};
      $('excModalBody').querySelectorAll('[data-f]').forEach(x => rec2[x.dataset.f] = x.value.trim());
      const miss = REQUIRED.filter(k => !rec2[k]);
      if (miss.length) { toast('缺少必填：' + miss.join('、'), true); return; }
      try {
        await api(edit ? 'update' : 'create', edit ? {id: rec.id, patch: rec2} : {rec: rec2});
        closeModal(); await loadRows(); renderGrid(); renderOverview(); toast(edit?'已保存':'已登记');
      } catch (e) { toast('操作失败：' + e.message, true); }
    };
    $('excMask').classList.add('active');
  }
  function showImportResult(j) {
    ST.report = j.report || null;
    const fails = j.failed || [];
    let html = '<div>新增 ' + (j.added || 0) + ' 行；更新 ' + (j.updated || 0) + ' 行；' + ((j.skipped || 0) ? ('跳过他人未改动 ' + j.skipped + ' 行；') : '') + '失败 ' + fails.length + ' 行。</div>';
    if ((j.updated || 0) > 0 && j.batch) {
      html += '<div class="exc-report-bar"><button class="btn" id="excRevertBtn">撤销本次导入（回退 ' + j.updated + ' 行更新，可再次撤销）</button></div>';
    }
    if (fails.length) {
      html += '<div class="exc-fail-list">' + fails.map(f =>
        '<div>第 ' + f.row + ' 行 ' + esc(f.pipe_no||'') + '：' + esc((f.errs||[]).join('、')) + '</div>').join('') + '</div>';
    }
    if (ST.report && (ST.report.rows||[]).length) {
      html += '<div class="exc-report-bar"><button class="btn" id="excReportBtn">导出报错详表</button></div>';
    }
    $('excFail').innerHTML = html;
    const btn = $('excReportBtn');
    if (btn) btn.onclick = downloadReport;
    const rv = $('excRevertBtn');
    if (rv) rv.onclick = () => revertBatch(j.batch);
    toast('导入完成');
  }
  /* ---------- 改动记录与按批次回退 ---------- */
  async function revertBatch(batch) {
    if (!batch) return;
    try {
      const j = await api('revert', {batch: batch});
      closeModal();
      await loadRows(); renderGrid(); renderOverview();
      toast('已回退 ' + (j.records||0) + ' 条记录 ' + (j.fields||0) + ' 个字段，可再次撤销');
    } catch (e) { toast('回退失败：' + e.message, true); }
  }
  function openChanges() {
    api('changes').then(j => {
      const rows = j.rows || [];
      $('excModalTitle').textContent = '改动记录';
      if (!rows.length) {
        $('excModalBody').innerHTML = '<div class="lead">暂无改动记录。手动编辑、批量处理关闭、导入更新都会在这里留下字段级记录。</div>';
        $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">关闭</button>';
        $('excMask').classList.add('active');
        return;
      }
      const byBatch = {};
      rows.forEach(r => (byBatch[r.batch] = byBatch[r.batch] || []).push(r));
      const html = Object.keys(byBatch).map(b => {
        const list = byBatch[b];
        return '<div class="exc-hist-batch"><div class="exc-hist-head"><span class="exc-hist-tag">' +
          (b.indexOf('revert-') === 0 ? '回退' : b.indexOf('edit-') === 0 ? '编辑' :
           b.indexOf('close-') === 0 ? '批量关闭' : '导入更新') + '</span><b>' + esc(b) + '</b>' +
          '<span class="exc-hist-meta">' + esc(list[0].created_at || '') + ' · ' + esc(list[0].who || '') +
          ' · ' + list.length + ' 处</span><button class="btn" data-rb="' + esc(b) + '">回退此批</button></div>' +
          list.map(r => '<div class="exc-hist-row"><b>' + esc((r.pipe_no||'') + ' / ' + (r.solver||'')) +
            '</b><span class="exc-hist-field">' + esc(r.field) + '</span><span class="exc-hist-diff">' +
            esc(r.old || '(空)') + ' → ' + esc(r.new || '(空)') + '</span></div>').join('') + '</div>';
      }).join('');
      $('excModalBody').innerHTML = '<div class="exc-hist-wrap">' + html + '</div>';
      $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">关闭</button>';
      setModalSize('wide');
      $('excMask').classList.add('active');
      $('excModalBody').querySelectorAll('button[data-rb]').forEach(btn =>
        btn.onclick = () => revertBatch(btn.dataset.rb));
    }).catch(e => toast('读取改动记录失败：' + e.message, true));
  }
  async function downloadReport() {
    if (!ST.report) { toast('暂无报错详表', true); return; }
    try {
      const r = await fetch('/api/exc/report_xlsx', {method:'POST',
        headers:{'Content-Type':'application/json'}, body:JSON.stringify({report: ST.report})});
      if (!r.ok) { const j = await r.json().catch(()=>({})); throw new Error(j.error || ('HTTP ' + r.status)); }
      const blob = await r.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a'); a.href = url; a.download = '异常导入报错详表.xlsx'; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast('已导出报错详表');
    } catch (e) { toast('导出失败：' + e.message, true); }
  }
  function openImport() {
    $('excModalTitle').textContent = '粘贴 Excel 批量导入';
    $('excModalBody').innerHTML = '<div class="lead" style="margin-bottom:8px">从 Excel 复制含表头的整块区域粘贴到下方（制表符分隔）。填写规范启用时，项目号与大类+小类组合须符合规范；非管理员仅可导入/更新工程师或提出人为本人的异常（自己提出的异常可修改处理工程师，未改动的他人行自动跳过）。</div><label class="full">粘贴区域<textarea id="excPaste" style="min-height:180px"></textarea></label><div class="exc-fail" id="excFail"></div>';
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="excImportGo">导入</button>';
    $('excImportGo').onclick = async () => {
      const txt = $('excPaste').value.replace(/\r/g,'').trim();
      if (!txt) { toast('请先粘贴数据', true); return; }
      const lines = txt.split('\n').filter(Boolean).map(l => l.split('\t'));
      const head = lines.shift().map(x=>x.trim());
      const rows = lines.map(l => head.map((_, i) => (l[i]||'').trim()));
      const recs = rows.map(cells => { const o = {}; head.forEach((h, i) => { const nk = (h === '解决人' || h === '工程师') ? '主管' : h; if (F2K[nk] || nk === '记录ID') o[nk] = cells[i]; }); return o; });
      try {
        const j = await api('import', {recs: recs, head: head, rows: rows});
        await loadRows(); renderGrid(); renderOverview();
        showImportResult(j);
      } catch (e) { toast('导入失败：' + e.message, true); }
    };
    $('excMask').classList.add('active');
  }
  function openUpload() {
    $('excModalTitle').textContent = '导入 Excel';
    $('excModalBody').innerHTML = '<div class="lead" style="margin-bottom:12px">先点「下载导入模板」，在「异常明细」表填好数据行后上传。按表头名匹配，8 列必填；处理状态、解决天数自动推导，无需填写。填写规范启用时，项目号与大类+小类组合须符合规范；非管理员仅可导入/更新工程师或提出人为本人的异常（自己提出的异常可修改处理工程师，未改动的他人行自动跳过）。</div>' +
      '<label class="full">选择 xlsx 文件<input type="file" id="excFile" accept=".xlsx"></label><div class="exc-fail" id="excFail"></div>';
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="excUploadGo">上传并导入</button>';
    $('excUploadGo').onclick = async () => {
      const f = $('excFile').files[0];
      if (!f) { toast('请先选择 xlsx 文件', true); return; }
      $('excFail').innerHTML = '<div>正在解析并导入…</div>';
      const fd = new FormData(); fd.append('file', f);
      try {
        const r = await fetch('/api/exc/import_xlsx', {method:'POST', body: fd});
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
        await loadRows(); renderGrid(); renderOverview();
        showImportResult(j);
      } catch (e) { $('excFail').innerHTML = '<div class="exc-fail-list">导入失败：' + esc(e.message) + '</div>'; toast('导入失败', true); }
    };
    $('excMask').classList.add('active');
  }
  function openClose() {
    const today = localToday();
    $('excModalTitle').textContent = '批量处理关闭';
    $('excModalBody').innerHTML =
      '<label>实际完成日期<input id="excDoneDate" type="date" value="' + today + '"></label>' +
      '<label>统一工程师<input id="excOwner" placeholder="可留空"></label>' +
      '<label class="full">统一进展说明<textarea id="excNote" placeholder="可留空，将追加到各记录进展"></textarea></label>' +
      '<label class="full">统一备注<textarea id="excRemark" placeholder="可留空，将追加到各记录备注"></textarea></label>';
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="excCloseGo">确认关闭</button>';
    $('excCloseGo').onclick = async () => {
      const btn = $('excCloseGo');
      if (!btn || btn.disabled) return;
      const origLabel = btn.textContent;
      btn.disabled = true;
      btn.textContent = '关闭中...';
      try {
        const j = await api('close', {ids:[...ST.sel], note:$('excNote').value.trim(), owner:$('excOwner').value.trim(),
          done_date:$('excDoneDate').value.trim(), remark:$('excRemark').value.trim()});
        ST.sel.clear(); closeModal(); await loadRows(); renderGrid(); renderOverview(); toast('已关闭 ' + j.closed + ' 条');
      } catch(e) {
        if (btn && document.body.contains(btn)) {
          btn.disabled = false;
          btn.textContent = origLabel;
        }
        toast('关闭失败：' + e.message, true);
      }
    };
    $('excMask').classList.add('active');
  }

  /* ---------- 事件 ---------- */
  function bind() {
    document.querySelectorAll('.tree-l1').forEach(a => a.addEventListener('click', () => switchPage(a.dataset.page)));
    document.querySelectorAll('#settingsTabs .set-tab').forEach(b => b.addEventListener('click', () => openSettingsTab(b.dataset.setTab)));
    // 下料作业二级条目由 app.js 绑定，异常管理二级条目在此绑定
    document.querySelectorAll('.tree-l2[data-owner="exception"] .nav-item').forEach(a => a.addEventListener('click', () => {
      switchPage('exception'); switchExcView(a.dataset.excView);
    }));
    on('excBtnNew', () => openForm(null, false));
    on('excBtnImport', openImport);
    on('excBtnUpload', openUpload);
    on('excBtnClose', openClose);
    on('excBtnDel', async () => {
      if (!confirm('确认删除选中的 ' + ST.sel.size + ' 条异常记录？删除后不可恢复。')) return;
      try { await api('delete', {ids:[...ST.sel]}); ST.sel.clear(); await loadRows(); renderGrid(); renderOverview(); toast('已删除'); }
      catch(e) { toast('删除失败：' + e.message, true); }
    });
    const excQ = $('excQ');
    let _excQT = null;
    if (excQ) excQ.addEventListener('input', () => { clearTimeout(_excQT); _excQT = setTimeout(() => { ST.gridLimit = 300; loadRows().then(() => { renderGrid(); renderOverview(); }); }, 180); });
    const dl = (path, name) => { const a = document.createElement('a'); a.href = '/api/exc/' + path; a.download = name; a.click(); };
    on('excBtnExport', () => dl('export','异常明细.xlsx'));
    on('excBtnChanges', openChanges);
    on('excBtnTemplate', () => dl('template','异常明细导入模板.xlsx'));
    const q = $('excQ');
    if (q) q.addEventListener('keydown', e => { if (e.key === 'Escape') { q.value=''; loadRows().then(renderGrid); } });
    const cSel = $('excFilterCat1'), sSel = $('excFilterSolver');
    if (cSel) cSel.addEventListener('change', () => { ST.boardCat1 = cSel.value; renderOverview(); });
    if (sSel) sSel.addEventListener('change', () => { ST.boardSolver = sSel.value; renderOverview(); });
    const rTabs = $('excRangeTabs');
    if (rTabs) rTabs.querySelectorAll('.seg-tab').forEach(b => b.addEventListener('click', () => {
      ST.boardDays = Number(b.dataset.days) || 14;
      renderOverview();
    }));
    const mask = $('excMask');
    if (mask) mask.addEventListener('click', e => { if (e.target === mask) closeModal(); });
  }
  function startTimer() { if (!ST.timer) ST.timer = setInterval(() => { const pg = $('app-exception'); if (ST.cloud && !document.hidden && pg && pg.classList.contains('active') && ST.view !== 'detail') loadRows().then(renderOverview); }, 8000); }
  function stopTimer() { if (ST.timer) { clearInterval(ST.timer); ST.timer = null; } }

  async function jumpToPipe(pipeNo) {
    switchPage('exception');
    switchExcView('detail');
    const q = $('excQ');
    if (q) q.value = pipeNo || '';
    await init();
    await loadRows();
    renderGrid();
    toast('已定位异常明细：' + (pipeNo || ''));
  }
  async function jumpToFilter(filters, toastMsg) {
    switchPage('exception');
    const q = $('excQ');
    if (q) q.value = '';
    await init();
    await loadRows();
    drillToDetail(filters || null);
    if (toastMsg) toast(toastMsg);
  }
  return {bind, switchPage, openSettingsTab, switchExcView, jumpToPipe, jumpToFilter, closeModal, setModalSize, init, bootAuth, toast, api, perm,
          me: () => ST.user, isCloud: () => ST.cloud};
})();
// 顶层 const 不挂 window；全站 window.EXC 守卫（下钻返回、权限、⌘K 跳转等）依赖此绑定
window.EXC = EXC;

document.addEventListener('DOMContentLoaded', function () {
  EXC.bind();
  EXC.bootAuth();
  // 默认落位首页看板（存在 #app-home 时展示首页看板，否则回退下料作业）
  EXC.switchPage(document.getElementById('app-home') ? 'home' : 'cutting');
});
