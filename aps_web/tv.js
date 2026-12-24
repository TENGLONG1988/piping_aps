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

  const params = new URLSearchParams(location.search);
  const IS_KIOSK = params.get('kiosk') === '1';
  if (IS_KIOSK) document.body.classList.add('kiosk-mode');

  const rawWs = (params.get('workshop') || 'all').trim().toLowerCase();
  const initWs = rawWs || 'all';
  const INTERVAL_SEC = Math.max(8, Math.min(120, parseInt(params.get('interval') || '15', 10) || 15));
  const POLL_MS = 60000;
  const MAX_PROJ_SLIDES = 4;

  const ST = {
    workshop: initWs,
    fixedProject: (params.get('project') || '').trim(),
    autoPlay: params.get('autoplay') !== '0',
    countdown: INTERVAL_SEC,
    slideIdx: 0,
    slides: [],
    overview: null,
    projOverviews: {},
    prioBoard: null,
    lastSync: null,
    syncState: 'loading',
    errorMsg: '',
  };

  let tickTimer = null;
  let pollTimer = null;
  let dockHideTimer = null;
  let dockHovered = false;
  let burnStep = 0;

  const $ = id => document.getElementById(id);

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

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
    if (pct >= 95) return 'is-ok';
    if (pct >= 85) return 'is-warn';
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

  function pickActiveProjects(ov) {
    const metaProjs = (ov && ov.meta && ov.meta.projects) || [];
    const health = (ov && ov.exec && ov.exec.project_health) || [];
    const ptypeMap = {};
    metaProjs.forEach(p => { ptypeMap[p.project_no] = p.project_type || '海工'; });
    health.forEach(p => { if (p.project_no && !ptypeMap[p.project_no]) ptypeMap[p.project_no] = p.project_type || '海工'; });

    if (ST.fixedProject) {
      return [{
        project_no: ST.fixedProject,
        project_type: ptypeMap[ST.fixedProject] || '海工',
      }];
    }

    const riskRank = { red: 0, amber: 1, green: 2, neutral: 3 };
    const withWeek = health.filter(p =>
      p && p.project_no && p.has_week_plan !== false && (Number(p.qty_total || 0) > 0 || Number(p.eng_total || 0) > 0)
    );
    const active = withWeek.length
      ? withWeek
      : health.filter(p => p && p.project_no && (Number(p.qty_total || 0) > 0 || Number(p.eng_total || 0) > 0));
    active.sort((a, b) => {
      const ra = riskRank[a.risk_level] != null ? riskRank[a.risk_level] : 2;
      const rb = riskRank[b.risk_level] != null ? riskRank[b.risk_level] : 2;
      return ra - rb
        || (Number(b.qty_total || 0) - Number(a.qty_total || 0))
        || (Number(b.overdue_exc || 0) - Number(a.overdue_exc || 0))
        || String(a.project_no).localeCompare(String(b.project_no));
    });
    return active.slice(0, MAX_PROJ_SLIDES).map(p => ({
      project_no: p.project_no,
      project_type: p.project_type || ptypeMap[p.project_no] || '海工',
    }));
  }

  function getWorkshopPrioItems() {
    if (!ST.prioBoard || !Array.isArray(ST.prioBoard.items)) return [];
    return ST.prioBoard.items.filter(it => {
      if (ST.fixedProject && (it.project_no || '').trim() !== ST.fixedProject) return false;
      const ow = (it.owner || it.supervisor || '').trim();
      return inWorkshop(ow);
    });
  }

  function buildSlides() {
    const slides = [];
    const activeProjs = pickActiveProjects(ST.overview);
    if (activeProjs.length) {
      activeProjs.forEach(p => {
        slides.push({
          key: 'proj:' + p.project_no,
          type: 'project',
          projectNo: p.project_no,
          projectType: p.project_type || '海工',
          label: p.project_no + ' 日计划（' + (p.project_type || '海工') + '）',
          shortLabel: p.project_no,
        });
      });
    } else {
      slides.push({
        key: 'overview',
        type: 'overview',
        projectNo: '',
        projectType: '',
        label: '日计划完成矩阵',
        shortLabel: '日计划',
      });
    }

    const prioItems = getWorkshopPrioItems();
    if (prioItems.length > 0) {
      slides.push({
        key: 'prio',
        type: 'prio',
        projectNo: ST.fixedProject || '',
        projectType: '',
        label: '高优重点推进',
        shortLabel: '高优重点',
      });
    }

    slides.push({
      key: 'trend',
      type: 'trend',
      projectNo: ST.fixedProject || '',
      projectType: '',
      label: '14天趋势与逾期督办',
      shortLabel: '趋势与逾期',
    });
    return slides;
  }

  function currentSlide() {
    if (!ST.slides.length) {
      return { key: 'overview', type: 'overview', projectNo: '', projectType: '', label: '加载中…', shortLabel: '加载' };
    }
    const idx = Math.max(0, Math.min(ST.slideIdx, ST.slides.length - 1));
    return ST.slides[idx];
  }

  function overviewUrl(projectNo) {
    const qs = new URLSearchParams();
    if (projectNo) qs.set('project', projectNo);
    if (ST.workshop && ST.workshop !== 'all') qs.set('workshop', ST.workshop);
    return '/api/home/overview' + (qs.toString() ? ('?' + qs.toString()) : '');
  }

  async function loadData() {
    try {
      const prevKey = ST.slides[ST.slideIdx] ? ST.slides[ST.slideIdx].key : '';
      const [ov, pb, wsResp] = await Promise.all([
        fetchJson(overviewUrl(ST.fixedProject || '')),
        fetchJson('/api/plan/weekly_priority_board').catch(() => null),
        fetchJson('/api/tv/workshops').catch(() => null),
      ]);
      if (wsResp && wsResp.ok !== false && Array.isArray(wsResp.workshops)) {
        applyWorkshops(wsResp.workshops);
      }
      if (!ov || ov.ok === false) throw new Error((ov && ov.error) || '接口异常');
      ST.overview = ov;
      ST.prioBoard = (pb && pb.ok !== false) ? pb : null;

      // 预取各活跃项目的单项目矩阵数据（含寸径/重量），切屏零延迟不闪烁
      const activeProjs = pickActiveProjects(ov);
      const projMap = {};
      if (ST.fixedProject) {
        projMap[ST.fixedProject] = ov;
      } else if (activeProjs.length) {
        const resList = await Promise.all(
          activeProjs.map(p =>
            fetchJson(overviewUrl(p.project_no))
              .then(data => ({ pno: p.project_no, data }))
              .catch(() => ({ pno: p.project_no, data: null }))
          )
        );
        resList.forEach(item => {
          if (item.data && item.data.ok !== false) projMap[item.pno] = item.data;
        });
      }
      ST.projOverviews = projMap;

      ST.slides = buildSlides();
      if (prevKey) {
        const found = ST.slides.findIndex(s => s.key === prevKey);
        ST.slideIdx = found >= 0 ? found : 0;
      } else if (ST.slideIdx >= ST.slides.length) {
        ST.slideIdx = 0;
      }

      ST.lastSync = new Date();
      ST.syncState = 'ok';
      ST.errorMsg = '';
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
    const alerts = (ST.overview.mid && ST.overview.mid.alerts) || {};
    $('tvCycle').textContent = (meta.cycle_start && meta.cycle_end)
      ? (shortDate(meta.cycle_start) + ' ~ ' + shortDate(meta.cycle_end))
      : '--';

    const cycDayEl = $('tvCycleDay');
    if (cycDayEl) {
      if (meta.cycle_start && meta.today) {
        const d0 = new Date(meta.cycle_start + 'T00:00:00');
        const d1 = new Date(meta.today + 'T00:00:00');
        const dayIdx = Math.floor((d1 - d0) / 86400000) + 1;
        cycDayEl.textContent = (dayIdx >= 1 && dayIdx <= 7) ? ('第 ' + dayIdx + '/7 天') : '';
      } else {
        cycDayEl.textContent = '';
      }
    }

    const todayOpenEl = $('tvTodayOpen');
    if (todayOpenEl) {
      let openCnt = Number(alerts.today_plan_open || 0);
      if (ST.fixedProject && meta.today) {
        const mm = (ST.overview.mid && ST.overview.mid.matrix) || {};
        const cells = mm.cells || {};
        let pOpen = 0;
        Object.keys(cells).forEach(sup => {
          if (!inWorkshop(sup)) return;
          const c = cells[sup] && cells[sup][meta.today];
          if (c) pOpen += Math.max(0, Number(c.qty_total || 0) - Number(c.qty_done || 0));
        });
        openCnt = pOpen;
      }
      todayOpenEl.textContent = openCnt > 0 ? (openCnt + ' 根') : '已清零';
      todayOpenEl.className = 'num' + (openCnt > 0 ? ' hd-open-pending' : ' hd-open-clear');
    }

    const bar = $('tvHeaderBar');
    const pill = $('tvStatusPill');
    const txt = $('tvStatusText');
    if (pill && txt) {
      const rRed = kpi.risk_red || 0;
      const ov = kpi.overdue_exc_total || 0;
      let stateCls = '';
      if (rRed > 0 || ov >= 3) {
        stateCls = 'is-danger';
        txt.textContent = rRed > 0 ? (rRed + ' 项红灯') : ('逾期 ' + ov + ' 项');
      } else if ((kpi.risk_amber || 0) > 0 || ov > 0) {
        stateCls = 'is-warn';
        txt.textContent = '关注预警';
      } else {
        txt.textContent = '全线受控';
      }
      pill.className = 'hd-bar-seg hd-bar-state' + (stateCls ? (' ' + stateCls) : '');
      if (bar) bar.className = 'hd-bar' + (stateCls ? (' ' + stateCls) : '');
    }
  }

  function buildMatrixModel(slide) {
    const today = (ST.overview && ST.overview.meta && ST.overview.meta.today) || '';
    const cfg = wsCfg();

    if (slide.type === 'prio' && ST.prioBoard && Array.isArray(ST.prioBoard.items)) {
      const pb = ST.prioBoard;
      const shown = getWorkshopPrioItems();
      const projs = (ST.overview && ST.overview.meta && ST.overview.meta.projects) || [];
      const ptypeMap = {};
      projs.forEach(p => { ptypeMap[p.project_no] = p.project_type || '海工'; });
      const isShip = ST.fixedProject ? (ptypeMap[ST.fixedProject] === '商船') : false;
      const unit = isShip ? 'kg' : 'DI';
      let dates = ((pb.daily_matrix && pb.daily_matrix.dates) || []).slice(-7);
      if (!dates.length) {
        const dSet = new Set();
        shown.forEach(it => (it.day_entries || []).forEach(e => { if (e.plan_date) dSet.add(e.plan_date); }));
        dates = Array.from(dSet).sort().slice(-7);
      }

      const map = {};
      if (cfg.engineers.length) {
        cfg.engineers.forEach(name => {
          map[name] = { name, role: '工程师', byDate: {}, done: 0, total: 0, eDone: 0, eTot: 0, undecomposed: 0, blocked: 0, hasPending: false };
        });
      }
      let prioDone = 0, prioUnd = 0, prioBlk = 0;
      shown.forEach(it => {
        const ow = (it.owner || it.supervisor || '').trim() || '未指派';
        if (!map[ow]) {
          map[ow] = { name: ow, role: ow === cfg.supervisor ? '主管' : '', byDate: {}, done: 0, total: 0, eDone: 0, eTot: 0, undecomposed: 0, blocked: 0, hasPending: false };
        }
        const eng = isShip ? Number(it.weight_kg || 0) : Number(it.prefab_inch || 0);
        map[ow].total += 1;
        map[ow].eTot += eng;
        if (it.stage === 'done') {
          map[ow].done += 1;
          map[ow].eDone += eng;
          prioDone++;
        } else if (it.stage === 'undecomposed') {
          map[ow].undecomposed++; prioUnd++;
        } else if (it.stage === 'blocked') {
          map[ow].blocked++; prioBlk++;
        }
        if (it.stage !== 'done' && !it.is_overdue) {
          map[ow].hasPending = true;
        }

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

      const rows = Object.values(map)
        .filter(r => cfg.members ? true : (r.total > 0 || r.undecomposed > 0 || r.blocked > 0))
        .sort((a, b) => (b.undecomposed + b.blocked) - (a.undecomposed + a.blocked) || b.total - a.total || a.name.localeCompare(b.name, 'zh'));

      return {
        title: '高优先级重点推进矩阵',
        badgeText: '高优 · 共 ' + shown.length + ' 项',
        badgeCls: 'is-prio',
        unitLabel: ST.fixedProject ? (ST.fixedProject + ' · ' + (isShip ? '重量' : 'DI')) : '根数 + 风险',
        unit,
        dates,
        rows,
        today,
        isPrio: true,
        showRiskCols: true,
        prioSummary: { total: shown.length, done: prioDone, undecomposed: prioUnd, blocked: prioBlk },
        projectNo: ST.fixedProject || '',
      };
    }

    const srcOv = (slide.type === 'project' && slide.projectNo && ST.projOverviews[slide.projectNo])
      ? ST.projOverviews[slide.projectNo]
      : ST.overview;
    const mm = (srcOv && srcOv.mid && srcOv.mid.matrix) || {};
    const dates = (mm.dates || []).slice(-7);
    const cells = mm.cells || {};
    const sups = mm.supervisors || [];
    const riskBySup = mm.risk_by_sup || {};
    const isMerchant = slide.projectType === '商船';
    const unit = mm.unit || (isMerchant ? 't' : 'DI');
    const hasEng = Boolean(mm.selected_project || slide.projectNo);

    const map = {};
    if (cfg.engineers.length) {
      cfg.engineers.forEach(name => {
        const rk = riskBySup[name] || {};
        map[name] = {
          name, role: '工程师', byDate: {}, done: 0, total: 0, eDone: 0, eTot: 0,
          undecomposed: Number(rk.undecomposed || 0),
          blocked: Number(rk.blocked || 0),
        };
      });
    }

    const supUnion = Array.from(new Set(sups.concat(Object.keys(riskBySup))));
    supUnion.forEach(sup => {
      if (!inWorkshop(sup)) return;
      if (!map[sup]) {
        const rk = riskBySup[sup] || {};
        map[sup] = {
          name: sup, role: sup === cfg.supervisor ? '主管' : '', byDate: {}, done: 0, total: 0, eDone: 0, eTot: 0,
          undecomposed: Number(rk.undecomposed || 0),
          blocked: Number(rk.blocked || 0),
        };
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

    const rows = Object.values(map).filter(r => cfg.members ? true : (r.total > 0 || r.undecomposed > 0 || r.blocked > 0));
    const pno = slide.projectNo || '';
    const engBadge = pno
      ? (isMerchant ? '商船 · 根数 + 重量' : '海工 · 根数 + 寸径 (DI)')
      : '全车间汇总';

    return {
      title: pno ? (pno + ' 日计划完成矩阵') : '日计划完成矩阵',
      badgeText: engBadge,
      badgeCls: 'is-proj',
      unitLabel: hasEng ? (pno + ' · ' + unit) : '根数',
      unit,
      dates,
      rows,
      today,
      isPrio: false,
      showRiskCols: true,
      projectNo: pno,
    };
  }

  function getFilteredOverdue() {
    const blockers = (ST.overview && ST.overview.exec && ST.overview.exec.overdue_blockers) || [];
    const flat = [];
    blockers.forEach(b => {
      (b.items || []).forEach(it => {
        const solver = (it.solver || '').trim() || '未指派';
        if (!inWorkshop(solver)) return;
        if (ST.fixedProject && (it.project || '').trim() !== ST.fixedProject) return;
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

  function renderKPIs() {
    const el = $('tvKpis');
    if (!el || !ST.overview) return;

    // 顶部 4 张 KPI 卡始终锚定本车间总盘子（仅在 URL 显式锁定单项目时锚定该项目）
    const kpi = (ST.overview.exec && ST.overview.exec.kpi) || {};
    const alerts = (ST.overview.mid && ST.overview.mid.alerts) || {};
    const healthList = (ST.overview.exec && ST.overview.exec.project_health) || [];
    const activeProj = ST.fixedProject ? healthList.find(p => p.project_no === ST.fixedProject) : null;
    const cfg = wsCfg();

    let dueDone = 0, dueTot = 0, dueRate = null;
    let wkDone = 0, wkTot = 0, wkRate = 0;
    if (activeProj) {
      dueDone = activeProj.due_done || 0;
      dueTot = activeProj.due_total || 0;
      dueRate = activeProj.due_rate;
      wkDone = activeProj.qty_done || 0;
      wkTot = activeProj.qty_total || 0;
      wkRate = Number(activeProj.qty_rate || 0);
    } else {
      dueDone = kpi.week_due_done || 0;
      dueTot = kpi.week_due_total || 0;
      dueRate = kpi.week_due_rate;
      wkDone = kpi.week_plan_done || 0;
      wkTot = kpi.week_plan_total || 0;
      wkRate = Number(kpi.week_plan_rate || 0);
    }

    let planTitle = '序时达成（截至昨日）';
    let planSt = 'is-info';
    let planBadge = '无排产';
    let planNumText = '--';
    let planSubText = '0/0 根';
    let planBarPct = 0;
    let planFootLeft = esc(ST.fixedProject || cfg.name);

    if (dueTot > 0 && dueRate != null) {
      const dRate = Number(dueRate);
      const missed = Math.max(0, dueTot - dueDone);
      const rawSt = stateOf(dRate);
      const wsOverdueLen = getFilteredOverdue().length;
      planSt = (rawSt === 'is-danger' && dueTot < 5 && missed <= 1 && wsOverdueLen === 0) ? 'is-warn' : rawSt;
      planBadge = planSt === 'is-ok' ? '达标' : planSt === 'is-warn' ? '关注' : '滞后';
      planNumText = dRate.toFixed(1) + '%';
      planSubText = dueDone + '/' + dueTot + ' 根';
      planBarPct = dRate;
      planFootLeft = '全周进度 ' + wkDone + '/' + wkTot + ' 根';
    } else if (wkTot > 0) {
      planTitle = '周期进度（待考核）';
      planSt = 'is-info';
      planBadge = '进行中';
      planNumText = wkRate.toFixed(1) + '%';
      planSubText = '本周 ' + wkDone + '/' + wkTot + ' 根';
      planBarPct = wkRate;
      planFootLeft = '计划均在今日及以后';
    }

    const rRed = kpi.risk_red || 0;
    const rAmb = kpi.risk_amber || 0;
    const rGrn = kpi.risk_green || 0;
    const hSt = rRed > 0 ? 'is-danger' : (rAmb > 0 ? 'is-warn' : 'is-ok');

    const wsOverdue = getFilteredOverdue();
    const overdueCnt = ST.fixedProject ? wsOverdue.length : (kpi.overdue_exc_total || 0);
    const openCnt = activeProj ? (activeProj.open_exc || 0) : (kpi.open_exc_total || 0);
    const ovRate = activeProj && activeProj.overdue_rate != null
      ? Number(activeProj.overdue_rate)
      : (wkTot > 0 ? (overdueCnt / wkTot * 100) : (overdueCnt > 0 ? 100 : 0));
    const excSt = overdueCnt <= 0 ? 'is-ok' : (ovRate > 15 ? 'is-danger' : (ovRate > 5 ? 'is-warn' : 'is-ok'));
    const topBlk = wsOverdue.length ? wsOverdue[0].cat : ((kpi.overdue_exc_top && kpi.overdue_exc_top[0]) ? kpi.overdue_exc_top[0].cat1 : '无');

    // 下料进度为批次累计完工比，使用中性进度蓝（完工 100% 变绿），不套用达成率红黄灯
    const cutPct = Number(kpi.cutting_progress_pct || 0);
    const cutDone = kpi.cutting_done_cuts || 0;
    const cutTot = kpi.cutting_total_cuts || 0;
    const cutSt = (cutTot > 0 && cutPct >= 100) ? 'is-ok' : 'is-info';

    $('tvRoot').classList.toggle('alert-critical', rRed >= 2 || (overdueCnt > 0 && ovRate > 15));

    el.innerHTML =
      '<div class="kpi-card ' + planSt + '">' +
        '<div class="kpi-head"><span>' + planTitle + '</span><span class="kpi-state ' + planSt + '">' + planBadge + '</span></div>' +
        '<div class="kpi-row"><span class="kpi-num num ' + planSt + '">' + planNumText + '</span><span class="kpi-sub num">' + planSubText + '</span></div>' +
        '<div class="kpi-bar"><div class="kpi-bar-fill ' + planSt + '" style="width:' + Math.min(100, planBarPct) + '%"></div></div>' +
        '<div class="kpi-foot"><span>' + planFootLeft + '</span><span class="num">目标 95%</span></div>' +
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
        '<div class="kpi-foot"><span>主因：' + esc(topBlk) + '</span><span class="num">待分解 ' + (alerts.weekly_missing || 0) + '</span></div>' +
      '</div>' +

      '<div class="kpi-card ' + cutSt + '">' +
        '<div class="kpi-head"><span>下料进度</span><span class="kpi-state ' + cutSt + ' num">' + (kpi.cutting_devices_count || 0) + ' 台</span></div>' +
        '<div class="kpi-row"><span class="kpi-num num ' + cutSt + '">' + cutPct.toFixed(1) + '%</span><span class="kpi-sub num">' + cutDone + '/' + cutTot + ' 刀</span></div>' +
        '<div class="kpi-bar"><div class="kpi-bar-fill ' + cutSt + '" style="width:' + Math.min(100, cutPct) + '%"></div></div>' +
        '<div class="kpi-foot"><span class="num">负荷 ' + Number(kpi.cutting_load_pct || 0).toFixed(0) + '%</span><span class="num">未报 ' + (alerts.cutting_unreported || 0) + '</span></div>' +
      '</div>';
  }

  function renderMatrixPanel(m, slide) {
    const badgeHtml = '<span class="panel-badge ' + esc(m.badgeCls || '') + '">' + esc(m.badgeText || '') + '</span>';
    const cfg = wsCfg();
    if (cfg.id !== 'all' && !cfg.configured) {
      return '<div class="panel-head"><span class="panel-title"><i class="panel-dot"></i>' + esc(m.title) + '</span><div class="panel-head-r">' + badgeHtml + '</div></div>' +
        '<div class="tv-empty">尚未配置「' + esc(cfg.name) + '」花名册，请在「设置 → 权限管理」维护</div>';
    }
    if ((!m.dates.length && !m.showRiskCols) || !m.rows.length) {
      return '<div class="panel-head"><span class="panel-title"><i class="panel-dot"></i>' + esc(m.title) + '</span><div class="panel-head-r">' + badgeHtml + '</div></div>' +
        '<div class="tv-empty">当前车间暂无排产记录</div>';
    }

    const showEng = !m.isPrio && m.rows.some(r => r.eTot > 0);
    const colTotals = m.dates.map(() => ({ done: 0, total: 0, eDone: 0, eTot: 0 }));
    const grand = { done: 0, total: 0, dueDone: 0, dueTotal: 0, eDone: 0, eTot: 0, undecomposed: 0, blocked: 0, hasPending: false };
    const visibleRows = m.rows.slice(0, 8);
    const isTruncated = m.rows.length > visibleRows.length;

    const tbody = visibleRows.map(r => {
      grand.undecomposed += (r.undecomposed || 0);
      grand.blocked += (r.blocked || 0);
      if (m.isPrio) {
        grand.done += (r.done || 0);
        grand.total += (r.total || 0);
        grand.eDone += (r.eDone || 0);
        grand.eTot += (r.eTot || 0);
        if (r.hasPending) grand.hasPending = true;
      }
      let rDueDone = 0, rDueTot = 0;
      const tds = m.dates.map((d, idx) => {
        const c = r.byDate[d];
        if (!c || c.total === 0) return '<td class="m-cell is-empty num">—</td>';
        colTotals[idx].done += c.done; colTotals[idx].total += c.total;
        colTotals[idx].eDone += c.eDone; colTotals[idx].eTot += c.eTot;
        if (!m.isPrio) {
          grand.done += c.done; grand.total += c.total;
          grand.eDone += c.eDone; grand.eTot += c.eTot;
        }
        if (!m.today || d < m.today) {
          rDueDone += c.done; rDueTot += c.total;
          if (!m.isPrio) {
            grand.dueDone += c.done; grand.dueTotal += c.total;
          }
        }

        const pct = Math.round((c.done / c.total) * 100);
        const isFuture = Boolean(m.today && d > m.today);
        const isToday = Boolean(m.today && d === m.today);
        if (isFuture && c.done === 0) {
          const ep = fmtEng(c.eDone, c.eTot, m.unit);
          return '<td class="m-cell is-future num"><div style="font-size:12px;font-weight:600;">' + c.total + ' 根</div>' +
            (showEng ? '<div style="font-size:10.5px;">' + ep.t + ' ' + ep.u + '</div>' : '') + '</td>';
        }
        // 今日与未来日期绝不标红：提前达标(>=95%)变绿，其余呈进行中中性蓝
        const st = (isToday || isFuture) ? (pct >= 95 ? 'is-ok' : 'is-progress') : stateOf(pct);
        const ep = fmtEng(c.eDone, c.eTot, m.unit);
        const ePct = (showEng && c.eTot > 0) ? Math.round((c.eDone / c.eTot) * 100) : null;
        return '<td class="m-cell ' + st + '">' +
          '<div class="m-top num"><span class="m-qty">' + c.done + '/' + c.total + '</span><span class="m-pct">' + pct + '%</span></div>' +
          (showEng ? '<div class="m-eng num"><span>' + ep.d + '/' + ep.t + ep.u + '</span><span>' + (ePct != null ? ePct + '%' : '—') + '</span></div>' : '') +
          '<div class="m-bar"><div class="m-bar-fill" style="width:' + Math.min(100, pct) + '%"></div></div>' +
        '</td>';
      }).join('');

      const riskTds = m.showRiskCols
        ? '<td class="m-risk num' + (r.undecomposed > 0 ? ' is-alert' : '') + '">' + (r.undecomposed || 0) + '</td>' +
          '<td class="m-risk num' + (r.blocked > 0 ? ' is-alert' : '') + '">' + (r.blocked || 0) + '</td>'
        : '';

      const rPct = r.total ? Math.round((r.done / r.total) * 100) : null;
      const rHasPendingDays = m.isPrio ? Boolean(r.hasPending) : (r.total > rDueTot);
      let rCol = 'var(--ok-text)';
      if (rPct != null) {
        if (rHasPendingDays) {
          rCol = rPct >= 95 ? 'var(--ok-text)' : '#7DD3FC';
        } else {
          const rSt = stateOf(rPct);
          rCol = rSt === 'is-danger' ? 'var(--danger-text)' : rSt === 'is-warn' ? 'var(--warn-text)' : 'var(--ok-text)';
        }
      }
      const rEp = fmtEng(r.eDone, r.eTot, m.unit);
      const stageLbl = getEngineerStage(r.name) || r.role;
      const fmName = (!m.isPrio && m.projectNo) ? getForeman(m.projectNo, r.name) : '';
      return '<tr>' +
        '<td class="eng-name">' +
          '<div class="eng-line1"><span class="eng-title">' + esc(r.name) + '</span>' +
            (stageLbl ? '<span class="eng-stage">' + esc(stageLbl) + '</span>' : '') +
          '</div>' +
          (fmName ? '<div class="eng-fm">班长 ' + esc(fmName) + '</div>' : '') +
        '</td>' +
        tds +
        riskTds +
        '<td class="m-sum">' +
          (r.total > 0
            ? '<div class="sum-stack num"><span class="m-pct" style="color:' + rCol + '">' + rPct + '%</span><span class="m-qty">' + r.done + '/' + r.total + '</span></div>' +
              (showEng && r.eTot > 0 ? '<div class="m-eng num" style="justify-content:center;gap:3px"><span>' + rEp.d + '/' + rEp.t + rEp.u + '</span><span>' + Math.round((r.eDone / r.eTot) * 100) + '%</span></div>' : '')
            : '<div class="num" style="text-align:center;color:var(--ink-3);">—</div>') +
        '</td>' +
      '</tr>';
    }).join('');

    const footTds = colTotals.map((ct, idx) => {
      if (ct.total === 0) return '<td class="num" style="text-align:center;color:var(--ink-3);">—</td>';
      const pct = Math.round((ct.done / ct.total) * 100);
      const isOngoing = Boolean(m.today && m.dates[idx] >= m.today);
      let col = 'var(--ink-2)';
      if (isOngoing) {
        col = pct >= 95 ? 'var(--ok-text)' : '#7DD3FC';
      } else {
        const st = stateOf(pct);
        col = st === 'is-danger' ? 'var(--danger-text)' : st === 'is-warn' ? 'var(--warn-text)' : 'var(--ok-text)';
      }
      const ep = fmtEng(ct.eDone, ct.eTot, m.unit);
      return '<td><div class="sum-stack num"><span class="m-pct" style="color:' + col + '">' + pct + '%</span><span class="m-qty">' + ct.done + '/' + ct.total + '</span></div>' +
        (showEng && ct.eTot > 0 ? '<div class="m-eng num" style="justify-content:center;gap:3px"><span>' + ep.d + '/' + ep.t + ep.u + '</span><span>' + Math.round((ct.eDone / ct.eTot) * 100) + '%</span></div>' : '') + '</td>';
    }).join('');

    const footRiskTds = m.showRiskCols
      ? '<td class="num" style="font-weight:700;color:' + (grand.undecomposed > 0 ? 'var(--danger-text)' : 'var(--ink-3)') + '">' + grand.undecomposed + '</td>' +
        '<td class="num" style="font-weight:700;color:' + (grand.blocked > 0 ? 'var(--danger-text)' : 'var(--ink-3)') + '">' + grand.blocked + '</td>'
      : '';

    const gPct = grand.total ? Math.round((grand.done / grand.total) * 100) : 0;
    const gHasPending = m.isPrio ? Boolean(grand.hasPending) : (grand.total > grand.dueTotal);
    let gCol = 'var(--ok-text)';
    if (grand.total) {
      if (gHasPending) {
        gCol = gPct >= 95 ? 'var(--ok-text)' : '#7DD3FC';
      } else {
        const gSt = stateOf(gPct);
        gCol = gSt === 'is-danger' ? 'var(--danger-text)' : gSt === 'is-warn' ? 'var(--warn-text)' : 'var(--ok-text)';
      }
    }
    const gEp = fmtEng(grand.eDone, grand.eTot, m.unit);

    let stripHtml = '';
    if (m.isPrio && m.prioSummary) {
      const ps = m.prioSummary;
      stripHtml =
        '<div class="foreman-strip">' +
          '<span class="fm-strip-label">高优推进</span>' +
          '<span class="fm-chip">总计 <strong>' + ps.total + ' 项</strong></span>' +
          '<span class="fm-chip">已完工 <strong style="color:var(--ok-text)">' + ps.done + '</strong></span>' +
          '<span class="fm-chip">未分解 <strong style="color:' + (ps.undecomposed > 0 ? 'var(--danger-text)' : 'var(--ok-text)') + '">' + ps.undecomposed + '</strong></span>' +
          '<span class="fm-chip">异常阻塞 <strong style="color:' + (ps.blocked > 0 ? 'var(--danger-text)' : 'var(--ok-text)') + '">' + ps.blocked + '</strong></span>' +
        '</div>';
    }

    return (
      '<div class="panel-head">' +
        '<span class="panel-title"><i class="panel-dot"' + (slide.type === 'prio' ? ' style="background:var(--danger)"' : '') + '></i>' + esc(m.title) + '</span>' +
        '<div class="panel-head-r">' + badgeHtml + '</div>' +
      '</div>' +
      '<div class="matrix-wrap">' +
        '<table class="tv-matrix">' +
          '<thead><tr>' +
            '<th class="eng-col">工程师</th>' +
            m.dates.map(d => '<th class="num' + (d === m.today ? ' today-col' : '') + '">' + esc(shortDate(d)) + ' ' + weekday(d) + '</th>').join('') +
            (m.showRiskCols ? '<th class="risk-col">未分解</th><th class="risk-col">阻塞</th>' : '') +
            '<th class="sum-col">合计</th>' +
          '</tr></thead>' +
          '<tbody>' + tbody + '</tbody>' +
          '<tfoot><tr>' +
            '<td style="font-weight:700;padding-left:9px;">' + (isTruncated ? '合计(前8)' : '合计') + '</td>' +
            footTds +
            footRiskTds +
            '<td><div class="sum-stack num"><span class="m-pct" style="color:' + gCol + '">' + gPct + '%</span><span class="m-qty">' + grand.done + '/' + grand.total + '</span></div>' +
              (showEng && grand.eTot > 0 ? '<div class="m-eng num" style="justify-content:center;gap:3px"><span>' + gEp.d + '/' + gEp.t + gEp.u + '</span><span>' + Math.round((grand.eDone / grand.eTot) * 100) + '%</span></div>' : '') + '</td>' +
          '</tr></tfoot>' +
        '</table>' +
      '</div>' +
      stripHtml +
      '<div class="matrix-foot">' +
        '<div class="legend-row">' +
          '<span><i class="lg-dot" style="background:var(--ok)"></i>≥95%</span>' +
          '<span><i class="lg-dot" style="background:var(--warn)"></i>85-94%</span>' +
          '<span><i class="lg-dot" style="background:var(--danger)"></i>&lt;85%（已到期）</span>' +
          '<span><i class="lg-dot" style="background:var(--info)"></i>今日/待到期</span>' +
        '</div>' +
        '<span class="num">' + esc(m.unitLabel) + '</span>' +
      '</div>'
    );
  }

  function buildTrendSVG(trend, today) {
    const list = (trend || []).filter(t => t && t.date);
    if (!list.length) return '<div class="tv-empty">暂无 14 天趋势数据</div>';
    const w = 680, h = 230, padL = 38, padR = 16, padT = 20, padB = 30;
    const iw = w - padL - padR, ih = h - padT - padB;
    const xAt = i => padL + (list.length === 1 ? iw / 2 : (i / (list.length - 1)) * iw);
    const yAt = v => padT + ih * (1 - Math.max(0, Math.min(100, v)) / 100);

    const pts = list.map((t, i) => {
      const ok = t.qty_rate != null;
      const v = ok ? Number(t.qty_rate) : 0;
      const isToday = Boolean(today && t.date === today);
      return { x: xAt(i), y: yAt(v), v, ok, d: t.date, isToday };
    });
    const hist = pts.filter(p => p.ok && !p.isToday);
    const todayPt = pts.find(p => p.ok && p.isToday) || null;
    const pathD = hist.map((p, i) => (i === 0 ? 'M' : 'L') + p.x.toFixed(1) + ',' + p.y.toFixed(1)).join(' ');
    const areaD = hist.length >= 2
      ? (pathD + ' L' + hist[hist.length - 1].x.toFixed(1) + ',' + (padT + ih) + ' L' + hist[0].x.toFixed(1) + ',' + (padT + ih) + ' Z')
      : '';
    const dashToToday = (todayPt && hist.length >= 1)
      ? ('M' + hist[hist.length - 1].x.toFixed(1) + ',' + hist[hist.length - 1].y.toFixed(1) + ' L' + todayPt.x.toFixed(1) + ',' + todayPt.y.toFixed(1))
      : '';
    const y95 = yAt(95), y85 = yAt(85);

    return (
      '<svg viewBox="0 0 ' + w + ' ' + h + '" style="width:100%;height:auto;display:block;font-family:var(--font-main);font-variant-numeric:tabular-nums;">' +
        '<defs><linearGradient id="tvTrendGrad" x1="0" y1="0" x2="0" y2="1">' +
          '<stop offset="0%" stop-color="#38BDF8" stop-opacity="0.32" />' +
          '<stop offset="100%" stop-color="#38BDF8" stop-opacity="0.01" />' +
        '</linearGradient></defs>' +
        [0, 50, 85, 95, 100].map(v => {
          const y = yAt(v);
          return '<line x1="' + padL + '" y1="' + y + '" x2="' + (w - padR) + '" y2="' + y + '" stroke="rgba(148,163,184,0.12)" />' +
            '<text x="' + (padL - 7) + '" y="' + (y + 4) + '" text-anchor="end" fill="#64748B" font-size="11">' + v + '%</text>';
        }).join('') +
        '<line x1="' + padL + '" y1="' + y95 + '" x2="' + (w - padR) + '" y2="' + y95 + '" stroke="#10B981" stroke-dasharray="4,4" stroke-opacity="0.7" />' +
        '<line x1="' + padL + '" y1="' + y85 + '" x2="' + (w - padR) + '" y2="' + y85 + '" stroke="#F59E0B" stroke-dasharray="4,4" stroke-opacity="0.7" />' +
        (areaD ? '<path d="' + areaD + '" fill="url(#tvTrendGrad)" />' : '') +
        (pathD ? '<path d="' + pathD + '" fill="none" stroke="#38BDF8" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" />' : '') +
        (dashToToday ? '<path d="' + dashToToday + '" fill="none" stroke="#38BDF8" stroke-width="2" stroke-dasharray="4,4" stroke-opacity="0.8" />' : '') +
        hist.map(p => {
          const col = p.v >= 95 ? '#10B981' : (p.v >= 85 ? '#F59E0B' : '#EF4444');
          return '<circle cx="' + p.x.toFixed(1) + '" cy="' + p.y.toFixed(1) + '" r="4" fill="' + col + '" stroke="#0B1120" stroke-width="1.5" />' +
            '<text x="' + p.x.toFixed(1) + '" y="' + (p.y - 9).toFixed(1) + '" text-anchor="middle" fill="#E2E8F0" font-size="10.5" font-weight="600">' + Math.round(p.v) + '%</text>';
        }).join('') +
        (todayPt
          ? '<circle cx="' + todayPt.x.toFixed(1) + '" cy="' + todayPt.y.toFixed(1) + '" r="4.5" fill="#0B1120" stroke="' + (todayPt.v >= 95 ? '#10B981' : '#38BDF8') + '" stroke-width="2.2" />' +
            '<text x="' + todayPt.x.toFixed(1) + '" y="' + (todayPt.y - 9).toFixed(1) + '" text-anchor="middle" fill="' + (todayPt.v >= 95 ? '#34D399' : '#7DD3FC') + '" font-size="10.5" font-weight="600">今日' + Math.round(todayPt.v) + '%</text>'
          : '') +
        pts.map((p, i) => (i % 2 === 0 || i === pts.length - 1)
          ? '<text x="' + p.x.toFixed(1) + '" y="' + (h - 8) + '" text-anchor="middle" fill="' + (p.isToday ? '#7DD3FC' : '#94A3B8') + '" font-size="10.5">' + esc(p.isToday ? '今日' : shortDate(p.d)) + '</text>'
          : '').join('') +
      '</svg>'
    );
  }

  function renderMain(slide) {
    const main = $('tvMain');
    if (!main || !ST.overview) return;

    if (slide.type !== 'trend') {
      main.className = 'tv-main';
      const matrix = buildMatrixModel(slide);
      const healthList = (ST.overview.exec && ST.overview.exec.project_health) || [];
      const devices = (ST.overview.exec && ST.overview.exec.cutting && ST.overview.exec.cutting.devices) || [];
      const blockers = (ST.overview.exec && ST.overview.exec.overdue_blockers) || [];

      const projHTML = healthList.length
        ? healthList.slice(0, 6).map(p => {
            const r = p.risk_level || 'green';
            const hasWk = p.has_week_plan !== false;
            const dueTot = Number(p.due_total || 0);
            const unit = p.eng_unit || p.unit || (p.project_type === '商船' ? 't' : 'DI');
            const isPlaying = slide.type === 'project' && slide.projectNo === p.project_no;
            let rLbl = r === 'red' ? '红灯' : r === 'amber' ? '关注' : r === 'neutral' ? '无排产' : '正常';
            let rCls = r;
            let line1 = '';
            if (!hasWk) {
              if (r === 'red') rLbl = '逾期红灯';
              else if (r === 'amber') rLbl = '逾期关注';
              line1 = '<div class="proj-line"><span>历史累计 <strong class="num">' + Number(p.qty_rate || 0).toFixed(0) + '%</strong></span><span class="num">' + (p.qty_done || 0) + '/' + (p.qty_total || 0) + ' 根</span></div>';
            } else if (dueTot > 0 && p.due_rate != null) {
              line1 = '<div class="proj-line"><span>序时 <strong class="num">' + Number(p.due_rate).toFixed(1) + '%</strong></span><span class="num">' + (p.due_done || 0) + '/' + dueTot + ' 根 · 周' + (p.qty_total || 0) + '</span></div>';
            } else {
              if (r === 'green') { rLbl = '进行中'; rCls = 'info'; }
              line1 = '<div class="proj-line"><span>本周进度 <strong class="num">' + Number(p.qty_rate || 0).toFixed(0) + '%</strong></span><span class="num">' + (p.qty_done || 0) + '/' + (p.qty_total || 0) + ' 根</span></div>';
            }
            return '<div class="proj-card ' + r + (isPlaying ? ' selected' : '') + '">' +
              '<div class="proj-top">' +
                '<span><span class="proj-no num">' + esc(p.project_no) + '</span><span class="proj-type">' + esc(p.project_type || '海工') + '</span>' +
                  (isPlaying ? '<span class="proj-live-tag">播放中</span>' : '') +
                '</span>' +
                '<span class="risk-txt ' + rCls + '">' + rLbl + '</span>' +
              '</div>' +
              line1 +
              '<div class="proj-line"><span>工程量 <strong class="num">' + Number(p.eng_done || 0).toFixed(unit === 't' ? 1 : 0) + '/' + Number(p.eng_total || 0).toFixed(unit === 't' ? 1 : 0) + ' ' + esc(unit) + '</strong></span>' +
                '<span style="color:' + ((p.overdue_exc || 0) > 0 ? 'var(--danger-text)' : 'var(--ink-2)') + '">逾期 ' + (p.overdue_exc || 0) + '</span></div>' +
            '</div>';
          }).join('')
        : '<div class="tv-empty">暂无项目</div>';

      const devHTML = devices.length
        ? devices.slice(0, 6).map(d => {
            const pct = Number(d.progress_pct || 0);
            // 设备下料进度为批次累计完工比，使用中性进度蓝（100% 完工变绿），避免新开批次误红
            const st = pct >= 100 ? 'is-ok' : 'is-info';
            return '<div class="dev-row">' +
              '<div class="dev-top"><span>' + esc(d.device || d.name) + '</span><span class="num">' + pct.toFixed(0) + '%</span></div>' +
              '<div class="dev-bar-wrap"><div class="dev-bar"><div class="dev-bar-fill ' + st + '" style="width:' + Math.min(100, pct) + '%"></div></div></div>' +
              '<div class="dev-sub num"><span>' + (d.done_cuts || 0) + '/' + (d.total_cuts || 0) + ' 刀</span><span>负荷 ' + Number(d.load_pct || 0).toFixed(0) + '%</span></div>' +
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
        '<section class="panel">' + renderMatrixPanel(matrix, slide) + '</section>' +
        '<div class="right-col">' +
          '<section class="panel" style="flex:1.15;"><div class="panel-head"><span class="panel-title"><i class="panel-dot"></i>下料设备</span><span class="panel-sub num">' + devices.length + ' 台</span></div><div class="dev-list">' + devHTML + '</div></section>' +
          '<section class="panel" style="flex:0.85;"><div class="panel-head"><span class="panel-title"><i class="panel-dot" style="background:var(--danger)"></i>逾期卡点</span><span class="panel-sub">Top</span></div><div class="blk-list">' + blkHTML + '</div></section>' +
        '</div>';
    } else {
      main.className = 'tv-main page-2';
      const trend = (ST.overview.exec && ST.overview.exec.trend_14d) || [];
      const today = (ST.overview.meta && ST.overview.meta.today) || '';
      const closedRates = trend.filter(t => t.qty_rate != null && (!today || t.date < today)).map(t => Number(t.qty_rate));
      const avg = closedRates.length ? (closedRates.reduce((a, b) => a + b, 0) / closedRates.length).toFixed(1) + '%' : '--';
      const okDays = closedRates.filter(r => r >= 95).length;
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
          '<div class="panel-head"><span class="panel-title"><i class="panel-dot"></i>14 天达成率趋势</span><span class="panel-sub num">95% 达标 / 85% 预警</span></div>' +
          '<div class="trend-box">' + buildTrendSVG(trend, today) + '</div>' +
          '<div class="trend-kpis">' +
            '<div class="mini-box"><div class="mini-k">已结束日均值</div><div class="mini-v num">' + avg + '</div></div>' +
            '<div class="mini-box"><div class="mini-k">达标天数</div><div class="mini-v num">' + okDays + '/' + closedRates.length + '</div></div>' +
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
      const rateTxt = (p.due_total > 0 && p.due_rate != null)
        ? ('序时 ' + Number(p.due_rate).toFixed(1) + '%')
        : ('待分解 ' + (p.missing_weekly || 0) + ' 项');
      msgs.push(p.project_no + ' 红灯 · ' + rateTxt + ' · 逾期 ' + (p.overdue_exc || 0) + ' 项');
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
    const slides = ST.slides;
    const slide = currentSlide();
    const lbl = $('tvSlideLabel');
    if (lbl) {
      lbl.textContent = slides.length
        ? ((ST.slideIdx + 1) + '/' + slides.length + ' · ' + slide.label)
        : '加载中…';
    }
    const dotsEl = $('tvDots');
    if (dotsEl) {
      dotsEl.innerHTML = slides.map((s, idx) =>
        '<button type="button" class="dot' + (idx === ST.slideIdx ? ' active' : '') +
        '" data-slide-idx="' + idx + '" title="' + esc(s.label) + '" aria-label="' + esc(s.label) + '"></button>'
      ).join('');
    }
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

  function stepSlide(delta) {
    if (!ST.slides.length) return;
    ST.slideIdx = (ST.slideIdx + delta + ST.slides.length) % ST.slides.length;
    ST.countdown = INTERVAL_SEC;
    renderAll();
  }

  function renderAll() {
    const slide = currentSlide();
    renderBanner();
    renderHeader();
    renderKPIs();
    renderMain(slide);
    renderFooter();
    updatePager();
    updateClock();
  }

  function showFloatDock() {
    if (IS_KIOSK) return;
    const dock = $('tvFloatDock');
    if (!dock) return;
    dock.classList.add('visible');
    if (dockHideTimer) clearTimeout(dockHideTimer);
    dockHideTimer = setTimeout(() => {
      if (!dockHovered) dock.classList.remove('visible');
    }, 5000);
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
        ST.slideIdx = 0;
        ST.countdown = INTERVAL_SEC;
        loadData();
      });
    }
    const prevBtn = $('tvBtnPrev');
    if (prevBtn) prevBtn.addEventListener('click', () => stepSlide(-1));
    const nextBtn = $('tvBtnNext');
    if (nextBtn) nextBtn.addEventListener('click', () => stepSlide(1));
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
    const dotsEl = $('tvDots');
    if (dotsEl) {
      dotsEl.addEventListener('click', e => {
        const btn = e.target && e.target.closest ? e.target.closest('.dot[data-slide-idx]') : null;
        if (!btn) return;
        const idx = parseInt(btn.dataset.slideIdx, 10);
        if (!isNaN(idx) && idx >= 0 && idx < ST.slides.length) {
          ST.slideIdx = idx;
          ST.countdown = INTERVAL_SEC;
          renderAll();
        }
      });
    }

    const dock = $('tvFloatDock');
    if (dock) {
      dock.addEventListener('mouseenter', () => { dockHovered = true; if (dockHideTimer) clearTimeout(dockHideTimer); });
      dock.addEventListener('mouseleave', () => { dockHovered = false; showFloatDock(); });
    }
    document.addEventListener('mousemove', showFloatDock, { passive: true });
    document.addEventListener('touchstart', showFloatDock, { passive: true });
    document.addEventListener('keydown', e => {
      if (e.key === 'ArrowLeft') { stepSlide(-1); showFloatDock(); }
      else if (e.key === 'ArrowRight') { stepSlide(1); showFloatDock(); }
      else if (e.key === ' ') {
        e.preventDefault();
        ST.autoPlay = !ST.autoPlay;
        if (ST.autoPlay) ST.countdown = INTERVAL_SEC;
        updatePager();
        showFloatDock();
      }
    });
  }

  function startLoops() {
    if (tickTimer) clearInterval(tickTimer);
    tickTimer = setInterval(() => {
      updateClock();
      if (ST.autoPlay && !document.hidden && ST.slides.length > 1) {
        ST.countdown -= 1;
        if (ST.countdown <= 0) {
          ST.slideIdx = (ST.slideIdx + 1) % ST.slides.length;
          ST.countdown = INTERVAL_SEC;
          renderAll();
        } else {
          $('tvCountdown').textContent = ST.countdown + 's';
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
