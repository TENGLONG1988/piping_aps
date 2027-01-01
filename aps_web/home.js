/* ==========================================================================
   Piping APS — 首页看板（经营总览 / 车间调度 / 我的工作台）
   统一数据源：GET /api/home/overview
   写操作复用既有接口：POST /api/plan/weekly_audit/run、POST /api/todo/batch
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
    frontRoleChosen: false,
    todoFilter: 'all',     // 'all' | 'late' | 'plan' | 'exc'
    selectedTodoKeys: new Set(),
  };

  const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function hasPerm(k) {
    return (window.EXC && typeof window.EXC.perm === 'function') ? window.EXC.perm(k) : true;
  }
  function permTitle(k) {
    const label = (window.EXC && typeof window.EXC.permName === 'function') ? window.EXC.permName(k) : k;
    return '无权限：需要「' + label + '」权限';
  }
  function lockBtn(el, permKey, opts) {
    if (!el) return;
    if (window.EXC && typeof window.EXC.lockBtn === 'function') {
      window.EXC.lockBtn(el, permKey, opts);
      return;
    }
    const ok = hasPerm(permKey);
    el.classList.toggle('perm-locked', !ok);
    el.disabled = !ok || !!(opts && opts.disabled);
    if (!ok) { el.title = permTitle(permKey); el.dataset.permTitleSet = '1'; }
    else if (el.dataset.permTitleSet) { el.removeAttribute('title'); delete el.dataset.permTitleSet; }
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
  function pctColor(pct) {
    if (pct == null) return 'var(--ink-3)';
    if (pct >= 95) return 'var(--green)';
    if (pct >= 85) return 'var(--orange)';
    return 'var(--red)';
  }
  function cellCls(pct, isOngoing) {
    if (pct == null) return isOngoing ? 'future' : 'warn';
    if (isOngoing) return pct >= 95 ? 'ok' : 'future';
    if (pct >= 95) return 'ok';
    if (pct >= 85) return 'warn';
    return 'err';
  }
  function fmtNum(v, digits) {
    if (v == null || isNaN(v)) return '-';
    const n = Number(v);
    return digits === 0 ? String(Math.round(n)) : n.toFixed(digits).replace(/\.0+$/, '').replace(/(\.\d*[1-9])0+$/, '$1');
  }
  function avatarChar(name) {
    const s = String(name || '?').trim();
    return s ? s.slice(0, 1) : '?';
  }
  function dayWeekday(iso, todayIso) {
    if (iso === todayIso) return '今天';
    const d = new Date(iso + 'T00:00:00');
    return isNaN(d.getTime()) ? '' : WEEKDAYS[d.getDay()];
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
      if (r.status === 401) {
        const body = $('homeBody');
        if (body) {
          body.innerHTML = '<div class="panel"><div class="panel-body"><div class="home-empty">' +
            '<div style="font-size:15px;font-weight:600;margin-bottom:6px">请先登录以查看首页看板</div>' +
            '<div style="color:var(--ink-3);font-size:13px;margin-bottom:12px">当前未登录，登录或注册账号后即可访问实时生产与项目总览数据。</div>' +
            '<button type="button" class="btn primary" id="homeAuthBtn">登录 / 注册</button>' +
            '</div></div></div>';
          const btn = $('homeAuthBtn');
          if (btn) btn.onclick = () => {
            if (window.EXC && typeof window.EXC.openAuthModal === 'function') window.EXC.openAuthModal();
            else if (window.EXC && typeof window.EXC.showAuth === 'function') window.EXC.showAuth();
            else if ($('authBtn')) $('authBtn').click();
          };
        }
        return;
      }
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
        body.innerHTML = '<div class="panel"><div class="panel-body"><div class="home-empty">首页看板数据暂未连接后端服务（' +
          esc(e.message) + '）。请通过 <code>python -m server</code> 启动后查看实时数据。</div></div></div>';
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

  function pushHomeDrillSnapshot() {
    if (!window.APS_DRILL || typeof window.APS_DRILL.push !== 'function') return;
    if (typeof window.APS_DRILL.isRestoring === 'function' && window.APS_DRILL.isRestoring()) return;
    const prevTier = ST.tier || 'exec';
    const prevProj = ST.midProject || '';
    const prevTrend = ST.trendMode;
    const prevScrollY = Math.max(0, Math.round(window.scrollY || document.documentElement.scrollTop || 0));
    const labels = { exec: '经营总览', mid: '车间调度', front: '我的工作台' };
    window.APS_DRILL.push({
      page: 'home',
      subView: prevTier,
      scrollY: prevScrollY,
      label: labels[prevTier] || '首页看板',
      restore: () => {
        ST.tier = prevTier;
        ST.midProject = prevProj;
        ST.trendMode = prevTrend;
        try { localStorage.setItem('aps_home_tier', prevTier); } catch (e) {}
        fetchOverview();
      },
    });
  }

  function drillToMid(projectNo) {
    pushHomeDrillSnapshot();
    ST.midProject = projectNo || '';
    ST.tier = 'mid';
    try { localStorage.setItem('aps_home_tier', 'mid'); } catch (e) {}
    fetchOverview();
    window.scrollTo({ top: 0, behavior: 'auto' });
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
    const W = 680, H = 228, padL = 42, padR = 44, padT = 18, padB = 30;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const maxVal = Math.max(
      1,
      ...rows.map(r => isDi ? Math.max(r.plan_di || 0, r.done_di || 0) : Math.max(r.plan_qty || 0, r.done_qty || 0))
    );
    const step = plotW / rows.length;
    const barW = Math.max(8, Math.min(20, step * 0.44));

    const defs = '<defs>' +
      '<linearGradient id="homeTrendAreaGrad" x1="0" y1="0" x2="0" y2="1">' +
        '<stop offset="0%" stop-color="var(--green)" stop-opacity="0.18"/>' +
        '<stop offset="100%" stop-color="var(--green)" stop-opacity="0.01"/>' +
      '</linearGradient>' +
      '</defs>';

    let gridSvg = '';
    for (let i = 0; i <= 4; i++) {
      const y = padT + (plotH * i) / 4;
      const v = Math.round(maxVal * (1 - i / 4));
      const pctTick = Math.round(100 * (1 - i / 4));
      const dash = i === 4 ? '' : ' stroke-dasharray="3 3"';
      gridSvg += '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + y.toFixed(1) + '" stroke="var(--line)" stroke-width="1"' + dash + '/>';
      gridSvg += '<text x="' + (padL - 8) + '" y="' + (y + 3.5).toFixed(1) + '" text-anchor="end" font-size="10" font-family="var(--font-mono)" fill="var(--ink-4)">' + v + '</text>';
      gridSvg += '<text x="' + (W - padR + 8) + '" y="' + (y + 3.5).toFixed(1) + '" text-anchor="start" font-size="10" font-family="var(--font-mono)" fill="var(--ink-4)">' + pctTick + '%</text>';
    }

    let barsSvg = '';
    let lineCoords = [];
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

      barsSvg += '<rect x="' + (cx - barW / 2).toFixed(1) + '" y="' + py.toFixed(1) + '" width="' + barW.toFixed(1) + '" height="' + ph.toFixed(1) + '" rx="3.5" fill="var(--line)" opacity="0.65"><title>' + esc(tip) + '</title></rect>';
      barsSvg += '<rect x="' + (cx - barW / 2).toFixed(1) + '" y="' + dy.toFixed(1) + '" width="' + barW.toFixed(1) + '" height="' + dh.toFixed(1) + '" rx="3.5" fill="' + (isDi ? 'var(--cyan)' : 'var(--blue)') + '" opacity="0.92"><title>' + esc(tip) + '</title></rect>';

      if (rate != null) {
        const ly = padT + plotH * (1 - Math.min(100, Math.max(0, rate)) / 100);
        lineCoords.push([cx, ly]);
        dotsSvg += '<circle cx="' + cx.toFixed(1) + '" cy="' + ly.toFixed(1) + '" r="3.5" fill="var(--surface)" stroke="var(--green)" stroke-width="2"><title>' + esc(tip) + '</title></circle>';
      }
      if (idx % 2 === 0 || idx === rows.length - 1) {
        labelsSvg += '<text x="' + cx.toFixed(1) + '" y="' + (H - 8) + '" text-anchor="middle" font-size="10" font-family="var(--font-mono)" fill="var(--ink-3)">' + esc(r.label) + '</text>';
      }
    });

    const linePts = lineCoords.map(p => p[0].toFixed(1) + ',' + p[1].toFixed(1));
    let areaSvg = '';
    if (lineCoords.length >= 2) {
      const firstX = lineCoords[0][0].toFixed(1);
      const lastX = lineCoords[lineCoords.length - 1][0].toFixed(1);
      const baseY = (padT + plotH).toFixed(1);
      areaSvg = '<polygon fill="url(#homeTrendAreaGrad)" points="' + firstX + ',' + baseY + ' ' + linePts.join(' ') + ' ' + lastX + ',' + baseY + '"/>';
    }
    const polySvg = linePts.length >= 2
      ? '<polyline fill="none" stroke="var(--green)" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round" points="' + linePts.join(' ') + '"/>'
      : '';

    return '<div class="home-svg-wrap"><svg class="home-svg-chart" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="xMidYMid meet">' +
      defs + gridSvg + areaSvg + barsSvg + polySvg + dotsSvg + labelsSvg +
      '</svg></div>' +
      '<div class="home-chart-legend">' +
      '<span><i class="home-legend-dot" style="background:var(--line)"></i>计划' + (isDi ? '寸径(DI)' : '根数') + '</span>' +
      '<span><i class="home-legend-dot" style="background:' + (isDi ? 'var(--cyan)' : 'var(--blue)') + '"></i>完成' + (isDi ? '寸径(DI)' : '根数') + '</span>' +
      '<span><i class="home-legend-line"></i>日达成率(%)</span>' +
      '</div>';
  }

  function renderExec() {
    const ex = ST.data.exec || {};
    const k = ex.kpi || {};
    const projs = ex.project_health || [];
    const blockers = ex.overdue_blockers || [];

    const meta = ST.data.meta || {};
    const auditPhase = meta.weekly_audit_phase || 'info';
    const riskText = (k.risk_red || 0) + ' 红 · ' + (k.risk_amber || 0) + ' 黄';
    const excTopStr = (k.overdue_exc_top || []).map(x => x.cat1 + ' ' + x.count).join(' · ') || '当前无超期异常';
    const riskCls = (k.risk_red || 0) > 0 ? 'kpi-danger' : ((k.risk_amber || 0) > 0 ? 'kpi-warn' : 'kpi-ok');
    const excOvRate = (k.week_plan_total || 0) > 0 ? ((k.overdue_exc_total || 0) / k.week_plan_total * 100) : ((k.overdue_exc_total || 0) > 0 ? 100 : 0);
    const excCls = (k.overdue_exc_total || 0) <= 0 ? 'kpi-ok' : (excOvRate > 15 ? 'kpi-danger' : (excOvRate > 5 ? 'kpi-warn' : 'kpi-ok'));

    const dueTot = k.week_due_total || 0;
    const dueDone = k.week_due_done || 0;
    const dueRate = k.week_due_rate;
    let planLabel = '序时计划达成（截至昨日）';
    let planVal = '--';
    let planSub = '本周暂无排产';
    let planCls = 'accent';
    if (dueTot > 0 && dueRate != null) {
      const dr = Number(dueRate);
      const missed = Math.max(0, dueTot - dueDone);
      const rawCls = dr >= 95 ? 'kpi-ok' : (dr >= 85 ? 'kpi-warn' : 'kpi-danger');
      planCls = (rawCls === 'kpi-danger' && dueTot < 5 && missed <= 1 && (k.overdue_exc_total || 0) === 0) ? 'kpi-warn' : rawCls;
      planVal = fmtNum(dr, 1) + '%';
      planSub = '已到期 ' + dueDone + '/' + dueTot + ' 根 · 全周 ' + (k.week_plan_done || 0) + '/' + (k.week_plan_total || 0);
    } else if ((k.week_plan_total || 0) > 0) {
      planLabel = '周期进度（待考核）';
      planCls = 'accent';
      planVal = fmtNum(k.week_plan_rate, 1) + '%';
      planSub = '全周 ' + (k.week_plan_done || 0) + '/' + (k.week_plan_total || 0) + ' 根（计划均在今日及以后）';
    }

    const kpiHtml =
      '<div class="kpis home-kpis-4">' +
        '<div class="kpi ' + planCls + ' plan-kpi-click" data-jump="plan" title="点击进入计划看板">' +
          '<div class="kpi-label">' + planLabel + '</div>' +
          '<div class="kpi-value">' + planVal + '</div>' +
          '<div class="kpi-sub">' + planSub + '</div>' +
        '</div>' +
        '<div class="kpi ' + riskCls + ' plan-kpi-click" data-jump="mid" title="点击切换车间调度视角">' +
          '<div class="kpi-label">交付风险项目</div>' +
          '<div class="kpi-value">' + riskText + '</div>' +
          '<div class="kpi-sub">' + esc(k.risk_top_note || ('受控项目 ' + (k.risk_green || 0) + ' 个')) + '</div>' +
        '</div>' +
        '<div class="kpi ' + excCls + ' plan-kpi-click" data-jump="exception" title="点击查看异常管理">' +
          '<div class="kpi-label">跨部门超期异常</div>' +
          '<div class="kpi-value">' + (k.overdue_exc_total || 0) + ' 条</div>' +
          '<div class="kpi-sub">' + esc(excTopStr) + '（未闭环共 ' + (k.open_exc_total || 0) + ' 条）</div>' +
        '</div>' +
        '<div class="kpi kpi-ok plan-kpi-click" data-jump="cutting" title="点击查看下料作业看板">' +
          '<div class="kpi-label">下料设备综合负荷</div>' +
          '<div class="kpi-value">' + fmtNum(k.cutting_load_pct, 1) + '%</div>' +
          '<div class="kpi-sub">' + (k.cutting_devices_count || 0) + ' 台设备 · 报工 ' + (k.cutting_done_cuts || 0) + '/' + (k.cutting_total_cuts || 0) + ' 刀</div>' +
        '</div>' +
      '</div>';

    const projCardsHtml = projs.length
      ? '<div class="home-proj-grid">' + projs.map(p => {
          const isShip = p.project_type === '商船';
          const hasWk = p.has_week_plan !== false;
          const pDueTot = Number(p.due_total || 0);
          let riskTag = '<span class="home-tag is-green">受控</span>';
          if (p.risk_level === 'red') riskTag = '<span class="home-tag is-red">高风险</span>';
          else if (p.risk_level === 'amber') riskTag = '<span class="home-tag is-amber">需关注</span>';
          else if (p.risk_level === 'neutral') riskTag = '<span class="home-tag is-muted">无本周排产</span>';
          else if (hasWk && pDueTot === 0) riskTag = '<span class="home-tag is-blue">进行中</span>';

          const typeTag = '<span class="home-tag ' + (isShip ? 'is-ship' : 'is-offshore') + '">' + esc(p.project_type) + '</span>';
          const engLabel = isShip ? '重量（全周）' : '寸径（全周）';
          const engText = p.eng_total > 0 ? (fmtNum(p.eng_done, isShip ? 2 : 1) + '/' + fmtNum(p.eng_total, isShip ? 2 : 1) + ' ' + p.unit) : '待导入周计划';
          const engPct = p.eng_rate != null ? p.eng_rate + '%' : '-';

          let qtyLabel = '数量（' + esc(p.scope) + '）';
          let qtyFrac = p.qty_done + '/' + p.qty_total;
          let qtyPctText = fmtNum(p.qty_rate, 1) + '%';
          let qtyBarW = Math.min(100, p.qty_rate || 0);
          let qtyCol = 'var(--ink-2)';
          if (hasWk && pDueTot > 0 && p.due_rate != null) {
            qtyLabel = '序时达成（截至昨日）';
            qtyFrac = (p.due_done || 0) + '/' + pDueTot + ' · 周' + p.qty_total;
            qtyPctText = fmtNum(p.due_rate, 1) + '%';
            qtyBarW = Math.min(100, p.due_rate);
            qtyCol = pctColor(p.due_rate);
          }
          const engDuePart = (hasWk && pDueTot > 0 && p.due_eng_rate != null)
            ? ('序时 <strong style="color:' + pctColor(p.due_eng_rate) + '">' + fmtNum(p.due_eng_rate, 1) + '%</strong> · 周' + esc(engPct))
            : esc(engPct);

          const wkDecR = p.weekly_decomp_rate;
          const missCol = (p.missing_weekly > 0 && auditPhase !== 'info')
            ? (auditPhase === 'enforce' && wkDecR != null && wkDecR < 85 ? 'var(--red)' : ((wkDecR == null || wkDecR < 95) ? 'var(--orange)' : 'var(--ink-2)'))
            : 'var(--ink-2)';
          const ovRate = Number(p.overdue_rate || 0);
          const ovCol = p.overdue_exc > 0
            ? (ovRate > 15 ? 'var(--red)' : (ovRate > 5 ? 'var(--orange)' : 'var(--ink-2)'))
            : 'var(--ink-2)';
          const ovText = p.overdue_exc > 0 ? (p.overdue_exc + ' (' + fmtNum(ovRate, 1) + '%)') : '0';

          return '<div class="home-proj-card risk-' + p.risk_level + '" data-drill-proj="' + esc(p.project_no) + '" title="点击下钻至该项目的车间调度矩阵">' +
            '<div class="home-proj-head">' +
              '<div class="home-proj-title"><span>' + esc(p.project_no) + '</span>' + typeTag + '</div>' +
              riskTag +
            '</div>' +
            '<div class="home-metric-row">' +
              '<div class="home-metric-line"><span class="k">' + qtyLabel + '</span><span class="v">' + qtyFrac + '</span><span class="p" style="color:' + qtyCol + '">' + qtyPctText + '</span></div>' +
              '<div class="home-bar"><i class="b-blue" style="width:' + qtyBarW + '%"></i></div>' +
            '</div>' +
            '<div class="home-metric-row">' +
              '<div class="home-metric-line"><span class="k">' + engLabel + '</span><span class="v">' + esc(engText) + '</span><span class="p" style="color:var(--ink-2)">' + engDuePart + '</span></div>' +
              '<div class="home-bar"><i class="' + (isShip ? 'b-violet' : 'b-cyan') + '" style="width:' + (p.eng_rate != null ? Math.min(100, p.eng_rate) : 0) + '%"></i></div>' +
            '</div>' +
            '<div class="home-proj-foot">' +
              '<span>超期异常 <strong style="color:' + ovCol + '">' + ovText + '</strong></span>' +
              '<span>周计划待分解 <strong style="color:' + missCol + '">' + p.missing_weekly + '</strong></span>' +
            '</div>' +
          '</div>';
        }).join('') + '</div>'
      : '<div class="home-empty">暂无项目数据，请先在「填写设置」或「计划管理」中维护项目与计划。</div>';

    const maxBlocker = Math.max(1, ...blockers.map(b => b.count || 0));
    const blockersHtml = blockers.length
      ? '<div class="rank-list">' + blockers.map((b, i) => {
          const w = Math.max(12, Math.round((b.count / maxBlocker) * 100));
          const projStr = b.projects && b.projects.length ? ' <span style="font-weight:400;color:var(--ink-3);font-size:12px">(' + esc(b.projects.join(' / ')) + ')</span>' : '';
          return '<div class="rank-row" data-blocker-idx="' + i + '" title="点击查看超期异常明细">' +
            '<div class="rank-top">' +
              '<span class="rank-name">' + esc(b.cat1) + projStr + '</span>' +
              '<span class="rank-meta"><b style="color:var(--red)">' + b.count + '</b> 条 · 最长 +' + b.max_delay + '天</span>' +
            '</div>' +
            '<div class="rank-track"><span class="rank-seg" style="width:' + w + '%;background:var(--red)"></span></div>' +
          '</div>';
        }).join('') + '</div>'
      : '<div class="home-empty">当前无超期阻塞异常</div>';

    return kpiHtml +
      '<div class="panel">' +
        '<div class="panel-head"><h2>项目交付健康度（按风险排序）</h2><span class="panel-note">海工核算预制寸径 DI · 商船核算重量 t · 点击项目卡片穿透至车间调度</span></div>' +
        '<div class="panel-body">' + projCardsHtml + '</div>' +
      '</div>' +
      '<div class="home-grid-2-wide">' +
        '<div class="panel">' +
          '<div class="panel-head">' +
            '<h2>近 14 天车间产出与达成率趋势</h2>' +
            '<div class="panel-head-r">' +
              '<div class="seg-tabs">' +
                '<button class="seg-tab ' + (ST.trendMode === 'qty' ? 'active' : '') + '" type="button" data-trend-mode="qty">按管段数量</button>' +
                '<button class="seg-tab ' + (ST.trendMode === 'di' ? 'active' : '') + '" type="button" data-trend-mode="di">按预制寸径 (DI)</button>' +
              '</div>' +
            '</div>' +
          '</div>' +
          '<div class="panel-body">' + renderTrendSvg(ex.trend_14d || [], ST.trendMode) + '</div>' +
        '</div>' +
        '<div class="panel">' +
          '<div class="panel-head"><h2>跨部门阻塞 Top 超期异常</h2><span class="panel-note">点击查看超期明细并督办</span></div>' +
          '<div class="panel-body">' + blockersHtml + '</div>' +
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

    const auditPhase = meta.weekly_audit_phase || 'info';
    const ovPlan = alerts.overdue_plan_open != null ? alerts.overdue_plan_open : 0;
    const tdPlan = alerts.today_plan_open != null ? alerts.today_plan_open : (alerts.due_today_open || 0);
    const dueCls = ovPlan > 0 ? 'kpi-danger' : (tdPlan > 0 ? 'accent' : 'kpi-ok');
    const excCls = (alerts.overdue_exc || 0) > 0 ? 'kpi-danger' : 'kpi-ok';
    const missCnt = alerts.weekly_missing || 0;
    const missCls = missCnt === 0
      ? 'kpi-ok'
      : (auditPhase === 'enforce' ? (missCnt >= 5 ? 'kpi-danger' : 'kpi-warn') : (auditPhase === 'warn' ? 'kpi-warn' : 'accent'));

    const alertHtml =
      '<div class="kpis home-kpis-4">' +
        '<div class="kpi ' + dueCls + ' plan-kpi-click" data-jump="plan" title="点击进入计划管理">' +
          '<div class="kpi-label">逾期未完日计划</div>' +
          '<div class="kpi-value">' + ovPlan + '</div>' +
          '<div class="kpi-sub">今日进行中 ' + tdPlan + ' 根（不计入逾期）</div>' +
        '</div>' +
        '<div class="kpi ' + excCls + ' plan-kpi-click" data-jump="exception" title="点击跳转异常明细">' +
          '<div class="kpi-label">已延期异常需督办</div>' +
          '<div class="kpi-value">' + (alerts.overdue_exc || 0) + '</div>' +
          '<div class="kpi-sub">点击跳转异常明细处理</div>' +
        '</div>' +
        '<div class="kpi ' + missCls + ' plan-kpi-click" data-jump="plan" title="点击进入计划管理">' +
          '<div class="kpi-label">' + (auditPhase === 'enforce' ? '本周周计划漏分解' : '本周周计划待分解') + '</div>' +
          '<div class="kpi-value">' + missCnt + '</div>' +
          '<div class="kpi-sub">' + (auditPhase === 'info' ? '周三起提醒 · 周四 07:00 考核' : '每周四 07:00 自动考核') + '</div>' +
        '</div>' +
        '<div class="kpi accent plan-kpi-click" data-jump="cutting" title="点击进入下料作业">' +
          '<div class="kpi-label">下料待报工刀次</div>' +
          '<div class="kpi-value">' + (alerts.cutting_unreported || 0) + '</div>' +
          '<div class="kpi-sub">' + esc(cut.batch_name || cut.batch || '当前批次') + '</div>' +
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
      const legendHtml = '<div class="dm-legend">' +
        '<span><i class="dot-ok"></i>≥95% 达标</span>' +
        '<span><i class="dot-warn"></i>85%–94% 预警</span>' +
        '<span><i class="dot-bad"></i>&lt;85% 滞后</span>' +
        '<span><i class="dot-prog"></i>今日/未来日计划</span>' +
        (isSingle ? '<span style="margin-left:auto;color:var(--ink-2)">双指标模式：上行管段数量 · 下行' + esc(m.unit) + '工程量</span>' : '') +
      '</div>';
      const sumToneCol = (pct, hasPending) => hasPending
        ? (pct >= 95 ? 'var(--green)' : 'var(--blue)')
        : (pct >= 95 ? 'var(--green)' : (pct >= 85 ? 'var(--orange)' : 'var(--red)'));
      const colTot = {};
      dates.forEach(d => { colTot[d] = { done: 0, total: 0, eDone: 0, eTot: 0 }; });
      let gDone = 0, gTot = 0, gDueDone = 0, gDueTot = 0, gEDone = 0, gETot = 0;

      const thead = '<thead><tr><th class="dm-sticky-l">工程师</th>' + dates.map(d => {
        const isToday = d === meta.today;
        const wd = dayWeekday(d, meta.today);
        return '<th class="' + (isToday ? 'dm-today-col' : '') + '">' +
          '<span class="dm-day-main">' + esc(d.slice(5)) + '</span>' +
          '<span class="dm-day-sub">' + esc(wd) + '</span>' +
        '</th>';
      }).join('') + '<th class="dm-sticky-r">周期合计</th></tr></thead>';
      const tbody = '<tbody>' + sups.map(sup => {
        let rDone = 0, rTot = 0, rDueDone = 0, rDueTot = 0, rEDone = 0, rETot = 0;
        const tds = dates.map(d => {
          const c = (cells[sup] && cells[sup][d]) || null;
          if (!c || !c.qty_total) {
            return '<td><span class="dm-empty">—</span></td>';
          }
          const isOngoing = Boolean(meta.today && d >= meta.today);
          rDone += c.qty_done; rTot += c.qty_total;
          colTot[d].done += c.qty_done; colTot[d].total += c.qty_total;
          gDone += c.qty_done; gTot += c.qty_total;
          if (!isOngoing) {
            rDueDone += c.qty_done; rDueTot += c.qty_total;
            gDueDone += c.qty_done; gDueTot += c.qty_total;
          }
          if (isSingle && c.eng_total > 0) {
            rEDone += c.eng_done; rETot += c.eng_total;
            colTot[d].eDone += c.eng_done; colTot[d].eTot += c.eng_total;
            gEDone += c.eng_done; gETot += c.eng_total;
          }
          const cls = cellCls(c.qty_rate, isOngoing);
          if (isSingle) {
            const engStr = c.eng_total > 0
              ? (fmtNum(c.eng_done, isShip ? 2 : 1) + '/' + fmtNum(c.eng_total, isShip ? 2 : 1) + '<span class="dm-a-unit">' + esc(m.unit) + '</span>')
              : '<span class="dm-a-unit">无周量</span>';
            const engPct = c.eng_rate != null ? fmtNum(c.eng_rate, 0) + '%' : '-';
            const engW = c.eng_rate != null ? Math.min(100, c.eng_rate) : 0;
            return '<td><div class="dm-cell dual-mode ' + cls + '">' +
              '<div class="dm-a-row"><span class="dm-a-val">' + c.qty_done + '/' + c.qty_total + '</span><span class="dm-a-pct">' + fmtNum(c.qty_rate, 0) + '%</span></div>' +
              '<div class="dm-cell-bar"><i style="width:' + Math.min(100, c.qty_rate) + '%"></i></div>' +
              '<div class="dm-a-row dm-a-eng"><span class="dm-a-val">' + engStr + '</span><span class="dm-a-pct">' + esc(engPct) + '</span></div>' +
              '<div class="dm-cell-bar dm-eng-bar"><i style="width:' + engW + '%;background:' + (isShip ? 'var(--violet)' : 'var(--cyan)') + '"></i></div>' +
            '</div></td>';
          }
          return '<td><div class="dm-cell ' + cls + '">' +
            '<div class="dm-cell-frac">' + c.qty_done + '/' + c.qty_total + '</div>' +
            '<div class="dm-cell-pct">' + fmtNum(c.qty_rate, 0) + '%</div>' +
            '<div class="dm-cell-bar"><i style="width:' + Math.min(100, c.qty_rate) + '%"></i></div>' +
          '</div></td>';
        }).join('');
        const rPct = rTot ? Math.round(rDone / rTot * 100) : null;
        const rCol = rPct != null ? sumToneCol(rPct, rTot > rDueTot) : 'var(--ink-3)';
        const rEngHtml = isSingle
          ? ('<div class="dm-sum-eng">' + (rETot > 0 ? (fmtNum(rEDone, isShip ? 2 : 1) + '/' + fmtNum(rETot, isShip ? 2 : 1) + ' ' + esc(m.unit) + ' (' + Math.round(rEDone / rETot * 100) + '%)') : '—') + '</div>')
          : '';
        const sumTd = '<td class="dm-sticky-r">' + (rTot
          ? ('<div class="dm-sum-main">' + rDone + ' / ' + rTot + ' <span style="color:' + rCol + '">(' + rPct + '%)</span></div>' + rEngHtml)
          : '<span class="dm-empty">—</span>') + '</td>';
        return '<tr><td class="dm-sticky-l"><span class="dm-sup-btn" style="cursor:default"><span class="dm-avatar">' + esc(avatarChar(sup)) + '</span><span>' + esc(sup) + '</span></span></td>' + tds + sumTd + '</tr>';
      }).join('') + '</tbody>';
      const gPct = gTot ? Math.round(gDone / gTot * 100) : null;
      const gHasPending = gTot > gDueTot;
      const gCol = gPct != null ? sumToneCol(gPct, gHasPending) : 'var(--ink-3)';
      const gDuePct = gDueTot ? Math.round(gDueDone / gDueTot * 100) : null;
      const tfoot = '<tfoot><tr><td class="dm-sticky-l">' + (isSingle ? esc(m.selected_project) + ' 合计' : '车间日合计') + '</td>' +
        dates.map(d => {
          const ct = colTot[d];
          if (!ct || !ct.total) return '<td><span class="dm-empty">—</span></td>';
          const pct = Math.round(ct.done / ct.total * 100);
          const isOngoing = Boolean(meta.today && d >= meta.today);
          const col = sumToneCol(pct, isOngoing);
          const engHtml = isSingle
            ? ('<div class="dm-sum-eng">' + (ct.eTot > 0 ? (fmtNum(ct.eDone, isShip ? 2 : 1) + '/' + fmtNum(ct.eTot, isShip ? 2 : 1) + esc(m.unit) + ' ' + Math.round(ct.eDone / ct.eTot * 100) + '%') : '—') + '</div>')
            : '';
          return '<td><div class="dm-sum-main">' + ct.done + '/' + ct.total + ' <span style="color:' + col + '">' + pct + '%</span></div>' + engHtml + '</td>';
        }).join('') +
        '<td class="dm-sticky-r"><div class="dm-sum-main">' + gDone + ' / ' + gTot +
        (gPct != null ? ' <span style="color:' + gCol + '">(' + gPct + '%)</span>' : '') + '</div>' +
        (isSingle && gETot > 0 ? ('<div class="dm-sum-eng">' + fmtNum(gEDone, isShip ? 2 : 1) + '/' + fmtNum(gETot, isShip ? 2 : 1) + ' ' + esc(m.unit) + ' (' + Math.round(gEDone / gETot * 100) + '%)</div>') : '') +
        '<div class="dm-sum-sub">' + (gTot ? (gDueTot > 0 && gHasPending ? ('截至昨日 ' + gDueDone + '/' + gDueTot + ' (' + gDuePct + '%)') : ('周期达成 ' + gPct + '%')) : '周期无计划') + '</div></td>' +
      '</tr></tfoot>';
      matrixHtml = legendHtml + '<div class="dm-wrap"><table class="dm-table">' + thead + tbody + tfoot + '</table></div>';
    }

    const auditSups = audit.supervisors || [];
    const auditCycKey = (audit.cycle_start && audit.cycle_end) ? (audit.cycle_start + '~' + audit.cycle_end) : 'current';
    const auditHtml = auditSups.length
      ? '<div class="plan-audit-cards">' + auditSups.map(s => {
          const hasMiss = (s.missing_count || 0) > 0;
          let badge = '<span class="plan-status s-done">全部覆盖</span>';
          let barCol = 'var(--green)';
          if (hasMiss) {
            if (auditPhase === 'enforce') {
              badge = '<span class="plan-status s-late">漏分解 ' + s.missing_count + '</span>';
              barCol = 'var(--red)';
            } else if (auditPhase === 'warn') {
              badge = '<span class="plan-status s-warn">待分解 ' + s.missing_count + '</span>';
              barCol = 'var(--orange)';
            } else {
              badge = '<span class="home-tag is-blue">待分解 ' + s.missing_count + '</span>';
              barCol = 'var(--blue)';
            }
          }
          const rate = s.rate != null ? Math.min(100, Math.max(0, Number(s.rate))) : 0;
          return '<div class="plan-audit-card ' + (hasMiss && auditPhase !== 'info' ? 'has-miss' : 'all-ok') + '" data-drill-weekly="1" data-owner="' + esc(s.supervisor) +
            '" data-miss="' + (s.missing_count || 0) + '" data-cycle="' + esc(auditCycKey) + '" title="点击下钻「周计划明细」">' +
            '<div class="plan-audit-top">' +
              '<span class="plan-audit-name"><span class="dm-avatar">' + esc(avatarChar(s.supervisor)) + '</span><span>' + esc(s.supervisor) + '</span></span>' +
              badge +
            '</div>' +
            '<div class="plan-audit-nums">' +
              '<span>' + esc(s.task_label || '周计划分解') + '</span>' +
              '<span><b>' + s.decomposed_count + '/' + s.weekly_count + '</b>（' + fmtNum(s.rate, 1) + '%）</span>' +
            '</div>' +
            '<div class="plan-audit-bar"><i style="width:' + rate + '%;background:' + barCol + '"></i></div>' +
          '</div>';
        }).join('') + '</div>'
      : '<div class="home-empty">本周期暂无周计划数据，可在「计划管理 → 周计划明细」导入周计划 Excel。</div>';

    const maxSupOpen = Math.max(1, ...supExc.map(x => x.open || 0));
    const supExcHtml = supExc.length
      ? '<div class="rank-list">' + supExc.slice(0, 6).map(x => {
          const w = Math.max(10, Math.round((x.open / maxSupOpen) * 100));
          const overdueW = x.open > 0 ? Math.round((x.overdue / x.open) * w) : 0;
          const normalW = Math.max(0, w - overdueW);
          return '<div class="rank-row" data-jump="exception" title="点击进入异常管理">' +
            '<div class="rank-top">' +
              '<span class="rank-name"><span class="dm-avatar">' + esc(avatarChar(x.solver)) + '</span><span>' + esc(x.solver) + '</span></span>' +
              '<span class="rank-meta">未闭环 <b>' + x.open + '</b> · 超期 <b style="color:' + (x.overdue > 0 ? 'var(--red)' : 'var(--ink-3)') + '">' + x.overdue + '</b></span>' +
            '</div>' +
            '<div class="rank-track">' +
              (overdueW > 0 ? '<span class="rank-seg" style="width:' + overdueW + '%;background:var(--red)"></span>' : '') +
              (normalW > 0 ? '<span class="rank-seg" style="width:' + normalW + '%;background:var(--orange)"></span>' : '') +
            '</div>' +
          '</div>';
        }).join('') + '</div>'
      : '<div class="home-empty">当前无未闭环异常</div>';

    const devs = cut.devices || [];
    const cutHtml = devs.length
      ? '<div class="rank-list">' + devs.map(d =>
          '<div class="rank-row" data-jump="cutting" title="点击进入下料作业看板">' +
            '<div class="rank-top">' +
              '<span class="rank-name">' + esc(d.name) + (d.status === 'bottleneck' ? ' <span class="home-tag is-red">瓶颈</span>' : '') + '</span>' +
              '<span class="rank-meta">负荷 <b style="color:' + (d.status === 'bottleneck' ? 'var(--red)' : 'var(--blue)') + '">' + fmtNum(d.load_pct, 0) + '%</b> · 报工 ' + d.done_cuts + '/' + d.total_cuts + '</span>' +
            '</div>' +
            '<div class="rank-track"><span class="rank-seg" style="width:' + Math.min(100, d.progress_pct) + '%;background:' + (d.status === 'bottleneck' ? 'var(--red)' : 'var(--blue)') + '"></span></div>' +
          '</div>'
        ).join('') + '</div>'
      : '<div class="home-empty">当前批次暂无下料设备排程明细</div>';

    return alertHtml +
      '<div class="panel">' +
        '<div class="panel-head">' +
          '<h2>每日 × 工程师日计划完成矩阵' + (isSingle ? '（' + esc(m.selected_project) + ' · 数量 + ' + esc(m.unit) + ' 双指标）' : '（全部项目合计）') + '</h2>' +
          '<div class="panel-head-r">' +
            '<label class="board-select"><span>项目</span><select id="homeMidProjSel">' + projOpts + '</select></label>' +
            '<button class="btn" type="button" data-jump="plan">进入计划看板 →</button>' +
          '</div>' +
        '</div>' +
        '<div class="panel-body">' + matrixHtml + '</div>' +
      '</div>' +
      '<div class="home-grid-2">' +
        '<div class="panel">' +
          '<div class="panel-head"><h2>周计划分解校验（上周五~本周四）</h2>' +
            '<div class="panel-head-r">' +
              '<span class="panel-note">点击卡片下钻周计划明细</span>' +
            '</div>' +
          '</div>' +
          '<div class="panel-body">' + auditHtml + '</div>' +
        '</div>' +
        '<div class="home-stack">' +
          '<div class="panel"><div class="panel-head"><h2>工程师异常积压</h2><span class="panel-note">按超期数排序</span></div><div class="panel-body">' + supExcHtml + '</div></div>' +
          '<div class="panel"><div class="panel-head"><h2>下料设备负荷与进度</h2><span class="panel-note">' + esc(cut.batch_name || cut.batch || '') + '</span></div><div class="panel-body">' + cutHtml + '</div></div>' +
        '</div>' +
      '</div>';
  }

  /* ---------- 3. 我的工作台（已合并「我的待办」全功能台账与下料报工） ---------- */
  function autoPickFrontRole() {
    if (ST.frontRoleChosen) return;
    const canCut = hasPerm('cut_report');
    const canEng = hasPerm('plan_edit') || hasPerm('edit') || hasPerm('close');
    ST.frontRoleMode = (canCut && !canEng) ? 'op' : 'sup';
  }

  function renderFront() {
    autoPickFrontRole();
    const fr = ST.data.front || {};
    const sups = fr.supervisors || [];
    const target = fr.target_name || '';
    const miss = fr.missing_weekly || [];
    const tasks = fr.cutting_tasks || [];

    const whoSelect = fr.can_switch_who && sups.length
      ? '<label class="board-select"><span>周计划视角</span>' +
          '<select id="homeFrontWhoSel">' +
          sups.map(s => '<option value="' + esc(s) + '"' + (s === target ? ' selected' : '') + '>' + esc(s) + '</option>').join('') +
          '</select></label>'
      : '<span class="home-tag is-blue">当前执行人：' + esc(target || '未登录') + '</span>';

    const topBar =
      '<div class="home-front-bar">' +
        '<div class="home-front-left">' +
          whoSelect +
          '<div class="seg-tabs">' +
            '<button class="seg-tab ' + (ST.frontRoleMode === 'sup' ? 'active' : '') + '" type="button" data-frole="sup">工程师待办工作台</button>' +
            '<button class="seg-tab ' + (ST.frontRoleMode === 'op' ? 'active' : '') + '" type="button" data-frole="op">操作工下料报工</button>' +
          '</div>' +
        '</div>' +
        '<div class="home-front-right">' +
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
          '<div class="panel-body">' + opHtml + '</div>' +
        '</div>';
    }

    const missHtml = miss.length
      ? '<div class="home-miss-banner">' +
          '<div style="font-size:13px;color:var(--ink)">本周周计划尚有 <b style="color:var(--red);font-family:var(--font-mono)">' + miss.length + '</b> 项管段未分解到日计划，请前往「周计划明细」查看筛选结果。</div>' +
          '<button class="btn" type="button" data-drill-weekly="1" data-owner="' + esc(target) + '" data-miss="' + miss.length + '" data-cycle="current">查看周计划明细 →</button>' +
        '</div>'
      : '<div class="home-miss-banner-ok">✓ 本周周计划已全部覆盖，暂无遗漏管段。</div>';

    return topBar +
      '<div class="panel">' +
        '<div class="panel-head"><h2>本周周计划漏分解提醒（' + miss.length + ' 项）</h2><span class="panel-note">点击右侧按钮下钻周计划明细查看遗漏项</span></div>' +
        '<div class="panel-body">' + missHtml + '</div>' +
      '</div>' +
      '<div id="homeTodoWorkbench"></div>';
  }

  /* ---------- 写操作：手动触发周计划分解校验 ---------- */
  async function runWeeklyAudit(btn) {
    if (!hasPerm('plan_edit')) {
      toast(permTitle('plan_edit'), true);
      return;
    }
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
      if (btn && document.body.contains(btn)) {
        btn.textContent = '手动校验';
        lockBtn(btn, 'plan_edit');
      }
    }
  }

  function localToday() {
    const d = new Date(), p = x => String(x).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  }

  /* ---------- 写操作：待办完工 ---------- */
  async function completeTodos(items) {
    if (!items || !items.length) return;
    const today = (ST.data && ST.data.meta && ST.data.meta.today) || localToday();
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
        pushHomeDrillSnapshot();
        if (window.EXC) { window.EXC.closeModal(); window.EXC.switchPage('exception'); window.EXC.switchExcView('detail'); }
      };
    }
    mask.classList.add('active');
  }

  function applyHomePerm() {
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
      btn.addEventListener('click', () => { ST.frontRoleChosen = true; ST.frontRoleMode = btn.dataset.frole; render(); });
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
        if (btn.disabled) return;
        completeTodos([{ kind: btn.dataset.doneKind, id: Number(btn.dataset.doneId) }]);
      });
    });
    body.querySelectorAll('.home-todo-chk').forEach(chk => {
      chk.addEventListener('change', () => {
        if (chk.disabled) return;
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
    applyHomePerm();
    if (ST.tier === 'front' && ST.frontRoleMode === 'sup' && window.TODO && typeof window.TODO.mount === 'function') {
      const host = $('homeTodoWorkbench');
      if (host) {
        window.TODO.mount(host, {
          onChanged: () => { fetchOverview(); }
        });
      }
    }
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
    refreshPerm() {
      if (ST.data) render();
      else applyHomePerm();
    },
  };

  // 接入全站导航（exc.js 已原生支持 home 路由与默认首屏落位首页看板）
  function wireGlobalNav() {
    if (window.EXC && typeof window.EXC.switchPage === 'function' && !window.EXC._homeWired) {
      const orig = window.EXC.switchPage;
      window.EXC.switchPage = function (page) {
        if (page === 'todo') {
          ST.tier = 'front';
          return orig.call(this, 'home');
        }
        return orig.apply(this, arguments);
      };
      window.EXC._homeWired = true;
    }
    // 在首页看板顶栏注入「车间大屏」快捷入口
    const refBtn = $('homeRefreshBtn');
    if (refBtn && refBtn.parentNode && !$('homeTvBtn')) {
      const tvLink = document.createElement('a');
      tvLink.id = 'homeTvBtn';
      tvLink.className = 'btn';
      tvLink.href = 'tv.html';
      tvLink.target = '_blank';
      tvLink.rel = 'noopener';
      tvLink.title = '打开 16:9 车间电视大屏看板';
      tvLink.textContent = '📺 车间大屏';
      refBtn.parentNode.insertBefore(tvLink, refBtn);
    }
    // 若首屏已激活 #app-home 但尚未初始化数据，立即进入渲染
    const h = $('app-home');
    if (h && h.classList.contains('active') && !_inited) {
      window.HOME.enter();
    }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wireGlobalNav);
  else wireGlobalNav();
})();
