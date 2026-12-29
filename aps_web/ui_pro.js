/* ==========================================================================
   ui_pro.js — Industrial Telemetry Enhancements
   1. Daylight Industrial / Control-Room Dark Theme Switcher
   2. Interactive Production Gantt Chart (Equipment × Time, Tray Filter, Popover)
   3. Global Command Palette (⌘K / Ctrl+K) for Instant Navigation & Pipe Search
   Zero modifications required to app.js spec registries (Gate 4 100% intact).
   ========================================================================== */
window.UI_PRO = (function () {
  const THEME_KEY = 'aps_ui_theme_v1';
  const TRAY_COLORS = ['#2563EB', '#0891B2', '#7C3AED', '#D97706', '#059669', '#E11D48'];
  const statePro = { activeTray: '', cmdIdx: 0, cmdItems: [] };

  const $id = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  /* ---------- 1. Theme Engine ---------- */
  const ICON_MOON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';
  const ICON_SUN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>';

  function applyTheme(theme) {
    const t = theme === 'dark' ? 'dark' : 'light';
    document.documentElement.dataset.theme = t;
    try { localStorage.setItem(THEME_KEY, t); } catch (e) { /* ignore */ }
    const btn = $id('btnTheme');
    if (btn) {
      btn.innerHTML = t === 'dark' ? ICON_SUN : ICON_MOON;
      btn.title = t === 'dark' ? '切换为日间工业白主题' : '切换为夜间中控暗主题';
    }
  }
  function toggleTheme() {
    applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
  }
  function initTheme() {
    let saved = 'light';
    try { saved = localStorage.getItem(THEME_KEY) || 'light'; } catch (e) { /* ignore */ }
    applyTheme(saved);
    const btn = $id('btnTheme');
    if (btn) btn.addEventListener('click', toggleTheme);
  }

  /* ---------- 2. Interactive Equipment Production Gantt ---------- */
  function parseClockMin(str) {
    if (!str) return null;
    const m = String(str).match(/(\d{1,2}):(\d{2})/);
    if (!m) return null;
    return parseInt(m[1], 10) * 60 + parseInt(m[2], 10);
  }
  function fmtMin(m) {
    const h = Math.floor(m / 60), mm = m % 60;
    return String(h).padStart(2, '0') + ':' + String(mm).padStart(2, '0');
  }

  function renderGantt() {
    const panel = $id('panelGantt');
    const tb = $id('ganttToolbar');
    const host = $id('apsGantt');
    if (!panel || !tb || !host) return;

    const okData = typeof hasData === 'function' ? hasData() : true;
    const seed = typeof activeSeed === 'function' ? activeSeed() : (window.APS_SEED || {});
    const rawSched = seed['原料级排程'] || [];
    const devLoads = seed['设备负荷'] || [];

    if (!okData || !rawSched.length) {
      tb.innerHTML = '';
      host.innerHTML = '<div class="empty">当前车间暂无原料级排程时间轴数据</div>';
      return;
    }

    const items = rawSched.map((r, idx) => {
      const s = parseClockMin(r['开始']);
      const e = parseClockMin(r['结束']);
      return Object.assign({ _idx: idx, _s: s, _e: e, _dur: (s != null && e != null) ? Math.max(1, e - s) : 1 }, r);
    }).filter(x => x._s != null && x._e != null);

    if (!items.length) {
      tb.innerHTML = '';
      host.innerHTML = '<div class="empty">排程时间字段为空</div>';
      return;
    }

    const minT = Math.floor(Math.min(...items.map(i => i._s)) / 30) * 30;
    const maxRaw = Math.max(...items.map(i => i._e));
    const maxT = Math.max(minT + 60, Math.ceil(maxRaw / 30) * 30);
    const span = maxT - minT;

    const trays = [...new Set(items.map(i => i['托盘号']).filter(Boolean))];
    const trayColor = {};
    trays.forEach((t, i) => { trayColor[t] = TRAY_COLORS[i % TRAY_COLORS.length]; });

    // Toolbar: tray filter pills
    tb.innerHTML = '<div class="gantt-filters">' +
      '<button type="button" class="gantt-pill ' + (!statePro.activeTray ? 'active' : '') + '" data-tray="">全部托盘 (' + items.length + ')</button>' +
      trays.map(t => {
        const cnt = items.filter(x => x['托盘号'] === t).length;
        const active = statePro.activeTray === t ? 'active' : '';
        return '<button type="button" class="gantt-pill ' + active + '" data-tray="' + esc(t) + '">' +
          '<span class="gp-dot" style="background:' + trayColor[t] + '"></span>' + esc(t) + ' (' + cnt + ')</button>';
      }).join('') +
      '</div><div class="gantt-meta-right">窗口 ' + fmtMin(minT) + ' – ' + fmtMin(maxT) + ' · 共 ' + items.length + ' 根原料</div>';

    tb.querySelectorAll('.gantt-pill').forEach(btn => btn.addEventListener('click', () => {
      statePro.activeTray = btn.dataset.tray || '';
      renderGantt();
    }));

    // Time ticks (every 60 min, or 30 min if span <= 180)
    const step = span <= 180 ? 30 : 60;
    const ticks = [];
    for (let t = minT; t <= maxT; t += step) ticks.push(t);
    if (ticks[ticks.length - 1] !== maxT) ticks.push(maxT);

    // Equipment lanes ordered by devLoads
    const devOrder = devLoads.map(d => d['设备']).filter(Boolean);
    items.forEach(i => { if (devOrder.indexOf(i['设备']) < 0) devOrder.push(i['设备']); });

    const axisHtml = '<div class="gantt-axis-row"><div class="gantt-axis-label">设备 / 负荷</div><div class="gantt-axis">' +
      ticks.map(t => '<div class="gantt-tick" style="left:' + ((t - minT) / span * 100).toFixed(2) + '%">' + fmtMin(t) + '</div>').join('') +
      '</div></div>';

    const gridLinesHtml = ticks.map(t =>
      '<div class="gantt-gridline" style="left:' + ((t - minT) / span * 100).toFixed(2) + '%"></div>').join('');

    const lanesHtml = devOrder.map(dev => {
      const dItems = items.filter(x => x['设备'] === dev);
      const dl = devLoads.find(x => x['设备'] === dev);
      const utilStr = dl ? (Math.round(Number(dl['利用率'] || 0) * 1000) / 10) + '%' : (dItems.length + ' 根');
      const dinSum = dl ? dl['计算DIN合计'] : dItems.reduce((a, b) => a + Number(b['总计算DIN'] || 0), 0);

      const barsHtml = dItems.map(it => {
        const left = ((it._s - minT) / span * 100);
        const width = Math.max(0.9, (it._dur / span * 100));
        const color = trayColor[it['托盘号']] || '#2563EB';
        const dim = statePro.activeTray && it['托盘号'] !== statePro.activeTray ? ' dimmed' : (statePro.activeTray ? ' highlighted' : '');
        const label = width >= 5.5 ? (it['原料编号'] + ' · ' + it['d'] + '"') : (width >= 2.6 ? (it['d'] + '"') : '');
        return '<div class="gantt-bar' + dim + '" data-gidx="' + it._idx + '" style="left:' + left.toFixed(2) + '%;width:' + width.toFixed(2) + '%;background:' + color + '">' + esc(label) + '</div>';
      }).join('');

      return '<div class="gantt-lane">' +
        '<div class="gantt-lane-head"><div class="gantt-lane-name">' + esc(dev) + '</div>' +
        '<div class="gantt-lane-sub">' + dItems.length + ' 根 · ' + esc(utilStr) + ' · ' + esc(dinSum) + ' DIN</div></div>' +
        '<div class="gantt-track">' + gridLinesHtml + barsHtml + '</div></div>';
    }).join('');

    host.innerHTML = '<div class="gantt-inner">' + axisHtml + lanesHtml + '</div>';

    // Hover telemetry popover & click-to-report jump
    const tip = $id('ganttTip');
    host.querySelectorAll('.gantt-bar').forEach(bar => {
      const it = items.find(x => String(x._idx) === bar.dataset.gidx);
      if (!it) return;
      bar.addEventListener('mouseenter', e => {
        if (!tip) return;
        const c = trayColor[it['托盘号']] || '#2563EB';
        tip.innerHTML =
          '<div class="gt-head"><span class="gt-id">' + esc(it['原料编号']) + '</span>' +
          '<span class="tag" style="background:' + c + '22;color:' + c + '">托盘 ' + esc(it['托盘号']) + '</span></div>' +
          '<div class="gt-grid">' +
            '<div class="gt-kv"><span>分配设备</span><b>' + esc(it['设备']) + '</b></div>' +
            '<div class="gt-kv"><span>管径 / 刀次</span><b>NPS ' + esc(it['d']) + '" · ' + esc(it['总切割次数']) + ' 刀</b></div>' +
            '<div class="gt-kv"><span>计划时段</span><b>' + fmtMin(it._s) + ' – ' + fmtMin(it._e) + ' (' + it._dur + 'm)</b></div>' +
            '<div class="gt-kv"><span>计算 DIN</span><b>' + esc(it['总计算DIN']) + '</b></div>' +
          '</div>' +
          '<div class="gt-seq"><b>段序：</b>' + esc(it['优化后段序'] || it['成品管段号'] || '-') +
          '<br><span style="color:var(--ink-3)">点击直达「工人报工」定位此原料</span></div>';
        tip.classList.add('show');
        positionTip(e, tip);
      });
      bar.addEventListener('mousemove', e => { if (tip) positionTip(e, tip); });
      bar.addEventListener('mouseleave', () => { if (tip) tip.classList.remove('show'); });
      bar.addEventListener('click', () => {
        if (tip) tip.classList.remove('show');
        jumpToReportRaw(it['原料编号']);
      });
    });
  }

  function positionTip(e, tip) {
    const pad = 14;
    let x = e.clientX + pad, y = e.clientY + pad;
    const rect = tip.getBoundingClientRect();
    if (x + rect.width > window.innerWidth - 10) x = e.clientX - rect.width - pad;
    if (y + rect.height > window.innerHeight - 10) y = e.clientY - rect.height - pad;
    tip.style.left = Math.max(8, x) + 'px';
    tip.style.top = Math.max(8, y) + 'px';
  }

  function jumpToReportRaw(rawNo) {
    if (window.EXC) window.EXC.switchPage('cutting');
    if (typeof state !== 'undefined') {
      state.reportDevice = '';
      state.reportKeyword = rawNo || '';
    }
    if (typeof switchView === 'function') switchView('report');
    if (typeof toast === 'function') toast('已定位原料 ' + rawNo);
  }

  /* ---------- 3. Global Command Palette (⌘K / Ctrl+K) ---------- */
  function buildCommands(query) {
    const q = (query || '').trim().toLowerCase();
    const out = [];

    const navs = [
      { group: '页面导航 · 首页看板', title: '经营总览（交付健康度 / 14天趋势 / 跨部门阻塞）', sub: 'home / exec', run: () => { EXC.switchPage('home'); if (window.HOME) HOME.setTier('exec'); } },
      { group: '页面导航 · 首页看板', title: '车间调度（双指标矩阵 / 周计划漏项 / 设备负荷）', sub: 'home / mid', run: () => { EXC.switchPage('home'); if (window.HOME) HOME.setTier('mid'); } },
      { group: '页面导航 · 首页看板', title: '我的工作台（漏项提醒 / 统一待办 / 下料报工）', sub: 'home / front', run: () => { EXC.switchPage('home'); if (window.HOME) HOME.setTier('front'); } },
      { group: '页面导航 · 计划管理', title: '计划看板（每日×工程师矩阵 / OTD达成率 / 趋势 / 项目进度）', sub: 'plan / board', run: () => { EXC.switchPage('plan'); if (window.PLAN) PLAN.switchView('board'); } },
      { group: '页面导航 · 计划管理', title: '日计划明细（日计划填报与异常自动流转）', sub: 'plan / detail', run: () => { EXC.switchPage('plan'); if (window.PLAN) PLAN.switchView('detail'); } },
      { group: '页面导航 · 计划管理', title: '周计划明细（导入周滚动计划与遗漏筛选）', sub: 'plan / weekly', run: () => { EXC.switchPage('plan'); if (window.PLAN) PLAN.switchView('weekly'); } },
      { group: '页面导航 · 异常管理', title: '异常看板（工程师剩余任务 / 负载 / 趋势 / 分类分布）', sub: 'exception / overview', run: () => { EXC.switchPage('exception'); EXC.switchExcView('overview'); } },
      { group: '页面导航 · 异常管理', title: '异常明细（类 Excel 编辑与批量导入）', sub: 'exception / detail', run: () => { EXC.switchPage('exception'); EXC.switchExcView('detail'); } },
      { group: '页面导航 · 异常管理', title: '填写设置与校验规范', sub: 'exception / rules', run: () => { EXC.switchPage('exception'); EXC.switchExcView('rules'); } },
      { group: '页面导航 · 下料作业', title: '看板（KPI + 设备甘特图 + 约束校验）', sub: 'cutting / dashboard', run: () => { EXC.switchPage('cutting'); switchView('dashboard'); } },
      { group: '页面导航 · 下料作业', title: '原始表导入与参数设置', sub: 'cutting / import', run: () => { EXC.switchPage('cutting'); switchView('import'); } },
      { group: '页面导航 · 下料作业', title: '交付表输出', sub: 'cutting / output', run: () => { EXC.switchPage('cutting'); switchView('output'); } },
      { group: '页面导航 · 下料作业', title: '工人报工与余料入库登记', sub: 'cutting / report', run: () => { EXC.switchPage('cutting'); switchView('report'); } },
      { group: '页面导航 · 下料作业', title: '历史记录与运行流水', sub: 'cutting / history', run: () => { EXC.switchPage('cutting'); switchView('history'); } },
      { group: '页面导航 · 下料作业', title: '工序管道与扩展约定', sub: 'cutting / pipeline', run: () => { EXC.switchPage('cutting'); switchView('pipeline'); } }
    ];
    const permNode = document.querySelector('.tree-l1[data-page="perms"]');
    if (permNode && permNode.style.display !== 'none') {
      navs.push({ group: '页面导航 · 权限管理', title: '权限管理（审批与全站细粒度授权）', sub: 'perms / admin', run: () => EXC.switchPage('perms') });
    }

    const actions = [
      { group: '快捷操作', title: '切换日间工业白 / 夜间中控暗主题', sub: 'Theme Toggle', run: () => { toggleTheme(); if (typeof toast === 'function') toast('已切换主题'); } },
      { group: '快捷操作', title: '导出参数配置 aps_params.json', sub: 'Export JSON', run: () => { if (typeof exportParams === 'function') exportParams(); } }
    ];
    if (typeof WORKSHOPS !== 'undefined' && typeof switchWorkshop === 'function') {
      WORKSHOPS.forEach(w => {
        actions.push({ group: '快捷操作', title: '切换车间：' + w.name, sub: w.id, run: () => { EXC.switchPage('cutting'); switchWorkshop(w.id); } });
      });
    }

    const seed = typeof activeSeed === 'function' ? activeSeed() : (window.APS_SEED || {});
    const raws = (seed['原料级排程'] || []).map(r => ({
      group: '原料快速定位（跳转工人报工）',
      title: r['原料编号'] + ' · ' + r['设备'] + ' · NPS ' + r['d'] + '"',
      sub: '托盘 ' + r['托盘号'] + ' · ' + (r['开始'] || '').slice(11) + '~' + (r['结束'] || '').slice(11) + ' · ' + r['总计算DIN'] + ' DIN',
      hay: [r['原料编号'], r['设备'], r['托盘号'], r['成品管段号'], r['优化后段序']].join(' ').toLowerCase(),
      run: () => jumpToReportRaw(r['原料编号'])
    }));

    const all = [...navs, ...actions, ...raws];
    all.forEach(item => {
      const text = (item.title + ' ' + item.sub + ' ' + (item.hay || '')).toLowerCase();
      if (!q || text.includes(q)) out.push(item);
    });
    return out.slice(0, 18);
  }

  function renderCmdList() {
    const list = $id('cmdkList');
    const inp = $id('cmdkInput');
    if (!list || !inp) return;
    statePro.cmdItems = buildCommands(inp.value);
    if (statePro.cmdIdx >= statePro.cmdItems.length) statePro.cmdIdx = 0;

    if (!statePro.cmdItems.length) {
      list.innerHTML = '<div class="empty">未匹配到页面、操作或原料编号</div>';
      return;
    }

    let html = '', lastGroup = '';
    statePro.cmdItems.forEach((it, idx) => {
      if (it.group !== lastGroup) {
        html += '<div class="cmdk-group">' + esc(it.group) + '</div>';
        lastGroup = it.group;
      }
      html += '<div class="cmdk-item' + (idx === statePro.cmdIdx ? ' active' : '') + '" data-cidx="' + idx + '">' +
        '<div class="cmdk-item-title">' + esc(it.title) + '</div>' +
        '<div class="cmdk-item-sub">' + esc(it.sub) + '</div></div>';
    });
    list.innerHTML = html;
    list.querySelectorAll('.cmdk-item').forEach(el => {
      el.addEventListener('mouseenter', () => {
        statePro.cmdIdx = parseInt(el.dataset.cidx, 10);
        list.querySelectorAll('.cmdk-item').forEach((n, i) => n.classList.toggle('active', i === statePro.cmdIdx));
      });
      el.addEventListener('click', () => runCmd(parseInt(el.dataset.cidx, 10)));
    });
  }

  function runCmd(idx) {
    const it = statePro.cmdItems[idx];
    closeCmdK();
    if (it && typeof it.run === 'function') it.run();
  }

  function openCmdK() {
    const mask = $id('cmdkMask'), inp = $id('cmdkInput');
    if (!mask || !inp) return;
    inp.value = '';
    statePro.cmdIdx = 0;
    mask.classList.add('active');
    renderCmdList();
    setTimeout(() => inp.focus(), 20);
  }
  function closeCmdK() {
    const mask = $id('cmdkMask');
    if (mask) mask.classList.remove('active');
  }

  function initCmdK() {
    const btn = $id('btnCmdK'), mask = $id('cmdkMask'), inp = $id('cmdkInput');
    if (btn) btn.addEventListener('click', openCmdK);
    if (mask) mask.addEventListener('click', e => { if (e.target === mask) closeCmdK(); });
    if (inp) {
      inp.addEventListener('input', () => { statePro.cmdIdx = 0; renderCmdList(); });
      inp.addEventListener('keydown', e => {
        if (e.key === 'ArrowDown') {
          e.preventDefault();
          statePro.cmdIdx = (statePro.cmdIdx + 1) % Math.max(1, statePro.cmdItems.length);
          renderCmdList();
        } else if (e.key === 'ArrowUp') {
          e.preventDefault();
          statePro.cmdIdx = (statePro.cmdIdx - 1 + Math.max(1, statePro.cmdItems.length)) % Math.max(1, statePro.cmdItems.length);
          renderCmdList();
        } else if (e.key === 'Enter') {
          e.preventDefault();
          runCmd(statePro.cmdIdx);
        } else if (e.key === 'Escape') {
          closeCmdK();
        }
      });
    }
    document.addEventListener('keydown', e => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        if (mask && mask.classList.contains('active')) closeCmdK();
        else openCmdK();
      } else if (e.key === 'Escape') {
        if (mask && mask.classList.contains('active')) closeCmdK();
        const excMask = $id('excMask');
        if (excMask && excMask.classList.contains('active') && window.EXC) window.EXC.closeModal();
      }
    });
  }

  /* ---------- 4. Global Permission Freeze Engine ---------- */
  const PERM_NAMES = {
    cut_import: '导入原始表',
    cut_run: '执行排程',
    cut_report: '工人报工',
    cut_params: '排程参数',
    plan_edit: '计划编辑',
    plan_delete: '计划删除',
    energy_edit: '能源管理',
    project_import: '管段状态导入',
    project_demand_import: '需求计划导入',
    project_manage: '项目规则与异常',
    add: '登记异常',
    import: '导入Excel',
    edit: '编辑明细',
    close: '关闭异常',
    delete: '删除异常',
    revert: '改动回退',
    rules: '修改规范',
    users: '用户管理'
  };

  function hasPerm(k) {
    if (k && k.indexOf('cut_') === 0) {
      if (!(window.CLOUD && window.CLOUD.available)) return true;
    }
    if (window.EXC && typeof window.EXC.perm === 'function') {
      return !!window.EXC.perm(k);
    }
    return true;
  }

  function permTip(k) {
    return '无权限：需要「' + (PERM_NAMES[k] || k) + '」权限';
  }

  function freezeEl(el, permKey, opts) {
    if (!el) return;
    const o = opts || {};
    const ok = hasPerm(permKey);
    if (!ok) {
      if (!o.keepHidden && el.style.display === 'none') {
        el.style.display = '';
      }
      if (!el.classList.contains('perm-locked')) el.classList.add('perm-locked');
      if ('disabled' in el && !el.disabled) el.disabled = true;
      if (el.getAttribute('aria-disabled') !== 'true') el.setAttribute('aria-disabled', 'true');
      const tip = permTip(permKey);
      if (el.title !== tip) el.title = tip;
      el.dataset.permLocked = permKey;
    } else if (el.dataset.permLocked) {
      el.classList.remove('perm-locked');
      el.removeAttribute('aria-disabled');
      if (el.title && el.title.indexOf('无权限：') === 0) el.removeAttribute('title');
      if ('disabled' in el && !o.keepDisabled) el.disabled = false;
      delete el.dataset.permLocked;
    }
  }

  const ID_PERM_RULES = [
    // 异常管理
    { id: 'excBtnNew', perm: 'add' },
    { id: 'excBtnImport', perm: 'import' },
    { id: 'excBtnUpload', perm: 'import' },
    { id: 'excBtnClose', perm: 'close', keepDisabled: true },
    { id: 'excBtnDel', perm: 'delete', keepDisabled: true },
    // 计划管理
    { id: 'planBtnNew', perm: 'plan_edit' },
    { id: 'planBtnUpload', perm: 'plan_edit' },
    { id: 'planBtnWeeklyUpload', perm: 'plan_edit' },
    { id: 'planBtnImport', perm: 'plan_edit' },
    { id: 'planBtnComplete', perm: 'plan_edit', keepDisabled: true },
    { id: 'planBtnDel', perm: 'plan_delete', keepDisabled: true },
    { id: 'planBtnWeeklyDelSel', perm: 'plan_delete', keepDisabled: true },
    { id: 'planBtnWeeklyDelFiltered', perm: 'plan_delete', keepDisabled: true },
    // 下料作业
    { id: 'btnNewBatch', perm: 'cut_params' },
    { id: 'btnArchiveBatch', perm: 'cut_params', keepHidden: true },
    { id: 'paramEdit', perm: 'cut_params' },
    { id: 'btnRunAllStages', perm: 'cut_run' },
    // 能源管理
    { id: 'enBtnImport', perm: 'energy_edit' },
    { id: 'enBtnImportLedger', perm: 'energy_edit' },
    { id: 'enBtnNew', perm: 'energy_edit' },
    // 项目看板
    { id: 'pjBtnImport', perm: 'project_import' },
    { id: 'pjBtnDemandImport', perm: 'project_demand_import' },
    { id: 'pjBtnConfig', perm: 'project_manage' },
    { id: 'pjBtnForwardSel', perm: 'project_manage' },
    { id: 'pjBtnForwardAll', perm: 'project_manage' },
    // 智能排程扩展（可选能力）：节拍校准 / 余料套料 / 异常滚动重排
    { id: 'btnCalib', perm: 'cut_run' },
    { id: 'btnNestOpt', perm: 'cut_run' },
    { id: 'excBtnReschedule', perm: 'cut_run' },
    { id: 'chkScanAutoDone', perm: 'cut_report' }
  ];

  const SEL_PERM_RULES = [
    // 下料作业动态控件
    { sel: '#importGrid .drop[data-src]', perm: 'cut_import' },
    { sel: '#outputCards [data-act="run"]', perm: 'cut_run' },
    { sel: '[data-save], [data-card-quick], [data-card-save], [data-card-remsave], [data-remsave]', perm: 'cut_report' },
    // 首页工作台动态按钮
    { sel: '#homeBody [data-done-kind="plan"]', perm: 'plan_edit' },
    { sel: '#homeBody [data-done-kind="exc"]', perm: 'close' },
    // 待办页动态按钮
    { sel: '#app-todo button[data-kind="plan"]', perm: 'plan_edit' },
    { sel: '#app-todo button[data-kind="exc"]', perm: 'close' },
    // 项目看板异常行内操作按钮
    { sel: '#app-project [data-an-fwd], #app-project [data-an-close]', perm: 'project_manage' },
    // 异常改动回退弹窗按钮
    { sel: '#excModalBody button[onclick*="revert"]', perm: 'revert' }
  ];

  let _applyingPerm = false;
  let _permRaf = 0;

  function applyPermFreeze() {
    if (_applyingPerm) return;
    _applyingPerm = true;
    try {
      ID_PERM_RULES.forEach(r => freezeEl($id(r.id), r.perm, r));
      SEL_PERM_RULES.forEach(r => {
        document.querySelectorAll(r.sel).forEach(el => freezeEl(el, r.perm, r));
      });
      // 我的工作台待办批量操作栏权限冻结
      if (!hasPerm('plan_edit') && !hasPerm('close')) {
        freezeEl($id('todoBatchDone'), 'plan_edit', { keepDisabled: true });
      }
      if (!hasPerm('plan_edit') && !hasPerm('edit')) {
        ['todoBatchShift', 'todoBatchCat', 'todoBatchProj', 'todoBatchText'].forEach(id =>
          freezeEl($id(id), 'plan_edit', { keepDisabled: true })
        );
      }
      if (!hasPerm('users')) {
        freezeEl($id('todoBatchOwner'), 'users', { keepDisabled: true });
      }
      if (!hasPerm('plan_delete') && !hasPerm('delete')) {
        freezeEl($id('todoBatchDel'), 'plan_delete', { keepDisabled: true });
      }
      // 扫码自动报工无权限时取消勾选
      const chkScan = $id('chkScanAutoDone');
      if (chkScan && !hasPerm('cut_report') && chkScan.checked) chkScan.checked = false;
    } finally {
      _applyingPerm = false;
    }
  }

  function schedulePermFreeze() {
    if (_applyingPerm || _permRaf) return;
    _permRaf = requestAnimationFrame(() => {
      _permRaf = 0;
      applyPermFreeze();
    });
  }

  function initPermFreeze() {
    // 捕获阶段阻断所有灰色冻结元素的点击 / 回车 / 拖拽上传
    ['click', 'drop'].forEach(evName => {
      document.addEventListener(evName, e => {
        const hit = e.target && e.target.closest ? e.target.closest('.perm-locked') : null;
        if (hit) {
          e.preventDefault();
          e.stopImmediatePropagation();
        }
      }, true);
    });
    document.addEventListener('keydown', e => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      const hit = e.target && e.target.closest ? e.target.closest('.perm-locked') : null;
      if (hit) {
        e.preventDefault();
        e.stopImmediatePropagation();
      }
    }, true);

    applyPermFreeze();
    setTimeout(applyPermFreeze, 350);
    setTimeout(applyPermFreeze, 1200);

    if (typeof MutationObserver !== 'undefined' && document.body) {
      const SKIP_ATTR_TAGS = new Set(['TR', 'TD', 'TH', 'SPAN', 'SVG', 'PATH', 'RECT', 'LINE', 'CIRCLE', 'TEXT']);
      new MutationObserver(muts => {
        for (let i = 0; i < muts.length; i++) {
          const m = muts[i];
          if (m.type === 'childList') {
            if (m.target && m.target.id === 'utblFltPanel') continue;
            if (m.addedNodes && m.addedNodes.length) { schedulePermFreeze(); return; }
          } else if (m.type === 'attributes') {
            const t = m.target;
            if (!t || SKIP_ATTR_TAGS.has(t.tagName)) continue;
            if (t.id === 'ganttTip' || t.id === 'utblFltPanel') continue;
            schedulePermFreeze();
            return;
          }
        }
      }).observe(document.body, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ['style', 'disabled', 'class']
      });
    }
  }


  /* ---------- 5. Global Drill-Back Stack (Top-Right Prominent Back Button + Scroll & State Restore) ---------- */
  function initDrillBack() {
    const stack = [];
    let pending = null;
    let restoring = false;
    let restoreTimers = [];
    let lastExplicitPushTs = 0;
    const observedEls = new WeakSet();
    let viewObs = null;

    function cancelRestoreTimers() {
      while (restoreTimers.length) clearTimeout(restoreTimers.pop());
    }

    function injectStyle() {
      if ($id('apsDrillBackStyle')) return;
      const st = document.createElement('style');
      st.id = 'apsDrillBackStyle';
      st.textContent = `
@keyframes apsDrillBackIn {
  from { opacity: 0; transform: translateX(8px) scale(0.96); }
  to { opacity: 1; transform: translateX(0) scale(1); }
}
.drill-back-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 14px 6px 11px;
  border-radius: 999px;
  border: 1px solid rgba(37, 99, 235, 0.35);
  background: linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%);
  color: #ffffff;
  font-size: 13px;
  font-weight: 700;
  line-height: 1.2;
  white-space: nowrap;
  cursor: pointer;
  box-shadow: 0 3px 12px rgba(37, 99, 235, 0.36);
  transition: transform 0.14s ease, box-shadow 0.14s ease, filter 0.14s ease;
  animation: apsDrillBackIn 0.18s ease-out;
}
.drill-back-btn svg {
  width: 15px;
  height: 15px;
  flex-shrink: 0;
}
.drill-back-btn:hover {
  transform: translateY(-1px);
  box-shadow: 0 5px 16px rgba(37, 99, 235, 0.48);
  filter: brightness(1.06);
}
.drill-back-btn:active {
  transform: translateY(0);
}
.drill-back-depth {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.22);
  font-size: 11px;
  font-weight: 700;
  font-family: var(--font-mono);
}
[data-theme="dark"] .drill-back-btn {
  background: linear-gradient(135deg, #0ea5e9 0%, #2563eb 100%);
  border-color: rgba(56, 189, 248, 0.45);
  box-shadow: 0 3px 14px rgba(14, 165, 233, 0.38);
}
[data-theme="dark"] .drill-back-btn:hover {
  box-shadow: 0 5px 18px rgba(14, 165, 233, 0.52);
}`;
      document.head.appendChild(st);
    }

    function ensureBtn() {
      let btn = $id('drillBackBtn');
      if (btn) return btn;
      const host = document.querySelector('.pagebar-right');
      if (!host) return null;
      btn = document.createElement('button');
      btn.type = 'button';
      btn.id = 'drillBackBtn';
      btn.className = 'drill-back-btn';
      btn.style.display = 'none';
      btn.title = '返回上次浏览位置 (Alt+←)';
      btn.innerHTML =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5"/><path d="m12 19-7-7 7-7"/></svg>' +
        '<span id="drillBackLabel">返回上级</span>' +
        '<span id="drillBackDepth" class="drill-back-depth" style="display:none"></span>';
      btn.addEventListener('click', () => back());
      host.appendChild(btn);
      return btn;
    }

    function currentPage() {
      const el = document.querySelector('.app.active');
      return el ? el.id.replace(/^app-/, '') : 'home';
    }

    function currentSubView(page) {
      if (page === 'home') {
        const b = document.querySelector('#homeTierSeg .home-tier-btn.active');
        return (b && b.dataset.tier) || 'exec';
      }
      if (page === 'plan') {
        const v = document.querySelector('#app-plan .view.active');
        return v ? v.id.replace(/^plan-view-/, '') : 'board';
      }
      if (page === 'exception') {
        const v = document.querySelector('#app-exception .view.active');
        return v ? v.id.replace(/^exc-view-/, '') : 'overview';
      }
      if (page === 'cutting') {
        const v = document.querySelector('#app-cutting .view.active');
        return v ? v.id.replace(/^view-/, '') : 'dashboard';
      }
      if (page === 'project') {
        const v = document.querySelector('#app-project .view.active');
        return v ? v.id.replace(/^project-view-/, '') : 'overview';
      }
      if (page === 'energy') {
        const v = document.querySelector('#app-energy .view.active');
        return v ? v.id.replace(/^energy-view-/, '') : 'board';
      }
      return '';
    }

    function labelFor(page, subView) {
      if (page === 'home') {
        return ({ exec: '经营总览', mid: '车间调度', front: '我的工作台' })[subView] || '首页看板';
      }
      if (page === 'plan') {
        return ({ board: '计划看板', detail: '日计划明细', weekly: '周计划明细' })[subView] || '计划管理';
      }
      if (page === 'exception') {
        return ({ overview: '异常看板', detail: '异常明细' })[subView] || '异常管理';
      }
      if (page === 'cutting') {
        return ({ dashboard: '下料看板', import: '原始表导入', output: '交付表输出', report: '工人报工', history: '历史记录', pipeline: '工序管道' })[subView] || '下料作业';
      }
      if (page === 'project') {
        return ({ overview: '项目总览', profile: '项目画像', anomalies: '数据异常', spools: '管段台账', batches: '导入记录' })[subView] || '项目看板';
      }
      if (page === 'energy') {
        return ({ board: '能源看板', ledger: '单耗台账' })[subView] || '能源管理';
      }
      if (page === 'todo') return '我的待办';
      if (page === 'rules') return '系统设置';
      return '上级页面';
    }

    function captureExcState() {
      const qEl = $id('excQ');
      const cEl = $id('excFilterCat1');
      const sEl = $id('excFilterSolver');
      const dEl = document.querySelector('#excRangeTabs .seg-tab.active');
      return {
        q: qEl ? qEl.value : '',
        cat1: cEl ? cEl.value : '',
        solver: sEl ? sEl.value : '',
        days: dEl ? (dEl.dataset.days || '') : '',
      };
    }

    function restoreExcState(st, subView) {
      if (!st) return;
      if (window.EXC && typeof window.EXC.switchExcView === 'function' && subView) {
        window.EXC.switchExcView(subView);
      }
      const cEl = $id('excFilterCat1');
      if (cEl && st.cat1 !== undefined && cEl.value !== st.cat1) {
        cEl.value = st.cat1;
        cEl.dispatchEvent(new Event('change'));
      }
      const sEl = $id('excFilterSolver');
      if (sEl && st.solver !== undefined && sEl.value !== st.solver) {
        sEl.value = st.solver;
        sEl.dispatchEvent(new Event('change'));
      }
      if (st.days) {
        const tab = document.querySelector('#excRangeTabs .seg-tab[data-days="' + CSS.escape(String(st.days)) + '"]');
        if (tab && !tab.classList.contains('active')) tab.click();
      }
      const qEl = $id('excQ');
      if (qEl && st.q !== undefined && qEl.value !== st.q) {
        qEl.value = st.q;
        qEl.dispatchEvent(new Event('input'));
      }
    }

    function capturePlanState() {
      const dEl = document.querySelector('#planRangeTabs .seg-tab.active');
      const pcEl = $id('planPrioCycle');
      const wqEl = $id('planWeeklyQ');
      const wcEl = $id('planWeeklyCycle');
      const woEl = $id('planWeeklyOwner');
      const wpEl = $id('planWeeklyPriority');
      const wsEl = document.querySelector('#planWeeklyStatusPills .gantt-pill.active');
      return {
        days: dEl ? (dEl.dataset.days || '') : '',
        prioCycle: pcEl ? pcEl.value : '',
        weeklyQ: wqEl ? wqEl.value : '',
        weeklyCycle: wcEl ? wcEl.value : '',
        weeklyOwner: woEl ? woEl.value : '',
        weeklyPriority: wpEl ? wpEl.value : '',
        weeklyStatus: wsEl ? (wsEl.dataset.wpill || '') : '',
      };
    }

    function restorePlanState(st, subView) {
      if (!st) return;
      if (window.PLAN && typeof window.PLAN.switchView === 'function' && subView) {
        window.PLAN.switchView(subView);
      }
      if (subView === 'board') {
        if (st.days) {
          const tab = document.querySelector('#planRangeTabs .seg-tab[data-days="' + CSS.escape(String(st.days)) + '"]');
          if (tab && !tab.classList.contains('active')) tab.click();
        }
        const pcEl = $id('planPrioCycle');
        if (pcEl && st.prioCycle !== undefined && pcEl.value !== st.prioCycle) {
          pcEl.value = st.prioCycle;
          pcEl.dispatchEvent(new Event('change'));
        }
      } else if (subView === 'weekly') {
        const wcEl = $id('planWeeklyCycle');
        if (wcEl && st.weeklyCycle !== undefined && wcEl.value !== st.weeklyCycle) {
          wcEl.value = st.weeklyCycle;
          wcEl.dispatchEvent(new Event('change'));
        }
        const woEl = $id('planWeeklyOwner');
        if (woEl && st.weeklyOwner !== undefined && woEl.value !== st.weeklyOwner) {
          woEl.value = st.weeklyOwner;
          woEl.dispatchEvent(new Event('change'));
        }
        const wpEl = $id('planWeeklyPriority');
        if (wpEl && st.weeklyPriority !== undefined && wpEl.value !== st.weeklyPriority) {
          wpEl.value = st.weeklyPriority;
          wpEl.dispatchEvent(new Event('change'));
        }
        if (st.weeklyStatus) {
          const pBtn = document.querySelector('#planWeeklyStatusPills .gantt-pill[data-wpill="' + CSS.escape(String(st.weeklyStatus)) + '"]');
          if (pBtn && !pBtn.classList.contains('active')) pBtn.click();
        }
        const wqEl = $id('planWeeklyQ');
        if (wqEl && st.weeklyQ !== undefined && wqEl.value !== st.weeklyQ) {
          wqEl.value = st.weeklyQ;
          wqEl.dispatchEvent(new Event('input'));
        }
      }
    }

    function captureState() {
      const page = currentPage();
      const subView = currentSubView(page);
      const scrollY = Math.max(0, Math.round(window.scrollY || document.documentElement.scrollTop || 0));
      const snap = { page, subView, scrollY, label: labelFor(page, subView), ts: Date.now() };
      if (page === 'exception') snap.excState = captureExcState();
      else if (page === 'plan') snap.planState = capturePlanState();
      return snap;
    }

    function bindDynamicObservers() {
      if (!viewObs) return;
      document.querySelectorAll('.app, .view, #homeTierSeg').forEach(el => {
        if (observedEls.has(el)) return;
        observedEls.add(el);
        viewObs.observe(el, { attributes: true, attributeFilter: ['class'], subtree: el.id === 'homeTierSeg' });
      });
    }

    function syncBtn() {
      const btn = ensureBtn();
      if (!btn) return;
      if (!stack.length) {
        btn.style.display = 'none';
        return;
      }
      const top = stack[stack.length - 1];
      const lbl = $id('drillBackLabel');
      const dep = $id('drillBackDepth');
      if (lbl) lbl.textContent = '返回' + (top.label || labelFor(top.page, top.subView));
      if (dep) {
        if (stack.length > 1) {
          dep.textContent = stack.length + '层';
          dep.style.display = 'inline-flex';
        } else {
          dep.style.display = 'none';
        }
      }
      btn.title = '返回「' + (top.label || labelFor(top.page, top.subView)) + '」上次浏览位置 (Alt+←)';
      btn.style.display = 'inline-flex';
    }

    function push(customEntry) {
      if (restoring) return;
      const base = captureState();
      const e = customEntry || {};
      const entry = {
        page: e.page != null ? e.page : base.page,
        subView: e.subView != null ? e.subView : base.subView,
        scrollY: e.scrollY != null ? Math.max(0, Math.round(Number(e.scrollY) || 0)) : base.scrollY,
        label: e.label || labelFor(e.page != null ? e.page : base.page, e.subView != null ? e.subView : base.subView),
        excState: e.excState || base.excState || null,
        planState: e.planState || base.planState || null,
        restore: typeof e.restore === 'function' ? e.restore : null,
        ts: Date.now(),
      };
      pending = null;
      lastExplicitPushTs = entry.ts;
      const prev = stack[stack.length - 1];
      if (prev && prev.page === entry.page && prev.subView === entry.subView && prev.label === entry.label && (entry.ts - prev.ts) < 280) {
        prev.scrollY = entry.scrollY;
        if (entry.restore) prev.restore = entry.restore;
      } else {
        stack.push(entry);
        if (stack.length > 12) stack.shift();
      }
      syncBtn();
    }

    function clear() {
      if (restoring) return;
      pending = null;
      cancelRestoreTimers();
      if (stack.length) {
        stack.length = 0;
        syncBtn();
      }
    }

    function checkTransition() {
      if (restoring || !pending) return;
      if (Date.now() - lastExplicitPushTs < 400) {
        pending = null;
        return;
      }
      if (Date.now() - pending.ts > 1600) {
        pending = null;
        return;
      }
      const now = captureState();
      if (now.page !== pending.page || now.subView !== pending.subView) {
        const entry = pending;
        pending = null;
        const prev = stack[stack.length - 1];
        if (prev && prev.page === entry.page && prev.subView === entry.subView && prev.label === entry.label && (entry.ts - prev.ts) < 300) {
          prev.scrollY = entry.scrollY;
        } else {
          stack.push(entry);
          if (stack.length > 12) stack.shift();
        }
        syncBtn();
        window.scrollTo({ top: 0, behavior: 'auto' });
      }
    }

    function restoreScroll(y) {
      cancelRestoreTimers();
      const targetY = Math.max(0, Number(y) || 0);
      const apply = () => {
        window.scrollTo({ top: targetY, behavior: 'auto' });
      };
      requestAnimationFrame(() => requestAnimationFrame(apply));
      [120, 320, 650, 1100].forEach(ms => {
        restoreTimers.push(setTimeout(apply, ms));
      });
    }

    function back() {
      if (!stack.length) return false;
      const entry = stack.pop();
      restoring = true;
      pending = null;
      try {
        if (entry.page === 'home') {
          if (window.EXC && window.EXC.switchPage) window.EXC.switchPage('home');
          if (!entry.restore && window.HOME && typeof window.HOME.setTier === 'function' && entry.subView) {
            window.HOME.setTier(entry.subView);
          }
        } else if (entry.page === 'plan') {
          if (window.EXC && window.EXC.switchPage) window.EXC.switchPage('plan');
          if (!entry.restore && entry.planState) {
            restorePlanState(entry.planState, entry.subView);
          } else if (!entry.restore && window.PLAN && typeof window.PLAN.switchView === 'function' && entry.subView) {
            window.PLAN.switchView(entry.subView);
          }
        } else if (entry.page === 'exception') {
          if (window.EXC && window.EXC.switchPage) window.EXC.switchPage('exception');
          if (!entry.restore && entry.excState) {
            restoreExcState(entry.excState, entry.subView);
          } else if (!entry.restore && window.EXC && typeof window.EXC.switchExcView === 'function' && entry.subView) {
            window.EXC.switchExcView(entry.subView);
          }
        } else if (entry.page === 'cutting') {
          if (window.EXC && window.EXC.switchPage) window.EXC.switchPage('cutting');
          if (!entry.restore && typeof window.switchView === 'function' && entry.subView) {
            window.switchView(entry.subView);
          }
        } else if (entry.page === 'project') {
          if (window.EXC && window.EXC.switchPage) window.EXC.switchPage('project');
          if (!entry.restore && window.PROJECT && typeof window.PROJECT.switchView === 'function' && entry.subView) {
            window.PROJECT.switchView(entry.subView);
          }
        } else if (entry.page === 'energy') {
          if (window.EXC && window.EXC.switchPage) window.EXC.switchPage('energy');
          if (!entry.restore && window.ENERGY && typeof window.ENERGY.switchView === 'function' && entry.subView) {
            window.ENERGY.switchView(entry.subView);
          }
        } else if (window.EXC && window.EXC.switchPage) {
          window.EXC.switchPage(entry.page);
        }
        if (entry.restore) {
          entry.restore(entry);
        }
        restoreScroll(entry.scrollY);
      } finally {
        setTimeout(() => { restoring = false; }, 0);
        syncBtn();
      }
      return true;
    }

    injectStyle();
    ensureBtn();

    document.addEventListener('click', (e) => {
      if (restoring) return;
      const t = e.target;
      if (!t || !t.closest) return;
      if (t.closest('#drillBackBtn, #pjBackToPallet')) return;
      if (t.closest('.tree-l1, .nav-item, .home-tier-btn, .cmdk-item')) {
        clear();
        return;
      }
      // 忽略输入框、弹窗、表头筛选、分页等非下钻点击，避免误压栈
      if (t.closest('input, select, textarea, .modal-mask, .exc-mask, #utblFltPanel, .exc-flt-panel, .pj-pager')) {
        return;
      }
      bindDynamicObservers();
      pending = captureState();
      Promise.resolve().then(checkTransition);
      setTimeout(checkTransition, 80);
    }, true);

    window.addEventListener('keydown', (e) => {
      if (e.altKey && e.key === 'ArrowLeft' && stack.length) {
        e.preventDefault();
        back();
      }
    });

    ['wheel', 'touchstart', 'pointerdown'].forEach(ev => {
      window.addEventListener(ev, () => {
        if (restoreTimers.length) cancelRestoreTimers();
      }, { passive: true });
    });

    if (typeof MutationObserver !== 'undefined') {
      viewObs = new MutationObserver(() => {
        if (pending && !restoring) checkTransition();
      });
      bindDynamicObservers();
    }

    function wrapProgrammaticDrills() {
      if (window.EXC && !window.EXC.__drillWrapped) {
        window.EXC.__drillWrapped = true;
        ['jumpToPipe', 'jumpToFilter'].forEach(fn => {
          const orig = window.EXC[fn];
          if (typeof orig === 'function') {
            window.EXC[fn] = function () {
              if (!restoring) push(captureState());
              return orig.apply(this, arguments);
            };
          }
        });
      }
      if (window.PLAN && !window.PLAN.__drillWrapped) {
        window.PLAN.__drillWrapped = true;
        const origWeekly = window.PLAN.openWeekly;
        if (typeof origWeekly === 'function') {
          window.PLAN.openWeekly = function () {
            if (!restoring) push(captureState());
            return origWeekly.apply(this, arguments);
          };
        }
      }
    }
    wrapProgrammaticDrills();
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', wrapProgrammaticDrills);
    }

    window.APS_DRILL = {
      push,
      back,
      clear,
      restoreScroll,
      depth: () => stack.length,
      isRestoring: () => restoring,
    };
  }


  /* ---------- 6. Universal Excel-like Header Filter Engine (DOM + Server Full-Dataset Multi-Column Cascading) ---------- */
  function initTableFilters() {
    const SKIP_IDS = new Set(['excGrid', 'planGrid', 'planWeeklyGrid']);
    const SKIP_HEADERS = new Set(['', '操作', '选择', '全选', '#']);
    const TARGET_SELECTOR = [
      '.table-wrap > table',
      'table.pj-table',
      'table.en-table',
      'table.en-matrix',
      'table.dev-table',
      'table.todo-grid',
      'table.dm-table'
    ].join(', ');
    const filterState = new Map(); // DOM tableKey -> Map(colIdx -> Set(values))
    const serverFilterState = new Map(); // serverKey -> Map(colKey -> Set(values))
    const serverColLabels = new Map(); // serverKey -> Map(colKey -> headerLabel)
    const lastServerParams = { spools: null, anomalies: null };
    const forceResetPage = { spools: false, anomalies: false };
    let scanTimer = null;

    const SPOOLS_COL_MAP = {
      '制作托盘号': 'fab_pallet',
      '制作托盘': 'fab_pallet',
      '分段号': 'block',
      '所属区域': 'area1',
      '区域/分段': 'area_block',
      '安装需求日期': 'install_req_date',
      '安装场地': 'install_site',
      '结构制作状态': 'struct_status',
      '总根数': 'total',
      '总寸径': 'total_inch',
      '总重(t)': 'wt_t',
      '未配齐': 'un_mat_ready',
      '未开料': 'un_open',
      '未下料': 'un_cut',
      '未组对': 'un_fit',
      '未焊接': 'un_weld',
      '未放行': 'un_release',
      '未交接': 'un_handover',
      '已下料': 'cut',
      '已组对': 'fit',
      '已焊接': 'weld',
      '已放行': 'release',
      '已交接': 'handover',
      '剩余': 'remaining',
      '已吊装': 'hoist',
      '已安装': 'install_done',
      '日计划(落实/已排)': 'dp_summary',
      '齐套率': 'handover_pct',
      '交接齐套率': 'handover_pct',
      '管段号': 'spool_no',
      '应属班组': 'assigned_team',
      '内场班组': 'assigned_team',
      '材质/DN': 'mat_dn',
      '材质 · 寸径(DN)': 'mat_inch_dn',
      '重量(kg)': 'weight_kg',
      '当前阶段': 'stage_label',
      '滞留(天)': 'dwell_days',
      '日计划落实': 'dp_status_label',
      '材料配齐': 'mat_ready_date',
      '已开料': 'open_date',
      '下料': 'cut_date',
      '组对': 'fit_date',
      '焊接': 'weld_date',
      '试压 / 报告': 'test_date',
      '放行': 'release_date',
      '放行 / 报告': 'release_date',
      '交接集配': 'handover_date',
      '吊装日期': 'hoist_date',
      '安装班组': 'install_team',
      '安装完成': 'install_done_date',
      '变更单 / 版本': 'dcr_rev',
      '异常大类': 'exc_cat1',
      '现场异常': 'exc_cat1',
      '异常小类': 'exc_cat2',
      '异常描述': 'exc_descr',
    };

    const ANOMALIES_COL_MAP = {
      '级别': 'severity',
      '标准化异常名称': 'anomaly_name',
      '管段 / 区域 / 托盘': 'spool_area_pal',
      '应属班组': 'assigned_team',
      '异常详情': 'detail',
      '状态': 'status_label',
      '责任人 / 截止日': 'assignee_due',
    };

    function serverKeyOf(target, proj, mode) {
      return target + '@' + (proj || '') + '@' + (mode || (target === 'spools' ? 'spool' : 'anomalies'));
    }

    function currentServerCtx(target) {
      const sp = lastServerParams[target];
      const proj = ($id('pjProjSel') && $id('pjProjSel').value) || (sp && sp.get('project')) || '';
      let mode = target === 'spools' ? 'spool' : 'anomalies';
      if (target === 'spools') {
        const activeBtn = document.querySelector('#project-view-spools [data-sp-mode].active');
        mode = (activeBtn && activeBtn.dataset.spMode) || (sp && sp.get('mode')) || 'spool';
      }
      return { target, proj, mode, key: serverKeyOf(target, proj, mode) };
    }

    function buildLiveServerParams(target, ctx) {
      const qs = new URLSearchParams(lastServerParams[target] ? lastServerParams[target].toString() : '');
      if (ctx.proj) qs.set('project', ctx.proj);
      if (target === 'spools') {
        qs.set('mode', ctx.mode || 'spool');
        const map = {
          area1: 'pjSpArea1',
          stage: 'pjSpStage',
          team: 'pjSpTeam',
          material: 'pjSpMat',
          dn_band: 'pjSpDn',
          wip_overdue: 'pjSpWipOver',
          excluded: 'pjSpExcl',
          daily_plan: 'pjSpDailyPlan',
        };
        Object.keys(map).forEach(param => {
          const el = $id(map[param]);
          if (el) qs.set(param, el.value);
        });
        const qEl = $id('pjSpSearch');
        if (qEl) qs.set('q', qEl.value.trim());
      } else if (target === 'anomalies') {
        const map = {
          category: 'pjAnCatSel',
          code: 'pjAnCodeSel',
          severity: 'pjAnSevSel',
          status: 'pjAnStatusSel',
          team: 'pjAnTeamSel',
        };
        Object.keys(map).forEach(param => {
          const el = $id(map[param]);
          if (el) qs.set(param, el.value);
        });
        const qEl = $id('pjAnSearch');
        if (qEl) qs.set('q', qEl.value.trim());
      }
      return qs;
    }

    function hasActiveToolbarFilters(target, qs) {
      if (!qs) return false;
      if (target === 'spools') {
        const isSet = (k, def) => {
          const v = (qs.get(k) || '').trim();
          return v !== '' && v !== def;
        };
        return isSet('area1', 'all') || isSet('stage', 'all') || isSet('team', 'all')
          || isSet('material', 'all') || isSet('dn_band', 'all') || isSet('wip_overdue', '')
          || isSet('excluded', '0') || isSet('daily_plan', '') || isSet('q', '')
          || isSet('pallet', '') || isSet('block', '');
      }
      if (target === 'anomalies') {
        const isSet = (k, def) => {
          const v = (qs.get(k) || '').trim();
          return v !== '' && v !== def;
        };
        return isSet('category', 'all') || isSet('code', 'all') || isSet('severity', 'all')
          || isSet('status', 'active') || isSet('team', 'all') || isSet('q', '');
      }
      return false;
    }

    function serializeServerFilters(st, skipCol) {
      if (!st || !st.size) return '';
      const keys = [...st.keys()].filter(k => k !== skipCol).sort();
      const obj = {};
      let cnt = 0;
      for (const k of keys) {
        const setVal = st.get(k);
        if (!setVal || !setVal.size) continue;
        obj[k] = [...setVal].map(String).sort();
        cnt += 1;
      }
      return cnt ? JSON.stringify(obj) : '';
    }

    function getServerState(key) {
      let m = serverFilterState.get(key);
      if (!m) {
        m = new Map();
        serverFilterState.set(key, m);
      }
      return m;
    }

    function reloadServerTarget(target) {
      forceResetPage[target] = true;
      if (target === 'spools') {
        // 通过搜索框 Enter 提交当前搜索词并重置第 1 页，避免 activeBtn.click() 清空未回车的搜索输入
        const searchEl = $id('pjSpSearch');
        if (searchEl) {
          searchEl.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
          return;
        }
        const activeBtn = document.querySelector('#project-view-spools [data-sp-mode].active');
        if (activeBtn) { activeBtn.click(); return; }
      } else if (target === 'anomalies') {
        const qEl = $id('pjAnSearch');
        if (qEl) {
          qEl.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
          return;
        }
        const stSel = $id('pjAnStatusSel');
        if (stSel) { stSel.dispatchEvent(new Event('change')); return; }
      }
      const ref = $id('pjBtnRefresh');
      if (ref) ref.click();
    }

    // 拦截 /api/project/spools 与 /api/project/anomalies，自动注入服务端全量 col_filters 并记录最新查询参数
    const rawFetch = window.fetch.bind(window);
    if (!window.__apsColFilterFetchWrapped) {
      window.__apsColFilterFetchWrapped = true;
      window.fetch = function (input, init) {
        let url = typeof input === 'string' ? input : (input && input.url) || '';
        const isSpools = url.indexOf('/api/project/spools') !== -1 && url.indexOf('/export') === -1;
        const isAnom = url.indexOf('/api/project/anomalies') !== -1 && url.indexOf('/export') === -1 && url.indexOf('/forward') === -1 && url.indexOf('/status') === -1;
        if (isSpools || isAnom) {
          const target = isSpools ? 'spools' : 'anomalies';
          try {
            const uObj = new URL(url, window.location.origin);
            const sp = uObj.searchParams;
            const proj = sp.get('project') || ($id('pjProjSel') && $id('pjProjSel').value) || '';
            const mode = isSpools ? (sp.get('mode') || 'spool') : 'anomalies';
            const clean = new URLSearchParams(sp.toString());
            clean.delete('page');
            clean.delete('page_size');
            clean.delete('col_filters');
            lastServerParams[target] = clean;

            const sKey = serverKeyOf(target, proj, mode);
            const st = serverFilterState.get(sKey);
            const cfJson = serializeServerFilters(st);
            let changed = false;
            if (cfJson) {
              sp.set('col_filters', cfJson);
              changed = true;
            } else if (sp.has('col_filters')) {
              sp.delete('col_filters');
              changed = true;
            }
            if (forceResetPage[target]) {
              forceResetPage[target] = false;
              if (sp.get('page') !== '1') {
                sp.set('page', '1');
                changed = true;
              }
            }
            if (changed) {
              const nextUrl = uObj.pathname + '?' + sp.toString();
              input = typeof input === 'string' ? nextUrl : new Request(nextUrl, input);
            }
          } catch (_) {}
        }
        return rawFetch(input, init);
      };
    }

    function injectFilterBarStyle() {
      if ($id('apsTblFltBarStyle')) return;
      const st = document.createElement('style');
      st.id = 'apsTblFltBarStyle';
      st.textContent = `
.utbl-active-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: 0 0 8px 0;
  padding: 5px 10px;
  border-radius: 8px;
  background: rgba(37, 99, 235, 0.08);
  border: 1px solid rgba(37, 99, 235, 0.22);
  color: var(--ink-1, #1e293b);
  font-size: 12px;
}
.utbl-active-bar .btn {
  padding: 2px 9px;
  font-size: 12px;
  line-height: 1.4;
}
.utbl-srv-note {
  padding: 4px 0 6px 0;
  font-size: 11px;
  color: var(--ink-3, #64748b);
}
[data-theme="dark"] .utbl-active-bar {
  background: rgba(56, 189, 248, 0.12);
  border-color: rgba(56, 189, 248, 0.30);
}`;
      document.head.appendChild(st);
    }

    function serverTargetOf(table) {
      if (!table) return null;
      if (table.closest('#pjSpoolsTableWrap')) return 'spools';
      if (table.closest('#pjAnomaliesBody')) return 'anomalies';
      return null;
    }

    function isNonServerPaginatedTable(table) {
      if (!table || serverTargetOf(table)) return false;
      const wrap = table.closest('.pj-table-wrap, .table-wrap');
      if (wrap) {
        const next = wrap.nextElementSibling;
        if (next && next.classList && next.classList.contains('pj-pager')) return true;
        const parent = wrap.parentElement;
        if (parent && parent.querySelector('#repPrev, #repNext')) return true;
      }
      return false;
    }

    function stripFilterButtons(table) {
      table.querySelectorAll('.utbl-flt').forEach(btn => btn.remove());
      const bar = table.parentElement && table.parentElement.querySelector(':scope > .utbl-active-bar');
      if (bar) bar.remove();
    }

    function normCellText(el) {
      if (!el) return '';
      if (el.tagName === 'TH' && el.querySelector('.utbl-flt, .exc-flt')) {
        const clone = el.cloneNode(true);
        clone.querySelectorAll('.utbl-flt, .exc-flt, script, style').forEach(n => n.remove());
        return (clone.textContent || '').replace(/\s+/g, ' ').trim();
      }
      return (el.textContent || '').replace(/\s+/g, ' ').trim();
    }

    function resolveServerColKey(target, th) {
      const raw = normCellText(th).replace(/[↑↓▲▼]+$/g, '').trim();
      const map = target === 'anomalies' ? ANOMALIES_COL_MAP : SPOOLS_COL_MAP;
      return map[raw] || '';
    }

    function headerCellsOf(table) {
      const thead = table.tHead;
      if (!thead || !thead.rows.length) return [];
      const row = thead.rows[thead.rows.length - 1];
      return [...row.cells].filter(th => th.tagName === 'TH');
    }

    function dataRowsOf(table) {
      const tbodies = [...table.tBodies];
      if (!tbodies.length) return [];
      const rows = [];
      tbodies.forEach(tb => {
        [...tb.rows].forEach(tr => {
          if (tr.cells.length <= 1 && tr.cells[0] && tr.cells[0].colSpan > 1) return;
          rows.push(tr);
        });
      });
      return rows;
    }

    function tableKeyOf(table, ths) {
      const projEl = $id('pjProjSel');
      const projCtx = (table.closest('#app-project') && projEl && projEl.value) ? ('@' + projEl.value) : '';
      if (table.id) return 'id:' + table.id + projCtx;
      const host = table.closest('[id]');
      const sig = ths.map(normCellText).join('|');
      return 'sig:' + (host ? host.id : 'root') + projCtx + ':' + sig;
    }

    function isEligibleCol(th, idx, rows) {
      if (th.colSpan > 1) return false;
      if (th.querySelector('input[type="checkbox"]')) return false;
      const label = normCellText(th);
      if (SKIP_HEADERS.has(label)) return false;
      if (th.dataset && th.dataset.noFilter === '1') return false;
      if (rows.length > 0) {
        const sample = rows[0].cells[idx];
        if (sample && sample.querySelector('input[type="checkbox"]') && normCellText(sample) === '') return false;
      }
      return true;
    }

    function rowVal(tr, colIdx) {
      const td = tr.cells[colIdx];
      return td ? normCellText(td) : '';
    }

    function getState(key) {
      let m = filterState.get(key);
      if (!m) {
        m = new Map();
        filterState.set(key, m);
      }
      return m;
    }

    function syncActiveBar(table, key, visibleCount, totalCount) {
      const host = table.parentElement;
      if (!host) return;
      const st = filterState.get(key);
      let bar = host.querySelector(':scope > .utbl-active-bar');
      if (!st || !st.size) {
        if (bar) bar.remove();
        return;
      }
      if (!bar) {
        bar = document.createElement('div');
        bar.className = 'utbl-active-bar';
        host.insertBefore(bar, table);
      }
      const ths = headerCellsOf(table);
      const tags = [...st.keys()].map(idx => {
        const name = ths[idx] ? normCellText(ths[idx]) : ('列' + (idx + 1));
        return esc(name) + '(' + st.get(idx).size + ')';
      }).join(' · ');
      bar.innerHTML =
        '<span>表头筛选：<b>' + tags + '</b> · 显示 <b>' + visibleCount + '</b> / ' + totalCount + ' 行</span>' +
        '<button type="button" class="btn" data-utbl-reset="1">重置筛选</button>';
      const resetBtn = bar.querySelector('[data-utbl-reset]');
      if (resetBtn) {
        resetBtn.onclick = e => {
          e.preventDefault();
          e.stopPropagation();
          st.clear();
          applyFilters(table, key);
        };
      }
    }

    function syncServerActiveBar(table, ctx) {
      const host = table.parentElement;
      if (!host) return;
      const st = serverFilterState.get(ctx.key);
      let bar = host.querySelector(':scope > .utbl-active-bar');
      if (!st || !st.size) {
        if (bar) bar.remove();
        return;
      }
      if (!bar) {
        bar = document.createElement('div');
        bar.className = 'utbl-active-bar';
        host.insertBefore(bar, table);
      }
      const lblMap = serverColLabels.get(ctx.key) || new Map();
      const tags = [...st.keys()].map(ck => esc(lblMap.get(ck) || ck) + '(' + st.get(ck).size + ')').join(' · ');
      bar.innerHTML =
        '<span>全量表头筛选：<b>' + tags + '</b></span>' +
        '<button type="button" class="btn" data-utbl-srv-reset="1">重置表头筛选</button>';
      const resetBtn = bar.querySelector('[data-utbl-srv-reset]');
      if (resetBtn) {
        resetBtn.onclick = e => {
          e.preventDefault();
          e.stopPropagation();
          st.clear();
          reloadServerTarget(ctx.target);
        };
      }
    }

    function applyFilters(table, key) {
      const st = filterState.get(key);
      const rows = dataRowsOf(table);
      let visibleCount = 0;
      rows.forEach(tr => {
        let visible = true;
        if (st && st.size) {
          for (const [colIdx, allowed] of st.entries()) {
            if (!allowed.has(rowVal(tr, colIdx))) {
              visible = false;
              break;
            }
          }
        }
        tr.style.display = visible ? '' : 'none';
        if (visible) visibleCount += 1;
      });
      headerCellsOf(table).forEach((th, idx) => {
        const btn = th.querySelector('.utbl-flt');
        if (!btn) return;
        const on = !!(st && st.has(idx));
        btn.classList.toggle('on', on);
        btn.title = on ? '已筛选（点击修改）' : '筛选此列';
      });
      syncActiveBar(table, key, visibleCount, rows.length);
    }

    function sortVals(vals) {
      const numRe = /^-?\d+(?:\.\d+)?$/;
      return vals.sort((a, b) => {
        if (a === '' && b !== '') return 1;
        if (b === '' && a !== '') return -1;
        const an = a.replace(/[% ,t天根]+$/g, '');
        const bn = b.replace(/[% ,t天根]+$/g, '');
        if (numRe.test(an) && numRe.test(bn)) return parseFloat(an) - parseFloat(bn);
        return a.localeCompare(b, 'zh');
      });
    }

    function mountPanel(th) {
      let panel = $id('utblFltPanel');
      if (!panel) {
        panel = document.createElement('div');
        panel.id = 'utblFltPanel';
        panel.className = 'exc-flt-panel utbl-panel';
        document.body.appendChild(panel);
      }
      if (panel._hide) panel._hide();
      const rect = th.getBoundingClientRect();
      panel.style.display = 'block';
      const pw = Math.min(260, window.innerWidth - 16);
      const ph = Math.min(panel.offsetHeight || 320, 380);
      const left = Math.max(8, Math.min(rect.left, window.innerWidth - pw - 8));
      const top = (rect.bottom + 4 + ph <= window.innerHeight - 8)
        ? rect.bottom + 4
        : Math.max(8, rect.top - ph - 4);
      panel.style.left = left + 'px';
      panel.style.top = top + 'px';

      function onKey(e) {
        if (e.key === 'Escape') hide();
      }
      function outsideClose(e) {
        if (!panel.contains(e.target) && !th.contains(e.target)) hide();
      }
      function hide() {
        panel.style.display = 'none';
        document.removeEventListener('click', outsideClose);
        document.removeEventListener('keydown', onKey);
      }
      setTimeout(() => {
        document.addEventListener('click', outsideClose);
        document.addEventListener('keydown', onKey);
      }, 0);
      panel._hide = hide;
      return { panel, hide };
    }

    function renderFilterChecklist(panel, hide, opts) {
      const { label, vals, cur, hasAnyFilter, noteText, onApply, onClear, onClearAll } = opts;
      const disp = v => v === '' ? '(空白)' : v;
      const listHtml = vals.length
        ? vals.map(v => '<label data-val="' + esc(String(v).toLowerCase()) + '"><input type="checkbox" value="' + esc(v) + '"' + (!cur || cur.has(v) ? ' checked' : '') + '> <span>' + esc(disp(v)) + '</span></label>').join('')
        : '<div style="padding:8px 0;color:var(--ink-4);text-align:center">当前筛选条件下无可选值</div>';
      const clearAllHtml = hasAnyFilter
        ? '<button type="button" class="flt-clear-all" data-op="clear-all">重置全部列筛选</button>'
        : '';
      const noteHtml = noteText ? '<div class="utbl-srv-note">' + esc(noteText) + '</div>' : '';

      panel.innerHTML =
        '<div class="flt-title">筛选：' + esc(label) + '（' + vals.length + '）</div>' +
        '<div class="flt-search-wrap"><input type="search" class="flt-search" placeholder="搜索筛选值…" autocomplete="off"></div>' +
        noteHtml +
        '<div class="flt-ops"><button type="button" class="btn" data-op="all">全选</button><button type="button" class="btn" data-op="none">清空</button></div>' +
        '<div class="flt-list">' + listHtml + '</div>' +
        '<div class="flt-foot">' + clearAllHtml +
          '<button type="button" class="btn btn-primary" data-op="ok">确定</button>' +
          '<button type="button" class="btn" data-op="clear">清除此列</button></div>';

      const titleEl = panel.querySelector('.flt-title');
      const searchEl = panel.querySelector('.flt-search');
      const okBtn = panel.querySelector('[data-op="ok"]');
      const labels = [...panel.querySelectorAll('.flt-list label')];
      const boxes = [...panel.querySelectorAll('.flt-list input[type="checkbox"]')];

      const getSearchQuery = () => (searchEl ? searchEl.value.trim().toLowerCase() : '');
      const getVisibleBoxes = () => boxes.filter(b => b.closest('label').style.display !== 'none');
      const updateSelectionStatus = () => {
        const q = getSearchQuery();
        const scope = q ? getVisibleBoxes() : boxes;
        const checkedCnt = scope.filter(b => b.checked).length;
        if (titleEl) {
          titleEl.textContent = q
            ? ('筛选：' + label + '（匹配 ' + scope.length + ' / 已选 ' + checkedCnt + '）')
            : ('筛选：' + label + '（已选 ' + checkedCnt + ' / ' + vals.length + '）');
        }
        if (okBtn) okBtn.disabled = checkedCnt === 0;
      };

      boxes.forEach(b => b.addEventListener('change', updateSelectionStatus));

      if (searchEl) {
        searchEl.oninput = () => {
          const q = getSearchQuery();
          labels.forEach(lb => {
            const match = !q || (lb.dataset.val || '').includes(q) || (q === '空白' && (lb.dataset.val === '' || lb.dataset.val === '—'));
            lb.style.display = match ? '' : 'none';
          });
          updateSelectionStatus();
        };
        setTimeout(() => { try { searchEl.focus(); } catch (e) { /* ignore */ } }, 10);
      }
      updateSelectionStatus();

      panel.onclick = e => {
        const btn = e.target.closest('[data-op]');
        if (!btn || btn.disabled) return;
        const op = btn.dataset.op;
        const q = getSearchQuery();
        const visibleBoxes = getVisibleBoxes();
        if (op === 'all') {
          visibleBoxes.forEach(b => { b.checked = true; });
          updateSelectionStatus();
        } else if (op === 'none') {
          visibleBoxes.forEach(b => { b.checked = false; });
          updateSelectionStatus();
        } else if (op === 'ok') {
          const fromSearch = !!q;
          const scope = fromSearch ? visibleBoxes : boxes;
          const picked = scope.filter(b => b.checked).map(b => b.value);
          if (!picked.length) return;
          hide();
          onApply(picked, vals, { fromSearch });
        } else if (op === 'clear') {
          hide();
          onClear();
        } else if (op === 'clear-all') {
          hide();
          onClearAll();
        }
      };
    }

    function openPanel(table, th, colIdx, key) {
      const { panel, hide } = mountPanel(th);
      const label = normCellText(th) || ('列 ' + (colIdx + 1));
      const st = getState(key);
      const cur = st.get(colIdx);
      const rows = dataRowsOf(table);
      const baseRows = rows.filter(tr => {
        for (const [otherIdx, allowed] of st.entries()) {
          if (otherIdx === colIdx) continue;
          if (!allowed.has(rowVal(tr, otherIdx))) return false;
        }
        return true;
      });
      const vals = sortVals([...new Set(baseRows.map(tr => rowVal(tr, colIdx)))]);
      renderFilterChecklist(panel, hide, {
        label,
        vals,
        cur,
        hasAnyFilter: st.size > 0,
        noteText: '',
        onApply: (picked, allVals, meta) => {
          const fromSearch = !!(meta && meta.fromSearch);
          const hasOtherCols = [...st.keys()].some(k => k !== colIdx);
          if (!picked.length) return;
          if (fromSearch) {
            st.set(colIdx, new Set(picked));
          } else if (allVals.length && picked.length === allVals.length) {
            if (!cur || !hasOtherCols) st.delete(colIdx);
            else st.set(colIdx, new Set([...cur, ...picked]));
          } else {
            st.set(colIdx, new Set(picked));
          }
          applyFilters(table, key);
        },
        onClear: () => { st.delete(colIdx); applyFilters(table, key); },
        onClearAll: () => { st.clear(); applyFilters(table, key); },
      });
    }

    let facetReqSeq = 0;
    async function openServerPanel(table, th, colKey, ctx) {
      const { panel, hide } = mountPanel(th);
      const label = normCellText(th).replace(/[↑↓▲▼]+$/g, '').trim() || colKey;
      const st = getServerState(ctx.key);
      const cur = st.get(colKey);
      const mySeq = ++facetReqSeq;
      panel.innerHTML =
        '<div class="flt-title">筛选：' + esc(label) + '</div>' +
        '<div style="padding:18px 8px;text-align:center;color:var(--ink-3);font-size:12px">正在加载全量筛选项…</div>';

      const qs = buildLiveServerParams(ctx.target, ctx);
      qs.set('target', ctx.target);
      qs.set('col', colKey);
      const otherCf = serializeServerFilters(st, colKey);
      if (otherCf) qs.set('col_filters', otherCf);
      else qs.delete('col_filters');
      const otherFiltersActive = !!otherCf || hasActiveToolbarFilters(ctx.target, qs);

      try {
        const res = await rawFetch('/api/project/col_facets?' + qs.toString());
        if (mySeq !== facetReqSeq || panel.style.display === 'none') return;
        const data = await res.json();
        if (!res.ok || data.ok === false) throw new Error(data.error || ('HTTP ' + res.status));
        const vals = Array.isArray(data.values) ? data.values.map(v => String(v)) : [];
        const noteText = data.truncated
          ? ('全量共 ' + data.total_distinct + ' 个不同值，当前展示前 ' + vals.length + ' 项')
          : '';
        renderFilterChecklist(panel, hide, {
          label,
          vals,
          cur,
          hasAnyFilter: st.size > 0,
          noteText,
          onApply: (picked, allVals, meta) => {
            const fromSearch = !!(meta && meta.fromSearch);
            if (!picked.length) return;
            if (fromSearch) {
              st.set(colKey, new Set(picked));
            } else if (!data.truncated && allVals.length && picked.length === allVals.length) {
              if (!cur || !otherFiltersActive) st.delete(colKey);
              else st.set(colKey, new Set([...cur, ...picked]));
            } else {
              st.set(colKey, new Set(picked));
            }
            reloadServerTarget(ctx.target);
          },
          onClear: () => { st.delete(colKey); reloadServerTarget(ctx.target); },
          onClearAll: () => { st.clear(); reloadServerTarget(ctx.target); },
        });
      } catch (err) {
        if (mySeq !== facetReqSeq || panel.style.display === 'none') return;
        panel.innerHTML =
          '<div class="flt-title">筛选：' + esc(label) + '</div>' +
          '<div style="padding:12px 8px;color:var(--red,#dc2626);font-size:12px">加载全量筛选项失败：' + esc(err && err.message || '网络错误') + '</div>';
      }
    }

    function ensureProjectResetButtons() {
      // 1. 管段台账 / 托盘聚合工具栏：注入「重置筛选」按钮
      const spToolbarR = document.querySelector('#project-view-spools .pj-toolbar-r');
      if (spToolbarR && !$id('pjSpBtnReset')) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.id = 'pjSpBtnReset';
        btn.className = 'btn';
        btn.textContent = '重置筛选';
        btn.title = '一键清空区域、阶段、班组、材质、管径、滞留、托盘、搜索词及全部表头筛选';
        btn.addEventListener('click', () => {
          const ctx = currentServerCtx('spools');
          ['spool', 'pallet'].forEach(m => {
            const st = serverFilterState.get(serverKeyOf('spools', ctx.proj, m));
            if (st) st.clear();
          });
          forceResetPage.spools = true;
          const defaults = {
            pjSpArea1: 'all', pjSpStage: 'all', pjSpTeam: 'all',
            pjSpMat: 'all', pjSpDn: 'all', pjSpWipOver: '', pjSpExcl: '0',
          };
          Object.keys(defaults).forEach(id => {
            const el = $id(id);
            if (el && el.value !== defaults[id]) {
              el.value = defaults[id];
              el.dispatchEvent(new Event('change'));
            }
          });
          const dpSel = $id('pjSpDailyPlan');
          if (dpSel && dpSel.value !== '') {
            dpSel.value = '';
            dpSel.dispatchEvent(new Event('change'));
          }
          const clrPal = $id('pjClrPal');
          if (clrPal) clrPal.click();
          const clrBlk = $id('pjClrBlk');
          if (clrBlk) clrBlk.click();
          const sEl = $id('pjSpSearch');
          if (sEl) {
            sEl.value = '';
            sEl.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
          } else {
            reloadServerTarget('spools');
          }
        });
        spToolbarR.insertBefore(btn, spToolbarR.firstChild);
      }

      // 2. 数据异常工具栏：补充「重置筛选」按钮
      const anToolbar = document.querySelector('#pjAnomaliesBody .pj-toolbar');
      if (anToolbar && !$id('pjAnBtnReset')) {
        const right = anToolbar.querySelector('.pj-toolbar-r') || anToolbar;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.id = 'pjAnBtnReset';
        btn.className = 'btn';
        btn.textContent = '重置筛选';
        btn.title = '一键清空工具栏筛选与全部表头筛选';
        btn.addEventListener('click', () => {
          const ctx = currentServerCtx('anomalies');
          const st = serverFilterState.get(ctx.key);
          if (st) st.clear();
          forceResetPage.anomalies = true;
          let lastSel = null;
          anToolbar.querySelectorAll('select').forEach(sel => {
            const want = sel.querySelector('option[value="active"]') ? 'active'
              : (sel.querySelector('option[value="all"]') ? 'all' : (sel.options[0] ? sel.options[0].value : ''));
            if (sel.value !== want) { sel.value = want; lastSel = sel; }
          });
          const qInput = anToolbar.querySelector('input');
          if (qInput) {
            qInput.value = '';
            qInput.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
          }
          if (lastSel) lastSel.dispatchEvent(new Event('change'));
          else reloadServerTarget('anomalies');
        });
        right.insertBefore(btn, right.firstChild);
      }
    }

    function enhanceServerTable(table, target) {
      const ths = headerCellsOf(table);
      if (!ths.length) return;
      const rows = dataRowsOf(table);
      const ctx = currentServerCtx(target);
      const st = serverFilterState.get(ctx.key);
      let lblMap = serverColLabels.get(ctx.key);
      if (!lblMap) {
        lblMap = new Map();
        serverColLabels.set(ctx.key, lblMap);
      }

      ths.forEach((th, idx) => {
        if (!isEligibleCol(th, idx, rows)) return;
        const colKey = resolveServerColKey(target, th);
        if (!colKey) return;
        const cleanLabel = normCellText(th).replace(/[↑↓▲▼]+$/g, '').trim();
        lblMap.set(colKey, cleanLabel);
        let btn = th.querySelector('.utbl-flt');
        if (!btn) {
          btn = document.createElement('span');
          btn.className = 'utbl-flt';
          btn.dataset.utblFlt = '1';
          btn.setAttribute('role', 'button');
          btn.setAttribute('aria-label', '全量筛选此列');
          btn.textContent = '▾';
          th.appendChild(btn);
        }
        const on = !!(st && st.has(colKey));
        btn.classList.toggle('on', on);
        btn.title = on ? '已全量筛选（点击修改）' : '全量筛选此列';
        btn.onclick = e => {
          e.preventDefault();
          e.stopPropagation();
          openServerPanel(table, th, colKey, currentServerCtx(target));
        };
      });

      syncServerActiveBar(table, ctx);
    }

    function enhanceTable(table) {
      if (!table || SKIP_IDS.has(table.id)) return;
      if (table.closest('.exc-grid-wrap') && (table.id === 'excGrid' || table.id === 'planGrid' || table.id === 'planWeeklyGrid')) return;
      const srvTarget = serverTargetOf(table);
      if (srvTarget) {
        enhanceServerTable(table, srvTarget);
        return;
      }
      if (isNonServerPaginatedTable(table)) {
        stripFilterButtons(table);
        return;
      }
      const ths = headerCellsOf(table);
      if (!ths.length) return;
      const rows = dataRowsOf(table);
      const key = tableKeyOf(table, ths);
      const st = filterState.get(key);
      if (rows.length < 2 && !(st && st.size)) return;

      ths.forEach((th, idx) => {
        if (!isEligibleCol(th, idx, rows)) return;
        let btn = th.querySelector('.utbl-flt');
        if (!btn) {
          btn = document.createElement('span');
          btn.className = 'utbl-flt';
          btn.dataset.utblFlt = '1';
          btn.setAttribute('role', 'button');
          btn.setAttribute('aria-label', '筛选此列');
          btn.title = '筛选此列';
          btn.textContent = '▾';
          th.appendChild(btn);
        }
        btn.onclick = e => {
          e.preventDefault();
          e.stopPropagation();
          openPanel(table, th, idx, key);
        };
      });

      if (st && st.size) applyFilters(table, key);
      else syncActiveBar(table, key, rows.length, rows.length);
    }

    function scanAll() {
      document.querySelectorAll(TARGET_SELECTOR).forEach(enhanceTable);
      ensureProjectResetButtons();
    }

    function scheduleScan() {
      if (scanTimer) clearTimeout(scanTimer);
      scanTimer = setTimeout(scanAll, 120);
    }

    injectFilterBarStyle();
    scanAll();
    if (typeof MutationObserver !== 'undefined') {
      const obs = new MutationObserver(muts => {
        for (const m of muts) {
          if (m.target && m.target.closest && m.target.closest('#utblFltPanel')) continue;
          if (m.addedNodes && m.addedNodes.length) {
            scheduleScan();
            return;
          }
        }
      });
      obs.observe(document.body, { childList: true, subtree: true });
    }
    window.APS_TABLE_FILTER = {
      scan: scanAll,
      resetAll: () => { filterState.clear(); serverFilterState.clear(); scanAll(); },
    };
  }

  /* ---------- Boot & Reactive Hook ---------- */
  function boot() {
    initTheme();
    initCmdK();
    renderGantt();
    initPermFreeze();
    initDrillBack();
    initTableFilters();
    // Observe KPI container updates (triggered by workshop switch or dashboard re-render)
    const kpis = $id('kpis');
    if (kpis && typeof MutationObserver !== 'undefined') {
      new MutationObserver(() => renderGantt()).observe(kpis, { childList: true });
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();

  return { renderGantt, openCmdK, closeCmdK, toggleTheme, applyPermFreeze };
})();
