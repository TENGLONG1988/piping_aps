/* ==========================================================================
   Piping APS · 能源管理前端模块 (ENERGY)
   支持：能源看板（KPI + 四象限月度趋势图 + 月度达标热力矩阵）& 能源台账（四表切换 + 导入/导出/模板/增删改）
   ========================================================================== */
window.ENERGY = (function () {
  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  const SHEETS = [
    { key: '不锈钢车间_电耗', workshop: '不锈钢车间', energy_type: '电耗', label: '不锈钢车间电耗' },
    { key: '碳钢车间_电耗', workshop: '碳钢车间', energy_type: '电耗', label: '碳钢车间电耗' },
    { key: '不锈钢车间_氩气', workshop: '不锈钢车间', energy_type: '氩气', label: '不锈钢车间氩气' },
    { key: '碳钢车间_氩气', workshop: '碳钢车间', energy_type: '氩气', label: '碳钢车间氩气' },
  ];

  const DEFAULT_TARGETS = {
    '不锈钢车间_电耗': { dept: 0.64, comp: 1.751 },
    '碳钢车间_电耗': { dept: 0.58, comp: 0.716 },
    '不锈钢车间_氩气': { dept: 2.7, comp: null },
    '碳钢车间_氩气': { dept: 0.14, comp: null },
  };

  const ST = {
    inited: false,
    view: 'board',       // 'board' | 'ledger'
    year: '',
    workshop: 'all',     // 'all' | '不锈钢车间' | '碳钢车间'
    activeSheet: '不锈钢车间_电耗',
    dash: null,
    tooltipEl: null,
  };

  function canEdit() {
    return typeof EXC !== 'undefined' && EXC.perm && EXC.perm('energy_edit');
  }

  function toast(msg, bad) {
    if (typeof EXC !== 'undefined' && EXC.toast) EXC.toast(msg, bad);
  }

  function fmt(v, digits) {
    if (v === null || v === undefined || v === '' || Number.isNaN(Number(v))) return '—';
    const n = Number(v);
    if (digits === 0) return Math.round(n).toLocaleString('zh-CN');
    return n.toLocaleString('zh-CN', { minimumFractionDigits: 0, maximumFractionDigits: digits == null ? 2 : digits });
  }

  async function apiGet(path) {
    const r = await fetch('/api/energy/' + path, { credentials: 'same-origin' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) throw new Error(j.error || ('请求失败 ' + r.status));
    return j;
  }

  async function apiPost(path, body) {
    const r = await fetch('/api/energy/' + path, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-APS-Client': '1' },
      body: JSON.stringify(body || {}),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) throw new Error(j.error || ('操作失败 ' + r.status));
    return j;
  }

  function ensureTooltip() {
    if (!ST.tooltipEl) {
      let el = $('enChartTooltip');
      if (!el) {
        el = document.createElement('div');
        el.id = 'enChartTooltip';
        el.className = 'en-tooltip';
        document.body.appendChild(el);
      }
      ST.tooltipEl = el;
    }
    return ST.tooltipEl;
  }

  function showTip(evt, html) {
    const tip = ensureTooltip();
    tip.innerHTML = html;
    tip.classList.add('show');
    const pad = 14;
    const tw = tip.offsetWidth || 190;
    const th = tip.offsetHeight || 110;
    let x = evt.clientX + pad;
    let y = evt.clientY + pad;
    if (x + tw > window.innerWidth - 10) x = evt.clientX - tw - pad;
    if (y + th > window.innerHeight - 10) y = evt.clientY - th - pad;
    tip.style.left = Math.max(8, x) + 'px';
    tip.style.top = Math.max(8, y) + 'px';
  }

  function hideTip() {
    if (ST.tooltipEl) ST.tooltipEl.classList.remove('show');
  }

  /* ---------- 视图切换 & 权限同步 ---------- */
  function switchView(v) {
    ST.view = v === 'ledger' ? 'ledger' : 'board';
    document.querySelectorAll('.tree-l2[data-owner="energy"] .nav-item').forEach(n => {
      n.classList.toggle('active', n.dataset.energyView === ST.view);
    });
    document.querySelectorAll('#app-energy .view').forEach(s => {
      s.classList.toggle('active', s.id === 'energy-view-' + ST.view);
    });
    const titleEl = $('energyViewTitle');
    if (titleEl) titleEl.textContent = ST.view === 'ledger' ? '能源单耗台账' : '能源管理看板';
    if (ST.dash) render();
  }

  function applyPerm() {
    const ok = canEdit();
    ['enBtnImport', 'enBtnImportLedger', 'enBtnNew'].forEach(id => {
      const b = $(id);
      if (!b) return;
      b.disabled = !ok;
      b.classList.toggle('en-btn-disabled', !ok);
      b.title = ok ? '' : '无「能源管理」权限，请联系管理员开通';
    });
    if (ST.dash && ST.view === 'ledger') renderLedger();
  }

  /* ---------- 数据加载 ---------- */
  async function reload() {
    try {
      const qs = new URLSearchParams();
      if (ST.year) qs.set('year', ST.year);
      if (ST.workshop && ST.workshop !== 'all') qs.set('workshop', ST.workshop);
      const data = await apiGet('dashboard' + (qs.toString() ? '?' + qs.toString() : ''));
      ST.dash = data;
      if (!ST.year && data.year) ST.year = data.year;
      syncYearSelects(data.years || [data.year], data.year);
      render();
    } catch (e) {
      toast('能源数据加载失败：' + e.message, true);
    }
  }

  function syncYearSelects(years, sel) {
    ['enYearSel', 'enYearSelLedger'].forEach(id => {
      const el = $(id);
      if (!el) return;
      el.innerHTML = years.map(y =>
        '<option value="' + esc(y) + '"' + (String(y) === String(sel) ? ' selected' : '') + '>' + esc(y) + '年</option>'
      ).join('');
    });
  }

  /* ---------- 渲染总入口 ---------- */
  function render() {
    if (!ST.dash) return;
    renderBoard();
    renderLedger();
    applyPerm();
  }

  /* ---------- 渲染看板 ---------- */
  function renderBoard() {
    const d = ST.dash;
    const series = d.series || [];
    const kpiEl = $('enKpiGrid');
    const chartsEl = $('enChartsGrid');
    const matEl = $('enMatrixWrap');
    const warnEl = $('enWarnBanner');

    const hasAnyData = series.some(s => (s.totals && s.totals.filled_months > 0));

    // 汇总数据校验提示（如分子分母疑似倒置）
    const warnItems = [];
    series.forEach(s => {
      (s.months || []).forEach(m => {
        if (m.data_warning) warnItems.push(s.title + ' ' + m.month_label + '：' + m.data_warning);
      });
    });
    if (warnEl) {
      if (warnItems.length) {
        warnEl.style.display = 'flex';
        warnEl.innerHTML = '<span>⚠️</span><div><b>数据校验提醒（' + warnItems.length + ' 项）：</b>' +
          warnItems.map(esc).join('；') + '</div>';
      } else {
        warnEl.style.display = 'none';
      }
    }

    // 1. KPI 卡片
    if (kpiEl) {
      kpiEl.innerHTML = series.map(s => {
        const lat = s.latest;
        const tot = s.totals || {};
        const stCode = lat ? lat.status_code : 'muted';
        const stLabel = lat ? lat.status_label : '暂无数据';
        const pillCls = stCode === 'ok' ? 'ok' : (stCode === 'warn' ? 'warn' : (stCode === 'bad' ? 'bad' : 'muted'));
        let momHtml = '<span class="en-kpi-mom">环比 —</span>';
        if (s.mom_delta !== null && s.mom_delta !== undefined) {
          const sign = s.mom_delta > 0 ? '+' : '';
          const cls = s.mom_delta < 0 ? 'down' : (s.mom_delta > 0 ? 'up' : '');
          const arrow = s.mom_delta < 0 ? '↓' : (s.mom_delta > 0 ? '↑' : '→');
          momHtml = '<span class="en-kpi-mom ' + cls + '">环比 ' + arrow + ' ' + sign + fmt(s.mom_delta, 2) + '</span>';
        }
        const targetText = s.energy_type === '电耗'
          ? '部门 ≤' + fmt(s.target_dept, 2) + ' / 公司 ≤' + fmt(s.target_company, 3)
          : '目标 ≤' + fmt(s.target_dept, 2);
        const usageLine = s.energy_type === '氩气'
          ? fmt(tot.usage, 0) + ' m³ (' + fmt(tot.usage_ton, 1) + ' 吨)'
          : fmt(tot.usage, 0) + ' 度';
        return '<div class="en-kpi-card st-' + pillCls + '">' +
          '<div class="en-kpi-head">' +
            '<span class="en-kpi-title">' + esc(s.title) + '</span>' +
            '<span class="en-pill ' + pillCls + '">' + esc(stLabel) + '</span>' +
          '</div>' +
          '<div class="en-kpi-main">' +
            '<div><span class="en-kpi-val">' + (lat ? fmt(lat.unit_consumption, 2) : '—') + '</span>' +
            '<span class="en-kpi-unit">' + esc(s.unit_ratio) + '</span></div>' +
            momHtml +
          '</div>' +
          '<div style="font-size:11px;color:var(--ink-3)">最新月：' + esc(lat ? lat.month_label : '待导入') +
            ' · ' + esc(targetText) + '</div>' +
          '<div class="en-kpi-meta">' +
            '<div>累计用量 <b>' + usageLine + '</b></div>' +
            '<div>累计产能 <b>' + fmt(tot.output_inch, 0) + ' 寸</b></div>' +
            '<div>年加权单耗 <b>' + fmt(tot.weighted_unit, 3) + '</b></div>' +
            '<div>月度达标率 <b>' + (tot.attainment_rate != null ? (tot.attainment_rate + '% (' + tot.ok_months + '/' + tot.filled_months + ')') : '—') + '</b></div>' +
          '</div>' +
        '</div>';
      }).join('');
    }

    // 2. 四象限趋势图
    if (chartsEl) {
      if (!hasAnyData) {
        chartsEl.innerHTML = '<div class="en-panel" style="grid-column:1/-1"><div class="en-empty">' +
          '当前年度暂无能源台账数据<div class="en-empty-sub">点击右上角「导入Excel台账」上传《机管部管车间能源单耗台账.xlsx》，或点击「下载导入模板」填写后导入</div></div></div>';
      } else {
        chartsEl.innerHTML = series.map((s, idx) => renderChartCard(s, idx)).join('');
        bindChartTooltips(series);
      }
    }

    // 3. 月度达标热力矩阵
    if (matEl) {
      if (!hasAnyData) {
        matEl.innerHTML = '<div class="en-empty">导入台账后自动生成 1–12 月达标矩阵</div>';
      } else {
        let html = '<table class="en-matrix"><thead><tr><th>车间 / 能源项</th>';
        for (let m = 1; m <= 12; m++) html += '<th>' + m + '月</th>';
        html += '<th>年加权</th><th>达标率</th></tr></thead><tbody>';
        series.forEach(s => {
          html += '<tr><td class="en-m-name">' + esc(s.title) + '</td>';
          (s.months || []).forEach(mo => {
            const valTxt = mo.unit_consumption != null ? fmt(mo.unit_consumption, 2) : (mo.status_code === 'pending' ? '待填' : '—');
            const warnDot = mo.data_warning ? '<span class="en-warn-dot" title="' + esc(mo.data_warning) + '">!</span>' : '';
            html += '<td class="en-m-cell ' + esc(mo.status_code) + '" data-en-cell="' + esc(s.workshop) + '|' + esc(s.energy_type) + '|' + esc(mo.ym) + '" title="' +
              esc(s.title + ' ' + mo.month_label + ' · ' + mo.status_label + (mo.data_warning ? ' · ' + mo.data_warning : '')) + '">' +
              valTxt + warnDot + '</td>';
          });
          const tot = s.totals || {};
          html += '<td style="font-weight:700">' + fmt(tot.weighted_unit, 2) + '</td>';
          html += '<td style="font-weight:700">' + (tot.attainment_rate != null ? tot.attainment_rate + '%' : '—') + '</td></tr>';
        });
        html += '</tbody></table>';
        matEl.innerHTML = html;
        matEl.querySelectorAll('[data-en-cell]').forEach(td => {
          td.addEventListener('click', () => {
            if (!canEdit()) { toast('无「能源管理」权限，仅可查看', true); return; }
            const [ws, et, ym] = td.dataset.enCell.split('|');
            const rec = (ST.dash.records || []).find(r => r.workshop === ws && r.energy_type === et && r.ym === ym);
            openEditModal(rec || { workshop: ws, energy_type: et, ym: ym });
          });
        });
      }
    }
  }

  function renderChartCard(s, sIdx) {
    const tot = s.totals || {};
    const months = s.months || [];
    const W = 540, H = 224;
    const padL = 44, padR = 16, padT = 18, padB = 28;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const unitVals = months.map(m => m.unit_consumption).filter(v => v !== null && v !== undefined);
    const outVals = months.map(m => m.output_inch).filter(v => v !== null && v !== undefined && v > 0);
    let maxU = Math.max(0.1, ...unitVals);
    if (s.target_dept != null) maxU = Math.max(maxU, s.target_dept);
    if (s.target_company != null) maxU = Math.max(maxU, s.target_company);
    maxU = maxU * 1.15;
    const maxOut = Math.max(1, ...outVals);

    const xOf = i => padL + (i + 0.5) * (plotW / 12);
    const yOf = v => padT + plotH - (v / maxU) * plotH;
    const barW = Math.max(10, (plotW / 12) * 0.46);

    // Y 轴网格线 (4 档)
    let gridSvg = '';
    for (let g = 0; g <= 4; g++) {
      const val = (maxU * g) / 4;
      const y = yOf(val);
      gridSvg += '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + y.toFixed(1) +
        '" stroke="var(--line)" stroke-dasharray="' + (g === 0 ? '' : '3 3') + '" stroke-width="1"/>';
      gridSvg += '<text x="' + (padL - 6) + '" y="' + (y + 3).toFixed(1) + '" text-anchor="end" font-size="10" fill="var(--ink-4)">' +
        fmt(val, maxU < 1 ? 2 : 1) + '</text>';
    }

    // 产能背景柱（柔和浅蓝）
    let barsSvg = '';
    months.forEach((m, i) => {
      if (m.output_inch && m.output_inch > 0) {
        const bh = Math.max(2, (m.output_inch / maxOut) * (plotH * 0.72));
        const x = xOf(i) - barW / 2;
        const y = padT + plotH - bh;
        barsSvg += '<rect x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" width="' + barW.toFixed(1) + '" height="' + bh.toFixed(1) +
          '" rx="3" fill="var(--blue-soft)" stroke="var(--blue-ring)" stroke-width="0.6"/>';
      }
      // X 轴月份
      barsSvg += '<text x="' + xOf(i).toFixed(1) + '" y="' + (H - 8) + '" text-anchor="middle" font-size="10" fill="var(--ink-3)">' + (i + 1) + '月</text>';
    });

    // 目标参考线
    let refSvg = '';
    if (s.target_dept != null) {
      const ty = yOf(s.target_dept);
      refSvg += '<line x1="' + padL + '" y1="' + ty.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + ty.toFixed(1) +
        '" stroke="var(--green)" stroke-width="1.5" stroke-dasharray="5 4"/>';
      refSvg += '<text x="' + (W - padR - 2) + '" y="' + (ty - 4).toFixed(1) + '" text-anchor="end" font-size="10" font-weight="600" fill="var(--green)">' +
        (s.energy_type === '电耗' ? '部门 ' : '目标 ') + fmt(s.target_dept, 2) + '</text>';
    }
    if (s.target_company != null) {
      const cy = yOf(s.target_company);
      refSvg += '<line x1="' + padL + '" y1="' + cy.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + cy.toFixed(1) +
        '" stroke="var(--red)" stroke-width="1.5" stroke-dasharray="4 3"/>';
      refSvg += '<text x="' + (W - padR - 2) + '" y="' + (cy - 4).toFixed(1) + '" text-anchor="end" font-size="10" font-weight="600" fill="var(--red)">公司 ' +
        fmt(s.target_company, 3) + '</text>';
    }

    // 单耗折线 + 状态着色点
    let pathD = '';
    let dotsSvg = '';
    months.forEach((m, i) => {
      if (m.unit_consumption === null || m.unit_consumption === undefined) return;
      const cx = xOf(i);
      const cy = yOf(m.unit_consumption);
      pathD += (pathD ? ' L ' : 'M ') + cx.toFixed(1) + ' ' + cy.toFixed(1);
      const dotColor = m.status_code === 'ok' ? 'var(--green)'
        : (m.status_code === 'warn' ? 'var(--orange)' : 'var(--red)');
      dotsSvg += '<circle cx="' + cx.toFixed(1) + '" cy="' + cy.toFixed(1) + '" r="4.2" fill="' + dotColor +
        '" stroke="var(--surface)" stroke-width="1.6"/>';
      if (m.data_warning) {
        dotsSvg += '<circle cx="' + cx.toFixed(1) + '" cy="' + cy.toFixed(1) + '" r="7.5" fill="none" stroke="var(--orange)" stroke-width="1.4" stroke-dasharray="2 2"/>';
      }
    });

    // 透明交互热区
    let hitSvg = '';
    const colW = plotW / 12;
    months.forEach((m, i) => {
      hitSvg += '<rect class="en-hit" data-sidx="' + sIdx + '" data-midx="' + i + '" x="' +
        (padL + i * colW).toFixed(1) + '" y="' + padT + '" width="' + colW.toFixed(1) + '" height="' + plotH +
        '" fill="transparent" style="cursor:pointer"/>';
    });

    const legHtml = '<div class="en-legend">' +
      '<span class="en-legend-item"><span class="en-leg-swatch" style="background:var(--blue-soft);border:1px solid var(--blue-ring)"></span>产能(寸)</span>' +
      '<span class="en-legend-item"><span class="en-leg-swatch" style="background:var(--blue);border-radius:99px"></span>单耗(' + esc(s.unit_ratio) + ')</span>' +
      (s.target_dept != null ? '<span class="en-legend-item" style="color:var(--green)"><span class="en-leg-line"></span>' + (s.energy_type === '电耗' ? '部门目标' : '单耗目标') + '</span>' : '') +
      (s.target_company != null ? '<span class="en-legend-item" style="color:var(--red)"><span class="en-leg-line"></span>公司目标</span>' : '') +
    '</div>';

    const ratePill = tot.attainment_rate != null
      ? '<span class="en-pill ' + (tot.attainment_rate >= 80 ? 'ok' : (tot.attainment_rate >= 50 ? 'warn' : 'bad')) + '">达标 ' + tot.ok_months + '/' + tot.filled_months + ' 月</span>'
      : '';

    return '<div class="en-panel">' +
      '<div class="en-panel-head">' +
        '<div class="en-panel-title">' + esc(s.title) + ' ' + ratePill + '</div>' +
        legHtml +
      '</div>' +
      '<div class="en-chart-wrap">' +
        '<svg class="en-svg" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none">' +
          gridSvg + barsSvg + refSvg +
          (pathD ? '<path d="' + pathD + '" fill="none" stroke="var(--blue)" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>' : '') +
          dotsSvg + hitSvg +
        '</svg>' +
      '</div>' +
    '</div>';
  }

  function bindChartTooltips(series) {
    document.querySelectorAll('#enChartsGrid .en-hit').forEach(el => {
      el.addEventListener('mousemove', evt => {
        const s = series[Number(el.dataset.sidx)];
        const m = s && s.months[Number(el.dataset.midx)];
        if (!s || !m) return;
        let html = '<div class="en-tt-title">' + esc(s.title) + ' · ' + esc(m.month_label) + '</div>';
        html += '<div class="en-tt-row"><span>状态</span><b>' + esc(m.status_label) + '</b></div>';
        html += '<div class="en-tt-row"><span>' + (s.energy_type === '电耗' ? '耗电量' : '抄表用量') + '</span><b>' +
          fmt(m.usage, 0) + ' ' + esc(s.unit_usage) + '</b></div>';
        if (s.energy_type === '氩气' && m.usage_ton != null) {
          html += '<div class="en-tt-row"><span>折算吨数</span><b>' + fmt(m.usage_ton, 2) + ' 吨</b></div>';
        }
        html += '<div class="en-tt-row"><span>产能</span><b>' + fmt(m.output_inch, 2) + ' 寸</b></div>';
        html += '<div class="en-tt-row"><span>单耗</span><b>' + fmt(m.unit_consumption, 2) + ' ' + esc(s.unit_ratio) + '</b></div>';
        if (m.target_dept != null) {
          html += '<div class="en-tt-row"><span>' + (s.energy_type === '电耗' ? '部门目标' : '单耗目标') + '</span><b>≤ ' + fmt(m.target_dept, 2) + '</b></div>';
        }
        if (m.target_company != null) {
          html += '<div class="en-tt-row"><span>公司目标</span><b>≤ ' + fmt(m.target_company, 3) + '</b></div>';
        }
        if (m.data_warning) {
          html += '<div class="en-tt-warn">⚠️ ' + esc(m.data_warning) + '</div>';
        }
        showTip(evt, html);
      });
      el.addEventListener('mouseleave', hideTip);
    });
  }

  /* ---------- 渲染能源台账 ---------- */
  function renderLedger() {
    const tabsEl = $('enSheetTabs');
    const wrapEl = $('enLedgerWrap');
    if (!tabsEl || !wrapEl || !ST.dash) return;

    tabsEl.innerHTML = SHEETS.map(sh =>
      '<button type="button" class="en-tab' + (ST.activeSheet === sh.key ? ' active' : '') +
      '" data-en-sheet="' + esc(sh.key) + '">' + esc(sh.label) + '</button>'
    ).join('');
    tabsEl.querySelectorAll('.en-tab').forEach(btn => {
      btn.addEventListener('click', () => {
        ST.activeSheet = btn.dataset.enSheet;
        renderLedger();
      });
    });

    const spec = SHEETS.find(x => x.key === ST.activeSheet) || SHEETS[0];
    const rows = (ST.dash.records || []).filter(r => r.workshop === spec.workshop && r.energy_type === spec.energy_type);
    const editable = canEdit();

    if (!rows.length) {
      wrapEl.innerHTML = '<div class="en-empty">「' + esc(spec.label) + '」暂无 ' + esc(ST.dash.year) + ' 年记录' +
        '<div class="en-empty-sub">可点击「导入Excel台账」批量导入，或点击「+ 新增记录」手动填报</div></div>';
      return;
    }

    const isElec = spec.energy_type === '电耗';
    let sumUsage = 0, sumTon = 0, sumOut = 0;
    rows.forEach(r => {
      if (r.usage != null) sumUsage += Number(r.usage);
      if (r.usage_ton != null) sumTon += Number(r.usage_ton);
      if (r.output_inch != null) sumOut += Number(r.output_inch);
    });
    const avgUnit = sumOut > 0 ? sumUsage / sumOut : null;
    const avgEff = (!isElec && sumUsage > 0) ? sumOut / sumUsage : null;

    let thead = '';
    if (isElec) {
      thead = '<tr><th>月份</th><th>耗电量 (度)</th><th>产能 (寸)</th><th>电能单耗 (度/寸)</th>' +
        '<th>部门目标</th><th>公司目标</th><th class="center">达标状态</th><th class="center">操作</th></tr>';
    } else {
      thead = '<tr><th>月份</th><th>产能 (寸)</th><th>抄表用量 (m³)</th><th>抄表用量 (吨)</th>' +
        '<th>氩气单耗 (m³/寸)</th><th>氩气单耗 (寸/m³)</th><th>单耗目标</th><th class="center">达标状态</th><th class="center">操作</th></tr>';
    }

    const tbody = rows.map(r => {
      const pillCls = r.status_code === 'ok' ? 'ok' : (r.status_code === 'warn' ? 'warn' : (r.status_code === 'bad' ? 'bad' : 'muted'));
      const warnIcon = r.data_warning
        ? ' <span class="en-warn-dot" title="' + esc(r.data_warning) + '">⚠</span>' : '';
      const ops = '<td class="center">' +
        '<button type="button" class="en-op-btn" data-en-edit="' + r.id + '"' + (editable ? '' : ' disabled title="无「能源管理」权限"') + '>编辑</button>' +
        '<button type="button" class="en-op-btn del" data-en-del="' + r.id + '"' + (editable ? '' : ' disabled title="无「能源管理」权限"') + '>删除</button>' +
        '</td>';
      if (isElec) {
        return '<tr>' +
          '<td>' + esc(r.month_label || r.ym) + '</td>' +
          '<td>' + fmt(r.usage, 0) + '</td>' +
          '<td>' + fmt(r.output_inch, 2) + '</td>' +
          '<td style="font-weight:600">' + fmt(r.unit_consumption, 2) + warnIcon + '</td>' +
          '<td>' + fmt(r.target_dept, 2) + '</td>' +
          '<td>' + fmt(r.target_company, 3) + '</td>' +
          '<td class="center"><span class="en-pill ' + pillCls + '">' + esc(r.status_label) + '</span></td>' +
          ops + '</tr>';
      } else {
        return '<tr>' +
          '<td>' + esc(r.month_label || r.ym) + '</td>' +
          '<td>' + fmt(r.output_inch, 2) + '</td>' +
          '<td>' + fmt(r.usage, 0) + '</td>' +
          '<td>' + fmt(r.usage_ton, 2) + '</td>' +
          '<td style="font-weight:600">' + fmt(r.unit_consumption, 2) + warnIcon + '</td>' +
          '<td>' + fmt(r.efficiency_inch_per_m3, 2) + '</td>' +
          '<td>' + fmt(r.target_dept, 2) + '</td>' +
          '<td class="center"><span class="en-pill ' + pillCls + '">' + esc(r.status_label) + '</span></td>' +
          ops + '</tr>';
      }
    }).join('');

    const tfoot = isElec
      ? '<tr><td>累计 / 加权平均</td><td>' + fmt(sumUsage, 0) + '</td><td>' + fmt(sumOut, 2) + '</td><td>' +
        fmt(avgUnit, 3) + '</td><td colspan="4"></td></tr>'
      : '<tr><td>累计 / 加权平均</td><td>' + fmt(sumOut, 2) + '</td><td>' + fmt(sumUsage, 0) + '</td><td>' +
        fmt(sumTon, 2) + '</td><td>' + fmt(avgUnit, 3) + '</td><td>' + fmt(avgEff, 2) + '</td><td colspan="3"></td></tr>';

    wrapEl.innerHTML = '<table class="en-table"><thead>' + thead + '</thead><tbody>' + tbody + '</tbody><tfoot>' + tfoot + '</tfoot></table>';

    wrapEl.querySelectorAll('[data-en-edit]').forEach(btn => {
      btn.addEventListener('click', () => {
        const id = Number(btn.dataset.enEdit);
        const rec = rows.find(x => x.id === id);
        if (rec) openEditModal(rec);
      });
    });
    wrapEl.querySelectorAll('[data-en-del]').forEach(btn => {
      btn.addEventListener('click', async () => {
        const id = Number(btn.dataset.enDel);
        const rec = rows.find(x => x.id === id);
        if (!rec || !confirm('确认删除「' + rec.workshop + ' · ' + rec.energy_type + ' · ' + (rec.month_label || rec.ym) + '」？')) return;
        try {
          await apiPost('delete', { ids: [id] });
          toast('已删除记录');
          await reload();
        } catch (e) {
          toast('删除失败：' + e.message, true);
        }
      });
    });
  }

  /* ---------- 新增 / 编辑弹窗（复用全局 excMask 弹窗容器） ---------- */
  function openEditModal(rec) {
    if (!canEdit()) { toast('无「能源管理」权限，请联系管理员开通', true); return; }
    const spec = SHEETS.find(x => x.key === ST.activeSheet) || SHEETS[0];
    const ws = (rec && rec.workshop) || spec.workshop;
    const et = (rec && rec.energy_type) || spec.energy_type;
    const isElec = et === '电耗';
    const defT = DEFAULT_TARGETS[ws + '_' + et] || { dept: '', comp: '' };
    const ymVal = (rec && rec.ym) || ((ST.year || new Date().getFullYear()) + '-' + String(new Date().getMonth() + 1).padStart(2, '0'));

    $('excModalTitle').textContent = (rec && rec.id) ? '编辑能源单耗记录' : '新增能源单耗记录';
    $('excModalBody').innerHTML =
      '<div class="form-grid">' +
        '<div class="field"><label>车间</label><select id="enF_ws">' +
          '<option value="不锈钢车间"' + (ws === '不锈钢车间' ? ' selected' : '') + '>不锈钢车间</option>' +
          '<option value="碳钢车间"' + (ws === '碳钢车间' ? ' selected' : '') + '>碳钢车间</option>' +
        '</select></div>' +
        '<div class="field"><label>能源类型</label><select id="enF_et">' +
          '<option value="电耗"' + (isElec ? ' selected' : '') + '>电耗</option>' +
          '<option value="氩气"' + (!isElec ? ' selected' : '') + '>氩气</option>' +
        '</select></div>' +
        '<div class="field"><label>月份 (YYYY-MM)</label><input id="enF_ym" type="month" value="' + esc(ymVal) + '"></div>' +
        '<div class="field"><label id="enF_usageLbl">' + (isElec ? '耗电量 (度)' : '抄表用量 (立方米)') + '</label>' +
          '<input id="enF_usage" type="number" step="any" value="' + (rec && rec.usage != null ? rec.usage : '') + '"></div>' +
        '<div class="field"><label>产能 (寸)</label>' +
          '<input id="enF_out" type="number" step="any" value="' + (rec && rec.output_inch != null ? rec.output_inch : '') + '"></div>' +
        '<div class="field"><label id="enF_unitLbl">' + (isElec ? '电能单耗 (度/寸，留空自动算)' : '氩气单耗 (立方米/寸，留空自动算)') + '</label>' +
          '<input id="enF_unit" type="number" step="any" value="' + (rec && rec.unit_consumption != null ? rec.unit_consumption : '') + '"></div>' +
        '<div class="field"><label id="enF_tdeptLbl">' + (isElec ? '单耗目标值（部门）' : '单耗目标值') + '</label>' +
          '<input id="enF_tdept" type="number" step="any" value="' + (rec && rec.target_dept != null ? rec.target_dept : defT.dept) + '"></div>' +
        '<div class="field" id="enF_tcompWrap" style="' + (isElec ? '' : 'display:none') + '"><label>单耗目标值（公司）</label>' +
          '<input id="enF_tcomp" type="number" step="any" value="' + (rec && rec.target_company != null ? rec.target_company : (defT.comp != null ? defT.comp : '')) + '"></div>' +
        '<div class="field full"><label>备注</label><input id="enF_remark" type="text" value="' + esc(rec && rec.remark || '') + '" placeholder="可选说明（如停机检修、表计更换等）"></div>' +
      '</div>';

    const syncLabels = () => {
      const e = $('enF_et').value === '电耗';
      $('enF_usageLbl').textContent = e ? '耗电量 (度)' : '抄表用量 (立方米)';
      $('enF_unitLbl').textContent = e ? '电能单耗 (度/寸，留空自动算)' : '氩气单耗 (立方米/寸，留空自动算)';
      $('enF_tdeptLbl').textContent = e ? '单耗目标值（部门）' : '单耗目标值';
      $('enF_tcompWrap').style.display = e ? '' : 'none';
    };
    $('enF_et').addEventListener('change', syncLabels);

    const autoCalc = () => {
      const u = parseFloat($('enF_usage').value);
      const o = parseFloat($('enF_out').value);
      if (Number.isFinite(u) && Number.isFinite(o) && o > 0) {
        $('enF_unit').value = (u / o).toFixed(2);
      }
    };
    $('enF_usage').addEventListener('input', autoCalc);
    $('enF_out').addEventListener('input', autoCalc);

    $('excModalFoot').innerHTML =
      '<button class="btn" id="enModalCancel">取消</button>' +
      '<button class="btn primary" id="enModalSave">保存</button>';
    $('enModalCancel').onclick = () => EXC.closeModal();
    $('enModalSave').onclick = async () => {
      try {
        const payload = {
          workshop: $('enF_ws').value,
          energy_type: $('enF_et').value,
          ym: $('enF_ym').value,
          usage: $('enF_usage').value,
          output_inch: $('enF_out').value,
          unit_consumption: $('enF_unit').value,
          target_dept: $('enF_tdept').value,
          target_company: $('enF_et').value === '电耗' ? $('enF_tcomp').value : null,
          remark: $('enF_remark').value,
        };
        await apiPost('save', payload);
        EXC.closeModal();
        toast('能源记录已保存');
        ST.year = (payload.ym || '').slice(0, 4) || ST.year;
        await reload();
      } catch (e) {
        toast('保存失败：' + e.message, true);
      }
    };
    $('excMask').classList.add('active');
  }

  /* ---------- Excel 导入 ---------- */
  function triggerImport() {
    if (!canEdit()) { toast('无「能源管理」权限，请联系管理员开通', true); return; }
    const inp = $('enFileInput');
    if (!inp) return;
    inp.value = '';
    inp.click();
  }

  async function handleFileUpload(file) {
    if (!file) return;
    const fd = new FormData();
    fd.append('file', file);
    try {
      toast('正在导入能源台账…');
      const r = await fetch('/api/energy/import_xlsx', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'X-APS-Client': '1' },
        body: fd,
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j.ok) throw new Error(j.error || ('导入失败 ' + r.status));

      const sheetLines = (j.sheets || []).map(s =>
        '<li><b>' + esc(s.sheet) + '</b>：解析 ' + s.rows + ' 条月度记录</li>'
      ).join('');
      const warnLines = (j.warnings || []).length
        ? '<div style="margin-top:10px;padding:8px 10px;border-radius:6px;background:var(--orange-soft);font-size:12px">' +
          '<b>数据校验提示：</b><ul style="margin:4px 0 0 16px">' +
          j.warnings.map(w => '<li>' + esc(w) + '</li>').join('') + '</ul></div>'
        : '';

      $('excModalTitle').textContent = '能源台账导入完成';
      $('excModalBody').innerHTML =
        '<div style="font-size:13px;line-height:1.7">' +
          '<p>共导入 <b>' + j.total + '</b> 条记录（新增 <b>' + j.added + '</b> 条，更新 <b>' + j.updated + '</b> 条）：</p>' +
          '<ul style="margin:6px 0 0 18px">' + sheetLines + '</ul>' +
          warnLines +
        '</div>';
      $('excModalFoot').innerHTML = '<button class="btn primary" id="enImpOk">确定</button>';
      $('enImpOk').onclick = () => EXC.closeModal();
      $('excMask').classList.add('active');

      ST.year = '';
      await reload();
    } catch (e) {
      toast('导入失败：' + e.message, true);
    }
  }

  /* ---------- 初始化与事件绑定 ---------- */

  /* ---------- 自挂载侧边栏、主容器与页面切换钩子 ---------- */
  function mountDom() {
    if ($('app-energy')) return;

    const navHtml =
      '<div class="tree-l1" data-page="energy">' +
        '<span class="ni"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg></span>' +
        '<span>能源管理</span><span class="tree-caret">⌄</span>' +
      '</div>' +
      '<div class="tree-l2" data-owner="energy">' +
        '<a class="nav-item" data-energy-view="board"><span class="ni"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><path d="M7 15v-4"/><path d="M12 15V7"/><path d="M17 15v-2"/></svg></span><span>能源看板</span></a>' +
        '<a class="nav-item" data-energy-view="ledger"><span class="ni"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="3" y1="10" x2="21" y2="10"/><line x1="9" y1="10" x2="9" y2="20"/></svg></span><span>能源台账</span></a>' +
      '</div>';

    // 1. 在所有现有侧边栏的“设置”之前插入“能源管理”菜单
    document.querySelectorAll('.side-tree .tree-l1[data-page="rules"]').forEach(ruleEl => {
      if (ruleEl.parentElement && !ruleEl.parentElement.querySelector('.tree-l1[data-page="energy"]')) {
        ruleEl.insertAdjacentHTML('beforebegin', navHtml);
      }
    });

    // 2. 克隆首页侧边栏并构建 #app-energy 工作区
    const homeSidebar = document.querySelector('#app-home .sidebar');
    if (!homeSidebar) return;
    const sbClone = homeSidebar.cloneNode(true);
    const navEl = sbClone.querySelector('.side-tree');
    if (navEl) navEl.id = 'energyNav';
    const footEl = sbClone.querySelector('#homeFootBatch');
    if (footEl) footEl.id = 'energyFootBatch';
    sbClone.querySelectorAll('.tree-l1').forEach(x => x.classList.toggle('active', x.dataset.page === 'energy'));
    sbClone.querySelectorAll('.tree-l2').forEach(x => x.classList.toggle('active', x.dataset.owner === 'energy'));
    sbClone.querySelectorAll('.tree-l2[data-owner="energy"] .nav-item').forEach(x => {
      x.classList.toggle('active', x.dataset.energyView === 'board');
    });

    const appDiv = document.createElement('div');
    appDiv.className = 'app';
    appDiv.id = 'app-energy';
    appDiv.appendChild(sbClone);

    const mainEl = document.createElement('main');
    mainEl.className = 'main';
    mainEl.innerHTML =
      '<div class="topbar">' +
        '<div>' +
          '<h1 id="energyViewTitle">能源管理看板</h1>' +
          '<div class="sub">机管部管车间 · 不锈钢 / 碳钢车间电耗与氩气月度单耗监测</div>' +
        '</div>' +
        '<div class="top-actions">' +
          '<input type="file" id="enFileInput" accept=".xlsx,.xlsm" style="display:none">' +
        '</div>' +
      '</div>' +
      '<section class="view active" id="energy-view-board">' +
        '<div class="en-toolbar">' +
          '<div class="en-toolbar-left">' +
            '<select id="enYearSel" class="en-select" title="选择年度"></select>' +
            '<div class="en-seg" id="enWsSeg">' +
              '<button type="button" class="en-seg-btn active" data-ws="all">全部车间</button>' +
              '<button type="button" class="en-seg-btn" data-ws="不锈钢车间">不锈钢车间</button>' +
              '<button type="button" class="en-seg-btn" data-ws="碳钢车间">碳钢车间</button>' +
            '</div>' +
          '</div>' +
          '<div class="en-toolbar-right">' +
            '<button type="button" class="btn primary" id="enBtnImport">导入Excel台账</button>' +
            '<button type="button" class="btn" id="enBtnTemplate">下载导入模板</button>' +
            '<button type="button" class="btn" id="enBtnExport">导出台账</button>' +
            '<button type="button" class="btn" id="enBtnRefresh">刷新</button>' +
          '</div>' +
        '</div>' +
        '<div class="en-warn-banner" id="enWarnBanner" style="display:none"></div>' +
        '<div class="en-kpi-grid" id="enKpiGrid"></div>' +
        '<div class="en-charts-grid" id="enChartsGrid"></div>' +
        '<div class="en-panel">' +
          '<div class="en-panel-head">' +
            '<div class="en-panel-title">月度单耗达标矩阵（点击单元格可直接编辑）</div>' +
            '<div class="en-legend">' +
              '<span class="en-legend-item"><span class="en-leg-swatch" style="background:var(--green-soft);border:1px solid var(--green)"></span>达标</span>' +
              '<span class="en-legend-item"><span class="en-leg-swatch" style="background:var(--orange-soft);border:1px solid var(--orange)"></span>超部门目标</span>' +
              '<span class="en-legend-item"><span class="en-leg-swatch" style="background:var(--red-soft);border:1px solid var(--red)"></span>超公司目标 / 超标</span>' +
              '<span class="en-legend-item"><span class="en-leg-swatch" style="background:var(--surface-2);border:1px solid var(--line)"></span>待填报</span>' +
            '</div>' +
          '</div>' +
          '<div class="en-matrix-wrap" id="enMatrixWrap"></div>' +
        '</div>' +
      '</section>' +
      '<section class="view" id="energy-view-ledger">' +
        '<div class="en-toolbar">' +
          '<div class="en-toolbar-left">' +
            '<select id="enYearSelLedger" class="en-select" title="选择年度"></select>' +
            '<div class="en-tabs" id="enSheetTabs" style="margin-bottom:0"></div>' +
          '</div>' +
          '<div class="en-toolbar-right">' +
            '<button type="button" class="btn primary" id="enBtnNew">+ 新增记录</button>' +
            '<button type="button" class="btn" id="enBtnImportLedger">导入Excel台账</button>' +
            '<button type="button" class="btn" id="enBtnTemplateLedger">下载导入模板</button>' +
            '<button type="button" class="btn" id="enBtnExportLedger">导出Excel</button>' +
            '<button type="button" class="btn" id="enBtnRefreshLedger">刷新</button>' +
          '</div>' +
        '</div>' +
        '<div class="en-table-wrap" id="enLedgerWrap"></div>' +
      '</section>';

    appDiv.appendChild(mainEl);
    const mask = $('excMask');
    if (mask && mask.parentNode) mask.parentNode.insertBefore(appDiv, mask);
    else document.body.appendChild(appDiv);

    // 3. 绑定新克隆侧边栏内的一级/二级菜单点击
    sbClone.querySelectorAll('.tree-l1').forEach(a => {
      a.addEventListener('click', () => {
        if (window.EXC && window.EXC.switchPage) window.EXC.switchPage(a.dataset.page);
      });
    });
    sbClone.querySelectorAll('.tree-l2[data-owner="plan"] .nav-item').forEach(a => {
      a.addEventListener('click', () => {
        if (window.EXC) window.EXC.switchPage('plan');
        if (window.PLAN) window.PLAN.switchView(a.dataset.planView);
      });
    });
    sbClone.querySelectorAll('.tree-l2[data-owner="exception"] .nav-item').forEach(a => {
      a.addEventListener('click', () => {
        if (window.EXC) { window.EXC.switchPage('exception'); window.EXC.switchExcView(a.dataset.excView); }
      });
    });
    sbClone.querySelectorAll('.tree-l2[data-owner="cutting"] .nav-item').forEach(a => {
      a.addEventListener('click', () => {
        if (window.EXC) window.EXC.switchPage('cutting');
        if (typeof window.switchView === 'function') window.switchView(a.dataset.view);
      });
    });
    // 为已有侧边栏新增的“能源管理”一级菜单绑定点击
    document.querySelectorAll('.tree-l1[data-page="energy"]').forEach(a => {
      if (!a._enBound) {
        a._enBound = true;
        a.addEventListener('click', () => {
          if (window.EXC && window.EXC.switchPage) window.EXC.switchPage('energy');
        });
      }
    });
  }

  function wireSwitchPage() {
    if (!window.EXC || typeof window.EXC.switchPage !== 'function' || window.EXC._energyWired) return;
    window.EXC._energyWired = true;
    const orig = window.EXC.switchPage;
    window.EXC.switchPage = function (page) {
      orig(page);
      const el = $('app-energy');
      if (el) el.classList.toggle('active', page === 'energy');
      if (page === 'energy') init();
    };
  }

  function bindOnce() {
    mountDom();
    wireSwitchPage();
    if (ST.inited) return;
    ST.inited = true;

    document.querySelectorAll('.tree-l2[data-owner="energy"] .nav-item').forEach(a => {
      a.addEventListener('click', () => {
        if (typeof EXC !== 'undefined' && EXC.switchPage) EXC.switchPage('energy');
        switchView(a.dataset.energyView);
      });
    });

    const on = (id, fn) => { const el = $(id); if (el) el.addEventListener('click', fn); };
    on('enBtnImport', triggerImport);
    on('enBtnImportLedger', triggerImport);
    on('enBtnNew', () => openEditModal(null));
    on('enBtnRefresh', reload);
    on('enBtnRefreshLedger', reload);

    const dl = (path, name) => { const a = document.createElement('a'); a.href = '/api/energy/' + path; a.download = name; a.click(); };
    on('enBtnTemplate', () => dl('template', '机管部管车间能源单耗台账_模板.xlsx'));
    on('enBtnTemplateLedger', () => dl('template', '机管部管车间能源单耗台账_模板.xlsx'));
    on('enBtnExport', () => dl('export' + (ST.year ? '?year=' + encodeURIComponent(ST.year) : ''), '机管部管车间能源单耗台账.xlsx'));
    on('enBtnExportLedger', () => dl('export' + (ST.year ? '?year=' + encodeURIComponent(ST.year) : ''), '机管部管车间能源单耗台账.xlsx'));

    ['enYearSel', 'enYearSelLedger'].forEach(id => {
      const el = $(id);
      if (el) el.addEventListener('change', () => { ST.year = el.value; reload(); });
    });

    const wsSeg = $('enWsSeg');
    if (wsSeg) {
      wsSeg.querySelectorAll('.en-seg-btn').forEach(btn => {
        btn.addEventListener('click', () => {
          ST.workshop = btn.dataset.ws || 'all';
          wsSeg.querySelectorAll('.en-seg-btn').forEach(b => b.classList.toggle('active', b === btn));
          reload();
        });
      });
    }

    const inp = $('enFileInput');
    if (inp) {
      inp.addEventListener('change', () => {
        if (inp.files && inp.files[0]) handleFileUpload(inp.files[0]);
      });
    }
  }

  function init() {
    bindOnce();
    applyPerm();
    reload();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bindOnce);
  } else {
    bindOnce();
  }
  window.addEventListener('load', () => { bindOnce(); applyPerm(); });

  return { init, switchView, applyPerm, reload, openEditModal };
})();
