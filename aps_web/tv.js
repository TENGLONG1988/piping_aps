(function () {
  'use strict';

  // 车间花名册由服务端 /api/tv/workshops 动态下发（源码不含硬编码真实姓名）
  const DEFAULT_ALL_WS = {
    id: 'all',
    name: '管道预制车间',
    short: '全厂',
    sup: '全厂',
    supervisor: '',
    engineers: [],
    engineer_stages: {},
    foremen: [],
    members: null, // null = 全厂不过滤
    configured: true,
  };
  let WORKSHOPS = { all: DEFAULT_ALL_WS };
  let WORKSHOP_ORDER = ['all'];

  function applyWorkshops(list) {
    const map = { all: DEFAULT_ALL_WS };
    const order = ['all'];
    (Array.isArray(list) ? list : []).forEach(w => {
      if (!w || !w.id || w.id === 'all') return;
      const id = String(w.id).trim().toLowerCase();
      if (!id || map[id]) return;
      const sup = String(w.supervisor || '').trim();
      const engs = Array.isArray(w.engineers)
        ? w.engineers.map(x => String(x || '').trim()).filter(x => x && x !== sup)
        : [];
      const members = (sup ? [sup] : []).concat(engs);
      map[id] = {
        id,
        name: String(w.name || id).trim(),
        short: String(w.short || w.name || id).trim(),
        sup: sup ? ('主管：' + sup) : (members.length ? '本车间' : '待配花名册'),
        supervisor: sup,
        engineers: engs,
        engineer_stages: (w.engineer_stages && typeof w.engineer_stages === 'object') ? w.engineer_stages : {},
        foremen: Array.isArray(w.foremen) ? w.foremen : [],
        members,
        configured: members.length > 0,
      };
      order.push(id);
    });
    WORKSHOPS = map;
    WORKSHOP_ORDER = order;
    if (!WORKSHOPS[ST.workshop]) ST.workshop = 'all';
    renderWorkshopTabs();
  }

  function renderWorkshopTabs() {
    const seg = $('tvWorkshopSeg');
    if (!seg) return;
    seg.innerHTML = WORKSHOP_ORDER.map(id => {
      const w = WORKSHOPS[id];
      return '<button type="button" class="seg-btn' + (ST.workshop === id ? ' active' : '') +
        '" data-ws="' + esc(id) + '">' + esc(w.short || w.name) + '</button>';
    }).join('');
  }

  const params = new URLSearchParams(location.search);
  if (params.get('kiosk') === '1') document.body.classList.add('kiosk-mode');

  const rawWs = (params.get('workshop') || 'all').trim().toLowerCase();
  const initWs = rawWs || 'all';
  const INTERVAL_SEC = Math.max(8, Math.min(120, parseInt(params.get('interval') || '15', 10) || 15));
  const POLL_MS = 30000;

  const ST = {
    workshop: initWs,
    matrixMode: params.get('mode') === 'prio' ? 'prio' : 'daily',
    page: params.get('page') === '2' ? 2 : 1,
    project: (params.get('project') || '').trim(),
    autoPlay: params.get('autoplay') !== '0',
    countdown: INTERVAL_SEC,
    overview: null,
    prioBoard: null,
    lastSync: null,
    syncState: 'loading',
    errorMsg: '',
  };

  let tickTimer = null;
  let pollTimer = null;
  let burnStep = 0;

  const $ = id => document.getElementById(id);

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function wsCfg() {
    return WORKSHOPS[ST.workshop] || WORKSHOPS.all;
  }

  function inWorkshop(personName) {
    const cfg = wsCfg();
    if (!cfg.members) return true;
    const n = String(personName || '').trim();
    return cfg.members.includes(n);
  }

  function getEngineerStage(personName) {
    const cfg = wsCfg();
    const n = String(personName || '').trim();
    if (cfg.engineer_stages && cfg.engineer_stages[n]) return cfg.engineer_stages[n];
    for (let i = 0; i < WORKSHOP_ORDER.length; i++) {
      const w = WORKSHOPS[WORKSHOP_ORDER[i]];
      if (w && w.engineer_stages && w.engineer_stages[n]) return w.engineer_stages[n];
    }
    return '';
  }

  function getForeman(projectNo, engineerName) {
    const p = String(projectNo || '').trim();
    const e = String(engineerName || '').trim();
    if (!p || !e) return '';
    const cfg = wsCfg();
    const searchList = cfg.id === 'all'
      ? WORKSHOP_ORDER.map(id => WORKSHOPS[id]).filter(Boolean)
      : [cfg];
    for (let i = 0; i < searchList.length; i++) {
      const fms = (searchList[i] && searchList[i].foremen) || [];
      for (let j = 0; j < fms.length; j++) {
        if (fms[j].project_no === p && fms[j].engineer === e && fms[j].foreman) {
          return fms[j].foreman;
        }
      }
    }
    return '';
  }

  function stateOf(pct) {
    if (pct >= 90) return 'is-ok';
    if (pct >= 80) return 'is-warn';
    return 'is-danger';
  }

  function fmtEng(done, total, unit) {
    if (unit === 'kg') {
      if (total >= 1000 || done >= 1000) {
        return { d: (done / 1000).toFixed(1), t: (total / 1000).toFixed(1), u: 't' };
      }
      return { d: Math.round(done).toString(), t: Math.round(total).toString(), u: 'kg' };
    }
    if (unit === 't') {
      return { d: Number(done || 0).toFixed(1), t: Number(total || 0).toFixed(1), u: 't' };
    }
    return { d: Math.round(done || 0).toString(), t: Math.round(total || 0).toString(), u: unit || 'DI' };
  }

  function shortDate(iso) {
    return (iso || '').length >= 10 ? iso.slice(5) : (iso || '');
  }

  function weekday(iso) {
    if (!iso) return '';
    const d = new Date(iso + 'T00:00:00');
    return isNaN(d.getTime()) ? '' : ['日', '一', '二', '三', '四', '五', '六'][d.getDay()];
  }

  async function fetchJson(url) {
    const r = await fetch(url, { credentials: 'same-origin', cache: 'no-store' });
    if (r.status === 401) {
      const e = new Error('AUTH_REQUIRED');
      e.code = 401;
      throw e;
    }
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }

  async function loadData() {
    try {
      const qs = new URLSearchParams();
      if (ST.project) qs.set('project', ST.project);
      if (ST.workshop && ST.workshop !== 'all') qs.set('workshop', ST.workshop);
      const ovUrl = '/api/home/overview' + (qs.toString() ? ('?' + qs.toString()) : '');
      const [ov, pb, wsResp] = await Promise.all([
        fetchJson(ovUrl),
        fetchJson('/api/plan/weekly_priority_board').catch(() => null),
        fetchJson('/api/tv/workshops').catch(() => null),
      ]);
      if (wsResp && wsResp.ok !== false && Array.isArray(wsResp.workshops)) {
        applyWorkshops(wsResp.workshops);
      }
      if (!ov || ov.ok === false) throw new Error((ov && ov.error) || '接口异常');
      ST.overview = ov;
      ST.prioBoard = (pb && pb.ok !== false) ? pb : null;
      ST.lastSync = new Date();
      ST.syncState = 'ok';
      ST.errorMsg = '';
      syncProjectSelect();
      renderAll();
    } catch (e) {
      ST.syncState = e && e.code === 401 ? 'err' : (ST.overview ? 'warn' : 'err');
      ST.errorMsg = e && e.code === 401
        ? '需先登录主站后再访问大屏'
        : ('数据同步失败（' + (e && e.message ? e.message : '网络异常') + '）');
      renderBanner();
      updateClock();
    }
  }

  function syncProjectSelect() {
    const sel = $('tvProjSelect');
    if (!sel || !ST.overview) return;
    const projs = (ST.overview.meta && ST.overview.meta.projects) || [];
    let html = '<option value="">全部项目</option>';
    projs.forEach(p => {
      const lbl = p.project_no + ' · ' + (p.project_type || '海工');
      html += '<option value="' + esc(p.project_no) + '"' + (ST.project === p.project_no ? ' selected' : '') + '>' + esc(lbl) + '</option>';
    });
    sel.innerHTML = html;
    if (ST.project && !projs.some(p => p.project_no === ST.project)) {
      ST.project = '';
      sel.value = '';
    }
  }

  function renderBanner() {
    const el = $('tvBanner');
    if (!el) return;
    if (!ST.errorMsg) { el.hidden = true; el.innerHTML = ''; return; }
    el.hidden = false;
    el.innerHTML = '<span>' + esc(ST.errorMsg) + '</span><a href="/">返回登录 →</a>';
  }

  function renderHeader() {
    const cfg = wsCfg();
    $('tvTitle').textContent = cfg.name;
    $('tvSupBadge').textContent = cfg.sup;
    document.querySelectorAll('#tvWorkshopSeg .seg-btn').forEach(b => {
      b.classList.toggle('active', b.dataset.ws === ST.workshop);
    });
    if (!ST.overview) return;
    const meta = ST.overview.meta || {};
    const kpi = (ST.overview.exec && ST.overview.exec.kpi) || {};
    $('tvCycle').textContent = (meta.cycle_start && meta.cycle_end)
      ? (shortDate(meta.cycle_start) + ' ~ ' + shortDate(meta.cycle_end))
      : '--';
    $('tvBatch').textContent = meta.active_batch_name || meta.active_batch || '无批次';

    // 中部态势状态胶囊
    const pill = $('tvStatusPill');
    const txt = $('tvStatusText');
    if (pill && txt) {
      const rRed = kpi.risk_red || 0;
      const ov = kpi.overdue_exc_total || 0;
      if (rRed > 0 || ov >= 3) {
        pill.className = 'hd-status-pill is-danger';
        txt.textContent = rRed > 0 ? (rRed + ' 项红灯') : ('逾期 ' + ov + ' 项');
      } else if ((kpi.risk_amber || 0) > 0 || ov > 0) {
        pill.className = 'hd-status-pill is-warn';
        txt.textContent = '关注预警';
      } else {
        pill.className = 'hd-status-pill';
        txt.textContent = '全线受控';
      }
    }
  }

  function buildMatrixModel() {
    const today = (ST.overview && ST.overview.meta && ST.overview.meta.today) || '';
    const projs = (ST.overview && ST.overview.meta && ST.overview.meta.projects) || [];
    const ptypeMap = {};
    projs.forEach(p => { ptypeMap[p.project_no] = p.project_type || '海工'; });
    const cfg = wsCfg();

    if (ST.matrixMode === 'prio' && ST.prioBoard && Array.isArray(ST.prioBoard.items)) {
      const pb = ST.prioBoard;
      const shown = pb.items.filter(it => {
        if (ST.project && (it.project_no || '').trim() !== ST.project) return false;
        const ow = (it.owner || it.supervisor || '').trim();
        return inWorkshop(ow);
      });
      const isShip = ST.project ? (ptypeMap[ST.project] === '商船') : false;
      const unit = isShip ? 'kg' : 'DI';
      let dates = ((pb.daily_matrix && pb.daily_matrix.dates) || []).slice(-6);
      if (ST.project && pb.daily_matrix && pb.daily_matrix.mode === 'recent') {
        const dSet = new Set();
        shown.forEach(it => (it.day_entries || []).forEach(e => { if (e.plan_date) dSet.add(e.plan_date); }));
        if (dSet.size) dates = Array.from(dSet).sort().slice(-6);
      }

      const map = {};
      if (cfg.engineers.length) {
        cfg.engineers.forEach(name => {
          map[name] = { name, role: '工程师', byDate: {}, done: 0, total: 0, eDone: 0, eTot: 0 };
        });
      }
      shown.forEach(it => {
        const ow = (it.owner || it.supervisor || '').trim() || '未指派';
        if (!map[ow]) {
          map[ow] = { name: ow, role: ow === cfg.supervisor ? '主管' : '', byDate: {}, done: 0, total: 0, eDone: 0, eTot: 0 };
        }
        const eng = isShip ? Number(it.weight_kg || 0) : Number(it.prefab_inch || 0);
        (it.day_entries || []).forEach(e => {
          const d = e.plan_date;
          if (!d || (dates.length && !dates.includes(d))) return;
          if (!map[ow].byDate[d]) map[ow].byDate[d] = { done: 0, total: 0, eDone: 0, eTot: 0 };
          const c = map[ow].byDate[d];
          c.total += 1;
          c.eTot += eng;
          if (e.done) { c.done += 1; c.eDone += eng; }
        });
      });

      const rows = Object.values(map).map(r => {
        dates.forEach(d => {
          const c = r.byDate[d];
          if (c) {
            r.done += c.done; r.total += c.total;
            r.eDone += c.eDone; r.eTot += c.eTot;
          }
        });
        return r;
      }).filter(r => cfg.members ? true : r.total > 0);

      return {
        title: '高优日计划矩阵',
        unitLabel: ST.project ? (ST.project + ' · ' + (isShip ? '重量' : 'DI')) : '根数 + DI',
        unit,
        dates,
        rows,
        today,
      };
    }

    const mm = (ST.overview && ST.overview.mid && ST.overview.mid.matrix) || {};
    const dates = (mm.dates || []).slice(-6);
    const cells = mm.cells || {};
    const sups = mm.supervisors || [];
    const unit = mm.unit || (ST.project && ptypeMap[ST.project] === '商船' ? 't' : 'DI');
    const hasEng = Boolean(mm.selected_project);

    const map = {};
    if (cfg.engineers.length) {
      cfg.engineers.forEach(name => {
        map[name] = { name, role: '工程师', byDate: {}, done: 0, total: 0, eDone: 0, eTot: 0 };
      });
    }

    sups.forEach(sup => {
      if (!inWorkshop(sup)) return;
      if (!map[sup]) {
        map[sup] = { name: sup, role: sup === cfg.supervisor ? '主管' : '', byDate: {}, done: 0, total: 0, eDone: 0, eTot: 0 };
      }
      dates.forEach(d => {
        const raw = cells[sup] && cells[sup][d];
        if (!raw) return;
        const tot = Number(raw.qty_total != null ? raw.qty_total : (raw.total || 0));
        const dn = Number(raw.qty_done != null ? raw.qty_done : (raw.done || 0));
        if (tot <= 0) return;
        const c = {
          done: dn,
          total: tot,
          eDone: Number(raw.eng_done || 0),
          eTot: Number(raw.eng_total || 0),
        };
        map[sup].byDate[d] = c;
        map[sup].done += c.done;
        map[sup].total += c.total;
        map[sup].eDone += c.eDone;
        map[sup].eTot += c.eTot;
      });
    });

    const rows = Object.values(map).filter(r => cfg.members ? true : r.total > 0);
    return {
      title: '日计划完成矩阵',
      unitLabel: hasEng ? (mm.selected_project + ' · ' + unit) : '根数',
      unit,
      dates,
      rows,
      today,
    };
  }

  function getFilteredOverdue() {
    const blockers = (ST.overview && ST.overview.exec && ST.overview.exec.overdue_blockers) || [];
    const flat = [];
    blockers.forEach(b => {
      (b.items || []).forEach(it => {
        const solver = (it.solver || '').trim() || '未指派';
        if (!inWorkshop(solver)) return;
        if (ST.project && (it.project || '').trim() !== ST.project) return;
        flat.push({
          project: it.project || '',
          pipe_no: it.pipe_no || '',
          cat: b.cat1 || it.cat2 || '',
          solver,
          delay: Number(it.delay_days || b.max_delay || 0),
          descr: it.descr || it.cat2 || '',
        });
      });
    });
    flat.sort((a, b) => b.delay - a.delay);
    return flat;
  }

  function renderKPIs(matrix) {
    const el = $('tvKpis');
    if (!el || !ST.overview) return;

    const kpi = (ST.overview.exec && ST.overview.exec.kpi) || {};
    const alerts = (ST.overview.mid && ST.overview.mid.alerts) || {};
    const healthList = (ST.overview.exec && ST.overview.exec.project_health) || [];
    const activeProj = ST.project ? healthList.find(p => p.project_no === ST.project) : null;
    const cfg = wsCfg();

    // 1. 周期达成（后端已按当前车间彻底隔离）
    let done = 0, total = 0, rate = 0;
    if (activeProj) {
      done = activeProj.qty_done || 0;
      total = activeProj.qty_total || 0;
      rate = Number(activeProj.qty_rate || 0);
    } else {
      done = kpi.week_plan_done || 0;
      total = kpi.week_plan_total || 0;
      rate = Number(kpi.week_plan_rate || 0);
    }
    const planSt = total === 0 ? 'is-ok' : stateOf(rate);

    // 2. 项目健康度（后端已按当前车间彻底隔离）
    const rRed = kpi.risk_red || 0;
    const rAmb = kpi.risk_amber || 0;
    const rGrn = kpi.risk_green || 0;
    const hSt = rRed > 0 ? 'is-danger' : (rAmb > 0 ? 'is-warn' : 'is-ok');

    // 3. 逾期异常（后端已按当前车间彻底隔离）
    const wsOverdue = getFilteredOverdue();
    const overdueCnt = ST.project ? wsOverdue.length : (kpi.overdue_exc_total || 0);
    const openCnt = activeProj ? (activeProj.open_exc || 0) : (kpi.open_exc_total || 0);
    const excSt = overdueCnt >= 3 ? 'is-danger' : (overdueCnt >= 1 ? 'is-warn' : 'is-ok');
    const topBlk = wsOverdue.length ? wsOverdue[0].cat : ((kpi.overdue_exc_top && kpi.overdue_exc_top[0]) ? kpi.overdue_exc_top[0].cat1 : '无');

    // 4. 下料进度（后端已按当前车间匹配对应批次）
    const cutPct = Number(kpi.cutting_progress_pct || 0);
    const cutDone = kpi.cutting_done_cuts || 0;
    const cutTot = kpi.cutting_total_cuts || 0;
    const cutSt = cutTot === 0 ? 'is-ok' : stateOf(cutPct);

    $('tvRoot').classList.toggle('alert-critical', rRed >= 2 || overdueCnt >= 5);

    el.innerHTML =
      '<div class="kpi-card ' + planSt + '">' +
        '<div class="kpi-head"><span>周期达成</span><span class="kpi-state ' + planSt + '">' + (total === 0 ? '无排产' : planSt === 'is-ok' ? '正常' : planSt === 'is-warn' ? '关注' : '滞后') + '</span></div>' +
        '<div class="kpi-row"><span class="kpi-num num ' + planSt + '">' + rate.toFixed(1) + '%</span><span class="kpi-sub num">' + done + '/' + total + ' 根</span></div>' +
        '<div class="kpi-bar"><div class="kpi-bar-fill ' + planSt + '" style="width:' + Math.min(100, rate) + '%"></div></div>' +
        '<div class="kpi-foot"><span>' + esc(ST.project || cfg.name) + '</span><span class="num">目标 90%</span></div>' +
      '</div>' +

      '<div class="kpi-card ' + hSt + '">' +
        '<div class="kpi-head"><span>项目健康（红/黄/绿）</span><span class="kpi-state ' + hSt + '">' + (rRed > 0 ? (rRed + ' 红灯') : rAmb > 0 ? (rAmb + ' 关注') : '受控') + '</span></div>' +
        '<div class="kpi-row">' +
          '<span class="kpi-num num ' + (rRed > 0 ? 'is-danger' : rAmb > 0 ? 'is-warn' : 'is-ok') + '">' + rRed + '</span>' +
          '<span class="kpi-sub num">/ ' + rAmb + ' / ' + rGrn + '</span>' +
        '</div>' +
        '<div class="kpi-bar" style="display:flex;gap:2px;">' +
          (rRed > 0 ? '<div style="flex:' + rRed + ';background:var(--danger)"></div>' : '') +
          (rAmb > 0 ? '<div style="flex:' + rAmb + ';background:var(--warn)"></div>' : '') +
          (rGrn > 0 ? '<div style="flex:' + rGrn + ';background:var(--ok)"></div>' : '') +
        '</div>' +
        '<div class="kpi-foot"><span>' + esc(kpi.risk_top_note || (healthList.length ? '全部受控' : '暂无项目')) + '</span><span class="num">共 ' + healthList.length + ' 项</span></div>' +
      '</div>' +

      '<div class="kpi-card ' + excSt + '">' +
        '<div class="kpi-head"><span>逾期异常</span><span class="kpi-state ' + excSt + '">' + (overdueCnt > 0 ? '待清零' : '零逾期') + '</span></div>' +
        '<div class="kpi-row"><span class="kpi-num num ' + excSt + '">' + overdueCnt + '</span><span class="kpi-sub num">/ ' + openCnt + ' 未闭环</span></div>' +
        '<div class="kpi-bar"><div class="kpi-bar-fill ' + excSt + '" style="width:' + Math.min(100, overdueCnt * 15) + '%"></div></div>' +
        '<div class="kpi-foot"><span>主因：' + esc(topBlk) + '</span><span class="num">缺报 ' + (alerts.weekly_missing || 0) + '</span></div>' +
      '</div>' +

      '<div class="kpi-card ' + cutSt + '">' +
        '<div class="kpi-head"><span>下料进度</span><span class="kpi-state is-ok num">' + (kpi.cutting_devices_count || 0) + ' 台</span></div>' +
        '<div class="kpi-row"><span class="kpi-num num ' + cutSt + '">' + cutPct.toFixed(1) + '%</span><span class="kpi-sub num">' + cutDone + '/' + cutTot + ' 刀</span></div>' +
        '<div class="kpi-bar"><div class="kpi-bar-fill ' + cutSt + '" style="width:' + Math.min(100, cutPct) + '%"></div></div>' +
        '<div class="kpi-foot"><span class="num">负荷 ' + Number(kpi.cutting_load_pct || 0).toFixed(0) + '%</span><span class="num">未报 ' + (alerts.cutting_unreported || 0) + '</span></div>' +
      '</div>';
  }

  function renderMatrixPanel(m) {
    const modeSwitch =
      '<div class="seg-group" id="tvModeSeg">' +
        '<button type="button" class="seg-btn' + (ST.matrixMode === 'daily' ? ' active' : '') + '" data-mode="daily">日计划</button>' +
        '<button type="button" class="seg-btn' + (ST.matrixMode === 'prio' ? ' active' : '') + '" data-mode="prio">高优</button>' +
      '</div>';

    const cfg = wsCfg();
    if (cfg.id !== 'all' && !cfg.configured) {
      return '<div class="panel-head"><span class="panel-title"><i class="panel-dot"></i>' + esc(m.title) + '</span><div class="panel-head-r">' + modeSwitch + '</div></div>' +
        '<div class="tv-empty">尚未配置「' + esc(cfg.name) + '」花名册，请在「权限管理 → 车间大屏花名册」维护</div>';
    }
    if (!m.dates.length || !m.rows.length) {
      return '<div class="panel-head"><span class="panel-title"><i class="panel-dot"></i>' + esc(m.title) + '</span><div class="panel-head-r">' + modeSwitch + '</div></div>' +
        '<div class="tv-empty">当前车间暂无排产记录</div>';
    }

    const showEng = m.rows.some(r => r.eTot > 0);
    const colTotals = m.dates.map(() => ({ done: 0, total: 0, eDone: 0, eTot: 0 }));
    const grand = { done: 0, total: 0, eDone: 0, eTot: 0 };

    const tbody = m.rows.slice(0, 8).map(r => {
      const tds = m.dates.map((d, idx) => {
        const c = r.byDate[d];
        if (!c || c.total === 0) return '<td class="m-cell is-empty num">—</td>';
        colTotals[idx].done += c.done; colTotals[idx].total += c.total;
        colTotals[idx].eDone += c.eDone; colTotals[idx].eTot += c.eTot;
        grand.done += c.done; grand.total += c.total;
        grand.eDone += c.eDone; grand.eTot += c.eTot;

        const pct = Math.round((c.done / c.total) * 100);
        const isFutureZero = m.today && d > m.today && c.done === 0;
        if (isFutureZero) {
          const ep = fmtEng(c.eDone, c.eTot, m.unit);
          return '<td class="m-cell is-future num"><div style="font-size:12.5px;font-weight:600;">' + c.total + ' 根</div>' +
            (showEng ? '<div style="font-size:11px;">' + ep.t + ' ' + ep.u + '</div>' : '') + '</td>';
        }
        const st = stateOf(pct);
        const ep = fmtEng(c.eDone, c.eTot, m.unit);
        const barW = (showEng && c.eTot > 0) ? Math.round((c.eDone / c.eTot) * 100) : pct;
        return '<td class="m-cell ' + st + '">' +
          '<div class="m-top num"><span class="m-qty">' + c.done + '/' + c.total + '</span><span class="m-pct">' + pct + '%</span></div>' +
          (showEng ? '<div class="m-eng num"><span>' + ep.d + '/' + ep.t + '</span><span>' + ep.u + '</span></div>' : '') +
          '<div class="m-bar"><div class="m-bar-fill" style="width:' + Math.min(100, barW) + '%"></div></div>' +
        '</td>';
      }).join('');

      const rPct = r.total ? Math.round((r.done / r.total) * 100) : null;
      const rSt = rPct == null ? '' : stateOf(rPct);
      const rCol = rSt === 'is-danger' ? 'var(--danger-text)' : rSt === 'is-warn' ? 'var(--warn-text)' : 'var(--ok-text)';
      const rEp = fmtEng(r.eDone, r.eTot, m.unit);
      const stageLbl = getEngineerStage(r.name) || r.role;
      const fmName = ST.project ? getForeman(ST.project, r.name) : '';
      return '<tr>' +
        '<td class="eng-name">' + esc(r.name) +
          (stageLbl ? '<span class="eng-role">' + esc(stageLbl) + '</span>' : '') +
          (fmName ? '<span class="eng-fm">班长：' + esc(fmName) + '</span>' : '') +
        '</td>' +
        tds +
        '<td class="m-sum">' +
          (r.total > 0
            ? '<div class="sum-stack num"><span class="m-pct" style="color:' + rCol + '">' + rPct + '%</span><span class="m-qty">' + r.done + '/' + r.total + '</span></div>' +
              (showEng ? '<div class="m-eng num" style="justify-content:center;gap:3px"><span>' + rEp.d + '/' + rEp.t + '</span><span>' + rEp.u + '</span></div>' : '')
            : '<div class="num" style="text-align:center;color:var(--ink-3);">—</div>') +
        '</td>' +
      '</tr>';
    }).join('');

    const footTds = colTotals.map((ct, idx) => {
      if (ct.total === 0) return '<td class="num" style="text-align:center;color:var(--ink-3);">—</td>';
      const pct = Math.round((ct.done / ct.total) * 100);
      const st = (m.today && m.dates[idx] > m.today && ct.done === 0) ? '' : stateOf(pct);
      const col = st === 'is-danger' ? 'var(--danger-text)' : st === 'is-warn' ? 'var(--warn-text)' : st === 'is-ok' ? 'var(--ok-text)' : 'var(--ink-2)';
      const ep = fmtEng(ct.eDone, ct.eTot, m.unit);
      return '<td><div class="sum-stack num"><span class="m-pct" style="color:' + col + '">' + pct + '%</span><span class="m-qty">' + ct.done + '/' + ct.total + '</span></div>' +
        (showEng ? '<div class="m-eng num" style="justify-content:center;gap:3px"><span>' + ep.d + '/' + ep.t + '</span><span>' + ep.u + '</span></div>' : '') + '</td>';
    }).join('');

    const gPct = grand.total ? Math.round((grand.done / grand.total) * 100) : 0;
    const gSt = grand.total ? stateOf(gPct) : '';
    const gCol = gSt === 'is-danger' ? 'var(--danger-text)' : gSt === 'is-warn' ? 'var(--warn-text)' : 'var(--ok-text)';
    const gEp = fmtEng(grand.eDone, grand.eTot, m.unit);

    return (
      '<div class="panel-head">' +
        '<span class="panel-title"><i class="panel-dot"></i>' + esc(m.title) + ' <span class="panel-sub num">(' + esc(m.unitLabel) + ')</span></span>' +
        '<div class="panel-head-r">' + modeSwitch + '</div>' +
      '</div>' +
      '<div class="matrix-wrap">' +
        '<table class="tv-matrix">' +
          '<thead><tr>' +
            '<th class="eng-col">工程师</th>' +
            m.dates.map(d => '<th class="num' + (d === m.today ? ' today-col' : '') + '">' + esc(shortDate(d)) + ' ' + weekday(d) + '</th>').join('') +
            '<th class="sum-col">合计</th>' +
          '</tr></thead>' +
          '<tbody>' + tbody + '</tbody>' +
          '<tfoot><tr>' +
            '<td style="font-weight:700;padding-left:9px;">合计</td>' +
            footTds +
            '<td><div class="sum-stack num"><span class="m-pct" style="color:' + gCol + '">' + gPct + '%</span><span class="m-qty">' + grand.done + '/' + grand.total + '</span></div>' +
              (showEng ? '<div class="m-eng num" style="justify-content:center;gap:3px"><span>' + gEp.d + '/' + gEp.t + '</span><span>' + gEp.u + '</span></div>' : '') + '</td>' +
          '</tr></tfoot>' +
        '</table>' +
      '</div>' +
      (function () {
        const chips = m.rows.slice(0, 6).map(r => {
          const st = getEngineerStage(r.name);
          const fm = ST.project ? getForeman(ST.project, r.name) : '';
          if (!st && !fm) return '';
          return '<span class="fm-chip">' +
            (st ? '<span class="fm-stage">' + esc(st) + '</span>' : '') +
            '<span>' + esc(r.name) + '</span>' +
            (fm ? '<strong>班长 ' + esc(fm) + '</strong>' : '') +
          '</span>';
        }).filter(Boolean);
        if (!chips.length) return '';
        const lbl = ST.project ? (esc(ST.project) + ' 当班班长') : '工序分工';
        return '<div class="foreman-strip"><span class="fm-strip-label">' + lbl + '</span>' + chips.join('') +
          (!ST.project ? '<span style="font-size:11.5px;color:var(--ink-3);margin-left:auto">选左侧项目显示对应班长</span>' : '') +
        '</div>';
      })() +
      '<div class="matrix-foot">' +
        '<div class="legend-row">' +
          '<span><i class="lg-dot" style="background:var(--ok)"></i>≥90%</span>' +
          '<span><i class="lg-dot" style="background:var(--warn)"></i>80–89%</span>' +
          '<span><i class="lg-dot" style="background:var(--danger)"></i>&lt;80%</span>' +
        '</div>' +
        '<span class="num">' + (showEng ? '根数 / 工程量' : '完成 / 计划根数') + '</span>' +
      '</div>'
    );
  }

  function buildTrendSVG(trend) {
    const list = (trend || []).filter(t => t && t.date);
    if (!list.length) return '<div class="tv-empty">暂无趋势数据</div>';
    const w = 620, h = 215, padL = 38, padR = 16, padT = 18, padB = 28;
    const iw = w - padL - padR, ih = h - padT - padB;
    const pts = list.map((it, i) => {
      const rate = it.qty_rate == null ? 0 : Number(it.qty_rate);
      const x = padL + (list.length > 1 ? (i / (list.length - 1)) * iw : iw / 2);
      const y = padT + ((100 - Math.max(0, Math.min(100, rate))) / 100) * ih;
      return { d: shortDate(it.date), rate, ok: it.qty_rate != null, x, y };
    });
    const y90 = padT + 0.1 * ih;
    const y80 = padT + 0.2 * ih;
    const valid = pts.filter(p => p.ok);
    const path = valid.map((p, i) => (i === 0 ? 'M' : 'L') + p.x.toFixed(1) + ',' + p.y.toFixed(1)).join(' ');
    const areaPath = valid.length > 1
      ? (path + ' L' + valid[valid.length - 1].x.toFixed(1) + ',' + (padT + ih).toFixed(1) +
         ' L' + valid[0].x.toFixed(1) + ',' + (padT + ih).toFixed(1) + ' Z')
      : '';

    return (
      '<svg viewBox="0 0 ' + w + ' ' + h + '" style="width:100%;height:auto;display:block;font-family:var(--font-main);font-variant-numeric:tabular-nums;">' +
        '<defs><linearGradient id="tvTrendFill" x1="0" y1="0" x2="0" y2="1">' +
          '<stop offset="0%" stop-color="#38BDF8" stop-opacity="0.28"/>' +
          '<stop offset="100%" stop-color="#38BDF8" stop-opacity="0.01"/>' +
        '</linearGradient></defs>' +
        '<line x1="' + padL + '" y1="' + y90 + '" x2="' + (w - padR) + '" y2="' + y90 + '" stroke="#10B981" stroke-dasharray="4,4" stroke-width="1" opacity="0.65" />' +
        '<line x1="' + padL + '" y1="' + y80 + '" x2="' + (w - padR) + '" y2="' + y80 + '" stroke="#F59E0B" stroke-dasharray="4,4" stroke-width="1" opacity="0.65" />' +
        [0, 50, 80, 100].map(v => {
          const y = padT + ((100 - v) / 100) * ih;
          return '<text x="' + (padL - 7) + '" y="' + (y + 3.5) + '" text-anchor="end" fill="#64748B" font-size="11">' + v + '%</text>';
        }).join('') +
        (areaPath ? '<path d="' + areaPath + '" fill="url(#tvTrendFill)" />' : '') +
        (path ? '<path d="' + path + '" fill="none" stroke="#38BDF8" stroke-width="2.4" stroke-linejoin="round" />' : '') +
        pts.map((p, idx) => {
          const col = !p.ok ? '#334155' : (p.rate < 80 ? '#EF4444' : p.rate < 90 ? '#F59E0B' : '#34D399');
          return (p.ok ? '<circle cx="' + p.x.toFixed(1) + '" cy="' + p.y.toFixed(1) + '" r="' + (idx === pts.length - 1 ? 4.5 : 3.2) + '" fill="' + col + '" />' : '') +
            ((idx % 2 === 0 || idx === pts.length - 1) ? '<text x="' + p.x.toFixed(1) + '" y="' + (h - 6) + '" text-anchor="middle" fill="#64748B" font-size="10.5">' + esc(p.d) + '</text>' : '') +
            (p.ok && idx === pts.length - 1 ? '<text x="' + (p.x - 6).toFixed(1) + '" y="' + Math.max(14, p.y - 8).toFixed(1) + '" text-anchor="end" fill="#F8FAFC" font-size="12" font-weight="700">' + p.rate.toFixed(1) + '%</text>' : '');
        }).join('') +
      '</svg>'
    );
  }

  function renderMain(matrix) {
    const main = $('tvMain');
    if (!main || !ST.overview) return;

    const healthList = (ST.overview.exec && ST.overview.exec.project_health) || [];
    const devices = (ST.overview.mid && ST.overview.mid.cutting && ST.overview.mid.cutting.devices) || [];
    const blockers = (ST.overview.exec && ST.overview.exec.overdue_blockers) || [];

    if (ST.page === 1) {
      main.className = 'tv-main';

      const projHTML = healthList.length
        ? healthList.slice(0, 6).map(p => {
            const r = p.risk_level || 'green';
            const rLbl = r === 'red' ? '红灯' : r === 'amber' ? '关注' : '正常';
            const ep = fmtEng(p.eng_done, p.eng_total, p.unit);
            return '<div class="proj-card ' + r + (ST.project === p.project_no ? ' selected' : '') + '" data-proj="' + esc(p.project_no) + '">' +
              '<div class="proj-top">' +
                '<div><span class="proj-no num">' + esc(p.project_no) + '</span><span class="proj-type">' + esc(p.project_type || '海工') + '</span></div>' +
                '<span class="risk-txt ' + r + '">' + rLbl + '</span>' +
              '</div>' +
              '<div class="proj-line num"><span>达成 <strong>' + Number(p.qty_rate || 0).toFixed(0) + '%</strong> (' + p.qty_done + '/' + p.qty_total + ')</span><span>' + ep.d + '/' + ep.t + ' ' + ep.u + '</span></div>' +
              '<div class="proj-line num"><span>逾期 <strong style="color:' + (p.overdue_exc > 0 ? 'var(--danger-text)' : 'var(--ink-2)') + '">' + (p.overdue_exc || 0) + '</strong></span><span>缺报 ' + (p.missing_weekly || 0) + '</span></div>' +
            '</div>';
          }).join('')
        : '<div class="tv-empty">本车间暂无项目</div>';

      const devHTML = devices.length
        ? devices.slice(0, 5).map(d => {
            const load = Number(d.load_pct || 0);
            const st = (d.status === 'bottleneck' || d.status === 'overload') ? 'is-danger' : d.status === 'busy' ? 'is-warn' : '';
            const col = st === 'is-danger' ? 'var(--danger-text)' : st === 'is-warn' ? 'var(--warn-text)' : 'var(--info)';
            return '<div class="dev-row">' +
              '<div class="dev-top"><span>' + esc(d.name) + '</span><span class="num" style="color:' + col + '">' + load.toFixed(0) + '%</span></div>' +
              '<div class="dev-bar-wrap"><div class="dev-bar"><div class="dev-bar-fill ' + st + '" style="width:' + Math.min(100, load) + '%"></div></div></div>' +
              '<div class="dev-sub num"><span>切割 ' + (d.done_cuts || 0) + '/' + (d.total_cuts || 0) + ' 刀</span><span>未报 ' + (d.unreported_cuts || 0) + '</span></div>' +
            '</div>';
          }).join('')
        : '<div class="tv-empty">本车间暂无下料批次</div>';

      const maxBlk = blockers.length ? Math.max(...blockers.map(b => b.count || 0), 1) : 1;
      const blkHTML = blockers.length
        ? blockers.slice(0, 5).map(b => (
            '<div class="blk-item">' +
              '<div class="blk-top"><span>' + esc(b.cat1 || '其他') + '</span><span class="blk-cnt num">' + (b.count || 0) + ' 项</span></div>' +
              '<div class="blk-bar"><div class="blk-fill" style="width:' + Math.round(((b.count || 0) / maxBlk) * 100) + '%"></div></div>' +
            '</div>'
          )).join('')
        : '<div class="tv-empty">无逾期卡点</div>';

      main.innerHTML =
        '<section class="panel"><div class="panel-head"><span class="panel-title"><i class="panel-dot"></i>项目健康</span><span class="panel-sub num">' + healthList.length + ' 项</span></div><div class="proj-list">' + projHTML + '</div></section>' +
        '<section class="panel">' + renderMatrixPanel(matrix) + '</section>' +
        '<div class="right-col">' +
          '<section class="panel" style="flex:1.15;"><div class="panel-head"><span class="panel-title"><i class="panel-dot"></i>下料设备</span><span class="panel-sub num">' + devices.length + ' 台</span></div><div class="dev-list">' + devHTML + '</div></section>' +
          '<section class="panel" style="flex:0.85;"><div class="panel-head"><span class="panel-title"><i class="panel-dot" style="background:var(--danger)"></i>逾期卡点</span><span class="panel-sub">Top</span></div><div class="blk-list">' + blkHTML + '</div></section>' +
        '</div>';

      main.querySelectorAll('.proj-card').forEach(c => {
        c.addEventListener('click', () => {
          const pno = c.getAttribute('data-proj') || '';
          ST.project = (ST.project === pno) ? '' : pno;
          $('tvProjSelect').value = ST.project;
          loadData();
        });
      });
      const modeSeg = $('tvModeSeg');
      if (modeSeg) {
        modeSeg.querySelectorAll('.seg-btn').forEach(btn => {
          btn.addEventListener('click', () => {
            ST.matrixMode = btn.dataset.mode;
            renderAll();
          });
        });
      }
    } else {
      main.className = 'tv-main page-2';
      const trend = (ST.overview.exec && ST.overview.exec.trend_14d) || [];
      const rates = trend.filter(t => t.qty_rate != null).map(t => Number(t.qty_rate));
      const avg = rates.length ? (rates.reduce((a, b) => a + b, 0) / rates.length).toFixed(1) + '%' : '--';
      const okDays = rates.filter(r => r >= 90).length;
      const sumDi = Math.round(trend.reduce((s, t) => s + Number(t.done_di || 0), 0));
      const overdue = getFilteredOverdue();

      const excHTML = overdue.length
        ? '<table class="exc-table"><thead><tr><th>项目</th><th>管段</th><th>大类</th><th>责任人</th><th>超期</th><th>说明</th></tr></thead><tbody>' +
            overdue.slice(0, 8).map(e => (
              '<tr>' +
                '<td class="num">' + esc(e.project) + '</td>' +
                '<td class="num">' + esc(e.pipe_no) + '</td>' +
                '<td>' + esc(e.cat) + '</td>' +
                '<td>' + esc(e.solver) + '</td>' +
                '<td class="num delay">+' + e.delay + '天</td>' +
                '<td style="color:var(--ink-2);">' + esc(e.descr) + '</td>' +
              '</tr>'
            )).join('') +
          '</tbody></table>'
        : '<div class="tv-empty">无逾期异常</div>';

      main.innerHTML =
        '<section class="panel">' +
          '<div class="panel-head"><span class="panel-title"><i class="panel-dot"></i>14 天达成率趋势</span><span class="panel-sub num">90% 达标 / 80% 预警</span></div>' +
          '<div class="trend-box">' + buildTrendSVG(trend) + '</div>' +
          '<div class="trend-kpis">' +
            '<div class="mini-box"><div class="mini-k">14 天均值</div><div class="mini-v num">' + avg + '</div></div>' +
            '<div class="mini-box"><div class="mini-k">达标天数</div><div class="mini-v num">' + okDays + '/' + rates.length + '</div></div>' +
            '<div class="mini-box"><div class="mini-k">累计寸径</div><div class="mini-v num">' + sumDi + ' DI</div></div>' +
          '</div>' +
        '</section>' +
        '<section class="panel">' +
          '<div class="panel-head"><span class="panel-title"><i class="panel-dot" style="background:var(--danger)"></i>逾期异常督办</span><span class="panel-sub num">' + overdue.length + ' 项</span></div>' +
          '<div style="overflow-x:auto;flex:1;">' + excHTML + '</div>' +
        '</section>';
    }
  }

  function renderFooter() {
    if (!ST.overview) return;
    const kpi = (ST.overview.exec && ST.overview.exec.kpi) || {};
    const health = (ST.overview.exec && ST.overview.exec.project_health) || [];
    const overdue = getFilteredOverdue();
    const msgs = [];

    health.filter(p => p.risk_level === 'red').forEach(p => {
      msgs.push(p.project_no + ' 红灯 · 达成 ' + Number(p.qty_rate || 0).toFixed(0) + '% · 逾期 ' + (p.overdue_exc || 0) + ' 项');
    });
    overdue.slice(0, 3).forEach(e => {
      msgs.push(e.project + ' ' + e.pipe_no + ' · ' + e.cat + ' · ' + e.solver + ' (+' + e.delay + '天)');
    });

    const isAlert = msgs.length > 0 || (kpi.risk_red || 0) > 0;
    $('tvFooter').className = 'tv-footer' + (isAlert ? ' is-alert' : '');
    $('tvFootTag').textContent = isAlert ? '预警' : '正常';

    const el = $('tvFootText');
    if (!msgs.length) {
      el.className = 'foot-text';
      el.textContent = '本车间指标正常';
    } else {
      el.className = 'foot-text' + (msgs.length > 1 ? ' scrolling' : '');
      const html = msgs.map(m => '<span>' + esc(m) + '</span>').join('<span style="color:var(--border-strong)">|</span>');
      el.innerHTML = msgs.length > 1 ? (html + '<span style="color:var(--border-strong)">|</span>' + html) : html;
    }
  }

  function updatePager() {
    $('tvDot1').className = 'dot' + (ST.page === 1 ? ' active' : '');
    $('tvDot2').className = 'dot' + (ST.page === 2 ? ' active' : '');
    $('tvCountdown').textContent = ST.autoPlay ? (ST.countdown + 's') : '停';
    const b = $('tvBtnAuto');
    if (b) {
      b.className = 'tv-btn' + (ST.autoPlay ? ' active' : '');
      b.textContent = ST.autoPlay ? '暂停' : '轮播';
    }
  }

  function updateClock() {
    const now = new Date();
    const p = n => String(n).padStart(2, '0');
    $('tvClockTime').textContent = p(now.getHours()) + ':' + p(now.getMinutes());
    const dot = $('tvSyncDot');
    const txt = $('tvSyncText');
    dot.className = 'sync-dot' + (ST.syncState === 'warn' ? ' warn' : ST.syncState === 'err' ? ' err' : '');
    txt.textContent = ST.lastSync
      ? ('同步 ' + p(ST.lastSync.getHours()) + ':' + p(ST.lastSync.getMinutes()))
      : (ST.syncState === 'err' ? '离线' : '加载');
  }

  function renderAll() {
    renderBanner();
    renderHeader();
    const matrix = buildMatrixModel();
    renderKPIs(matrix);
    renderMain(matrix);
    renderFooter();
    updatePager();
    updateClock();
  }

  function bindEvents() {
    const wsSeg = $('tvWorkshopSeg');
    if (wsSeg) {
      wsSeg.addEventListener('click', e => {
        const btn = e.target && e.target.closest ? e.target.closest('.seg-btn[data-ws]') : null;
        if (!btn) return;
        const nextWs = btn.dataset.ws;
        if (nextWs === ST.workshop) return;
        ST.workshop = nextWs;
        ST.project = '';
        ST.page = 1;
        ST.countdown = INTERVAL_SEC;
        loadData();
      });
    }
    $('tvProjSelect').addEventListener('change', e => {
      ST.project = e.target.value;
      ST.page = 1;
      ST.countdown = INTERVAL_SEC;
      loadData();
    });
    $('tvBtnAuto').addEventListener('click', () => {
      ST.autoPlay = !ST.autoPlay;
      if (ST.autoPlay) ST.countdown = INTERVAL_SEC;
      updatePager();
    });
    $('tvBtnFull').addEventListener('click', () => {
      if (!document.fullscreenElement) {
        if (document.documentElement.requestFullscreen) document.documentElement.requestFullscreen().catch(() => {});
      } else if (document.exitFullscreen) {
        document.exitFullscreen().catch(() => {});
      }
    });
    $('tvDot1').addEventListener('click', () => { ST.page = 1; ST.countdown = INTERVAL_SEC; renderAll(); });
    $('tvDot2').addEventListener('click', () => { ST.page = 2; ST.countdown = INTERVAL_SEC; renderAll(); });
  }

  function startLoops() {
    if (tickTimer) clearInterval(tickTimer);
    tickTimer = setInterval(() => {
      updateClock();
      if (ST.autoPlay && !document.hidden) {
        ST.countdown -= 1;
        if (ST.countdown <= 0) {
          ST.page = ST.page === 1 ? 2 : 1;
          ST.countdown = INTERVAL_SEC;
          renderAll();
        } else {
          updatePager();
        }
      }
    }, 1000);

    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(() => {
      if (!document.hidden) loadData();
    }, POLL_MS);

    setInterval(() => {
      burnStep = (burnStep + 1) % 4;
      const sh = ['translate(0px,0px)', 'translate(1px,0px)', 'translate(1px,1px)', 'translate(0px,1px)'];
      const root = $('tvRoot');
      if (root) root.style.transform = sh[burnStep];
    }, 30 * 60 * 1000);
  }

  document.addEventListener('DOMContentLoaded', () => {
    bindEvents();
    updateClock();
    loadData();
    startLoops();
  });
})();
