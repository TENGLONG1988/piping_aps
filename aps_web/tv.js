(function () {
  'use strict';

  const params = new URLSearchParams(location.search);
  const KIOSK = params.get('kiosk') === '1';
  if (KIOSK) document.body.classList.add('kiosk-mode');

  const INTERVAL_SEC = Math.max(8, Math.min(120, parseInt(params.get('interval') || '15', 10) || 15));
  const POLL_MS = 30000;

  const ST = {
    page: params.get('page') === '2' ? 2 : 1,
    project: (params.get('project') || '').trim(),
    autoPlay: params.get('autoplay') !== '0',
    countdown: INTERVAL_SEC,
    overview: null,
    prioBoard: null,
    lastSync: null,
    syncState: 'loading', // loading | ok | warn | err
    errorMsg: '',
  };

  let tickTimer = null;
  let pollTimer = null;
  let burnInStep = 0;

  const $ = id => document.getElementById(id);

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function statusClass(pct) {
    if (pct >= 90) return 'ok';
    if (pct >= 80) return 'warn';
    return 'danger';
  }

  function colorForStatus(cls) {
    if (cls === 'ok') return '#34D399';
    if (cls === 'warn') return '#FBBF24';
    if (cls === 'danger') return '#FCA5A5';
    return '#94A3B8';
  }

  function fmtEngPair(done, total, unit) {
    if (unit === 'kg') {
      const useTon = total >= 1000 || done >= 1000;
      if (useTon) {
        return { d: (done / 1000).toFixed(1), t: (total / 1000).toFixed(1), u: 't' };
      }
      return { d: Math.round(done).toString(), t: Math.round(total).toString(), u: 'kg' };
    }
    if (unit === 't') {
      return { d: Number(done || 0).toFixed(1), t: Number(total || 0).toFixed(1), u: 't' };
    }
    return { d: Math.round(done || 0).toString(), t: Math.round(total || 0).toString(), u: unit || 'DI' };
  }

  function weekdayLabel(isoDate) {
    if (!isoDate) return '';
    const d = new Date(isoDate + 'T00:00:00');
    if (isNaN(d.getTime())) return '';
    const ws = ['日', '一', '二', '三', '四', '五', '六'];
    return ws[d.getDay()];
  }

  function shortDate(isoDate) {
    return (isoDate || '').length >= 10 ? isoDate.slice(5) : (isoDate || '');
  }

  async function fetchJson(url) {
    const resp = await fetch(url, { credentials: 'same-origin', cache: 'no-store' });
    if (resp.status === 401) {
      const err = new Error('AUTH_REQUIRED');
      err.code = 401;
      throw err;
    }
    if (!resp.ok) {
      throw new Error('HTTP ' + resp.status);
    }
    return resp.json();
  }

  async function loadData() {
    try {
      const ovUrl = '/api/home/overview' + (ST.project ? ('?project=' + encodeURIComponent(ST.project)) : '');
      const [ov, pb] = await Promise.all([
        fetchJson(ovUrl),
        fetchJson('/api/plan/weekly_priority_board').catch(() => null),
      ]);
      if (!ov || ov.ok === false) {
        throw new Error((ov && ov.error) || '接口返回异常');
      }
      ST.overview = ov;
      ST.prioBoard = (pb && pb.ok !== false) ? pb : null;
      ST.lastSync = new Date();
      ST.syncState = 'ok';
      ST.errorMsg = '';
      syncProjectDropdown();
      renderAll();
    } catch (e) {
      if (e && e.code === 401) {
        ST.syncState = 'err';
        ST.errorMsg = '当前系统开启了登录校验，请先在主站登录后再打开车间大屏。';
      } else {
        ST.syncState = ST.overview ? 'warn' : 'err';
        ST.errorMsg = '实时同步受阻（' + (e && e.message ? e.message : '网络异常') + '），将自动重试。';
      }
      renderBanner();
      updateClockAndSync();
    }
  }

  function syncProjectDropdown() {
    const sel = $('tvProjSelect');
    if (!sel || !ST.overview) return;
    const projs = (ST.overview.meta && ST.overview.meta.projects) || [];
    const cur = ST.project;
    let html = '<option value="">全部项目（全厂视图）</option>';
    projs.forEach(p => {
      const lbl = p.project_no + '（' + (p.project_type || '海工') + ' · ' + (p.unit || 'DI') + '）';
      html += '<option value="' + esc(p.project_no) + '"' + (cur === p.project_no ? ' selected' : '') + '>' + esc(lbl) + '</option>';
    });
    sel.innerHTML = html;
    if (cur && !projs.some(p => p.project_no === cur)) {
      ST.project = '';
      sel.value = '';
    }
  }

  function renderBanner() {
    const el = $('tvBanner');
    if (!el) return;
    if (!ST.errorMsg) {
      el.hidden = true;
      el.innerHTML = '';
      return;
    }
    el.hidden = false;
    el.innerHTML =
      '<span>⚠ ' + esc(ST.errorMsg) + '</span>' +
      '<a href="/">前往登录 / 返回主站 →</a>';
  }

  function renderHeaderMeta() {
    if (!ST.overview) return;
    const meta = ST.overview.meta || {};
    const batchTxt = meta.active_batch_name || meta.active_batch || '暂无活跃下料批次';
    $('tvBatchTag').textContent = '活跃批次：' + batchTxt;
    if (meta.cycle_start && meta.cycle_end) {
      $('tvCycleTag').textContent = '滚动周期 ' + shortDate(meta.cycle_start) + '(五) ~ ' + shortDate(meta.cycle_end) + '(四)';
    }
    if (meta.audit_schedule) {
      $('tvAuditTag').textContent = '考核节点：' + meta.audit_schedule;
    }
  }

  function renderKPIs() {
    const el = $('tvKpiStrip');
    if (!el || !ST.overview) return;

    const kpi = (ST.overview.exec && ST.overview.exec.kpi) || {};
    const alerts = (ST.overview.mid && ST.overview.mid.alerts) || {};
    const healthList = (ST.overview.exec && ST.overview.exec.project_health) || [];
    const activeProjObj = ST.project ? healthList.find(p => p.project_no === ST.project) : null;

    const planDone = activeProjObj ? activeProjObj.qty_done : (kpi.week_plan_done || 0);
    const planTotal = activeProjObj ? activeProjObj.qty_total : (kpi.week_plan_total || 0);
    const planRate = activeProjObj
      ? Number(activeProjObj.qty_rate || 0)
      : Number(kpi.week_plan_rate || 0);
    const planCls = planTotal === 0 ? 'info' : statusClass(planRate);

    let engFoot = '目标线 90%';
    if (activeProjObj) {
      const ep = fmtEngPair(activeProjObj.eng_done, activeProjObj.eng_total, activeProjObj.unit);
      engFoot = '工程量：' + ep.d + ' / ' + ep.t + ' ' + ep.u;
    } else {
      let diDone = 0, diTot = 0, tDone = 0, tTot = 0;
      healthList.forEach(p => {
        if (p.project_type === '商船') { tDone += Number(p.eng_done || 0); tTot += Number(p.eng_total || 0); }
        else { diDone += Number(p.eng_done || 0); diTot += Number(p.eng_total || 0); }
      });
      const parts = [];
      if (diTot > 0) parts.push(Math.round(diDone) + '/' + Math.round(diTot) + ' DI');
      if (tTot > 0) parts.push(tDone.toFixed(1) + '/' + tTot.toFixed(1) + ' t');
      if (parts.length) engFoot = '工程量：' + parts.join(' · ');
    }

    const rRed = kpi.risk_red || 0;
    const rAmb = kpi.risk_amber || 0;
    const rGrn = kpi.risk_green || 0;
    const healthCls = rRed > 0 ? 'danger' : (rAmb > 0 ? 'warn' : 'ok');

    const overdueCnt = activeProjObj ? (activeProjObj.overdue_exc || 0) : (kpi.overdue_exc_total || 0);
    const openCnt = activeProjObj ? (activeProjObj.open_exc || 0) : (kpi.open_exc_total || 0);
    const excCls = overdueCnt >= 3 ? 'danger' : (overdueCnt >= 1 ? 'warn' : 'ok');
    const topBlocker = (kpi.overdue_exc_top && kpi.overdue_exc_top[0])
      ? ('头号卡点：' + kpi.overdue_exc_top[0].cat1 + ' (' + kpi.overdue_exc_top[0].count + ')')
      : '当前无逾期阻塞项';

    const cutPct = Number(kpi.cutting_progress_pct || 0);
    const cutTotal = kpi.cutting_total_cuts || 0;
    const cutDone = kpi.cutting_done_cuts || 0;
    const cutCls = cutTotal === 0 ? 'info' : statusClass(cutPct);

    const hasCritical = rRed >= 2 || overdueCnt >= 5;
    $('tvRoot').classList.toggle('alert-critical', hasCritical);

    el.innerHTML =
      '<div class="kpi-card ' + planCls + '">' +
        '<div class="kpi-top">' +
          '<span class="kpi-label">本周期计划达成率（' + esc(ST.project || '全厂') + '）</span>' +
          '<span class="kpi-tag ' + planCls + '">' + (planTotal === 0 ? '暂无计划' : planCls === 'ok' ? '达标 ≥90%' : planCls === 'warn' ? '关注 80-89%' : '落后 <80%') + '</span>' +
        '</div>' +
        '<div class="kpi-main">' +
          '<span class="kpi-val" style="color:' + colorForStatus(planCls) + '">' + planRate.toFixed(1) + '%</span>' +
          '<span class="kpi-sub-val">' + planDone + ' / ' + planTotal + ' 根</span>' +
        '</div>' +
        '<div class="kpi-bar"><div class="kpi-bar-fill" style="width:' + Math.min(100, planRate) + '%;background:' + colorForStatus(planCls) + '"></div></div>' +
        '<div class="kpi-foot"><span>' + esc(engFoot) + '</span><span>目标线 90%</span></div>' +
      '</div>' +

      '<div class="kpi-card ' + healthCls + (rRed > 0 ? ' danger-glow' : '') + '">' +
        '<div class="kpi-top">' +
          '<span class="kpi-label">项目交付健康度（红 / 黄 / 绿）</span>' +
          '<span class="kpi-tag ' + healthCls + '">' + rRed + ' 红 ' + rAmb + ' 黄 ' + rGrn + ' 绿</span>' +
        '</div>' +
        '<div class="kpi-main">' +
          '<span class="kpi-val" style="color:#FCA5A5">' + rRed + '</span>' +
          '<span class="kpi-sub-val" style="color:#FBBF24;font-size:22px;">/ ' + rAmb + '</span>' +
          '<span class="kpi-sub-val" style="color:#34D399;font-size:22px;">/ ' + rGrn + '</span>' +
        '</div>' +
        '<div class="kpi-bar" style="display:flex;gap:3px;background:transparent;">' +
          (rRed > 0 ? '<div style="flex:' + rRed + ';background:var(--danger);border-radius:999px;"></div>' : '') +
          (rAmb > 0 ? '<div style="flex:' + rAmb + ';background:var(--warn);border-radius:999px;"></div>' : '') +
          (rGrn > 0 ? '<div style="flex:' + rGrn + ';background:var(--ok);border-radius:999px;"></div>' : '') +
          (rRed + rAmb + rGrn === 0 ? '<div style="flex:1;background:rgba(148,163,184,0.2);border-radius:999px;"></div>' : '') +
        '</div>' +
        '<div class="kpi-foot"><span>' + esc(kpi.risk_top_note || '全厂合规项目受控') + '</span><span>' + healthList.length + ' 个合规项目</span></div>' +
      '</div>' +

      '<div class="kpi-card ' + excCls + (overdueCnt >= 3 ? ' danger-glow' : '') + '">' +
        '<div class="kpi-top">' +
          '<span class="kpi-label">逾期未闭环异常 / 总未闭环</span>' +
          '<span class="kpi-tag ' + excCls + '">' + (overdueCnt >= 3 ? '红灯 ≥3 项' : overdueCnt >= 1 ? '待清零' : '零逾期') + '</span>' +
        '</div>' +
        '<div class="kpi-main">' +
          '<span class="kpi-val" style="color:' + colorForStatus(excCls) + '">' + overdueCnt + '</span>' +
          '<span class="kpi-sub-val">/ ' + openCnt + ' 项未闭环</span>' +
        '</div>' +
        '<div class="kpi-bar"><div class="kpi-bar-fill" style="width:' + Math.min(100, openCnt ? (overdueCnt / openCnt * 100) : 0) + '%;background:var(--danger)"></div></div>' +
        '<div class="kpi-foot"><span>' + esc(topBlocker) + '</span><span>周计划缺报 ' + (alerts.weekly_missing || 0) + '</span></div>' +
      '</div>' +

      '<div class="kpi-card ' + cutCls + '">' +
        '<div class="kpi-top">' +
          '<span class="kpi-label">下料产线进度</span>' +
          '<span class="kpi-tag info">' + (kpi.cutting_devices_count || 0) + ' 台设备</span>' +
        '</div>' +
        '<div class="kpi-main">' +
          '<span class="kpi-val" style="color:' + colorForStatus(cutCls) + '">' + cutPct.toFixed(1) + '%</span>' +
          '<span class="kpi-sub-val">' + cutDone + ' / ' + cutTotal + ' 刀</span>' +
        '</div>' +
        '<div class="kpi-bar"><div class="kpi-bar-fill" style="width:' + Math.min(100, cutPct) + '%;background:var(--info)"></div></div>' +
        '<div class="kpi-foot"><span>平均设备负荷 ' + Number(kpi.cutting_load_pct || 0).toFixed(1) + '%</span><span>未报工 ' + (alerts.cutting_unreported || 0) + ' 刀</span></div>' +
      '</div>';
  }

  function buildPriorityMatrixHTML() {
    const today = (ST.overview && ST.overview.meta && ST.overview.meta.today) || '';
    const projs = (ST.overview && ST.overview.meta && ST.overview.meta.projects) || [];
    const ptypeMap = {};
    projs.forEach(p => { ptypeMap[p.project_no] = p.project_type || '海工'; });

    const pb = ST.prioBoard;
    const allItems = (pb && Array.isArray(pb.items)) ? pb.items : [];
    const shown = ST.project ? allItems.filter(it => (it.project_no || '').trim() === ST.project) : allItems;

    // If high-priority items exist, compute dual-metric matrix (exact parity with aps_web/plan.js)
    if (shown.length > 0 && pb && pb.daily_matrix) {
      const isShip = ST.project ? (ptypeMap[ST.project] === '商船') : false;
      const unit = isShip ? 'kg' : 'DI';
      const typeLabel = ST.project
        ? (isShip ? (ST.project + ' · 商船 · 数量 + 重量') : (ST.project + ' · 海工 · 数量 + 寸径 (DI)'))
        : '高优先级 · 数量 + 寸径 (DI)';

      let dates = (pb.daily_matrix.dates || []).slice();
      if (ST.project && pb.daily_matrix.mode === 'recent') {
        const dSet = new Set();
        shown.forEach(it => (it.day_entries || []).forEach(e => { if (e.plan_date) dSet.add(e.plan_date); }));
        if (dSet.size > 0) dates = Array.from(dSet).sort().slice(-7);
      } else {
        dates = dates.slice(-7);
      }

      const supMap = {};
      shown.forEach(it => {
        const sup = (it.supervisor || '').trim() || '未指派';
        if (!supMap[sup]) supMap[sup] = { sup, byDate: {}, done: 0, total: 0, eDone: 0, eTot: 0 };
        const eng = isShip ? Number(it.weight_kg || 0) : Number(it.prefab_inch || 0);
        const entries = it.day_entries || [];
        entries.forEach(e => {
          const d = e.plan_date;
          if (!d || (dates.length && !dates.includes(d))) return;
          if (!supMap[sup].byDate[d]) supMap[sup].byDate[d] = { done: 0, total: 0, eDone: 0, eTot: 0 };
          const c = supMap[sup].byDate[d];
          c.total += 1;
          c.eTot += eng;
          if (e.done) { c.done += 1; c.eDone += eng; }
        });
      });

      const rows = Object.values(supMap).map(r => {
        dates.forEach(d => {
          const c = r.byDate[d];
          if (c) {
            r.done += c.done; r.total += c.total;
            r.eDone += c.eDone; r.eTot += c.eTot;
          }
        });
        return r;
      }).filter(r => r.total > 0).sort((a, b) => b.total - a.total);

      if (rows.length > 0 && dates.length > 0) {
        return renderMatrixTable('各主管高优先级日计划完成矩阵', typeLabel, dates, rows, unit, today);
      }
    }

    // Fallback to mid.matrix from /api/home/overview so TV is never blank
    const mm = ST.overview && ST.overview.mid && ST.overview.mid.matrix;
    if (mm && mm.dates && mm.dates.length && mm.supervisors && mm.supervisors.length) {
      const dates = mm.dates.slice(-7);
      const unit = mm.unit || 'DI';
      const typeLabel = mm.selected_project
        ? (mm.selected_project + ' · ' + (mm.project_type || '海工') + ' · 数量 + ' + unit)
        : '全量日计划 · 数量达成矩阵';
      const rows = mm.supervisors.map(sup => {
        const r = { sup, byDate: {}, done: 0, total: 0, eDone: 0, eTot: 0 };
        dates.forEach(d => {
          const cell = mm.cells && mm.cells[sup] && mm.cells[sup][d];
          if (cell && cell.total > 0) {
            const c = {
              done: cell.done || 0,
              total: cell.total || 0,
              eDone: Number(cell.eng_done || 0),
              eTot: Number(cell.eng_total || 0),
            };
            r.byDate[d] = c;
            r.done += c.done; r.total += c.total;
            r.eDone += c.eDone; r.eTot += c.eTot;
          }
        });
        return r;
      }).filter(r => r.total > 0);
      if (rows.length > 0) {
        return renderMatrixTable('各主管日计划完成矩阵', typeLabel, dates, rows, unit, today);
      }
    }

    return (
      '<div class="panel-head">' +
        '<div class="panel-title"><span class="panel-dot"></span>各主管高优先级日计划完成矩阵</div>' +
        '<span class="panel-meta">暂无排产数据</span>' +
      '</div>' +
      '<div class="tv-empty">当前筛选条件下暂无已分解的高优先级日计划记录。</div>'
    );
  }

  function renderMatrixTable(title, typeLabel, dates, rows, unit, today) {
    const colTotals = dates.map(() => ({ done: 0, total: 0, eDone: 0, eTot: 0 }));
    const grand = { done: 0, total: 0, eDone: 0, eTot: 0 };
    const showEng = rows.some(r => r.eTot > 0);

    const bodyHTML = rows.slice(0, 8).map(r => {
      const tds = dates.map((d, idx) => {
        const c = r.byDate[d];
        if (!c || c.total === 0) return '<td class="dm-cell empty">—</td>';
        colTotals[idx].done += c.done; colTotals[idx].total += c.total;
        colTotals[idx].eDone += c.eDone; colTotals[idx].eTot += c.eTot;
        grand.done += c.done; grand.total += c.total;
        grand.eDone += c.eDone; grand.eTot += c.eTot;

        const pct = Math.round((c.done / c.total) * 100);
        const isFutureZero = today && d > today && c.done === 0;
        if (isFutureZero) {
          const ep = fmtEngPair(c.eDone, c.eTot, unit);
          return '<td class="dm-cell empty" style="border:1px dashed rgba(148,163,184,0.22);">' +
            '<div style="font-size:12px;color:#94A3B8;">待排 ' + c.total + ' 根</div>' +
            (showEng ? '<div style="font-size:11px;color:#64748B;margin-top:2px;">' + ep.t + ' ' + ep.u + '</div>' : '') +
          '</td>';
        }
        const cls = statusClass(pct);
        const ep = fmtEngPair(c.eDone, c.eTot, unit);
        const barPct = (showEng && c.eTot > 0) ? Math.round((c.eDone / c.eTot) * 100) : pct;
        return '<td class="dm-cell ' + cls + '">' +
          '<div class="dm-top"><span class="dm-qty">' + c.done + '/' + c.total + '</span><span class="dm-pct">' + pct + '%</span></div>' +
          (showEng ? '<div class="dm-eng"><span>' + ep.d + '/' + ep.t + '</span><span>' + ep.u + '</span></div>' : '') +
          '<div class="dm-mini-bar"><div class="dm-mini-fill" style="width:' + Math.min(100, barPct) + '%"></div></div>' +
        '</td>';
      }).join('');

      const rPct = r.total ? Math.round((r.done / r.total) * 100) : 0;
      const rCls = statusClass(rPct);
      const rEp = fmtEngPair(r.eDone, r.eTot, unit);
      return '<tr>' +
        '<td class="sup-name">' + esc(r.sup) + '</td>' +
        tds +
        '<td class="dm-sum-cell">' +
          '<div class="dm-top"><span class="dm-qty">' + r.done + '/' + r.total + '</span><span class="dm-pct" style="color:' + colorForStatus(rCls) + '">' + rPct + '%</span></div>' +
          (showEng ? '<div class="dm-eng"><span>' + rEp.d + '/' + rEp.t + '</span><span>' + rEp.u + '</span></div>' : '') +
        '</td>' +
      '</tr>';
    }).join('');

    const footCells = colTotals.map((ct, idx) => {
      const pct = ct.total ? Math.round((ct.done / ct.total) * 100) : 0;
      const cls = (today && dates[idx] > today && ct.done === 0) ? 'info' : statusClass(pct);
      const ep = fmtEngPair(ct.eDone, ct.eTot, unit);
      return '<td>' +
        '<div class="dm-top"><span class="dm-qty">' + ct.done + '/' + ct.total + '</span><span class="dm-pct" style="color:' + colorForStatus(cls) + '">' + pct + '%</span></div>' +
        (showEng ? '<div class="dm-eng"><span>' + ep.d + '/' + ep.t + '</span><span>' + ep.u + '</span></div>' : '') +
      '</td>';
    }).join('');

    const gPct = grand.total ? Math.round((grand.done / grand.total) * 100) : 0;
    const gCls = statusClass(gPct);
    const gEp = fmtEngPair(grand.eDone, grand.eTot, unit);

    return (
      '<div class="panel-head">' +
        '<div class="panel-title"><span class="panel-dot"></span>' + esc(title) + '</div>' +
        '<span class="eng-pill">' + esc(typeLabel) + '</span>' +
      '</div>' +
      '<div class="matrix-wrap">' +
        '<table class="tv-matrix">' +
          '<thead><tr>' +
            '<th class="sup-col">责任主管</th>' +
            dates.map(d => {
              const isToday = today && d === today;
              return '<th class="' + (isToday ? 'today-col' : '') + '">' + esc(shortDate(d)) + '(' + weekdayLabel(d) + ')' + (isToday ? '·今' : '') + '</th>';
            }).join('') +
            '<th class="sum-col">周期合计</th>' +
          '</tr></thead>' +
          '<tbody>' + bodyHTML + '</tbody>' +
          '<tfoot><tr>' +
            '<td style="text-align:left;padding-left:10px;font-weight:800;font-size:13px;color:#E2E8F0;">全班组汇总</td>' +
            footCells +
            '<td>' +
              '<div class="dm-top"><span class="dm-qty">' + grand.done + '/' + grand.total + '</span><span class="dm-pct" style="color:' + colorForStatus(gCls) + '">' + gPct + '%</span></div>' +
              (showEng ? '<div class="dm-eng"><span>' + gEp.d + '/' + gEp.t + '</span><span>' + gEp.u + '</span></div>' : '') +
            '</td>' +
          '</tr></tfoot>' +
        '</table>' +
      '</div>' +
      '<div class="matrix-legend">' +
        '<div class="legend-items">' +
          '<span class="lg-item"><span class="lg-swatch" style="background:var(--ok)"></span>≥90% 达标</span>' +
          '<span class="lg-item"><span class="lg-swatch" style="background:var(--warn)"></span>80–89% 关注</span>' +
          '<span class="lg-item"><span class="lg-swatch" style="background:var(--danger)"></span>&lt;80% 滞后</span>' +
        '</div>' +
        '<span class="mono" style="font-size:11.5px;">上行：完成/计划根数' + (showEng ? ' · 下行：完成/计划工程量' : '') + '</span>' +
      '</div>'
    );
  }

  function buildTrendSVG(trend) {
    const list = (trend || []).filter(t => t && t.date);
    if (!list.length) return '<div class="tv-empty">暂无近 14 天趋势数据</div>';

    const w = 640, h = 220, padL = 40, padR = 16, padT = 22, padB = 30;
    const innerW = w - padL - padR;
    const innerH = h - padT - padB;
    const minY = 0, maxY = 100;

    const pts = list.map((item, i) => {
      const rate = item.qty_rate == null ? 0 : Number(item.qty_rate);
      const x = padL + (list.length > 1 ? (i / (list.length - 1)) * innerW : innerW / 2);
      const y = padT + ((maxY - Math.max(0, Math.min(100, rate))) / (maxY - minY)) * innerH;
      return { date: shortDate(item.date), rate, hasData: item.qty_rate != null, x, y };
    });

    const y90 = padT + ((maxY - 90) / (maxY - minY)) * innerH;
    const y80 = padT + ((maxY - 80) / (maxY - minY)) * innerH;
    const validPts = pts.filter(p => p.hasData);
    const linePath = validPts.map((p, i) => (i === 0 ? 'M' : 'L') + p.x.toFixed(1) + ',' + p.y.toFixed(1)).join(' ');
    const areaPath = validPts.length
      ? (linePath + ' L' + validPts[validPts.length - 1].x.toFixed(1) + ',' + (padT + innerH).toFixed(1) + ' L' + validPts[0].x.toFixed(1) + ',' + (padT + innerH).toFixed(1) + ' Z')
      : '';

    return (
      '<svg viewBox="0 0 ' + w + ' ' + h + '" style="width:100%;height:auto;display:block;">' +
        '<defs><linearGradient id="tvTrendGrad" x1="0" y1="0" x2="0" y2="1">' +
          '<stop offset="0%" stop-color="#38BDF8" stop-opacity="0.35" />' +
          '<stop offset="100%" stop-color="#38BDF8" stop-opacity="0.02" />' +
        '</linearGradient></defs>' +
        '<line x1="' + padL + '" y1="' + y90 + '" x2="' + (w - padR) + '" y2="' + y90 + '" stroke="#10B981" stroke-dasharray="5,4" stroke-width="1.2" opacity="0.7" />' +
        '<text x="' + (w - padR - 4) + '" y="' + (y90 - 5) + '" text-anchor="end" fill="#34D399" font-size="11" font-family="monospace">90% 达标线</text>' +
        '<line x1="' + padL + '" y1="' + y80 + '" x2="' + (w - padR) + '" y2="' + y80 + '" stroke="#F59E0B" stroke-dasharray="4,4" stroke-width="1.2" opacity="0.6" />' +
        '<text x="' + (w - padR - 4) + '" y="' + (y80 - 5) + '" text-anchor="end" fill="#FBBF24" font-size="11" font-family="monospace">80% 红线</text>' +
        [0, 50, 80, 100].map(v => {
          const y = padT + ((maxY - v) / (maxY - minY)) * innerH;
          return '<text x="' + (padL - 8) + '" y="' + (y + 4) + '" text-anchor="end" fill="#64748B" font-size="11" font-family="monospace">' + v + '%</text>';
        }).join('') +
        (areaPath ? '<path d="' + areaPath + '" fill="url(#tvTrendGrad)" />' : '') +
        (linePath ? '<path d="' + linePath + '" fill="none" stroke="#38BDF8" stroke-width="2.6" stroke-linejoin="round" />' : '') +
        pts.map((p, idx) => {
          const col = !p.hasData ? '#475569' : (p.rate >= 90 ? '#10B981' : p.rate >= 80 ? '#38BDF8' : '#EF4444');
          const showLbl = idx % 2 === 0 || idx === pts.length - 1;
          return (p.hasData ? '<circle cx="' + p.x.toFixed(1) + '" cy="' + p.y.toFixed(1) + '" r="' + (idx === pts.length - 1 ? 5 : 3.5) + '" fill="' + col + '" stroke="#0B1120" stroke-width="1.5" />' : '') +
            (showLbl ? '<text x="' + p.x.toFixed(1) + '" y="' + (h - 8) + '" text-anchor="middle" fill="#94A3B8" font-size="10.5" font-family="monospace">' + esc(p.date) + '</text>' : '') +
            (p.hasData && idx === pts.length - 1 ? '<text x="' + (p.x - 6).toFixed(1) + '" y="' + Math.max(14, p.y - 10).toFixed(1) + '" text-anchor="end" fill="#F8FAFC" font-size="12" font-weight="700" font-family="monospace">' + p.rate.toFixed(1) + '%</text>' : '');
        }).join('') +
      '</svg>'
    );
  }

  function renderMain() {
    const main = $('tvMain');
    if (!main || !ST.overview) return;

    const healthList = (ST.overview.exec && ST.overview.exec.project_health) || [];
    const devices = (ST.overview.mid && ST.overview.mid.cutting && ST.overview.mid.cutting.devices) || [];
    const blockers = (ST.overview.exec && ST.overview.exec.overdue_blockers) || [];

    if (ST.page === 1) {
      main.className = 'tv-main';

      const projHTML = healthList.length
        ? healthList.slice(0, 6).map(p => {
            const risk = p.risk_level || 'green';
            const riskTxt = risk === 'red' ? '红灯预警' : risk === 'amber' ? '黄灯关注' : '绿灯受控';
            const ep = fmtEngPair(p.eng_done, p.eng_total, p.unit);
            const sel = ST.project === p.project_no ? ' selected' : '';
            return '<div class="proj-card ' + risk + sel + '" data-proj="' + esc(p.project_no) + '">' +
              '<div class="proj-row1">' +
                '<div class="proj-code">' + esc(p.project_no) +
                  '<span class="ptype-badge' + (p.project_type === '商船' ? ' ship' : '') + '">' + esc(p.project_type || '海工') + '</span>' +
                '</div>' +
                '<span class="risk-pill ' + risk + '">' + riskTxt + '</span>' +
              '</div>' +
              '<div class="proj-metrics">' +
                '<div class="pm-box"><div class="pm-k">计划达成</div><div class="pm-v">' + Number(p.qty_rate || 0).toFixed(1) + '% <span style="font-size:11px;color:#94A3B8;">(' + p.qty_done + '/' + p.qty_total + ')</span></div></div>' +
                '<div class="pm-box"><div class="pm-k">' + (p.project_type === '商船' ? '吨位进度' : '寸径进度') + '</div><div class="pm-v">' + ep.d + '/' + ep.t + ' ' + ep.u + '</div></div>' +
              '</div>' +
              '<div class="proj-alerts"><span>逾期异常 <strong class="mono" style="color:' + (p.overdue_exc > 0 ? '#FCA5A5' : '#34D399') + '">' + (p.overdue_exc || 0) + '</strong> · 缺报 <strong class="mono">' + (p.missing_weekly || 0) + '</strong></span></div>' +
            '</div>';
          }).join('')
        : '<div class="tv-empty">暂无合规项目数据</div>';

      const devHTML = devices.length
        ? devices.slice(0, 5).map(d => {
            const st = d.status === 'overload' ? 'over' : d.status === 'busy' ? 'high' : 'run';
            const stTxt = st === 'over' ? '过载' : st === 'high' ? '高负荷' : '正常';
            const barCol = st === 'over' ? 'var(--danger)' : st === 'high' ? 'var(--warn)' : 'var(--ok)';
            const load = Number(d.load_pct || 0);
            return '<div class="dev-item">' +
              '<div class="dev-top"><span>' + esc(d.name) + '</span><span class="dev-status ' + st + '">' + stTxt + '</span></div>' +
              '<div class="dev-bar-row"><div class="dev-bar"><div class="dev-bar-fill" style="width:' + Math.min(100, load) + '%;background:' + barCol + '"></div></div><span class="dev-pct" style="color:' + barCol + '">' + load.toFixed(0) + '%</span></div>' +
              '<div class="dev-sub"><span>切割 ' + (d.done_cuts || 0) + '/' + (d.total_cuts || 0) + ' 刀</span><span>负荷率</span></div>' +
            '</div>';
          }).join('')
        : '<div class="tv-empty">暂无在网下料设备记录</div>';

      const maxBlk = blockers.length ? Math.max(...blockers.map(b => b.count || 0), 1) : 1;
      const blkHTML = blockers.length
        ? blockers.slice(0, 5).map(b => (
            '<div class="blk-row">' +
              '<div class="blk-head"><span class="blk-name">' + esc(b.cat1 || '未分类') + '</span><span class="blk-cnt">' + (b.count || 0) + ' 项（最长 ' + (b.max_delay || 0) + ' 天）</span></div>' +
              '<div class="blk-track"><div class="blk-fill" style="width:' + Math.round(((b.count || 0) / maxBlk) * 100) + '%"></div></div>' +
            '</div>'
          )).join('')
        : '<div class="tv-empty" style="color:#34D399;">当前无逾期卡点，全线畅通</div>';

      main.innerHTML =
        '<section class="panel">' +
          '<div class="panel-head"><div class="panel-title"><span class="panel-dot" style="background:var(--warn)"></span>项目交付健康度</div><span class="panel-meta">点击切换项目</span></div>' +
          '<div class="proj-list">' + projHTML + '</div>' +
        '</section>' +
        '<section class="panel">' + buildPriorityMatrixHTML() + '</section>' +
        '<div class="right-col">' +
          '<section class="panel" style="flex:1.15;">' +
            '<div class="panel-head"><div class="panel-title"><span class="panel-dot" style="background:var(--ok)"></span>下料设备实时负荷</div><span class="panel-meta">' + devices.length + ' 台</span></div>' +
            '<div class="device-list">' + devHTML + '</div>' +
          '</section>' +
          '<section class="panel" style="flex:0.85;">' +
            '<div class="panel-head"><div class="panel-title"><span class="panel-dot" style="background:var(--danger)"></span>逾期卡点 Top 分布</div><span class="panel-meta">按异常大类</span></div>' +
            '<div class="blocker-list">' + blkHTML + '</div>' +
          '</section>' +
        '</div>';

      main.querySelectorAll('.proj-card').forEach(card => {
        card.addEventListener('click', () => {
          const pno = card.getAttribute('data-proj') || '';
          ST.project = (ST.project === pno) ? '' : pno;
          $('tvProjSelect').value = ST.project;
          loadData();
        });
      });
    } else {
      main.className = 'tv-main page-2';
      const trend = (ST.overview.exec && ST.overview.exec.trend_14d) || [];
      const validRates = trend.filter(t => t.qty_rate != null).map(t => Number(t.qty_rate));
      const avgRate = validRates.length ? (validRates.reduce((a, b) => a + b, 0) / validRates.length).toFixed(1) : '--';
      const okDays = validRates.filter(r => r >= 90).length;
      const sumDoneDi = trend.reduce((s, t) => s + Number(t.done_di || 0), 0);

      // Flatten overdue items from overdue_blockers
      const flatOverdue = [];
      blockers.forEach(b => {
        (b.items || []).forEach(it => {
          flatOverdue.push({
            project: it.project || '',
            pipe_no: it.pipe_no || '',
            cat: b.cat1 || it.cat2 || '',
            solver: it.solver || '未指派',
            delay: Number(it.delay_days || b.max_delay || 0),
            descr: it.descr || it.cat2 || '',
          });
        });
      });
      flatOverdue.sort((a, b) => b.delay - a.delay);

      const excHTML = flatOverdue.length
        ? '<table class="exc-table"><thead><tr><th>项目</th><th>管段号</th><th>异常大类</th><th>责任主管</th><th>超期</th><th>阻塞说明</th></tr></thead><tbody>' +
            flatOverdue.slice(0, 8).map(e => (
              '<tr class="overdue-row">' +
                '<td class="mono" style="font-weight:700;color:#7DD3FC;">' + esc(e.project) + '</td>' +
                '<td class="mono">' + esc(e.pipe_no) + '</td>' +
                '<td><span class="risk-pill red">' + esc(e.cat) + '</span></td>' +
                '<td style="font-weight:700;">' + esc(e.solver) + '</td>' +
                '<td class="mono" style="color:#FCA5A5;font-weight:800;">+' + e.delay + '天</td>' +
                '<td style="color:#CBD5E1;">' + esc(e.descr) + '</td>' +
              '</tr>'
            )).join('') +
          '</tbody></table>'
        : '<div class="tv-empty" style="color:#34D399;">当前无逾期未闭环异常项</div>';

      main.innerHTML =
        '<section class="panel">' +
          '<div class="panel-head"><div class="panel-title"><span class="panel-dot"></span>近 14 天车间日计划达成率趋势</div><span class="panel-meta">基准：90% 达标 / 80% 红线</span></div>' +
          '<div class="trend-box">' + buildTrendSVG(trend) + '</div>' +
          '<div style="display:grid;grid-template-columns:repeat(3,1fr);gap:10px;">' +
            '<div class="pm-box"><div class="pm-k">14 天平均达成率</div><div class="pm-v" style="color:#38BDF8;font-size:18px;">' + avgRate + (avgRate === '--' ? '' : '%') + '</div></div>' +
            '<div class="pm-box"><div class="pm-k">达标天数 (≥90%)</div><div class="pm-v" style="color:#34D399;font-size:18px;">' + okDays + ' / ' + validRates.length + ' 天</div></div>' +
            '<div class="pm-box"><div class="pm-k">14 天累计完成寸径</div><div class="pm-v" style="color:#DDD6FE;font-size:18px;">' + Math.round(sumDoneDi) + ' DI</div></div>' +
          '</div>' +
        '</section>' +
        '<section class="panel">' +
          '<div class="panel-head"><div class="panel-title"><span class="panel-dot" style="background:var(--danger)"></span>逾期未闭环异常攻坚清单（红牌督办）</div><span class="panel-meta">共 ' + flatOverdue.length + ' 项</span></div>' +
          '<div style="overflow-x:auto;flex:1;">' + excHTML + '</div>' +
        '</section>';
    }
  }

  function renderTicker() {
    if (!ST.overview) return;
    const kpi = (ST.overview.exec && ST.overview.exec.kpi) || {};
    const healthList = (ST.overview.exec && ST.overview.exec.project_health) || [];
    const alerts = (ST.overview.mid && ST.overview.mid.alerts) || {};

    const msgs = [];
    healthList.filter(p => p.risk_level === 'red').forEach(p => {
      msgs.push('【红灯预警】' + p.project_no + ' 计划达成率 ' + Number(p.qty_rate || 0).toFixed(1) + '%，逾期异常 ' + (p.overdue_exc || 0) + ' 项，请责任主管立即督办');
    });
    if (kpi.overdue_exc_top && kpi.overdue_exc_top.length) {
      const top = kpi.overdue_exc_top[0];
      msgs.push('【头号卡点】' + top.cat1 + ' 累计逾期 ' + top.count + ' 项，需跨部门优先消缺');
    }
    if ((alerts.weekly_missing || 0) > 0) {
      msgs.push('【周计划提醒】当前存在 ' + alerts.weekly_missing + ' 项周计划遗漏未分解，请于每周四 07:00 考核前补齐');
    }
    if ((alerts.cutting_unreported || 0) > 0) {
      msgs.push('【下料报工】当前活跃批次仍有 ' + alerts.cutting_unreported + ' 刀待报工');
    }
    healthList.filter(p => p.risk_level === 'green').slice(0, 2).forEach(p => {
      msgs.push('【绿灯受控】' + p.project_no + ' 达成率 ' + Number(p.qty_rate || 0).toFixed(1) + '%，按期稳步推进');
    });
    if (!msgs.length) {
      msgs.push('【运行平稳】当前全厂计划与异常指标均处于受控状态');
    }

    const isAlert = (kpi.risk_red || 0) > 0 || (kpi.overdue_exc_total || 0) >= 3;
    $('tvFooter').className = 'tv-footer' + (isAlert ? ' alert-mode' : '');
    const badge = $('tvTickerBadge');
    badge.className = 'ticker-badge' + (isAlert ? '' : ' ok');
    badge.textContent = isAlert ? '实时预警' : '运行播报';

    const html = msgs.map(m => '<span class="ticker-item">' + esc(m) + '</span>').join('<span class="ticker-sep">•</span>');
    $('tvTickerContent').innerHTML = html + '<span class="ticker-sep">•</span>' + html;
  }

  function updateCarouselUI() {
    $('tvDot1').className = 'page-dot' + (ST.page === 1 ? ' active' : '');
    $('tvDot2').className = 'page-dot' + (ST.page === 2 ? ' active' : '');
    $('tvPageLabel').textContent = ST.page === 1 ? '1/2 全局指挥' : '2/2 趋势与异常';
    $('tvCountdown').textContent = ST.autoPlay ? (ST.countdown + 's') : '已暂停';
    const btn = $('tvBtnAuto');
    if (btn) {
      btn.className = 'tv-ctrl-btn' + (ST.autoPlay ? ' active' : '');
      btn.textContent = ST.autoPlay ? ('⏸ ' + ST.countdown + 's') : '▶ 轮播';
    }
  }

  function updateClockAndSync() {
    const now = new Date();
    const pad = n => String(n).padStart(2, '0');
    $('tvClockTime').textContent = pad(now.getHours()) + ':' + pad(now.getMinutes()) + ':' + pad(now.getSeconds());
    const dot = $('tvSyncDot');
    const txt = $('tvSyncText');
    dot.className = 'live-dot' + (ST.syncState === 'warn' ? ' warn' : ST.syncState === 'err' ? ' err' : '');
    if (ST.lastSync) {
      const s = pad(ST.lastSync.getHours()) + ':' + pad(ST.lastSync.getMinutes()) + ':' + pad(ST.lastSync.getSeconds());
      txt.textContent = (ST.syncState === 'ok' ? '已同步 ' : '重试中 · 上次 ') + s;
    } else {
      txt.textContent = ST.syncState === 'err' ? '连接异常' : '同步中…';
    }
  }

  function renderAll() {
    renderBanner();
    renderHeaderMeta();
    renderKPIs();
    renderMain();
    renderTicker();
    updateCarouselUI();
    updateClockAndSync();
  }

  function bindEvents() {
    $('tvProjSelect').addEventListener('change', e => {
      ST.project = e.target.value;
      ST.page = 1;
      ST.countdown = INTERVAL_SEC;
      loadData();
    });
    $('tvBtnAuto').addEventListener('click', () => {
      ST.autoPlay = !ST.autoPlay;
      if (ST.autoPlay) ST.countdown = INTERVAL_SEC;
      updateCarouselUI();
    });
    $('tvBtnRefresh').addEventListener('click', () => {
      loadData();
    });
    $('tvBtnFull').addEventListener('click', () => {
      if (!document.fullscreenElement) {
        if (document.documentElement.requestFullscreen) document.documentElement.requestFullscreen().catch(() => {});
      } else if (document.exitFullscreen) {
        document.exitFullscreen().catch(() => {});
      }
    });
    $('tvDot1').addEventListener('click', () => { ST.page = 1; ST.countdown = INTERVAL_SEC; renderMain(); updateCarouselUI(); });
    $('tvDot2').addEventListener('click', () => { ST.page = 2; ST.countdown = INTERVAL_SEC; renderMain(); updateCarouselUI(); });
  }

  function startLoops() {
    if (tickTimer) clearInterval(tickTimer);
    tickTimer = setInterval(() => {
      updateClockAndSync();
      if (ST.autoPlay && !document.hidden) {
        ST.countdown -= 1;
        if (ST.countdown <= 0) {
          ST.page = ST.page === 1 ? 2 : 1;
          ST.countdown = INTERVAL_SEC;
          renderMain();
        }
        updateCarouselUI();
      }
    }, 1000);

    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(() => {
      if (!document.hidden) loadData();
    }, POLL_MS);

    // Subtle 1px pixel shift every 30 min to protect workshop TV panels from burn-in
    setInterval(() => {
      burnInStep = (burnInStep + 1) % 4;
      const shifts = ['translate(0px,0px)', 'translate(1px,0px)', 'translate(1px,1px)', 'translate(0px,1px)'];
      const root = $('tvRoot');
      if (root) root.style.transform = shifts[burnInStep];
    }, 30 * 60 * 1000);
  }

  document.addEventListener('DOMContentLoaded', () => {
    bindEvents();
    updateClockAndSync();
    loadData();
    startLoops();
  });
})();
