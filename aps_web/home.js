/* ==========================================================================
   Piping APS — 首页看板（经营总览 / 车间调度 / 我的工作台）
   统一数据源：GET /api/home/overview
   写操作复用既有接口：POST /api/plan/create、POST /api/todo/batch
   ========================================================================== */
(function () {
  'use strict';

  const ST = {
    tier: null,            // 'exec' | 'mid' | 'front'
    data: null,
    loading: false,
    trendMode: 'qty',      // 'qty' | 'di'
    midProject: '',        // '' = 全部项目合计，或单项目号
    frontWho: '',          // 管理员可切换查看任意工程师
    frontRoleMode: 'sup',  // 'sup' | 'op'
    todoFilter: 'all',     // 'all' | 'late' | 'plan' | 'exc'
    selectedTodoKeys: new Set(),
  };

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function toast(msg, bad) {
    if (window.EXC && typeof window.EXC.toast === 'function') {
      window.EXC.toast(msg, bad);
      return;
    }
    const t = $('toast');
    if (!t) return;
    t.textContent = msg;
    t.className = 'toast show' + (bad ? ' bad' : '');
    setTimeout(() => { t.className = 'toast'; }, 2600);
  }
  function barTone(pct) {
    if (pct == null) return 'b-blue';
    if (pct >= 90) return 'b-green';
    if (pct >= 80) return 'b-amber';
    return 'b-red';
  }
  function pctColor(pct) {
    if (pct == null) return 'var(--ink-3)';
    if (pct >= 90) return 'var(--green)';
    if (pct >= 80) return 'var(--orange)';
    return 'var(--red)';
  }
  function fmtNum(v, digits) {
    if (v == null || isNaN(v)) return '-';
    const n = Number(v);
    return digits === 0 ? String(Math.round(n)) : n.toFixed(digits).replace(/\.0+$/, '').replace(/(\.\d*[1-9])0+$/, '$1');
  }

  async function fetchOverview() {
    ST.loading = true;
    const params = new URLSearchParams();
    if (ST.midProject) params.set('project', ST.midProject);
    if (ST.frontWho) params.set('who', ST.frontWho);
    if (window.CLOUD && window.CLOUD.batch) params.set('batch', window.CLOUD.batch);
    const qs = params.toString() ? '?' + params.toString() : '';
    try {
      const r = await fetch('/api/home/overview' + qs, { credentials: 'same-origin' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const j = await r.json();
      if (!j.ok) throw new Error(j.error || '加载失败');
      ST.data = j;
      if (!ST.tier) {
        const saved = localStorage.getItem('aps_home_tier');
        ST.tier = (saved === 'exec' || saved === 'mid' || saved === 'front')
          ? saved
          : ((j.meta && j.meta.default_tier) || 'exec');
      }
      if (!ST.frontWho && j.front && j.front.target_name) {
        ST.frontWho = j.front.target_name;
      }
      render();
    } catch (e) {
      const body = $('homeBody');
      if (body) {
        body.innerHTML = '<div class="panel"><div class="home-empty">首页看板数据暂未连接后端服务（' +
          esc(e.message) + '）。请通过 <code>python -m server</code> 启动后查看实时数据。</div></div>';
      }
    } finally {
      ST.loading = false;
    }
  }

  function setTier(tier) {
    if (tier !== 'exec' && tier !== 'mid' && tier !== 'front') return;
    ST.tier = tier;
    try { localStorage.setItem('aps_home_tier', tier); } catch (e) {}
    render();
  }

  function drillToMid(projectNo) {
    ST.midProject = projectNo || '';
    ST.tier = 'mid';
    try { localStorage.setItem('aps_home_tier', 'mid'); } catch (e) {}
    fetchOverview();
  }

  function renderHeader() {
    const meta = (ST.data && ST.data.meta) || {};
    const cyc = $('homeCycleChip');
    if (cyc && meta.cycle_start && meta.cycle_end) {
      cyc.textContent = '周周期 ' + meta.cycle_start.slice(5) + ' ~ ' + meta.cycle_end.slice(5);
    }
    const batchEl = $('homeFootBatch');
    if (batchEl) batchEl.textContent = meta.active_batch_name || meta.active_batch || '默认批次';
    document.querySelectorAll('#homeTierSeg .home-tier-btn').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.tier === ST.tier);
    });
    const subMap = {
      exec: '经营总览 · 全局交付健康度、近14天产能趋势与跨部门阻塞',
      mid: '车间调度 · 今日预警、每日×工程师双指标矩阵、周计划漏项与下料负荷',
      front: '我的工作台 · 个人周计划漏项提醒、统一待办闭环与下料报工',
    };
    const sub = $('homeTierSub');
    if (sub) sub.textContent = subMap[ST.tier] || '';
  }

  /* ---------- 1. 经营总览 ---------- */
  function renderTrendSvg(rows, mode) {
    if (!rows || !rows.length) {
      return '<div class="home-empty">近 14 天暂无计划记录</div>';
    }
    const isDi = mode === 'di';
    const W = 680, H = 220, padL = 42, padR = 42, padT = 18, padB = 30;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const maxVal = Math.max(
      1,
      ...rows.map(r => isDi ? Math.max(r.plan_di || 0, r.done_di || 0) : Math.max(r.plan_qty || 0, r.done_qty || 0))
    );
    const step = plotW / rows.length;
    const barW = Math.max(8, Math.min(20, step * 0.42));

    let gridSvg = '';
    for (let i = 0; i <= 4; i++) {
      const y = padT + (plotH * i) / 4;
      const v = Math.round(maxVal * (1 - i / 4));
      const pctTick = Math.round(100 * (1 - i / 4));
      gridSvg += '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + y.toFixed(1) + '" stroke="var(--line-2)" stroke-width="1"/>';
      gridSvg += '<text x="' + (padL - 6) + '" y="' + (y + 3.5).toFixed(1) + '" text-anchor="end" font-size="10" fill="var(--ink-4)">' + v + '</text>';
      gridSvg += '<text x="' + (W - padR + 6) + '" y="' + (y + 3.5).toFixed(1) + '" text-anchor="start" font-size="10" fill="var(--ink-4)">' + pctTick + '%</text>';
    }

    let barsSvg = '';
    let linePts = [];
    let dotsSvg = '';
    let labelsSvg = '';

    rows.forEach((r, idx) => {
      const cx = padL + step * (idx + 0.5);
      const pv = isDi ? (r.plan_di || 0) : (r.plan_qty || 0);
      const dv = isDi ? (r.done_di || 0) : (r.done_qty || 0);
      const rate = isDi ? r.di_rate : r.qty_rate;

      const ph = (pv / maxVal) * plotH;
      const dh = (dv / maxVal) * plotH;
      const py = padT + plotH - ph;
      const dy = padT + plotH - dh;
      const tip = r.date + ' · 计划 ' + fmtNum(pv, isDi ? 1 : 0) + (isDi ? ' DI' : ' 根') +
        ' / 完成 ' + fmtNum(dv, isDi ? 1 : 0) + (rate != null ? '（' + rate + '%）' : '');

      barsSvg += '<rect x="' + (cx - barW / 2).toFixed(1) + '" y="' + py.toFixed(1) + '" width="' + barW.toFixed(1) + '" height="' + ph.toFixed(1) + '" rx="3" fill="var(--line)" opacity="0.75"><title>' + esc(tip) + '</title></rect>';
      barsSvg += '<rect x="' + (cx - barW / 2).toFixed(1) + '" y="' + dy.toFixed(1) + '" width="' + barW.toFixed(1) + '" height="' + dh.toFixed(1) + '" rx="3" fill="' + (isDi ? 'var(--cyan)' : 'var(--blue)') + '"><title>' + esc(tip) + '</title></rect>';

      if (rate != null) {
        const ly = padT + plotH * (1 - Math.min(100, Math.max(0, rate)) / 100);
        linePts.push(cx.toFixed(1) + ',' + ly.toFixed(1));
        dotsSvg += '<circle cx="' + cx.toFixed(1) + '" cy="' + ly.toFixed(1) + '" r="3.2" fill="var(--surface)" stroke="var(--green)" stroke-width="2"><title>' + esc(tip) + '</title></circle>';
      }
      if (idx % 2 === 0 || idx === rows.length - 1) {
        labelsSvg += '<text x="' + cx.toFixed(1) + '" y="' + (H - 8) + '" text-anchor="middle" font-size="10" fill="var(--ink-3)">' + esc(r.label) + '</text>';
      }
    });

    const polySvg = linePts.length >= 2
      ? '<polyline fill="none" stroke="var(--green)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" points="' + linePts.join(' ') + '"/>'
      : '';

    return '<div class="home-svg-wrap"><svg class="home-svg-chart" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="xMidYMid meet">' +
      gridSvg + barsSvg + polySvg + dotsSvg + labelsSvg +
      '</svg></div>' +
      '<div class="home-chart-legend">' +
      '<span><i class="home-legend-dot" style="background:var(--line)"></i>计划' + (isDi ? '寸径(DI)' : '根数') + '</span>' +
      '<span><i class="home-legend-dot" style="background:' + (isDi ? 'var(--cyan)' : 'var(--blue)') + '"></i>完成' + (isDi ? '寸径(DI)' : '根数') + '</span>' +
      '<span><i class="home-legend-dot" style="background:var(--green)"></i>日达成率(%)</span>' +
      '</div>';
  }

  function renderExec() {
    const ex = ST.data.exec || {};
    const k = ex.kpi || {};
    const projs = ex.project_health || [];
    const blockers = ex.overdue_blockers || [];

    const riskText = (k.risk_red || 0) + ' 红 · ' + (k.risk_amber || 0) + ' 黄';
    const excTopStr = (k.overdue_exc_top || []).map(x => x.cat1 + ' ' + x.count).join(' · ') || '当前无超期异常';

    const kpiHtml =
      '<div class="home-kpi-grid">' +
        '<div class="home-kpi-card clickable" data-jump="plan">' +
          '<div class="home-kpi-label">本周期全厂计划达成</div>' +
          '<div class="home-kpi-val is-blue">' + fmtNum(k.week_plan_rate, 1) + '%</div>' +
          '<div class="home-kpi-sub">' + (k.week_plan_done || 0) + ' / ' + (k.week_plan_total || 0) + ' 根（周五~下周四）</div>' +
        '</div>' +
        '<div class="home-kpi-card clickable" data-jump="mid">' +
          '<div class="home-kpi-label">交付风险项目</div>' +
          '<div class="home-kpi-val ' + ((k.risk_red || 0) > 0 ? 'is-red' : ((k.risk_amber || 0) > 0 ? 'is-amber' : 'is-green')) + '">' + riskText + '</div>' +
          '<div class="home-kpi-sub">' + esc(k.risk_top_note || ('受控项目 ' + (k.risk_green || 0) + ' 个')) + '</div>' +
        '</div>' +
        '<div class="home-kpi-card clickable" data-jump="exception">' +
          '<div class="home-kpi-label">跨部门超期异常</div>' +
          '<div class="home-kpi-val ' + ((k.overdue_exc_total || 0) > 0 ? 'is-amber' : 'is-green') + '">' + (k.overdue_exc_total || 0) + ' 条</div>' +
          '<div class="home-kpi-sub">' + esc(excTopStr) + '（未闭环共 ' + (k.open_exc_total || 0) + ' 条）</div>' +
        '</div>' +
        '<div class="home-kpi-card clickable" data-jump="cutting">' +
          '<div class="home-kpi-label">下料设备综合负荷</div>' +
          '<div class="home-kpi-val is-green">' + fmtNum(k.cutting_load_pct, 1) + '%</div>' +
          '<div class="home-kpi-sub">' + (k.cutting_devices_count || 0) + ' 台设备 · 报工 ' + (k.cutting_done_cuts || 0) + '/' + (k.cutting_total_cuts || 0) + ' 刀</div>' +
        '</div>' +
      '</div>';

    const projCardsHtml = projs.length
      ? '<div class="home-proj-grid">' + projs.map(p => {
          const isShip = p.project_type === '商船';
          const riskTag = p.risk_level === 'red'
            ? '<span class="home-tag is-red">高风险</span>'
            : (p.risk_level === 'amber' ? '<span class="home-tag is-amber">需关注</span>' : '<span class="home-tag is-green">受控</span>');
          const typeTag = '<span class="home-tag ' + (isShip ? 'is-ship' : 'is-offshore') + '">' + esc(p.project_type) + '</span>';
          const engLabel = isShip ? '重量' : '寸径';
          const engText = p.eng_total > 0 ? (fmtNum(p.eng_done, isShip ? 2 : 1) + '/' + fmtNum(p.eng_total, isShip ? 2 : 1) + ' ' + p.unit) : '待导入周计划';
          const engPct = p.eng_rate != null ? p.eng_rate + '%' : '-';
          return '<div class="home-proj-card risk-' + p.risk_level + '" data-drill-proj="' + esc(p.project_no) + '">' +
            '<div class="home-proj-head">' +
              '<div class="home-proj-title"><span>' + esc(p.project_no) + '</span>' + typeTag + '</div>' +
              riskTag +
            '</div>' +
            '<div class="home-metric-row">' +
              '<div class="home-metric-line"><span class="k">数量（' + esc(p.scope) + '）</span><span class="v">' + p.qty_done + '/' + p.qty_total + '</span><span class="p" style="color:' + pctColor(p.qty_rate) + '">' + fmtNum(p.qty_rate, 0) + '%</span></div>' +
              '<div class="home-bar"><i class="b-blue" style="width:' + Math.min(100, p.qty_rate) + '%"></i></div>' +
            '</div>' +
            '<div class="home-metric-row">' +
              '<div class="home-metric-line"><span class="k">' + engLabel + '</span><span class="v">' + esc(engText) + '</span><span class="p" style="color:' + pctColor(p.eng_rate) + '">' + esc(engPct) + '</span></div>' +
              '<div class="home-bar"><i class="' + (isShip ? 'b-violet' : 'b-cyan') + '" style="width:' + (p.eng_rate != null ? Math.min(100, p.eng_rate) : 0) + '%"></i></div>' +
            '</div>' +
            '<div class="home-proj-foot">' +
              '<span>超期异常 <strong style="color:' + (p.overdue_exc > 0 ? 'var(--red)' : 'var(--ink-2)') + '">' + p.overdue_exc + '</strong></span>' +
              '<span>周计划漏项 <strong style="color:' + (p.missing_weekly > 0 ? 'var(--orange)' : 'var(--ink-2)') + '">' + p.missing_weekly + '</strong></span>' +
            '</div>' +
          '</div>';
        }).join('') + '</div>'
      : '<div class="home-empty">暂无项目数据，请先在「填写设置」或「计划管理」中维护项目与计划。</div>';

    const maxBlocker = Math.max(1, ...blockers.map(b => b.count || 0));
    const blockersHtml = blockers.length
      ? '<div class="home-blocker-list">' + blockers.map((b, i) => {
          const w = Math.max(14, Math.round((b.count / maxBlocker) * 100));
          return '<div class="home-blocker-item" data-blocker-idx="' + i + '">' +
            '<div class="home-blocker-top">' +
              '<strong>' + esc(b.cat1) + (b.projects && b.projects.length ? ' <span style="font-weight:400;color:var(--ink-3)">(' + esc(b.projects.join(' / ')) + ')</span>' : '') + '</strong>' +
              '<span class="meta">' + b.count + ' 条 · 最长 +' + b.max_delay + '天</span>' +
            '</div>' +
            '<div class="home-bar"><i class="b-red" style="width:' + w + '%"></i></div>' +
          '</div>';
        }).join('') + '</div>'
      : '<div class="home-empty">当前无超期阻塞异常</div>';

    return kpiHtml +
      '<div class="panel">' +
        '<div class="panel-head"><h2>项目交付健康度（按风险排序）</h2><span class="panel-note">海工核算预制寸径 DI · 商船核算重量 t · 点击项目卡片穿透至车间调度</span></div>' +
        projCardsHtml +
      '</div>' +
      '<div class="home-grid-2-wide">' +
        '<div class="panel">' +
          '<div class="panel-head">' +
            '<h2>近 14 天车间产出与达成率趋势</h2>' +
            '<div class="home-pill-group">' +
              '<button class="home-pill ' + (ST.trendMode === 'qty' ? 'active' : '') + '" data-trend-mode="qty">按管段数量</button>' +
              '<button class="home-pill ' + (ST.trendMode === 'di' ? 'active' : '') + '" data-trend-mode="di">按预制寸径 (DI)</button>' +
            '</div>' +
          '</div>' +
          renderTrendSvg(ex.trend_14d || [], ST.trendMode) +
        '</div>' +
        '<div class="panel">' +
          '<div class="panel-head"><h2>跨部门阻塞 Top 超期异常</h2><span class="panel-note">点击查看超期明细并督办</span></div>' +
          blockersHtml +
        '</div>' +
      '</div>';
  }

  /* ---------- 2. 车间调度 ---------- */
  function renderMid() {
    const mid = ST.data.mid || {};
    const alerts = mid.alerts || {};
    const m = mid.matrix || {};
    const audit = mid.weekly_audit || {};
    const supExc = mid.supervisor_exc || [];
    const cut = mid.cutting || {};
    const meta = ST.data.meta || {};
    const projs = meta.projects || [];

    const alertHtml =
      '<div class="home-alert-grid">' +
        '<div class="home-alert-pill is-red" data-jump="plan">' +
          '<div><div class="lbl">今日到期未完计划</div><div class="sub">含历史逾期未闭环日计划</div></div>' +
          '<div class="num">' + (alerts.due_today_open || 0) + '</div>' +
        '</div>' +
        '<div class="home-alert-pill is-red" data-jump="exception">' +
          '<div><div class="lbl">已延期异常需督办</div><div class="sub">点击跳转异常明细</div></div>' +
          '<div class="num">' + (alerts.overdue_exc || 0) + '</div>' +
        '</div>' +
        '<div class="home-alert-pill is-amber" data-jump="plan">' +
          '<div><div class="lbl">本周周计划漏分解</div><div class="sub">每周四 07:00 自动校验</div></div>' +
          '<div class="num">' + (alerts.weekly_missing || 0) + '</div>' +
        '</div>' +
        '<div class="home-alert-pill is-blue" data-jump="cutting">' +
          '<div><div class="lbl">下料待报工刀次</div><div class="sub">' + esc(cut.batch_name || cut.batch || '当前批次') + '</div></div>' +
          '<div class="num">' + (alerts.cutting_unreported || 0) + '</div>' +
        '</div>' +
      '</div>';

    const projOpts = '<option value="">全部项目合计（仅数量）</option>' +
      projs.map(p => '<option value="' + esc(p.project_no) + '"' + (p.project_no === m.selected_project ? ' selected' : '') + '>' +
        esc(p.project_no) + '（' + esc(p.project_type) + ' · ' + esc(p.unit) + '）</option>').join('');

    const isSingle = Boolean(m.selected_project);
    const isShip = m.project_type === '商船';
    const dates = m.dates || [];
    const sups = m.supervisors || [];
    const cells = m.cells || {};

    let matrixHtml = '';
    if (!sups.length) {
      matrixHtml = '<div class="home-empty">当前筛选周期内暂无工程师日计划数据</div>';
    } else {
      const thead = '<thead><tr><th>工程师</th>' + dates.map(d => {
        const isToday = d === meta.today;
        return '<th class="' + (isToday ? 'is-today' : '') + '">' + esc(d.slice(5)) + (isToday ? ' · 今' : '') + '</th>';
      }).join('') + '</tr></thead>';
      const tbody = '<tbody>' + sups.map(sup => {
        const tds = dates.map(d => {
          const c = (cells[sup] && cells[sup][d]) || null;
          if (!c || !c.qty_total) {
            return '<td><div class="home-mcell-empty">—</div></td>';
          }
          let inner = '<div class="home-mcell">' +
            '<div class="home-mcell-block">' +
              '<div class="home-mcell-row"><span>' + c.qty_done + '/' + c.qty_total + '</span><span class="pct" style="color:' + pctColor(c.qty_rate) + '">' + fmtNum(c.qty_rate, 0) + '%</span></div>' +
              '<div class="home-bar"><i class="' + barTone(c.qty_rate) + '" style="width:' + Math.min(100, c.qty_rate) + '%"></i></div>' +
            '</div>';
          if (isSingle) {
            const engStr = c.eng_total > 0 ? (fmtNum(c.eng_done, isShip ? 2 : 1) + '/' + fmtNum(c.eng_total, isShip ? 2 : 1) + ' ' + m.unit) : '无周计划量';
            const engPct = c.eng_rate != null ? fmtNum(c.eng_rate, 0) + '%' : '-';
            inner += '<div class="home-mcell-block">' +
              '<div class="home-mcell-row"><span style="color:var(--ink-3)">' + esc(engStr) + '</span><span class="pct" style="color:' + pctColor(c.eng_rate) + '">' + esc(engPct) + '</span></div>' +
              '<div class="home-bar"><i class="' + (isShip ? 'b-violet' : 'b-cyan') + '" style="width:' + (c.eng_rate != null ? Math.min(100, c.eng_rate) : 0) + '%"></i></div>' +
            '</div>';
          }
          inner += '</div>';
          return '<td>' + inner + '</td>';
        }).join('');
        return '<tr><td class="sup-col">' + esc(sup) + '</td>' + tds + '</tr>';
      }).join('') + '</tbody>';
      matrixHtml = '<div class="home-matrix-wrap"><table class="home-matrix">' + thead + tbody + '</table></div>';
    }

    const auditSups = audit.supervisors || [];
    const auditCycKey = (audit.cycle_start && audit.cycle_end) ? (audit.cycle_start + '~' + audit.cycle_end) : 'current';
    const auditHtml = auditSups.length
      ? '<div class="home-audit-list">' + auditSups.map(s => {
          const badge = s.missing_count > 0
            ? '<span class="home-tag is-amber">漏分解 ' + s.missing_count + ' 根</span>'
            : '<span class="home-tag is-green">已全部覆盖</span>';
          return '<div class="home-audit-card" style="cursor:pointer" data-drill-weekly="1" data-owner="' + esc(s.supervisor) +
            '" data-miss="' + (s.missing_count || 0) + '" data-cycle="' + esc(auditCycKey) + '" title="点击下钻「周计划明细」">' +
            '<div class="home-audit-head">' +
              '<div><strong>' + esc(s.supervisor) + '</strong> <span style="font-size:11.5px;color:var(--ink-3)">' + esc(s.task_label || '') + ' · 分解 ' + s.decomposed_count + '/' + s.weekly_count + '（' + fmtNum(s.rate, 1) + '%）</span></div>' +
              badge +
            '</div>' +
          '</div>';
        }).join('') + '</div>'
      : '<div class="home-empty">本周期暂无周计划数据，可在「计划管理 → 周计划明细」导入周计划 Excel。</div>';

    const maxSupOpen = Math.max(1, ...supExc.map(x => x.open || 0));
    const supExcHtml = supExc.length
      ? '<div class="home-blocker-list">' + supExc.slice(0, 6).map(x => {
          const w = Math.max(10, Math.round((x.open / maxSupOpen) * 100));
          return '<div class="home-blocker-item" data-jump="exception">' +
            '<div class="home-blocker-top"><strong>' + esc(x.solver) + '</strong><span class="meta">未闭环 ' + x.open + ' · 超期 ' + x.overdue + '</span></div>' +
            '<div class="home-bar"><i class="' + (x.overdue > 0 ? 'b-red' : 'b-amber') + '" style="width:' + w + '%"></i></div>' +
          '</div>';
        }).join('') + '</div>'
      : '<div class="home-empty">当前无未闭环异常</div>';

    const devs = cut.devices || [];
    const cutHtml = devs.length
      ? '<div class="home-blocker-list">' + devs.map(d =>
          '<div class="home-blocker-item" data-jump="cutting">' +
            '<div class="home-blocker-top"><strong>' + esc(d.name) + '</strong><span class="meta" style="color:' + (d.status === 'bottleneck' ? 'var(--red)' : 'var(--blue)') + '">负荷 ' + fmtNum(d.load_pct, 0) + '% · 报工 ' + d.done_cuts + '/' + d.total_cuts + '</span></div>' +
            '<div class="home-bar"><i class="' + (d.status === 'bottleneck' ? 'b-red' : 'b-blue') + '" style="width:' + Math.min(100, d.progress_pct) + '%"></i></div>' +
          '</div>'
        ).join('') + '</div>'
      : '<div class="home-empty">当前批次暂无下料设备排程明细</div>';

    return alertHtml +
      '<div class="panel">' +
        '<div class="panel-head">' +
          '<h2>每日 × 工程师日计划完成矩阵' + (isSingle ? '（' + esc(m.selected_project) + ' · 数量 + ' + esc(m.unit) + ' 双指标）' : '（全部项目合计）') + '</h2>' +
          '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
            '<select id="homeMidProjSel" style="padding:4px 8px;border:1px solid var(--line);border-radius:6px;background:var(--surface);color:var(--ink);font-size:12px">' + projOpts + '</select>' +
            '<button class="btn" type="button" data-jump="plan">进入计划看板 →</button>' +
          '</div>' +
        '</div>' +
        matrixHtml +
      '</div>' +
      '<div class="home-grid-2">' +
        '<div class="panel">' +
          '<div class="panel-head"><h2>周计划分解校验（上周五~本周四）</h2>' +
            '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
              '<span class="panel-note">点击工程师卡片下钻周计划明细</span>' +
              '<button class="btn btn-primary" type="button" id="homeMidAuditRunBtn">手动校验</button>' +
            '</div>' +
          '</div>' +
          auditHtml +
        '</div>' +
        '<div style="display:flex;flex-direction:column;gap:14px">' +
          '<div class="panel"><div class="panel-head"><h2>工程师异常积压</h2><span class="panel-note">按超期数排序</span></div>' + supExcHtml + '</div>' +
          '<div class="panel"><div class="panel-head"><h2>下料设备负荷与进度</h2><span class="panel-note">' + esc(cut.batch_name || cut.batch || '') + '</span></div>' + cutHtml + '</div>' +
        '</div>' +
      '</div>';
  }

  /* ---------- 3. 我的工作台 ---------- */
  function renderFront() {
    const fr = ST.data.front || {};
    const sups = fr.supervisors || [];
    const target = fr.target_name || '';
    const miss = fr.missing_weekly || [];
    const allTodos = fr.todos || [];
    const tasks = fr.cutting_tasks || [];

    const filteredTodos = allTodos.filter(it => {
      if (ST.todoFilter === 'late') return it.late;
      if (ST.todoFilter === 'plan') return it.kind === 'plan';
      if (ST.todoFilter === 'exc') return it.kind === 'exc';
      return true;
    });

    const whoSelect = fr.can_switch_who && sups.length
      ? '<label style="font-size:12px;color:var(--ink-3);display:inline-flex;align-items:center;gap:6px">当前视角人 ' +
          '<select id="homeFrontWhoSel" style="padding:4px 8px;border:1px solid var(--line);border-radius:6px;background:var(--surface);color:var(--ink);font-size:12px">' +
          sups.map(s => '<option value="' + esc(s) + '"' + (s === target ? ' selected' : '') + '>' + esc(s) + '</option>').join('') +
          '</select></label>'
      : '<span class="home-tag is-blue">当前执行人：' + esc(target || '未登录') + '</span>';

    const topBar =
      '<div class="home-front-bar">' +
        '<div class="home-front-left">' +
          whoSelect +
          '<div class="home-pill-group">' +
            '<button class="home-pill ' + (ST.frontRoleMode === 'sup' ? 'active' : '') + '" data-frole="sup">工程师待办工作台</button>' +
            '<button class="home-pill ' + (ST.frontRoleMode === 'op' ? 'active' : '') + '" data-frole="op">操作工下料报工</button>' +
          '</div>' +
        '</div>' +
        '<div style="display:flex;gap:8px">' +
          '<button class="btn" type="button" data-jump="todo">完整待办表 →</button>' +
          '<button class="btn" type="button" data-jump="cutting-report">完整工人报工 →</button>' +
        '</div>' +
      '</div>';

    if (ST.frontRoleMode === 'op') {
      const opHtml = tasks.length
        ? '<div class="home-todo-list">' + tasks.map(t =>
            '<div class="home-todo-row">' +
              '<div class="home-todo-main">' +
                '<span class="home-tag ' + (t.reported ? 'is-green' : 'is-blue') + '">' + (t.reported ? '已报工' : '待切割') + '</span>' +
                '<div style="min-width:0">' +
                  '<div class="home-todo-title">' + esc(t.raw_no) + ' · 第 ' + esc(t.cut_no) + ' 刀 · ' + esc(t.device) + '</div>' +
                  '<div class="home-todo-meta">图纸 ' + esc(t.drawing || '-') + ' · 长度 ' + esc(t.seg_len != null ? t.seg_len + ' mm' : '-') +
                    (t.remnant_no ? ' · 余料编号 ' + esc(t.remnant_no) : '') + '</div>' +
                '</div>' +
              '</div>' +
              '<button class="btn" type="button" data-jump-raw="' + esc(t.raw_no) + '">去报工 →</button>' +
            '</div>'
          ).join('') + '</div>'
        : '<div class="home-empty">当前批次暂无下料刀次任务</div>';
      return topBar +
        '<div class="panel">' +
          '<div class="panel-head"><h2>下料刀次任务清单（精简防误触）</h2><span class="panel-note">点击「去报工」直达对应原料刀次</span></div>' +
          opHtml +
        '</div>';
    }

    const missHtml = miss.length
      ? '<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:6px 2px">' +
          '<div style="font-size:13px;color:var(--ink-2)">本周周计划尚有 <b style="color:var(--red)">' + miss.length + '</b> 项管段未分解到日计划，请前往「周计划明细」查看筛选结果。</div>' +
          '<button class="btn" type="button" data-drill-weekly="1" data-owner="' + esc(target) + '" data-miss="' + miss.length + '" data-cycle="current">查看周计划明细 →</button>' +
        '</div>'
      : '<div class="home-empty" style="padding:14px">本周周计划已全部覆盖，暂无遗漏管段。</div>';

    const selCount = ST.selectedTodoKeys.size;
    const todoHtml = filteredTodos.length
      ? '<div class="home-todo-list">' + filteredTodos.map(it => {
          const key = it.kind + ':' + it.id;
          const checked = ST.selectedTodoKeys.has(key) ? ' checked' : '';
          const kindTag = it.kind === 'exc'
            ? '<span class="home-tag is-red">异常</span>'
            : '<span class="home-tag is-blue">计划</span>';
          const lateTag = it.late ? '<span class="home-tag is-red">逾期</span>' : '';
          return '<div class="home-todo-row ' + (it.late ? 'is-late' : '') + '">' +
            '<div class="home-todo-main">' +
              '<input type="checkbox" class="home-todo-chk" data-tkey="' + esc(key) + '"' + checked + '>' +
              kindTag + lateTag +
              '<div style="min-width:0">' +
                '<div class="home-todo-title">' + esc(it.pipe_no || it.title || ('#' + it.id)) + (it.project ? ' · ' + esc(it.project) : '') + '</div>' +
                '<div class="home-todo-meta">' + esc(it.title || it.descr || '') + ' · 截止 ' + esc(it.due || '-') + '</div>' +
              '</div>' +
            '</div>' +
            '<button class="btn" type="button" data-done-kind="' + esc(it.kind) + '" data-done-id="' + esc(it.id) + '">' + (it.kind === 'exc' ? '关闭' : '完工') + '</button>' +
          '</div>';
        }).join('') + '</div>'
      : '<div class="home-empty">当前筛选条件下暂无待办事项</div>';

    return topBar +
      '<div class="panel">' +
        '<div class="panel-head"><h2>本周周计划漏分解提醒（' + miss.length + ' 项）</h2><span class="panel-note">点击右侧按钮下钻周计划明细查看遗漏项</span></div>' +
        missHtml +
      '</div>' +
      '<div class="panel">' +
        '<div class="panel-head">' +
          '<h2>统一待办流（共 ' + allTodos.length + ' 项）</h2>' +
          '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
            '<div class="home-pill-group">' +
              '<button class="home-pill ' + (ST.todoFilter === 'all' ? 'active' : '') + '" data-tfilter="all">全部</button>' +
              '<button class="home-pill ' + (ST.todoFilter === 'late' ? 'active' : '') + '" data-tfilter="late">仅逾期</button>' +
              '<button class="home-pill ' + (ST.todoFilter === 'plan' ? 'active' : '') + '" data-tfilter="plan">日计划</button>' +
              '<button class="home-pill ' + (ST.todoFilter === 'exc' ? 'active' : '') + '" data-tfilter="exc">异常</button>' +
            '</div>' +
            (selCount > 0 ? '<button class="btn btn-primary" type="button" id="homeBatchDoneBtn">批量完工 (' + selCount + ')</button>' : '') +
          '</div>' +
        '</div>' +
        todoHtml +
      '</div>';
  }

  /* ---------- 写操作：手动触发周计划分解校验 ---------- */
  async function runWeeklyAudit(btn) {
    if (btn) { btn.disabled = true; btn.textContent = '校验中…'; }
    try {
      const r = await fetch('/api/plan/weekly_audit/run', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-APS-Client': '1' },
        body: JSON.stringify({}),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || j.error) {
        toast(j.error || ('校验失败（HTTP ' + r.status + '）'), true);
        return;
      }
      toast('校验完成（' + (j.cycle_start || '') + ' ~ ' + (j.cycle_end || '') + '）：共遗漏 ' + (j.total_missing || 0) + ' 条');
      await fetchOverview();
    } catch (e) {
      toast('校验失败：' + e.message, true);
    } finally {
      if (btn && document.body.contains(btn)) { btn.disabled = false; btn.textContent = '手动校验'; }
    }
  }

  /* ---------- 写操作：待办完工 ---------- */
  async function completeTodos(items) {
    if (!items || !items.length) return;
    const today = (ST.data && ST.data.meta && ST.data.meta.today) || new Date().toISOString().slice(0, 10);
    try {
      const r = await fetch('/api/todo/batch', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-APS-Client': '1' },
        body: JSON.stringify({ action: 'complete', items: items, value: today }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || j.error) {
        toast(j.error || ('操作失败（HTTP ' + r.status + '）'), true);
        return;
      }
      ST.selectedTodoKeys.clear();
      toast('已完成 ' + items.length + ' 项待办');
      await fetchOverview();
    } catch (e) {
      toast('操作失败：' + e.message, true);
    }
  }

  function openBlockerModal(idx) {
    const b = ST.data && ST.data.exec && ST.data.exec.overdue_blockers && ST.data.exec.overdue_blockers[idx];
    if (!b) return;
    const titleEl = $('excModalTitle');
    const bodyEl = $('excModalBody');
    const footEl = $('excModalFoot');
    const mask = $('excMask');
    if (!mask || !bodyEl) return;
    if (titleEl) titleEl.textContent = '超期异常明细 · ' + b.cat1 + '（' + b.count + ' 条）';
    bodyEl.innerHTML = (b.items || []).length
      ? '<div class="home-todo-list">' + b.items.map(it =>
          '<div class="home-todo-row is-late">' +
            '<div class="home-todo-main"><div style="min-width:0">' +
              '<div class="home-todo-title">' + esc(it.project || '-') + ' · ' + esc(it.pipe_no || '-') + '（' + esc(it.cat2 || b.cat1) + '）</div>' +
              '<div class="home-todo-meta">' + esc(it.descr || '') + ' · 解决人 ' + esc(it.solver || '-') + ' · 截止 ' + esc(it.due_date || '-') + '（超期 +' + it.delay_days + ' 天）</div>' +
            '</div></div>' +
          '</div>'
        ).join('') + '</div>'
      : '<div class="home-empty">暂无明细</div>';
    if (footEl) {
      footEl.innerHTML = '<button class="btn" type="button" onclick="EXC.closeModal()">关闭</button>' +
        '<button class="btn btn-primary" type="button" id="homeModalJumpExc">前往异常明细处理 →</button>';
      const jbtn = $('homeModalJumpExc');
      if (jbtn) jbtn.onclick = () => {
        if (window.EXC) { window.EXC.closeModal(); window.EXC.switchPage('exception'); window.EXC.switchExcView('detail'); }
      };
    }
    mask.classList.add('show');
  }

  function bindBodyEvents() {
    const body = $('homeBody');
    if (!body) return;

    body.querySelectorAll('[data-drill-proj]').forEach(el => {
      el.addEventListener('click', () => drillToMid(el.dataset.drillProj));
    });
    body.querySelectorAll('[data-trend-mode]').forEach(btn => {
      btn.addEventListener('click', () => { ST.trendMode = btn.dataset.trendMode; render(); });
    });
    body.querySelectorAll('[data-blocker-idx]').forEach(el => {
      el.addEventListener('click', () => openBlockerModal(Number(el.dataset.blockerIdx)));
    });
    body.querySelectorAll('[data-jump]').forEach(el => {
      el.addEventListener('click', () => {
        const dst = el.dataset.jump;
        if (dst === 'mid') { setTier('mid'); return; }
        if (dst === 'cutting-report') {
          if (window.EXC) window.EXC.switchPage('cutting');
          if (typeof window.switchView === 'function') window.switchView('report');
          return;
        }
        if (window.EXC) window.EXC.switchPage(dst);
      });
    });
    body.querySelectorAll('[data-jump-raw]').forEach(el => {
      el.addEventListener('click', () => {
        if (window.EXC) window.EXC.switchPage('cutting');
        if (typeof window.state !== 'undefined') {
          window.state.reportDevice = '';
          window.state.reportKeyword = el.dataset.jumpRaw || '';
        }
        if (typeof window.switchView === 'function') window.switchView('report');
      });
    });

    const auditBtn = $('homeMidAuditRunBtn');
    if (auditBtn) {
      auditBtn.addEventListener('click', () => runWeeklyAudit(auditBtn));
    }
    const projSel = $('homeMidProjSel');
    if (projSel) {
      projSel.addEventListener('change', () => {
        ST.midProject = projSel.value;
        fetchOverview();
      });
    }
    const whoSel = $('homeFrontWhoSel');
    if (whoSel) {
      whoSel.addEventListener('change', () => {
        ST.frontWho = whoSel.value;
        ST.selectedTodoKeys.clear();
        fetchOverview();
      });
    }
    body.querySelectorAll('[data-frole]').forEach(btn => {
      btn.addEventListener('click', () => { ST.frontRoleMode = btn.dataset.frole; render(); });
    });
    body.querySelectorAll('[data-tfilter]').forEach(btn => {
      btn.addEventListener('click', () => { ST.todoFilter = btn.dataset.tfilter; render(); });
    });
    body.querySelectorAll('[data-drill-weekly]').forEach(el => {
      el.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const ow = el.dataset.owner || '';
        const mc = Number(el.dataset.miss) || 0;
        const cyc = el.dataset.cycle || 'current';
        if (typeof PLAN !== 'undefined' && PLAN.openWeekly) {
          PLAN.openWeekly({ owner: ow, status: mc > 0 ? 'missing' : 'all', cycle: cyc });
        } else if (window.EXC && window.EXC.switchPage) {
          window.EXC.switchPage('plan');
        }
      });
    });
    body.querySelectorAll('[data-done-id]').forEach(btn => {
      btn.addEventListener('click', () => {
        completeTodos([{ kind: btn.dataset.doneKind, id: Number(btn.dataset.doneId) }]);
      });
    });
    body.querySelectorAll('.home-todo-chk').forEach(chk => {
      chk.addEventListener('change', () => {
        const k = chk.dataset.tkey;
        if (chk.checked) ST.selectedTodoKeys.add(k);
        else ST.selectedTodoKeys.delete(k);
        render();
      });
    });
    const batchBtn = $('homeBatchDoneBtn');
    if (batchBtn) {
      batchBtn.addEventListener('click', () => {
        const items = Array.from(ST.selectedTodoKeys).map(k => {
          const [kind, id] = k.split(':');
          return { kind, id: Number(id) };
        });
        completeTodos(items);
      });
    }
  }

  function render() {
    if (!ST.data) return;
    renderHeader();
    const body = $('homeBody');
    if (!body) return;
    if (ST.tier === 'exec') body.innerHTML = renderExec();
    else if (ST.tier === 'mid') body.innerHTML = renderMid();
    else body.innerHTML = renderFront();
    bindBodyEvents();
  }

  function initDom() {
    document.querySelectorAll('#homeTierSeg .home-tier-btn').forEach(btn => {
      btn.addEventListener('click', () => setTier(btn.dataset.tier));
    });
    const refBtn = $('homeRefreshBtn');
    if (refBtn) refBtn.addEventListener('click', () => fetchOverview());
  }

  let _inited = false;
  window.HOME = {
    enter() {
      if (!_inited) { _inited = true; initDom(); }
      fetchOverview();
    },
    setTier,
    drillToMid,
    refresh: fetchOverview,
  };

  // 无侵入接入全站导航与默认首页落位（不修改 exc.js 内部代码）
  function wireGlobalNav() {
    const hideHome = () => {
      const h = $('app-home');
      if (h) h.classList.remove('active');
    };
    const showHome = () => {
      document.querySelectorAll('.tree-l1').forEach(a => a.classList.toggle('active', a.dataset.page === 'home'));
      document.querySelectorAll('.tree-l2').forEach(g => g.classList.remove('active'));
      ['cutting', 'plan', 'exception', 'rules', 'perms', 'todo'].forEach(k => {
        const el = $('app-' + k);
        if (el) el.classList.remove('active');
      });
      const h = $('app-home');
      if (h) h.classList.add('active');
      window.HOME.enter();
    };
    if (window.EXC && typeof window.EXC.switchPage === 'function') {
      const orig = window.EXC.switchPage;
      window.EXC.switchPage = function (page) {
        if (page === 'home') { showHome(); return; }
        hideHome();
        return orig.apply(this, arguments);
      };
    }
    document.addEventListener('click', (e) => {
      const l1 = e.target && e.target.closest ? e.target.closest('.tree-l1') : null;
      if (l1 && l1.dataset && l1.dataset.page) {
        if (l1.dataset.page === 'home') {
          e.stopImmediatePropagation();
          showHome();
        } else {
          hideHome();
        }
        return;
      }
      const sub = e.target && e.target.closest ? e.target.closest('.tree-l2 .nav-item') : null;
      if (sub) hideHome();
    }, true);
    showHome();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wireGlobalNav);
  else wireGlobalNav();
})();
