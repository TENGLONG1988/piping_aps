/* ==========================================================================
   下料与配料一体化工作台（nesting_studio.js）
   单源承载：
     1. 套料排产与配料工作台（#view-nesting：下料段明细 / 母料与余料池 / 套料排产与派工 / 托盘配料与发料）
     2. 参数中心云端配置标签（#view-import：下料设备工艺 / 表面处理与成品管优先级 / 配料规则与载具）
     3. 排程看板前道配料概览（#dashKittingBody）与现场报工配料齐套/缺件核销（#reportKittingHost）
   ========================================================================== */
(function () {
  'use strict';

  const ST = {
    tab: 'segments', // segments | stock | result | kitting
    jobs: [],
    activeJobId: '',
    job: null,
    segments: [],
    stock: [],
    remnants: [],
    devices: [],
    projects: [],
    surfaceRules: null,
    tierLabels: { 1: 'T1-涂塑/FBE/成品管(穿舱件)', 2: 'T2-内环氧/镀锌/酸洗', 3: 'T3-无表面处理/常规' },
    enrichment: null,
    workshopRemnantCount: 0,
    loading: false,
    solving: false,
    scheduling: false,
    editingDevCode: '',
    isolateOversize: true,
    showSegAdd: false,
    showStkAdd: false,
    // 派工交付表缓存
    deliverables: [],
    deliverablesBatch: '',
    runningStages: false,
    // 配料配置缓存（供参数中心 kitting_config 使用）
    schedCfg: null,
    paramHost: null,
    paramGid: '',
    // 配料与发料工作台状态
    kit: {
      loading: false,
      generating: false,
      projectNo: '',
      startDate: new Date().toISOString().slice(0, 10),
      horizonDays: 21,
      runId: '',
      overview: null,
      itemsData: { items: [], total: 0, page: 1, page_size: 40 },
      filterWc: '',
      filterDate: '',
      filterQ: '',
      readiness: { items: [], total: 0, status_counts: {} },
      readinessStatus: 'kitting_ready',
      readinessQ: '',
    },
    // 现场报工配料缺件状态
    repKit: {
      loading: false,
      status: 'kitting_ready',
      q: '',
      data: { items: [], total: 0, status_counts: {} },
    },
  };

  function $(id) { return document.getElementById(id); }

  function bridge() {
    return window.APS_CUTTING_BRIDGE || {
      getWorkshop: () => 'W1',
      getBatch: () => (window.CLOUD && window.CLOUD.batch) || '',
      getBatches: () => (window.CLOUD && window.CLOUD.batches) || [],
      cloudAvailable: () => !!(window.CLOUD && window.CLOUD.available),
      syncBatch: () => Promise.resolve(),
      switchView: (v, sub) => { if (typeof window.switchView === 'function') window.switchView(v, sub); },
      deliverablesOf: () => Promise.resolve([]),
      deliverablesZipUrl: () => '',
      runAllStages: () => Promise.reject(new Error('后端未连接')),
      runStage: () => Promise.reject(new Error('后端未连接')),
    };
  }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function toast(msg, isErr) {
    if (window.EXC && typeof window.EXC.toast === 'function') {
      window.EXC.toast(msg, isErr);
      return;
    }
    const el = $('toast');
    if (!el) return;
    el.textContent = msg;
    el.className = 'toast show' + (isErr ? ' err' : '');
    clearTimeout(el._t);
    el._t = setTimeout(() => { el.className = 'toast'; }, 3200);
  }

  function apiFetch(path, body) {
    const opts = {
      method: body ? 'POST' : 'GET',
      credentials: 'same-origin',
      headers: { 'X-APS-Client': '1' },
    };
    if (body instanceof FormData) {
      opts.body = body;
    } else if (body) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(async r => {
      let j = {};
      try { j = await r.json(); } catch (_) {}
      if (!r.ok || j.ok === false) {
        const err = new Error(j.error || ('请求失败 (' + r.status + ')'));
        err.status = r.status;
        err.data = j;
        throw err;
      }
      return j;
    });
  }

  function canEdit() {
    if (!window.EXC || typeof window.EXC.perm !== 'function') return true;
    return !!(
      window.EXC.perm('cut_run') ||
      window.EXC.perm('cut_import') ||
      window.EXC.perm('plan_edit') ||
      window.EXC.perm('users')
    );
  }

  /* ---------- 1. 入口与数据加载 ---------- */
  function openNestingView(subTab) {
    if (subTab && ['segments', 'stock', 'result', 'kitting'].includes(subTab)) {
      ST.tab = subTab;
    }
    if (ST.tab === 'kitting') {
      loadKittingWorkspace();
    } else {
      loadAll();
    }
  }

  async function loadDeliverablesForBatch(batchName) {
    const b = batchName || (ST.job && ST.job.batch) || bridge().getBatch() || '';
    ST.deliverablesBatch = b;
    if (!b || !bridge().cloudAvailable()) {
      ST.deliverables = [];
      return;
    }
    try {
      const list = await bridge().deliverablesOf(b);
      ST.deliverables = Array.isArray(list) ? list : [];
    } catch (_) {
      ST.deliverables = [];
    }
  }

  async function loadAll() {
    ST.loading = true;
    render();
    try {
      const [devRes, jobsRes, projRes, surfRes] = await Promise.all([
        apiFetch('/api/nesting/devices'),
        apiFetch('/api/nesting/jobs'),
        apiFetch('/api/nesting/projects').catch(() => ({ projects: [] })),
        apiFetch('/api/nesting/surface-rules').catch(() => ({ rules: null })),
      ]);
      ST.devices = devRes.devices || [];
      ST.jobs = jobsRes.jobs || [];
      ST.projects = projRes.projects || [];
      if (surfRes && surfRes.rules) ST.surfaceRules = surfRes.rules;
      if (surfRes && surfRes.tier_labels) ST.tierLabels = surfRes.tier_labels;
      ST.workshopRemnantCount = jobsRes.workshop_remnant_count || 0;
      if (ST.jobs.length) {
        if (!ST.activeJobId || !ST.jobs.some(j => j.id === ST.activeJobId)) {
          ST.activeJobId = ST.jobs[0].id;
        }
        await loadJobDetail(ST.activeJobId);
      } else {
        ST.activeJobId = '';
        ST.job = null;
        ST.segments = [];
        ST.stock = [];
        ST.remnants = [];
      }
      await loadDeliverablesForBatch((ST.job && ST.job.batch) || bridge().getBatch());
    } catch (e) {
      toast(e.message || '加载套料数据失败', true);
    } finally {
      ST.loading = false;
      render();
    }
  }

  async function loadJobDetail(jid) {
    if (!jid) return;
    const d = await apiFetch('/api/nesting/job?id=' + encodeURIComponent(jid));
    ST.activeJobId = jid;
    ST.job = d.job;
    ST.segments = d.segments || [];
    ST.stock = d.stock || [];
    ST.remnants = d.remnants || [];
  }

  /* ---------- 2. 套料与排产业务操作 ---------- */
  async function createJob() {
    const name = window.prompt('请输入新套料任务名称（如：S416-第12批碳钢套料）：', '套料任务-' + new Date().toISOString().slice(5, 10));
    if (name === null) return;
    try {
      const batch = bridge().getBatch() || '';
      const pno = ($('nsProjSel') && $('nsProjSel').value) || (ST.projects[0] ? ST.projects[0].project_no : '');
      const r = await apiFetch('/api/nesting/jobs/create', { name: name.trim(), batch, project_no: pno });
      ST.activeJobId = r.id;
      toast('已创建套料任务：' + r.name);
      await loadAll();
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function deleteCurrentJob() {
    if (!ST.activeJobId) return;
    if (!window.confirm('确认删除当前套料任务及其明细？此操作不可撤销。')) return;
    try {
      await apiFetch('/api/nesting/jobs/delete', { id: ST.activeJobId });
      ST.activeJobId = '';
      toast('已删除套料任务');
      await loadAll();
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function importExcel(kind, file) {
    if (!file) return;
    if (kind === 'segments' && !ST.activeJobId) {
      const r = await apiFetch('/api/nesting/jobs/create', { name: file.name.replace(/\.[^.]+$/, '') });
      ST.activeJobId = r.id;
    }
    const fd = new FormData();
    fd.append('job_id', ST.activeJobId || '');
    fd.append('replace', kind === 'segments' ? '1' : '0');
    fd.append('file', file);
    const url = kind === 'segments' ? '/api/nesting/segments/import' : '/api/nesting/stock/import';
    try {
      const r = await apiFetch(url, fd);
      let msg = '成功导入 ' + r.imported + ' 条记录';
      if (r.warnings && r.warnings.length) msg += '（跳过 ' + r.warnings.length + ' 条异常行）';
      toast(msg);
      await loadAll();
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function addSegment() {
    if (!ST.activeJobId) {
      toast('请先新建或选择一个套料任务', true);
      return;
    }
    const drawing_no = ($('nsSegDraw') && $('nsSegDraw').value || '').trim();
    const material = ($('nsSegMat') && $('nsSegMat').value || '').trim() || 'ASTM A106B';
    const nps_raw = ($('nsSegNps') && $('nsSegNps').value || '').trim();
    const wall_thk = ($('nsSegThk') && $('nsSegThk').value || '').trim();
    const len_mm = Number($('nsSegLen') && $('nsSegLen').value || 0);
    const qty = Number($('nsSegQty') && $('nsSegQty').value || 1);
    const bevel_code = ($('nsSegBevel') && $('nsSegBevel').value || 'BE-BE').trim();
    const tray = ($('nsSegTray') && $('nsSegTray').value || '').trim();
    const spool_type = ($('nsSegType') && $('nsSegType').value || '').trim();
    if (!drawing_no || !nps_raw || !(len_mm > 0)) {
      toast('请填写图号、管径(NPS)与有效下料长度', true);
      return;
    }
    try {
      await apiFetch('/api/nesting/segments/save', {
        job_id: ST.activeJobId, drawing_no, material, nps_raw, wall_thk, len_mm, qty, bevel_code, tray, spool_type,
      });
      toast('已添加下料段');
      await loadJobDetail(ST.activeJobId);
      render();
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function deleteSegment(id) {
    try {
      await apiFetch('/api/nesting/segments/save', { action: 'delete', job_id: ST.activeJobId, id });
      await loadJobDetail(ST.activeJobId);
      render();
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function addStock() {
    const stock_no = ($('nsStkNo') && $('nsStkNo').value || '').trim();
    const material = ($('nsStkMat') && $('nsStkMat').value || '').trim() || 'ASTM A106B';
    const nps_raw = ($('nsStkNps') && $('nsStkNps').value || '').trim();
    const len_mm = Number($('nsStkLen') && $('nsStkLen').value || 0);
    const qty = Number($('nsStkQty') && $('nsStkQty').value || 1);
    const heat_no = ($('nsStkHeat') && $('nsStkHeat').value || '').trim();
    if (!nps_raw || !(len_mm > 0)) {
      toast('请填写管径(NPS)与实际母料长度', true);
      return;
    }
    try {
      await apiFetch('/api/nesting/stock/save', {
        job_id: ST.activeJobId || '', stock_no, material, nps_raw, len_mm, qty, heat_no,
      });
      toast('已添加不定尺母料');
      if (ST.activeJobId) await loadJobDetail(ST.activeJobId);
      render();
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function deleteStock(id) {
    try {
      await apiFetch('/api/nesting/stock/save', { action: 'delete', id });
      if (ST.activeJobId) await loadJobDetail(ST.activeJobId);
      render();
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function runSolve() {
    if (!ST.activeJobId) {
      toast('请先新建任务并导入下料段明细', true);
      return;
    }
    const devSel = $('nsDevModeSel') ? $('nsDevModeSel').value : 'auto';
    const device_mode = devSel === 'auto' ? 'auto' : 'manual';
    const device_code = devSel === 'auto' ? '' : devSel;
    const fallback_lengths = $('nsFallbackInp') ? $('nsFallbackInp').value : '6000,12000';
    const use_remnants = $('nsUseRemChk') ? ($('nsUseRemChk').checked ? 1 : 0) : 1;
    const project_no = $('nsProjSel') ? $('nsProjSel').value : ((ST.job && ST.job.project_no) || '');

    ST.solving = true;
    render();
    try {
      const isolate_oversize = $('nsIsolateOvChk') ? !!$('nsIsolateOvChk').checked : !!ST.isolateOversize;
      ST.isolateOversize = isolate_oversize;
      const r = await apiFetch('/api/nesting/solve', {
        job_id: ST.activeJobId,
        project_no,
        device_mode,
        device_code,
        fallback_lengths,
        use_remnants,
        isolate_oversize,
      });
      if (r.enrichment) ST.enrichment = r.enrichment;
      await loadJobDetail(ST.activeJobId);
      ST.tab = 'result';
      const util = r.summary ? r.summary.overall_utilization_pct : 0;
      toast('联合套料完成 · 总利用率 ' + util + '%');
    } catch (e) {
      toast(e.message, true);
    } finally {
      ST.solving = false;
      render();
    }
  }

  async function enrichJob() {
    if (!ST.activeJobId) {
      toast('请先新建或选择一个套料任务', true);
      return;
    }
    const project_no = $('nsProjSel') ? $('nsProjSel').value : '';
    try {
      const r = await apiFetch('/api/nesting/enrich', { job_id: ST.activeJobId, project_no });
      ST.enrichment = r;
      if (r.segments) ST.segments = r.segments;
      if (ST.job) ST.job.project_no = r.project_no || project_no;
      const tc = r.tier_counts || {};
      let msg = `同步完成：匹配 ${r.matched_count}/${r.total_segments} 段（T1:${tc.T1 || 0} / T2:${tc.T2 || 0} / T3:${tc.T3 || 0}）`;
      if (r.unmatched_count > 0) msg += ` · ⚠ ${r.unmatched_count} 段未匹配台账`;
      toast(msg, r.unmatched_count > 0);
      render();
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function runSolveAndSchedule(overrideBatch) {
    if (!ST.activeJobId) {
      toast('请先新建任务并导入下料段明细', true);
      return;
    }
    const devSel = $('nsDevModeSel') ? $('nsDevModeSel').value : 'auto';
    const device_mode = devSel === 'auto' ? 'auto' : 'manual';
    const device_code = devSel === 'auto' ? '' : devSel;
    const fallback_lengths = $('nsFallbackInp') ? $('nsFallbackInp').value : '6000,12000';
    const use_remnants = $('nsUseRemChk') ? ($('nsUseRemChk').checked ? 1 : 0) : 1;
    const isolate_oversize = $('nsIsolateOvChk') ? !!$('nsIsolateOvChk').checked : !!ST.isolateOversize;
    ST.isolateOversize = isolate_oversize;
    const project_no = $('nsProjSel') ? $('nsProjSel').value : ((ST.job && ST.job.project_no) || '');
    const batch = (typeof overrideBatch === 'string' && overrideBatch) ? overrideBatch : (
      ($('nsPushBatchSel') && $('nsPushBatchSel').value) ||
      (ST.job && ST.job.batch) ||
      bridge().getBatch() ||
      ST.activeJobId
    );

    ST.scheduling = true;
    render();
    try {
      const r = await apiFetch('/api/nesting/solve-and-schedule', {
        job_id: ST.activeJobId,
        batch,
        project_no,
        device_mode,
        device_code,
        fallback_lengths,
        use_remnants,
        isolate_oversize,
      });
      if (r.enrichment) ST.enrichment = r.enrichment;
      await loadJobDetail(ST.activeJobId);
      // 自动同步顶部批次、看板、派工单与现场报工
      try { await bridge().syncBatch(r.batch); } catch (_) {}
      await loadDeliverablesForBatch(r.batch);
      ST.tab = 'result';
      const util = r.summary ? r.summary.overall_utilization_pct : 0;
      toast(`一键套料与四阶段排程完成（批次 ${r.batch} · 利用率 ${util}%），派工单已同步就绪`);
    } catch (e) {
      if (e.status === 409 && e.data && e.data.suggested_batch) {
        const sugg = e.data.suggested_batch;
        if (window.confirm(e.message + '\n\n是否立即改用新修订批次「' + sugg + '」执行套料并排程？')) {
          ST.scheduling = false;
          return runSolveAndSchedule(sugg);
        }
      }
      toast(e.message, true);
    } finally {
      ST.scheduling = false;
      render();
    }
  }

  async function pushToBatch(overrideBatch) {
    if (!ST.activeJobId) return;
    const batch = (typeof overrideBatch === 'string' && overrideBatch) ? overrideBatch : (
      ($('nsPushBatchSel') && $('nsPushBatchSel').value) ||
      bridge().getBatch() || 'F502-J001'
    );
    try {
      const r = await apiFetch('/api/nesting/push-to-batch', { job_id: ST.activeJobId, batch });
      try { await bridge().syncBatch(r.batch); } catch (_) {}
      await loadDeliverablesForBatch(r.batch);
      toast('已推送「' + r.filename + '」至批次 ' + r.batch + '，可点击下方「一键重跑四阶段」生成最新派工单');
      render();
    } catch (e) {
      if (e.status === 409 && e.data && e.data.suggested_batch) {
        const sugg = e.data.suggested_batch;
        if (window.confirm(e.message + '\n\n是否立即推送至新修订批次「' + sugg + '」？')) {
          return pushToBatch(sugg);
        }
      }
      toast(e.message, true);
    }
  }

  async function rerunAllStagesForDispatch() {
    const batch = ($('nsPushBatchSel') && $('nsPushBatchSel').value) || ST.deliverablesBatch || bridge().getBatch();
    if (!batch) {
      toast('请先选择目标批次', true);
      return;
    }
    ST.runningStages = true;
    render();
    try {
      await bridge().syncBatch(batch);
      await bridge().runAllStages({});
      await loadDeliverablesForBatch(batch);
      toast('四阶段排程与派工单已重新生成（批次 ' + batch + '）');
    } catch (e) {
      toast(e.message || '四阶段排程执行失败', true);
    } finally {
      ST.runningStages = false;
      render();
    }
  }

  async function releaseReservations() {
    if (!ST.activeJobId) return;
    if (!window.confirm('确定释放当前任务预占的车间余料与在库不定尺母料吗？（已核销消耗的余料不会受影响）')) return;
    try {
      await apiFetch('/api/nesting/release-reservations', { job_id: ST.activeJobId });
      await loadAll();
      toast('已释放当前任务的库存预占');
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function commitRemnants() {
    if (!ST.activeJobId) return;
    const batch = (ST.job && ST.job.batch) || bridge().getBatch() || ST.activeJobId;
    try {
      const r = await apiFetch('/api/nesting/commit-remnants', { job_id: ST.activeJobId, batch });
      let msg = '已回库 ' + (r.committed_count || 0) + ' 根可复用余料';
      if (r.consumed_parent_remnants) msg += '，核销父余料 ' + r.consumed_parent_remnants + ' 根';
      if (r.consumed_stock_bars) msg += '，核减不定尺库存 ' + r.consumed_stock_bars + ' 根';
      if (r.skipped_locked) msg += '（跳过 ' + r.skipped_locked + ' 根已被其他任务占用的余料）';
      toast(msg);
      await loadAll();
    } catch (e) {
      toast(e.message, true);
    }
  }

  /* ---------- 3. 参数中心（单源：下料设备 / 表面处理优先级 / 配料规则与载具） ---------- */
  async function renderUnifiedParamTab(gid, host) {
    if (!host) return;
    ST.paramHost = host;
    ST.paramGid = gid;
    host.innerHTML = '<div class="ns-empty">正在加载参数配置…</div>';
    try {
      if (gid === 'cutting_devices') {
        const devRes = await apiFetch('/api/nesting/devices');
        ST.devices = devRes.devices || [];
        renderParamCuttingDevices(host);
      } else if (gid === 'surface_priority') {
        const surfRes = await apiFetch('/api/nesting/surface-rules').catch(() => ({ rules: null }));
        if (surfRes && surfRes.rules) ST.surfaceRules = surfRes.rules;
        if (surfRes && surfRes.tier_labels) ST.tierLabels = surfRes.tier_labels;
        renderParamSurfaceRules(host);
      } else if (gid === 'kitting_config') {
        ST.schedCfg = await apiFetch('/api/schedule/config');
        renderParamKittingConfig(host);
      }
    } catch (e) {
      host.innerHTML = `<div class="ns-empty" style="color:#dc2626">加载失败：${esc(e.message)}</div>`;
    }
  }

  function renderParamCuttingDevices(host) {
    const ws = bridge().getWorkshop() || 'W1';
    const editDev = ST.devices.find(d => d.code === ST.editingDevCode) || null;
    const rows = ST.devices.map(d => `
      <tr>
        <td><b>${esc(d.code)}</b></td>
        <td>${esc(d.name)}</td>
        <td class="ns-num">NPS ${d.d_min} ~ ${d.d_max}</td>
        <td class="ns-num"><b>${d.kerf_mm}</b> mm</td>
        <td class="ns-num">${d.trim_head_mm} / ${d.trim_tail_mm} mm</td>
        <td class="ns-num">${d.min_reusable_mm} mm</td>
        <td class="ns-num">${d.machine_count || 1}台 · ${d.din_per_hour || 15}DIN/h · 换装${d.setup_min || 8}m</td>
        <td>${esc((d.default_stock_lengths_list || []).join(', '))}</td>
        <td>${esc(d.note || '')}</td>
        <td style="white-space:nowrap">
          ${canEdit() ? `
            <button class="ns-btn-xs btn" data-pc-edit-dev="${esc(d.code)}" type="button">编辑</button>
            <button class="ns-btn-xs ns-btn-danger" data-pc-del-dev="${esc(d.code)}" type="button">删</button>
          ` : ''}
        </td>
      </tr>`).join('');

    host.innerHTML = `
      <div class="ns-param-card" style="width:100%">
        <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:8px">
          <h3 style="margin:0">⚙ 下料设备物理工艺与产能参数（单源管理 · 当前视角 ${esc(ws)}）</h3>
          <span style="font-size:12px;color:var(--ink-3)">此处配置同时驱动「套料排产与配料」的切缝/修口/回库阈值与下料阶段产能计算</span>
        </div>
        ${canEdit() ? `
        <div class="ns-add-form">
          <input class="ns-input ns-input-sm" id="pcDevCode" placeholder="代码如 SAW2" value="${esc(editDev ? editDev.code : '')}" ${editDev ? 'readonly' : ''}>
          <input class="ns-input ns-input-md" id="pcDevName" placeholder="设备名称" value="${esc(editDev ? editDev.name : '')}">
          <input class="ns-input" id="pcDevDmin" type="number" step="0.5" style="width:68px" title="最小管径(NPS)" value="${editDev ? editDev.d_min : 0.5}">
          <input class="ns-input" id="pcDevDmax" type="number" step="0.5" style="width:68px" title="最大管径(NPS)" value="${editDev ? editDev.d_max : 12}">
          <input class="ns-input" id="pcDevKerf" type="number" step="0.5" style="width:72px" title="切缝(mm)" value="${editDev ? editDev.kerf_mm : 3}">
          <input class="ns-input" id="pcDevTrimH" type="number" step="1" style="width:74px" title="前端修口(mm)" value="${editDev ? editDev.trim_head_mm : 15}">
          <input class="ns-input" id="pcDevTrimT" type="number" step="1" style="width:74px" title="后端夹持(mm)" value="${editDev ? editDev.trim_tail_mm : 25}">
          <input class="ns-input" id="pcDevMinR" type="number" step="50" style="width:78px" title="回库阈值(mm)" value="${editDev ? editDev.min_reusable_mm : 500}">
          <input class="ns-input" id="pcDevMixP" type="number" step="50" style="width:72px" title="混盘权重" value="${editDev ? editDev.tray_mix_penalty : 500}">
          <input class="ns-input" id="pcDevMachines" type="number" min="1" max="20" style="width:64px" title="台数" value="${editDev ? (editDev.machine_count || 1) : 1}">
          <input class="ns-input" id="pcDevDinH" type="number" step="0.5" style="width:76px" title="产能(DIN/h)" value="${editDev ? (editDev.din_per_hour || 15) : 15}">
          <input class="ns-input" id="pcDevSetupM" type="number" step="1" style="width:72px" title="换装(min)" value="${editDev ? (editDev.setup_min || 8) : 8}">
          <input class="ns-input ns-input-md" id="pcDevDefLen" placeholder="默认定尺 6000,12000" value="${esc(editDev ? (editDev.default_stock_lengths_list || []).join(',') : '6000,12000')}">
          <input class="ns-input ns-input-md" id="pcDevNote" placeholder="工艺说明" value="${esc(editDev ? (editDev.note || '') : '')}">
          <button class="btn primary" id="pcBtnSaveDev" type="button">${editDev ? '保存修改' : '+ 保存设备'}</button>
          ${editDev ? `<button class="btn" id="pcBtnCancelDev" type="button">取消</button>` : ''}
        </div>` : ''}
        <div class="ns-scroll-pane" style="max-height:56vh">
          <table class="ns-table">
            <thead>
              <tr>
                <th>代码</th><th>下料设备名称</th><th class="ns-num">适配管径</th>
                <th class="ns-num">切缝(kerf)</th><th class="ns-num">前修/后夹</th>
                <th class="ns-num">回库阈值</th><th class="ns-num">产能/换装</th><th>补料定尺(mm)</th><th>工艺说明</th><th>操作</th>
              </tr>
            </thead>
            <tbody>${rows || '<tr><td colspan="10" style="text-align:center;color:var(--ink-3)">暂无设备配置</td></tr>'}</tbody>
          </table>
        </div>
      </div>`;

    const btnSave = $('pcBtnSaveDev');
    if (btnSave) {
      btnSave.onclick = async () => {
        const code = ($('pcDevCode').value || '').trim().toUpperCase();
        const name = ($('pcDevName').value || '').trim();
        if (!code || !name) { toast('设备代码与名称必填', true); return; }
        try {
          const r = await apiFetch('/api/nesting/devices/save', {
            code, name,
            d_min: Number($('pcDevDmin').value || 0.5),
            d_max: Number($('pcDevDmax').value || 60),
            kerf_mm: Number($('pcDevKerf').value || 3),
            trim_head_mm: Number($('pcDevTrimH').value || 0),
            trim_tail_mm: Number($('pcDevTrimT').value || 0),
            min_reusable_mm: Number($('pcDevMinR').value || 500),
            tray_mix_penalty: Number($('pcDevMixP').value || 500),
            default_stock_lengths: ($('pcDevDefLen').value || '6000,12000').trim(),
            machine_count: Number($('pcDevMachines').value || 1),
            din_per_hour: Number($('pcDevDinH').value || 15),
            setup_min: Number($('pcDevSetupM').value || 8),
            enabled: 1,
            note: ($('pcDevNote').value || '').trim(),
          });
          ST.devices = r.devices || [];
          ST.editingDevCode = '';
          toast('已保存下料设备参数：' + name);
          renderParamCuttingDevices(host);
        } catch (e) { toast(e.message, true); }
      };
    }
    const btnCancel = $('pcBtnCancelDev');
    if (btnCancel) btnCancel.onclick = () => { ST.editingDevCode = ''; renderParamCuttingDevices(host); };
    host.querySelectorAll('[data-pc-edit-dev]').forEach(b => {
      b.onclick = () => { ST.editingDevCode = b.dataset.pcEditDev; renderParamCuttingDevices(host); };
    });
    host.querySelectorAll('[data-pc-del-dev]').forEach(b => {
      b.onclick = async () => {
        const code = b.dataset.pcDelDev;
        if (!window.confirm('确认删除下料设备配置「' + code + '」？')) return;
        try {
          const r = await apiFetch('/api/nesting/devices/delete', { code });
          ST.devices = r.devices || [];
          toast('已删除设备配置');
          renderParamCuttingDevices(host);
        } catch (e) { toast(e.message, true); }
      };
    });
  }

  function renderParamSurfaceRules(host) {
    const r = ST.surfaceRules || {
      tier1_keywords: ['涂塑', 'FBE', '熔结环氧', '衬塑', '衬胶', '3PE', '内涂塑'],
      tier2_keywords: ['内环氧', '环氧', '镀锌', '热镀锌', 'HDG', '酸洗', '酸洗磷化', '酸洗涂油', '酸洗钝化', '磷化', '钝化'],
      tier1_spool_types: ['成品管', '穿舱件', '穿舱管', '穿舱'],
      allow_cross_tier_mix: false,
      due_window_days: 3,
    };
    const t1Str = Array.isArray(r.tier1_keywords) ? r.tier1_keywords.join(', ') : String(r.tier1_keywords || '');
    const t2Str = Array.isArray(r.tier2_keywords) ? r.tier2_keywords.join(', ') : String(r.tier2_keywords || '');
    const t1StStr = Array.isArray(r.tier1_spool_types) ? r.tier1_spool_types.join(', ') : String(r.tier1_spool_types || '成品管, 穿舱件, 穿舱管, 穿舱');

    host.innerHTML = `
      <div class="ns-param-card" style="width:100%">
        <h3>🎯 3 级优先级（内表面处理 + 成品管/穿舱件）与防混套规则（同托盘/同分段内生效）</h3>
        <div class="ns-surf-grid">
          <div class="ns-surf-field">
            <label>第一优先级 T1 内表面处理（涂塑 / FBE 等，逗号分隔）</label>
            <textarea id="pcSurfT1" rows="2">${esc(t1Str)}</textarea>
          </div>
          <div class="ns-surf-field">
            <label>第一优先级 T1 管段类型（成品管 / 穿舱件等，逗号分隔）</label>
            <textarea id="pcSurfT1Types" rows="2">${esc(t1StStr)}</textarea>
          </div>
          <div class="ns-surf-field">
            <label>第二优先级 T2 内表面处理（内环氧 / 镀锌 / 酸洗大类，逗号分隔）</label>
            <textarea id="pcSurfT2" rows="2">${esc(t2Str)}</textarea>
          </div>
          <div class="ns-surf-field">
            <label>混套与交期窗口控制（其余未命中归入第三优先级 T3 常规直发）</label>
            <div style="display:flex;align-items:center;gap:12px;margin-top:6px;flex-wrap:wrap">
              <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;margin:0;color:var(--text)">
                <input type="checkbox" id="pcSurfCrossMix" ${r.allow_cross_tier_mix ? 'checked' : ''}>
                允许不同表面处理档位混套同一根母管（默认关闭）
              </label>
              <span style="display:inline-flex;align-items:center;gap:4px">
                交期窗口(天):
                <input id="pcSurfDueWin" type="number" min="0" max="30" value="${Number(r.due_window_days ?? 3)}" style="width:68px">
              </span>
            </div>
          </div>
        </div>
        ${canEdit() ? `<button class="btn primary" id="pcBtnSaveSurf" type="button">💾 保存表面处理优先级规则</button>` : ''}
      </div>`;

    const btn = $('pcBtnSaveSurf');
    if (btn) {
      btn.onclick = async () => {
        try {
          const res = await apiFetch('/api/nesting/surface-rules', {
            tier1_keywords: ($('pcSurfT1').value || '').trim(),
            tier2_keywords: ($('pcSurfT2').value || '').trim(),
            tier1_spool_types: ($('pcSurfT1Types').value || '').trim(),
            allow_cross_tier_mix: !!$('pcSurfCrossMix').checked,
            due_window_days: Number($('pcSurfDueWin').value || 3),
          });
          ST.surfaceRules = res.rules;
          toast('已保存 3 级内表面处理与成品管优先级规则');
        } catch (e) { toast(e.message, true); }
      };
    }
  }

  function renderParamKittingConfig(host) {
    const cfg = ST.schedCfg || {};
    const kc = cfg.kitting_config || {};
    const cars = cfg.kitting_carriers || [];
    const wcs = (cfg.workcenters || []).filter(w => w.stage === 'kitting');
    const editable = canEdit();
    const shiftH = Number(kc.default_shift_hours || 7.5);
    const bandCn = { small: '小管', medium: '中管', large: '大管' };
    const typeCn = { steel_pallet: '标准铁托盘', long_rack: '长料架', ground_slot: '大管地面位' };

    const carRows = cars.map(c => `
      <tr>
        <td><b>${esc(c.code)}</b></td>
        <td>${esc(c.name)}</td>
        <td>${esc(bandCn[c.dn_band] || c.dn_band)}</td>
        <td>${esc(typeCn[c.carrier_type] || c.carrier_type)}</td>
        <td>${esc(c.material_scope || 'ALL')}</td>
        <td class="ns-num">${c.max_spools} 根</td>
        <td class="ns-num">${c.max_weight_kg} kg</td>
        <td class="ns-num">${c.max_inch_dia} 寸</td>
        <td class="ns-num">${c.total_pool_qty} 个</td>
        <td class="ns-num">${c.buffer_slot_cap} 位</td>
        <td>${editable ? `<button class="ns-btn-xs ns-btn-danger" data-pc-del-car="${esc(c.code)}" type="button">删</button>` : ''}</td>
      </tr>`).join('');

    const wcRows = wcs.map(w => `
      <tr>
        <td><b>${esc(w.code)}</b></td>
        <td>${esc(w.name)}</td>
        <td>${esc(w.team_name || '-')}</td>
        <td>${esc(w.material_scope || 'ALL')}</td>
        <td class="ns-num">DN ${w.dn_min} ~ ${w.dn_max}</td>
        <td class="ns-num"><b>${w.headcount || 2} 人</b> · ${((w.headcount || 2) * shiftH).toFixed(1)} h/天</td>
        <td class="ns-num">${w.daily_cap_value} ${esc(w.cap_unit || 'spool')}</td>
        <td class="ns-num">${w.std_min_per_unit} min</td>
        <td>${editable ? `<button class="ns-btn-xs ns-btn-danger" data-pc-del-wc="${esc(w.code)}" type="button">删</button>` : ''}</td>
      </tr>`).join('');

    host.innerHTML = `
      <div style="display:flex;flex-direction:column;gap:12px;width:100%">
        <div class="ns-param-card">
          <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:10px">
            <h3 style="margin:0">📦 托盘配料核心规则（单源管理 · 已从计划管理全面迁入）</h3>
            <button class="btn" id="pcJumpToKittingTab" type="button">前往「套料排产与配料 → 托盘配料与发料」→</button>
          </div>
          <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(175px,1fr));gap:10px;margin-bottom:10px">
            <label class="ns-surf-field"><span>小管上限 (DN)</span><input class="ns-input" id="pcKcSmDn" type="number" value="${kc.small_max_dn ?? 100}"></label>
            <label class="ns-surf-field"><span>中管上限 (DN)</span><input class="ns-input" id="pcKcMdDn" type="number" value="${kc.medium_max_dn ?? 250}"></label>
            <label class="ns-surf-field"><span>默认班次工时 (h/人·天)</span><input class="ns-input" id="pcKcShiftH" type="number" step="0.5" value="${shiftH}"></label>
            <label class="ns-surf-field"><span>小管单管段工时 (分)</span><input class="ns-input" id="pcKcSmMin" type="number" step="0.5" value="${kc.small_min_per_spool ?? 6}"></label>
            <label class="ns-surf-field"><span>中管单管段工时 (分)</span><input class="ns-input" id="pcKcMdMin" type="number" step="0.5" value="${kc.medium_min_per_spool ?? 10}"></label>
            <label class="ns-surf-field"><span>大管单管段工时 (分)</span><input class="ns-input" id="pcKcLgMin" type="number" step="0.5" value="${kc.large_min_per_spool ?? 16}"></label>
            <label class="ns-surf-field"><span>载具准备工时 (分/车)</span><input class="ns-input" id="pcKcSetupMin" type="number" step="1" value="${kc.carrier_setup_min ?? 12}"></label>
            <label class="ns-surf-field"><span>最小提前期 (天)</span><input class="ns-input" id="pcKcMinLead" type="number" value="${kc.min_lead_days ?? 1}"></label>
            <label class="ns-surf-field"><span>最大提前期 (天)</span><input class="ns-input" id="pcKcMaxLead" type="number" value="${kc.max_lead_days ?? 5}"></label>
            <label class="ns-surf-field">
              <span>小托盘合箱策略</span>
              <select class="ns-select" id="pcKcMergeMode">
                <option value="same_block_due" ${kc.small_pallet_merge_mode === 'same_block_due' ? 'selected' : ''}>同分段且交期相近可合箱</option>
                <option value="same_project" ${kc.small_pallet_merge_mode === 'same_project' ? 'selected' : ''}>同项目可合箱</option>
                <option value="strict_pallet" ${kc.small_pallet_merge_mode === 'strict_pallet' ? 'selected' : ''}>严禁跨托盘合箱</option>
              </select>
            </label>
          </div>
          <div style="display:flex;align-items:center;gap:16px;flex-wrap:wrap;margin-bottom:10px;font-size:12.5px">
            <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer"><input type="checkbox" id="pcKcSplitDn" ${kc.split_by_dn_band !== 0 ? 'checked' : ''}> 按大/中/小管径分档装车</label>
            <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer"><input type="checkbox" id="pcKcCrossDay" ${kc.allow_cross_day_split ? 'checked' : ''}> 允许单托盘跨日拆分</label>
            <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer"><input type="checkbox" id="pcKcFullCut" ${kc.require_full_pallet_cut !== 0 ? 'checked' : ''}> 要求整托盘下料齐套后发料</label>
            ${editable ? `<button class="btn primary" id="pcSaveKc" type="button" style="margin-left:auto">💾 保存配料核心规则</button>` : ''}
          </div>
        </div>

        <div class="ns-param-card">
          <h3>🛒 物理载具与缓存位池（铁托盘 / 长料架 / 大管地面位）</h3>
          ${editable ? `
          <div class="ns-add-form">
            <input class="ns-input ns-input-sm" id="pcCarCode" placeholder="代码如 CAR-SM">
            <input class="ns-input ns-input-md" id="pcCarName" placeholder="载具名称">
            <select class="ns-select" id="pcCarBand">
              <option value="small">小管</option><option value="medium">中管</option><option value="large">大管</option>
            </select>
            <select class="ns-select" id="pcCarType">
              <option value="steel_pallet">标准铁托盘</option><option value="long_rack">长料架</option><option value="ground_slot">大管地面位</option>
            </select>
            <select class="ns-select" id="pcCarMat"><option value="ALL">通用材质</option><option value="CS">碳钢(CS)</option><option value="SS">不锈钢(SS)</option></select>
            <input class="ns-input" id="pcCarMaxSp" type="number" style="width:72px" title="最大根数" placeholder="根数" value="20">
            <input class="ns-input" id="pcCarMaxWt" type="number" style="width:78px" title="最大载重(kg)" placeholder="载重kg" value="1500">
            <input class="ns-input" id="pcCarMaxIn" type="number" style="width:74px" title="最大寸径" placeholder="寸径" value="80">
            <input class="ns-input" id="pcCarPool" type="number" style="width:70px" title="载具池总数" placeholder="池数量" value="30">
            <input class="ns-input" id="pcCarBuf" type="number" style="width:70px" title="缓存位上限" placeholder="缓存位" value="12">
            <button class="btn primary" id="pcSaveCar" type="button">+ 保存载具</button>
          </div>` : ''}
          <table class="ns-table">
            <thead>
              <tr><th>代码</th><th>载具名称</th><th>管径档</th><th>类型</th><th>材质</th><th class="ns-num">限根数</th><th class="ns-num">限重</th><th class="ns-num">限寸径</th><th class="ns-num">池总数</th><th class="ns-num">缓存位</th><th>操作</th></tr>
            </thead>
            <tbody>${carRows || '<tr><td colspan="11" style="text-align:center;color:var(--ink-3)">暂无物理载具配置</td></tr>'}</tbody>
          </table>
        </div>

        <div class="ns-param-card">
          <h3>👷 配料发料区班组与日产能（Kitting Workcenters）</h3>
          ${editable ? `
          <div class="ns-add-form">
            <input class="ns-input ns-input-sm" id="pcWcCode" placeholder="工位码如 KIT-01">
            <input class="ns-input ns-input-md" id="pcWcName" placeholder="发料区名称">
            <input class="ns-input ns-input-sm" id="pcWcTeam" placeholder="班组名">
            <select class="ns-select" id="pcWcMat"><option value="ALL">通用</option><option value="CS">碳钢(CS)</option><option value="SS">不锈钢(SS)</option></select>
            <input class="ns-input" id="pcWcDnMin" type="number" style="width:68px" title="最小DN" value="15">
            <input class="ns-input" id="pcWcDnMax" type="number" style="width:68px" title="最大DN" value="1200">
            <input class="ns-input" id="pcWcHead" type="number" style="width:68px" title="配置人数" value="2">
            <input class="ns-input" id="pcWcCap" type="number" style="width:74px" title="日产能参考值" value="60">
            <input class="ns-input" id="pcWcStd" type="number" style="width:74px" title="单件标工(分)" value="10">
            <button class="btn primary" id="pcSaveWc" type="button">+ 保存配料工位</button>
          </div>` : ''}
          <table class="ns-table">
            <thead>
              <tr><th>代码</th><th>配料区名称</th><th>班组</th><th>材质</th><th class="ns-num">适配DN</th><th class="ns-num">定员与日工时</th><th class="ns-num">日产能参考</th><th class="ns-num">标准工时</th><th>操作</th></tr>
            </thead>
            <tbody>${wcRows || '<tr><td colspan="9" style="text-align:center;color:var(--ink-3)">暂无配料工位</td></tr>'}</tbody>
          </table>
        </div>
      </div>`;

    const jumpBtn = $('pcJumpToKittingTab');
    if (jumpBtn) jumpBtn.onclick = () => bridge().switchView('nesting', 'kitting');

    const btnKc = $('pcSaveKc');
    if (btnKc) {
      btnKc.onclick = async () => {
        try {
          const res = await apiFetch('/api/schedule/kitting-config', {
            small_max_dn: Number($('pcKcSmDn').value),
            medium_max_dn: Number($('pcKcMdDn').value),
            default_shift_hours: Number($('pcKcShiftH').value),
            small_min_per_spool: Number($('pcKcSmMin').value),
            medium_min_per_spool: Number($('pcKcMdMin').value),
            large_min_per_spool: Number($('pcKcLgMin').value),
            carrier_setup_min: Number($('pcKcSetupMin').value),
            min_lead_days: Number($('pcKcMinLead').value),
            max_lead_days: Number($('pcKcMaxLead').value),
            split_by_dn_band: $('pcKcSplitDn').checked ? 1 : 0,
            allow_cross_day_split: $('pcKcCrossDay').checked ? 1 : 0,
            require_full_pallet_cut: $('pcKcFullCut').checked ? 1 : 0,
            small_pallet_merge_mode: $('pcKcMergeMode').value,
          });
          ST.schedCfg.kitting_config = res.kitting_config;
          toast('配料核心规则已保存');
          renderParamKittingConfig(host);
        } catch (e) { toast(e.message, true); }
      };
    }

    const bandSel = $('pcCarBand');
    const typeSel = $('pcCarType');
    if (bandSel && typeSel) {
      bandSel.onchange = () => {
        if (bandSel.value === 'large') typeSel.value = 'ground_slot';
        else if (bandSel.value === 'medium') typeSel.value = 'long_rack';
        else typeSel.value = 'steel_pallet';
      };
    }

    const btnCar = $('pcSaveCar');
    if (btnCar) {
      btnCar.onclick = async () => {
        const code = ($('pcCarCode').value || '').trim();
        const name = ($('pcCarName').value || '').trim();
        if (!code || !name) { toast('载具代码与名称必填', true); return; }
        try {
          await apiFetch('/api/schedule/kitting-carrier', {
            code, name,
            dn_band: $('pcCarBand').value,
            carrier_type: $('pcCarType').value,
            material_scope: $('pcCarMat').value,
            max_spools: Number($('pcCarMaxSp').value),
            max_weight_kg: Number($('pcCarMaxWt').value),
            max_inch_dia: Number($('pcCarMaxIn').value),
            total_pool_qty: Number($('pcCarPool').value),
            buffer_slot_cap: Number($('pcCarBuf').value),
            enabled: 1,
          });
          toast('物理载具配置已保存');
          ST.schedCfg = await apiFetch('/api/schedule/config');
          renderParamKittingConfig(host);
        } catch (e) { toast(e.message, true); }
      };
    }

    host.querySelectorAll('[data-pc-del-car]').forEach(btn => {
      btn.onclick = async () => {
        if (!window.confirm('确认删除载具「' + btn.dataset.pcDelCar + '」？')) return;
        try {
          await apiFetch('/api/schedule/kitting-carrier/delete', { code: btn.dataset.pcDelCar });
          toast('已删除载具记录');
          ST.schedCfg = await apiFetch('/api/schedule/config');
          renderParamKittingConfig(host);
        } catch (e) { toast(e.message, true); }
      };
    });

    const btnWc = $('pcSaveWc');
    if (btnWc) {
      btnWc.onclick = async () => {
        const code = ($('pcWcCode').value || '').trim();
        const name = ($('pcWcName').value || '').trim();
        if (!code || !name) { toast('工位代码与名称必填', true); return; }
        try {
          await apiFetch('/api/schedule/workcenter', {
            stage: 'kitting',
            code, name,
            team_name: ($('pcWcTeam').value || '').trim() || name,
            material_scope: $('pcWcMat').value,
            dn_min: Number($('pcWcDnMin').value || 15),
            dn_max: Number($('pcWcDnMax').value || 1200),
            headcount: Number($('pcWcHead').value || 2),
            daily_cap_value: Number($('pcWcCap').value || 60),
            cap_unit: 'spool',
            std_min_per_unit: Number($('pcWcStd').value || 10),
            enabled: 1,
          });
          toast('配料工位配置已保存');
          ST.schedCfg = await apiFetch('/api/schedule/config');
          renderParamKittingConfig(host);
        } catch (e) { toast(e.message, true); }
      };
    }

    host.querySelectorAll('[data-pc-del-wc]').forEach(btn => {
      btn.onclick = async () => {
        if (!window.confirm('确认删除配料工位「' + btn.dataset.pcDelWc + '」？')) return;
        try {
          await apiFetch('/api/schedule/workcenter/delete', { code: btn.dataset.pcDelWc });
          toast('已删除配料工位');
          ST.schedCfg = await apiFetch('/api/schedule/config');
          renderParamKittingConfig(host);
        } catch (e) { toast(e.message, true); }
      };
    });
  }

  /* ---------- 4. 托盘配料与发料工作台（Tab 4，单源迁自 stage_planner.js） ---------- */
  async function loadKittingWorkspace() {
    ST.kit.loading = true;
    render();
    try {
      const qs = new URLSearchParams();
      if (ST.kit.runId) qs.set('run_id', ST.kit.runId);
      if (ST.kit.projectNo) qs.set('project_no', ST.kit.projectNo);
      const ov = await apiFetch('/api/stage-plan/overview?' + qs.toString());
      ST.kit.overview = ov;
      if (ov.active_run && !ST.kit.runId) ST.kit.runId = ov.active_run.run_id;
      if (!ST.kit.projectNo && ov.projects && ov.projects.length) {
        ST.kit.projectNo = ov.projects[0].project_no || '';
      }
      await Promise.all([loadKittingItems(), loadKittingReadiness()]);
    } catch (e) {
      toast(e.message || '加载配料工作台失败', true);
    } finally {
      ST.kit.loading = false;
      render();
    }
  }

  async function loadKittingItems() {
    if (!ST.kit.runId) {
      ST.kit.itemsData = { items: [], total: 0, page: 1, page_size: 40 };
      return;
    }
    const qs = new URLSearchParams({
      run_id: ST.kit.runId,
      stage: 'kitting',
      page: '1',
      page_size: '50',
    });
    if (ST.kit.filterWc) qs.set('workcenter_code', ST.kit.filterWc);
    if (ST.kit.filterDate) qs.set('plan_date', ST.kit.filterDate);
    if (ST.kit.filterQ) qs.set('q', ST.kit.filterQ);
    try {
      ST.kit.itemsData = await apiFetch('/api/stage-plan/items?' + qs.toString());
    } catch (_) {
      ST.kit.itemsData = { items: [], total: 0, page: 1, page_size: 50 };
    }
  }

  async function loadKittingReadiness() {
    const qs = new URLSearchParams({ page: '1', page_size: '30' });
    if (ST.kit.projectNo) qs.set('project_no', ST.kit.projectNo);
    if (ST.kit.readinessStatus && ST.kit.readinessStatus !== 'all') qs.set('status', ST.kit.readinessStatus);
    if (ST.kit.readinessQ) qs.set('q', ST.kit.readinessQ);
    try {
      ST.kit.readiness = await apiFetch('/api/schedule/readiness?' + qs.toString());
    } catch (_) {
      ST.kit.readiness = { items: [], total: 0, status_counts: {} };
    }
  }

  async function generateKittingPlan() {
    ST.kit.generating = true;
    render();
    try {
      const res = await apiFetch('/api/stage-plan/generate', {
        project_no: ST.kit.projectNo,
        start_date: ST.kit.startDate,
        horizon_days: Number(ST.kit.horizonDays) || 21,
      });
      ST.kit.runId = res.run_id || '';
      toast('配料波次计划已生成');
      await loadKittingWorkspace();
    } catch (e) {
      toast(e.message || '生成配料计划失败', true);
    } finally {
      ST.kit.generating = false;
      render();
    }
  }

  async function publishKittingPlan() {
    if (!ST.kit.runId) return;
    try {
      await apiFetch('/api/stage-plan/publish', { run_id: ST.kit.runId });
      toast('配料与发料计划已正式发布');
      await loadKittingWorkspace();
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function moveKittingItem(itemId, planDate, wcCode) {
    try {
      await apiFetch('/api/stage-plan/item/move', {
        item_id: Number(itemId),
        plan_date: planDate,
        workcenter_code: wcCode,
      });
      toast('已调整配料波次排程');
      await loadKittingWorkspace();
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function toggleShortage(projectNo, spoolNo, isShortage, onDone) {
    let reason = '';
    if (isShortage) {
      const input = window.prompt('请输入缺件原因（如：法兰/弯头未到货）：', '配件未齐套');
      if (input === null) return;
      reason = input.trim() || '人工标记缺件';
    }
    try {
      await apiFetch('/api/schedule/shortage', {
        project_no: projectNo,
        spool_no: spoolNo,
        is_shortage: isShortage ? 1 : 0,
        reason,
      });
      toast(isShortage ? ('已标记缺件：' + spoolNo) : ('已解除缺件：' + spoolNo));
      if (typeof onDone === 'function') await onDone();
    } catch (e) {
      toast(e.message, true);
    }
  }

  /* ---------- 5. 视图渲染 ---------- */
  function renderJobBar() {
    const jobOpts = ST.jobs.map(j =>
      `<option value="${esc(j.id)}" ${j.id === ST.activeJobId ? 'selected' : ''}>${esc(j.name)} (${j.segment_count || 0}段 · ${j.status === 'solved' ? '已求解' : '草稿'})</option>`
    ).join('');

    const curDevVal = (ST.job && ST.job.device_mode === 'manual' && ST.job.device_code) ? ST.job.device_code : 'auto';
    const devOpts = `<option value="auto" ${curDevVal === 'auto' ? 'selected' : ''}>按管径自动匹配下料设备</option>` +
      ST.devices.filter(d => d.enabled).map(d =>
        `<option value="${esc(d.code)}" ${curDevVal === d.code ? 'selected' : ''}>指定设备：${esc(d.name)} (缝${d.kerf_mm}/修${Number(d.trim_head_mm) + Number(d.trim_tail_mm)}mm)</option>`
      ).join('');

    const fbStr = ST.job && ST.job.fallback_lengths_list ? ST.job.fallback_lengths_list.join(',') : '6000,12000';
    const useRem = ST.job ? !!ST.job.use_remnants : true;
    const curProj = (ST.job && ST.job.project_no) || '';
    const projOpts = `<option value="">-- 绑定项目需求计划(SSOT) --</option>` +
      ST.projects.map(pr =>
        `<option value="${esc(pr.project_no)}" ${curProj === pr.project_no ? 'selected' : ''}>${esc(pr.project_no)} (需求${pr.demand_count}条 · 管段${pr.spool_count}根)</option>`
      ).join('');

    return `
      <div class="ns-jobbar">
        <div class="ns-jobbar-left">
          <select class="ns-select" id="nsJobSel" title="切换套料任务">
            ${jobOpts || '<option value="">暂无套料任务，请新建</option>'}
          </select>
          ${canEdit() ? `<button class="btn" id="nsBtnNewJob" type="button">+ 新建任务</button>` : ''}
          ${canEdit() && ST.activeJobId ? `<button class="ns-btn-xs ns-btn-danger" id="nsBtnDelJob" type="button">删除</button>` : ''}
          <select class="ns-select" id="nsProjSel" style="min-width:190px" title="以项目看板需求计划为唯一排产优先级源">${projOpts}</select>
          ${canEdit() && ST.activeJobId ? `<button class="btn" id="nsBtnEnrich" type="button" title="从项目台账同步内表面处理并从项目需求计划拉取交期">🔄 同步项目需求与表面处理</button>` : ''}
        </div>
        <div class="ns-jobbar-right">
          <select class="ns-select" id="nsDevModeSel" style="min-width:160px">${devOpts}</select>
          <input class="ns-input ns-input-md" id="nsFallbackInp" value="${esc(fbStr)}" title="当不定尺库存不足时，允许补领的候选定尺(mm)，逗号分隔" placeholder="补料定尺如 6000,12000">
          <label style="font-size:12.5px;display:inline-flex;align-items:center;gap:4px;cursor:pointer">
            <input type="checkbox" id="nsUseRemChk" ${useRem ? 'checked' : ''}> 余料(${ST.workshopRemnantCount})
          </label>
          <label style="font-size:12.5px;display:inline-flex;align-items:center;gap:4px;cursor:pointer" title="勾选后超长下料段将被自动隔离并给出拆分/增配定尺建议，不阻断其余管段套料">
            <input type="checkbox" id="nsIsolateOvChk" ${ST.isolateOversize ? 'checked' : ''}> 隔离超长件
          </label>
          ${canEdit() ? `<button class="btn" id="nsBtnSolve" type="button" ${ST.solving || ST.scheduling ? 'disabled' : ''}>${ST.solving ? '套料中…' : '⚡ 仅套料'}</button>` : ''}
          ${canEdit() ? `<button class="btn primary" id="nsBtnSolveSched" type="button" ${ST.solving || ST.scheduling ? 'disabled' : ''}>${ST.scheduling ? '排程中…' : '🚀 一键套料并排程派工'}</button>` : ''}
        </div>
      </div>`;
  }

  function renderTabs() {
    const resGroups = (ST.job && ST.job.result && ST.job.result.groups) ? ST.job.result.groups.length : 0;
    const totalSegQty = ST.segments.reduce((a, b) => a + (Number(b.qty) || 1), 0);
    const totalStkQty = ST.stock.reduce((a, b) => a + (Number(b.qty) || 1), 0);
    const kitCount = (ST.kit.overview && ST.kit.overview.active_run && ST.kit.overview.active_run.summary)
      ? (ST.kit.overview.active_run.summary.kitting_spools || 0) : '';
    const tabs = [
      { id: 'segments', label: '① 下料段明细', badge: totalSegQty },
      { id: 'stock', label: '② 母料与余料池', badge: totalStkQty },
      { id: 'result', label: '③ 套料排产与派工', badge: resGroups ? (resGroups + '组') : '未算' },
      { id: 'kitting', label: '④ 托盘配料与发料', badge: kitCount !== '' ? (kitCount + '根') : '配料' },
    ];
    return `
      <div class="ns-tabs" style="display:flex;align-items:center;justify-content:space-between;gap:8px">
        <div class="ns-tab-list">
          ${tabs.map(t => `<button class="ns-tab ${ST.tab === t.id ? 'active' : ''}" data-ns-tab="${t.id}" type="button">${t.label}<span class="ns-tab-badge">${t.badge}</span></button>`).join('')}
        </div>
        <button class="btn" id="nsGoParamCenter" type="button" style="font-size:12px;padding:4px 10px">⚙ 参数中心</button>
      </div>`;
  }

  function tierBadgeHtml(tier) {
    const t = Number(tier || 3);
    const lbl = (ST.tierLabels && ST.tierLabels[t]) || (t === 1 ? 'T1-涂塑/FBE/成品管(穿舱件)' : (t === 2 ? 'T2-内环氧/镀锌/酸洗' : 'T3-无表面处理/常规'));
    return `<span class="ns-tier-pill ns-tier-${t}">${esc(lbl)}</span>`;
  }

  function renderSegmentsTab() {
    let t1Cnt = 0, t2Cnt = 0, t3Cnt = 0, unmCnt = 0, noDueCnt = 0;
    const unmList = [], noDueList = [];
    ST.segments.forEach(s => {
      const q = Number(s.qty || 1);
      const t = Number(s.surface_tier || 3);
      if (t === 1) t1Cnt += q;
      else if (t === 2) t2Cnt += q;
      else t3Cnt += q;
      if (s.match_status === 'unmatched') {
        unmCnt += 1;
        if (unmList.length < 8) unmList.push(s.drawing_no);
      }
      if (!s.install_req_date) {
        noDueCnt += 1;
        const k = s.tray || s.block_no || s.drawing_no;
        if (k && !noDueList.includes(k) && noDueList.length < 8) noDueList.push(k);
      }
    });

    const tierStrip = `
      <div class="ns-tier-strip">
        <b>优先级分布：</b>
        <span class="ns-tier-pill ns-tier-1">T1 涂塑/FBE/成品管(穿舱件)：${t1Cnt} 段</span>
        <span class="ns-tier-pill ns-tier-2">T2 内环氧/镀锌/酸洗：${t2Cnt} 段</span>
        <span class="ns-tier-pill ns-tier-3">T3 常规直发：${t3Cnt} 段</span>
        <span style="margin-left:auto;color:var(--muted);font-size:11.5px">同托盘/同分段严格按 <b>T1 &gt; T2 &gt; T3</b> 排程，默认禁止跨档混套</span>
      </div>`;

    const warnParts = [];
    if (unmCnt > 0) {
      warnParts.push(`⚠ <b>${unmCnt} 条下料段未匹配到项目管段台账（project_spools）</b>，当前按 T3 暂定，请核对管段号/图号：${esc(unmList.join('、'))}${unmCnt > unmList.length ? ' 等' : ''}`);
    }
    if (ST.segments.length > 0 && noDueCnt > 0) {
      warnParts.push(`⚠ <b>${noDueCnt} 条下料段尚未匹配到项目需求交期（project_demand_plans）</b>，排程时将自动排在有交期托盘之后：${esc(noDueList.join('、'))}${noDueList.length >= 8 ? ' 等' : ''}`);
    }
    const warnHtml = warnParts.length ? `<div class="ns-warn-box">${warnParts.join('<br>')}</div>` : '';

    const statusMap = {
      matched: '<span style="color:#16a34a;font-weight:600">已匹配台账</span>',
      manual_surface: '<span style="color:#2563eb">表内手工指定</span>',
      unmatched: '<span style="color:#dc2626;font-weight:600">⚠ 未匹配台账</span>',
      pending: '<span style="color:var(--muted)">待同步</span>',
    };

    const rows = ST.segments.map((s, i) => `
      <tr>
        <td class="ns-num">${i + 1}</td>
        <td><b>${esc(s.drawing_no)}</b>${s.spool_type ? `<span class="ns-type-badge">${esc(s.spool_type)}</span>` : ''}${s.spool_no && s.spool_no !== s.drawing_no ? `<div style="font-size:11px;color:var(--muted)">管段:${esc(s.spool_no)}</div>` : ''}</td>
        <td>${esc(s.material)}</td>
        <td>${esc(s.nps_raw)} <span style="color:var(--muted)">(d=${s.d})</span></td>
        <td class="ns-num"><b>${Number(s.len_mm).toFixed(0)}</b></td>
        <td class="ns-num">${s.qty}</td>
        <td>${esc(s.bevel_code)}</td>
        <td>${esc(s.tray || '-')}${s.block_no ? `<div style="font-size:11px;color:var(--muted)">分段:${esc(s.block_no)}</div>` : ''}</td>
        <td>${esc(s.in_surface || '-')}</td>
        <td>${tierBadgeHtml(s.surface_tier)}</td>
        <td>${s.install_req_date ? `<b>${esc(s.install_req_date)}</b>` : '<span style="color:var(--muted)">未排交期</span>'}</td>
        <td>${statusMap[s.match_status] || statusMap.pending}</td>
        <td>${canEdit() ? `<button class="ns-btn-xs ns-btn-danger" data-del-seg="${s.id}" type="button">删</button>` : ''}</td>
      </tr>`).join('');

    return `
      <div class="ns-toolbar">
        <div class="ns-toolbar-group">
          <a class="btn" href="/api/nesting/template-cut-segments" download="1、下料段模板.xlsx">⬇ 1、下料段模板</a>
          <a class="btn" href="/api/nesting/template" download>⬇ 通用 2A 模板</a>
          ${canEdit() ? `<label class="btn primary" style="cursor:pointer">⬆ 导入下料段 Excel<input type="file" id="nsSegFile" accept=".xlsx,.xlsm" style="display:none"></label>` : ''}
          ${canEdit() ? `<button class="btn" id="nsBtnToggleSegAdd" type="button">${ST.showSegAdd ? '收起录入' : '+ 手工录入'}</button>` : ''}
          <span style="font-size:11.5px;color:var(--muted)">支持「管段号 / 管段类型(成品管·穿舱件) / 内表面处理 / 分段号」列，自动同步台账与交期</span>
        </div>
      </div>
      ${tierStrip}
      ${warnHtml}
      ${canEdit() && ST.showSegAdd ? `
      <div class="ns-add-form">
        <input class="ns-input ns-input-md" id="nsSegDraw" placeholder="图号如 K001-101-P1">
        <input class="ns-input ns-input-md" id="nsSegMat" placeholder="材质如 ASTM A106B" value="ASTM A106B">
        <input class="ns-input ns-input-sm" id="nsSegNps" placeholder="管径 NPS 6">
        <input class="ns-input ns-input-sm" id="nsSegThk" placeholder="壁厚 SCH40">
        <input class="ns-input ns-input-sm" id="nsSegLen" type="number" placeholder="长度(mm)">
        <input class="ns-input" id="nsSegQty" type="number" value="1" min="1" style="width:56px" title="数量">
        <select class="ns-select" id="nsSegBevel" style="min-width:86px">
          <option value="BE-BE">BE-BE</option><option value="BE-PE">BE-PE</option><option value="PE-PE">PE-PE</option>
        </select>
        <input class="ns-input ns-input-sm" id="nsSegTray" placeholder="托盘号">
        <input class="ns-input ns-input-sm" id="nsSegType" placeholder="管段类型如 成品管">
        <button class="btn primary" id="nsBtnAddSeg" type="button">确定录入</button>
      </div>` : ''}
      <div class="ns-scroll-pane">
        ${ST.segments.length ? `
          <table class="ns-table">
            <thead>
              <tr>
                <th class="ns-num">#</th><th>图号/管段号</th><th>材质</th><th>管径</th>
                <th class="ns-num">长度(mm)</th><th class="ns-num">数量</th><th>坡口</th><th>托盘/分段</th>
                <th>内表面处理</th><th>优先级档位</th><th>需求交期</th><th>台账匹配</th><th>操作</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>` : `<div class="ns-empty">暂无下料段明细。请先下载《1、下料段模板.xlsx》导入，或点击上方快速录入。</div>`}
      </div>`;
  }

  function renderStockTab() {
    const rows = ST.stock.map((s, i) => `
      <tr>
        <td class="ns-num">${i + 1}</td>
        <td><b>${esc(s.stock_no)}</b></td>
        <td>${esc(s.material)}</td>
        <td>${esc(s.nps_raw)} <span style="color:var(--muted)">(d=${s.d})</span></td>
        <td class="ns-num"><b>${Number(s.len_mm).toFixed(0)}</b></td>
        <td class="ns-num">${s.qty}</td>
        <td>${esc(s.heat_no || '-')}</td>
        <td><span class="ns-tag ns-tag-stk">${s.job_id ? '本任务专属' : '车间共享'}</span></td>
        <td>${canEdit() ? `<button class="ns-btn-xs ns-btn-danger" data-del-stk="${s.id}" type="button">删</button>` : ''}</td>
      </tr>`).join('');

    const remNote = ST.remnants.length
      ? `车间余料库当前可用 <b>${ST.remnants.length}</b> 根（求解时将按同材质同管径自动优先消化）`
      : '车间余料库当前暂无可用余料记录';

    return `
      <div class="ns-toolbar">
        <div class="ns-toolbar-group">
          <a class="btn" href="/api/nesting/stock-template" download>⬇ 不定尺母料模板</a>
          <a class="btn" href="/api/nesting/template-raw-materials" download="2、原材料模板.xlsx">⬇ 2、原材料模板</a>
          ${canEdit() ? `<label class="btn primary" style="cursor:pointer">⬆ 导入不定尺母料 Excel<input type="file" id="nsStkFile" accept=".xlsx,.xlsm" style="display:none"></label>` : ''}
          ${canEdit() ? `<button class="btn" id="nsBtnToggleStkAdd" type="button">${ST.showStkAdd ? '收起录入' : '+ 手工添加'}</button>` : ''}
          <span style="font-size:11.5px;color:var(--muted)">${remNote}</span>
        </div>
      </div>
      ${canEdit() && ST.showStkAdd ? `
      <div class="ns-add-form">
        <input class="ns-input ns-input-md" id="nsStkNo" placeholder="母料编号如 STK-6-01">
        <input class="ns-input ns-input-md" id="nsStkMat" placeholder="材质如 ASTM A106B" value="ASTM A106B">
        <input class="ns-input ns-input-sm" id="nsStkNps" placeholder="管径 NPS 6">
        <input class="ns-input ns-input-sm" id="nsStkLen" type="number" placeholder="实际长度(mm)">
        <input class="ns-input" id="nsStkQty" type="number" value="1" min="1" style="width:56px" title="根数">
        <input class="ns-input ns-input-sm" id="nsStkHeat" placeholder="炉批号">
        <button class="btn primary" id="nsBtnAddStk" type="button">确定添加</button>
      </div>` : ''}
      <div class="ns-scroll-pane">
        ${ST.stock.length ? `
          <table class="ns-table">
            <thead>
              <tr>
                <th class="ns-num">#</th><th>母料编号</th><th>材质</th><th>管径</th>
                <th class="ns-num">实测长度(mm)</th><th class="ns-num">根数</th><th>炉批号</th><th>范围</th><th>操作</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>` : `<div class="ns-empty">暂未录入在库不定尺母料。不录入时，求解器将直接使用顶部「补料定尺」与车间余料库进行套料。</div>`}
      </div>`;
  }

  function renderDispatchPanel(batchOpts, curBatch) {
    const zipUrl = bridge().deliverablesZipUrl(curBatch);
    const delivBtns = ST.deliverables.length
      ? ST.deliverables.map(d => {
          const isWorker = /工人|派工/.test(d.name || '');
          return `<a class="btn ${isWorker ? 'primary' : ''}" href="${esc(d.url)}" download style="font-size:12px;padding:4px 9px">${isWorker ? '👷 ' : '📄 '}${esc(d.name)}</a>`;
        }).join('')
      : '<span style="font-size:12px;color:var(--ink-3)">当前批次尚未生成派工单，请点击「🚀 一键套料并排程派工」或「⚡ 一键重跑四阶段」。</span>';

    return `
      <div class="ns-param-card" style="margin-bottom:8px;padding:10px 12px">
        <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:8px">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <b style="font-size:13px">📋 派工单与交付表下发</b>
            <select class="ns-select" id="nsPushBatchSel" style="min-width:140px">${batchOpts}</select>
            ${canEdit() ? `
              <button class="btn" id="nsBtnPushBatch" type="button">推送套料至批次</button>
              <button class="btn" id="nsBtnRerunStages" type="button" ${ST.runningStages ? 'disabled' : ''}>${ST.runningStages ? '排程中…' : '⚡ 一键重跑四阶段'}</button>
            ` : ''}
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            ${zipUrl && ST.deliverables.length ? `<a class="btn" href="${esc(zipUrl)}" download style="font-size:12px;padding:4px 9px">📦 打包下载全部交付表 (ZIP)</a>` : ''}
            <a class="btn" href="/api/nesting/export?job_id=${encodeURIComponent(ST.activeJobId)}" download style="font-size:12px;padding:4px 9px">⬇ 套料清单 (.xlsx)</a>
            <a class="btn" href="/api/nesting/export-picking?job_id=${encodeURIComponent(ST.activeJobId)}" download style="font-size:12px;padding:4px 9px">📦 领料与余料回库单</a>
            ${canEdit() ? `
              <button class="btn" id="nsBtnCommitRem" type="button" style="font-size:12px;padding:4px 9px">♻ 完工回库与核销</button>
              <button class="btn" id="nsBtnReleaseInv" type="button" style="font-size:12px;padding:4px 9px" title="释放当前任务预占的余料与不定尺母料">🔓 释放库存占用</button>
            ` : ''}
          </div>
        </div>
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">${delivBtns}</div>
      </div>`;
  }

  function renderResultTab() {
    const res = ST.job && ST.job.result ? ST.job.result : null;
    const batches = bridge().getBatches();
    const curBatch = ST.deliverablesBatch || (ST.job && ST.job.batch) || bridge().getBatch() || 'F502-J001';
    const batchList = (Array.isArray(batches) && batches.length)
      ? batches
      : [{ id: curBatch, name: curBatch }];
    const batchOpts = batchList.map(b =>
      `<option value="${esc(b.id)}" ${b.id === curBatch ? 'selected' : ''}>${esc(b.name || b.id)}</option>`
    ).join('');

    if (!res || !res.groups || !res.groups.length) {
      return `
        ${renderDispatchPanel(batchOpts, curBatch)}
        <div class="ns-scroll-pane"><div class="ns-empty">尚未执行联合套料。请先确认下料段明细与参数中心配置，点击右上角 <b>「🚀 一键套料并排程派工」</b>。</div></div>`;
    }

    const kpisHtml = `
      <div class="ns-kpis">
        <div class="ns-kpi"><div class="ns-kpi-lbl">综合材料利用率</div><div class="ns-kpi-val good">${Number(res.overall_utilization_pct || 0).toFixed(2)}%</div><div class="ns-kpi-sub">净需求 ${(res.total_demand_mm / 1000).toFixed(2)}m / 消耗 ${(res.total_consumed_mm / 1000).toFixed(2)}m</div></div>
        <div class="ns-kpi"><div class="ns-kpi-lbl">消化车间余料</div><div class="ns-kpi-val brand">${res.used_remnants || 0} 根</div><div class="ns-kpi-sub">合计 ${((res.reused_remnant_mm || 0) / 1000).toFixed(2)}m</div></div>
        <div class="ns-kpi"><div class="ns-kpi-lbl">耗用在库不定尺</div><div class="ns-kpi-val">${res.stock_pool_used || 0} 根</div><div class="ns-kpi-sub">合计 ${((res.stock_pool_mm || 0) / 1000).toFixed(2)}m</div></div>
        <div class="ns-kpi"><div class="ns-kpi-lbl">需补领标准新料</div><div class="ns-kpi-val">${res.new_stock_used || 0} 根</div><div class="ns-kpi-sub">较零余料基线省 ${Number(res.new_steel_saving_pct || 0).toFixed(1)}%</div></div>
        <div class="ns-kpi"><div class="ns-kpi-lbl">新产可回库余料</div><div class="ns-kpi-val good">${res.new_reusable_count || 0} 根</div><div class="ns-kpi-sub">合计 ${((res.new_reusable_mm || 0) / 1000).toFixed(2)}m</div></div>
      </div>`;

    const ovList = Array.isArray(res.oversize_segments) ? res.oversize_segments : [];
    const ovWarnHtml = ovList.length ? `
      <div class="ns-warn-banner" style="margin-bottom:8px;padding:8px 12px;border-radius:8px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;font-size:12px">
        <b>⚠ 已隔离 ${ovList.length} 条超长下料段（不阻断其余管段排程）：</b>
        ${ovList.slice(0, 6).map(o => `${esc(o.id)} (${o.len_mm}mm · ${esc(o.advice || '')})`).join('；')}
      </div>` : '';

    const groupsHtml = res.groups.map(grp => {
      const pu = grp.device_params || grp.params_used || {};
      const binsHtml = (grp.bins || []).map(bn => {
        const L = Math.max(1, Number(bn.stock_len_mm || 1));
        const trimPct = (Number(bn.trim_loss_mm || 0) / L) * 100;
        const offPct = (Number(bn.offcut_mm || 0) / L) * 100;
        const srcBadge = bn.type === 'remnant'
          ? '<span class="ns-tag ns-tag-rem">车间余料</span>'
          : (bn.type === 'stock_pool' ? '<span class="ns-tag ns-tag-stk">在库不定尺</span>' : '<span class="ns-tag ns-tag-new">补领新料</span>');
        const offBadge = bn.reusable
          ? `<span class="ns-tag ns-tag-rem">可回库余料 ${bn.offcut_mm}mm</span>`
          : `<span class="ns-tag ns-tag-scrap">废料 ${bn.offcut_mm}mm</span>`;

        const segBars = (bn.segments || []).map((seg, idx) => {
          const kMm = Number(seg.eff_kerf_mm != null ? seg.eff_kerf_mm : (pu.kerf_mm || 0));
          const wPct = ((Number(seg.len_mm || 0) + kMm) / L) * 100;
          const cls = 'c' + ((idx % 5) + 1);
          const tip = `${seg.id} | 长度 ${seg.len_mm}mm | 切缝 ${kMm}mm | 坡口 ${seg.h} | 托盘 ${seg.raw_tray || seg.tray}`;
          return `<div class="ns-bar-seg ${cls}" style="width:${wPct.toFixed(3)}%" title="${esc(tip)}">${esc(seg.id)} (${seg.len_mm})</div>`;
        }).join('');

        return `
          <div class="ns-bin-row">
            <div class="ns-bin-head">
              <div>
                <b>${esc(bn.bin_id)}</b> ${srcBadge} ${tierBadgeHtml(bn.surface_tier)}
                ${bn.install_req_date ? `<span style="color:var(--muted)">交期 ${esc(bn.install_req_date)}</span>` : ''}
                ${bn.heat_no ? `<span style="color:var(--muted)">炉批 ${esc(bn.heat_no)}</span>` : ''}
                · 母料长 <b>${bn.stock_len_mm}mm</b> · 利用率 <b>${Number(bn.utilization_pct || 0).toFixed(1)}%</b>
                · 切缝 ${bn.kerf_loss_mm}mm ${bn.trim_loss_mm ? `· 修口/夹持 ${bn.trim_loss_mm}mm` : ''}
              </div>
              <div>托盘：${esc((bn.trays || []).join(', '))} · ${offBadge}</div>
            </div>
            <div class="ns-bar-track">
              ${trimPct > 0.2 ? `<div class="ns-bar-trim" style="width:${trimPct.toFixed(3)}%" title="端头修口/夹持余量 ${bn.trim_loss_mm}mm">修口</div>` : ''}
              ${segBars}
              ${offPct > 0.2 ? `<div class="${bn.reusable ? 'ns-bar-offcut-reus' : 'ns-bar-offcut-scrap'}" style="width:${offPct.toFixed(3)}%" title="剩余 ${bn.offcut_mm}mm">${bn.reusable ? '余' : '废'} ${bn.offcut_mm}</div>` : ''}
            </div>
          </div>`;
      }).join('');

      const errHtml = grp.error ? `<div class="ns-empty" style="color:#dc2626">${esc(grp.error)}</div>` : '';
      return `
        <div class="ns-group-card">
          <div class="ns-group-head">
            <div>
              ${grp.material_code ? `<span class="ns-tag ns-tag-stk">${esc(grp.material_code)}</span> ` : ''}
              <b>${esc(grp.mat || '未指定材质')} · NPS ${grp.d}${grp.wall_thk ? ' · ' + esc(grp.wall_thk) : ''}</b>
            </div>
            <div class="ns-group-meta">
              <span>匹配设备：<b>${esc(grp.device_name || grp.device_code || '默认')}</b></span>
              <span>切缝 ${pu.kerf_mm || 0}mm · 修口/夹持 ${(pu.trim_head_mm || 0) + (pu.trim_tail_mm || 0)}mm · 回库阈值 ${pu.min_reusable_mm || 500}mm</span>
              <span>求解器：${esc(grp.solver || '-')} (${grp.elapsed_ms != null ? grp.elapsed_ms : (grp.solve_time_ms || 0)}ms)</span>
              <span>利用率：<b>${Number(grp.utilization_pct || 0).toFixed(2)}%</b></span>
            </div>
          </div>
          ${errHtml || binsHtml}
        </div>`;
    }).join('');

    return `
      ${kpisHtml}
      ${ovWarnHtml}
      ${renderDispatchPanel(batchOpts, curBatch)}
      <div class="ns-scroll-pane">
        <div class="ns-plan-inner">${groupsHtml}</div>
      </div>`;
  }

  function renderKittingTab() {
    if (ST.kit.loading && !ST.kit.overview) {
      return '<div class="ns-scroll-pane"><div class="ns-empty">正在加载托盘配料与发料工作台…</div></div>';
    }
    const ov = ST.kit.overview || { active_run: null, runs: [], projects: [], workcenters: [], load_matrix: { dates: [], matrix: {} } };
    const run = ov.active_run;
    const summ = (run && run.summary) || {};
    const editable = canEdit();
    const kittingWcs = (ov.workcenters || []).filter(w => w.stage === 'kitting' && w.enabled);
    const projOpts = `<option value="">全部项目</option>` +
      (ov.projects || []).map(p => `<option value="${esc(p.project_no)}" ${ST.kit.projectNo === p.project_no ? 'selected' : ''}>${esc(p.project_no)}</option>`).join('');
    const runOpts = (ov.runs || []).map(r =>
      `<option value="${esc(r.run_id)}" ${ST.kit.runId === r.run_id ? 'selected' : ''}>${esc(r.run_id)} (${r.status === 'published' ? '已发布' : '草稿'})</option>`
    ).join('') || '<option value="">暂无配料排程记录</option>';

    // 负荷热力图
    const lm = ov.load_matrix || { dates: [], matrix: {} };
    const dates = (lm.dates || []).slice(0, 14);
    const kitMatrix = (lm.matrix && lm.matrix.kitting) || {};
    let matrixHtml = '';
    if (dates.length && kittingWcs.length) {
      const headCols = dates.map(d => `<th class="ns-num" style="min-width:54px">${esc(d.slice(5))}</th>`).join('');
      const bodyRows = kittingWcs.map(w => {
        const wcCells = kitMatrix[w.code] || {};
        const tds = dates.map(d => {
          const cell = wcCells[d];
          if (!cell || !cell.used) {
            return `<td class="ns-num" style="color:var(--ink-3);cursor:pointer" data-kit-cell-wc="${esc(w.code)}" data-kit-cell-date="${esc(d)}">-</td>`;
          }
          const pct = Math.round(Number(cell.pct || 0));
          const bg = pct > 100 ? '#fee2e2' : (pct >= 80 ? '#fef3c7' : '#dcfce7');
          const fg = pct > 100 ? '#991b1b' : (pct >= 80 ? '#92400e' : '#166534');
          return `<td class="ns-num" style="background:${bg};color:${fg};font-weight:600;cursor:pointer" data-kit-cell-wc="${esc(w.code)}" data-kit-cell-date="${esc(d)}" title="${esc(w.name)} ${d}: ${pct}%">${pct}%</td>`;
        }).join('');
        return `<tr><td><b>${esc(w.team_name || w.name)}</b> <span style="color:var(--ink-3)">${esc(w.code)}</span></td>${tds}</tr>`;
      }).join('');
      matrixHtml = `
        <div class="ns-param-card" style="margin-bottom:8px;padding:10px 12px">
          <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:6px">
            <b style="font-size:12.5px">📊 配料发料区日工时负荷热力图（点击单元格筛选明细）</b>
            ${(ST.kit.filterWc || ST.kit.filterDate) ? `<button class="ns-btn-xs btn" id="nsKitClearCell" type="button">清除筛选 (${esc(ST.kit.filterWc || '全部')} ${esc(ST.kit.filterDate || '')})</button>` : ''}
          </div>
          <div style="overflow-x:auto">
            <table class="ns-table"><thead><tr><th>配料班组 / 工位</th>${headCols}</tr></thead><tbody>${bodyRows}</tbody></table>
          </div>
        </div>`;
    }

    // 配料波次明细表
    const items = (ST.kit.itemsData && ST.kit.itemsData.items) || [];
    const bCn = { small: '小管', medium: '中管', large: '大管' };
    const itemRows = items.map(it => {
      const isGround = it.carrier_type === 'ground_slot';
      const wcSelectOpts = kittingWcs.map(w =>
        `<option value="${esc(w.code)}" ${it.workcenter_code === w.code ? 'selected' : ''}>${esc(w.team_name || w.name)} · ${esc(w.code)}</option>`
      ).join('');
      return `
        <tr data-kit-item-id="${it.id}">
          <td>${editable ? `<input type="date" class="ns-input kit-edit-date" value="${esc(it.plan_date)}" style="width:128px">` : esc(it.plan_date)}</td>
          <td>${editable ? `<select class="ns-select kit-edit-wc" style="min-width:130px">${wcSelectOpts}</select>` : `${esc(it.team_name)} · ${esc(it.workcenter_code)}`}</td>
          <td><b>${esc(it.project_no)}</b><div style="font-size:11px;color:var(--ink-3)">${esc(it.fab_pallet || '-')}</div></td>
          <td><b>${esc(it.spool_no)}</b></td>
          <td>${esc(it.material || '-')} · DN${esc(it.dn_mm || 0)} · <b>${esc(it.inch_dia)}"</b></td>
          <td>${esc(it.install_req_date || '-')}</td>
          <td><span class="ns-tag ${it.dn_band === 'large' ? 'ns-tag-scrap' : 'ns-tag-rem'}">${esc(bCn[it.dn_band] || it.dn_band || '-')}</span></td>
          <td>${esc(it.carrier_name || it.carrier_code || '-')}${isGround ? ' <span class="ns-tag ns-tag-scrap">不进铁托盘</span>' : ''}</td>
          <td>${esc(it.pack_label || it.note || '-')}</td>
          <td class="ns-num"><b>${it.labor_min != null ? Number(it.labor_min).toFixed(1) : '-'}</b> 分</td>
          ${editable ? `<td><button class="ns-btn-xs btn kit-btn-move" type="button">保存</button></td>` : ''}
        </tr>`;
    }).join('');

    // 可配料管段准入与人工缺件表
    const rItems = (ST.kit.readiness && ST.kit.readiness.items) || [];
    const rCounts = (ST.kit.readiness && ST.kit.readiness.status_counts) || {};
    const readyRows = rItems.map(r => {
      const isShort = !!r.is_shortage;
      return `
        <tr>
          <td><b>${esc(r.project_no)}</b></td>
          <td><b>${esc(r.spool_no)}</b></td>
          <td>${esc(r.fab_pallet || r.block_no || '-')}</td>
          <td>${esc(r.material || '-')} · DN${esc(r.dn_mm || 0)}</td>
          <td>${esc(r.install_req_date || '-')}</td>
          <td>${isShort ? `<span class="ns-tag ns-tag-scrap">缺件：${esc(r.shortage_reason || '未齐套')}</span>` : `<span class="ns-tag ns-tag-rem">${esc(r.readiness_status || '可配料')}</span>`}</td>
          <td>${editable ? `<button class="ns-btn-xs ${isShort ? 'btn' : 'ns-btn-danger'}" data-kit-short-proj="${esc(r.project_no)}" data-kit-short-spool="${esc(r.spool_no)}" data-kit-short-val="${isShort ? '0' : '1'}" type="button">${isShort ? '解除缺件' : '标记缺件'}</button>` : ''}</td>
        </tr>`;
    }).join('');

    return `
      <div class="ns-toolbar">
        <div class="ns-toolbar-group">
          <select class="ns-select" id="nsKitProjSel" style="min-width:130px">${projOpts}</select>
          <input type="date" class="ns-input" id="nsKitStartDate" value="${esc(ST.kit.startDate)}" style="width:132px">
          <input type="number" class="ns-input" id="nsKitHorizon" value="${ST.kit.horizonDays}" min="7" max="90" style="width:66px" title="排程天数">
          <select class="ns-select" id="nsKitRunSel" style="min-width:180px">${runOpts}</select>
          ${editable ? `<button class="btn primary" id="nsKitBtnGen" type="button" ${ST.kit.generating ? 'disabled' : ''}>${ST.kit.generating ? '生成中…' : '⚡ 一键生成配料计划'}</button>` : ''}
          ${editable && ST.kit.runId ? `<button class="btn" id="nsKitBtnPub" type="button">发布计划</button>` : ''}
          ${ST.kit.runId ? `<a class="btn" href="/api/stage-plan/export?run_id=${encodeURIComponent(ST.kit.runId)}" target="_blank">⬇ 导出 Excel</a>` : ''}
          <button class="btn" id="nsKitBtnConfig" type="button" style="margin-left:auto">⚙ 配料参数与载具</button>
        </div>
      </div>
      <div class="ns-kpis">
        <div class="ns-kpi"><div class="ns-kpi-lbl">已排配料管段</div><div class="ns-kpi-val brand">${summ.kitting_spools || 0} 根</div><div class="ns-kpi-sub">当前波次 ${esc(ST.kit.runId || '未生成')}</div></div>
        <div class="ns-kpi"><div class="ns-kpi-lbl">技术托盘 / 物理载具</div><div class="ns-kpi-val">${summ.kitting_tech_pallets || summ.kitting_pallets || 0} / ${summ.kitting_carriers || summ.kitting_pallets || 0}</div><div class="ns-kpi-sub">含铁托盘、长料架与大管位</div></div>
        <div class="ns-kpi"><div class="ns-kpi-lbl">可配料就绪管段</div><div class="ns-kpi-val good">${rCounts.kitting_ready || 0} 根</div><div class="ns-kpi-sub">人工标记缺件 ${rCounts.shortage || 0} 根</div></div>
        <div class="ns-kpi"><div class="ns-kpi-lbl">发料区超载格</div><div class="ns-kpi-val ${(lm.overload_cells || 0) > 0 ? 'warn' : 'good'}">${lm.overload_cells || 0} 格</div><div class="ns-kpi-sub">可点击下方热力图逐日微调</div></div>
      </div>
      <div class="ns-scroll-pane">
        ${matrixHtml}
        <div class="ns-param-card" style="margin-bottom:10px;padding:10px 12px">
          <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:8px">
            <b style="font-size:12.5px">🚚 配料波次日计划明细（共 ${ST.kit.itemsData.total || 0} 条）</b>
            <div style="display:flex;gap:6px;align-items:center">
              <input class="ns-input ns-input-md" id="nsKitItemQ" placeholder="搜管段/托盘/载具..." value="${esc(ST.kit.filterQ)}">
              <button class="btn" id="nsKitItemSearch" type="button">筛选</button>
            </div>
          </div>
          ${items.length ? `
            <table class="ns-table">
              <thead>
                <tr><th>计划日期</th><th>配料班组 / 工位</th><th>项目 / 托盘</th><th>管段号</th><th>材质 / DN / 寸径</th><th>安装需求日</th><th>管径档</th><th>物理载具</th><th>实体包号</th><th class="ns-num">标工(分)</th>${editable ? '<th>操作</th>' : ''}</tr>
              </thead>
              <tbody>${itemRows}</tbody>
            </table>` : '<div class="ns-empty">当前筛选条件下无配料波次明细，请点击上方「一键生成配料计划」。</div>'}
        </div>
        <div class="ns-param-card" style="padding:10px 12px">
          <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:8px">
            <b style="font-size:12.5px">✅ 可配料管段准入与人工缺件管理（共 ${ST.kit.readiness.total || 0} 条）</b>
            <div style="display:flex;gap:6px;align-items:center">
              <select class="ns-select" id="nsKitReadyStatus">
                <option value="kitting_ready" ${ST.kit.readinessStatus === 'kitting_ready' ? 'selected' : ''}>仅可配料 (${rCounts.kitting_ready || 0})</option>
                <option value="shortage" ${ST.kit.readinessStatus === 'shortage' ? 'selected' : ''}>仅人工缺件 (${rCounts.shortage || 0})</option>
                <option value="all" ${ST.kit.readinessStatus === 'all' ? 'selected' : ''}>全部管段</option>
              </select>
              <input class="ns-input ns-input-md" id="nsKitReadyQ" placeholder="搜管段号/托盘..." value="${esc(ST.kit.readinessQ)}">
              <button class="btn" id="nsKitReadySearch" type="button">查询</button>
            </div>
          </div>
          ${rItems.length ? `
            <table class="ns-table">
              <thead><tr><th>项目</th><th>管段号</th><th>托盘/分段</th><th>材质/DN</th><th>安装需求日</th><th>准入/缺件状态</th><th>操作</th></tr></thead>
              <tbody>${readyRows}</tbody>
            </table>` : '<div class="ns-empty">当前条件下暂无准入管段记录。</div>'}
        </div>
      </div>`;
  }

  function render() {
    const root = $('nsRoot');
    if (!root) return;
    if (ST.loading && !ST.jobs.length && !ST.devices.length && ST.tab !== 'kitting') {
      root.innerHTML = '<div class="ns-empty">正在加载套料排产与配料工作台…</div>';
      return;
    }
    let tabBody = '';
    if (ST.tab === 'segments') tabBody = renderSegmentsTab();
    else if (ST.tab === 'stock') tabBody = renderStockTab();
    else if (ST.tab === 'result') tabBody = renderResultTab();
    else tabBody = renderKittingTab();

    const topBar = ST.tab === 'kitting' ? '' : renderJobBar();
    root.innerHTML = topBar + renderTabs() + `<div class="ns-body">${tabBody}</div>`;
    bindEvents();
  }

  function bindEvents() {
    const jobSel = $('nsJobSel');
    if (jobSel) {
      jobSel.onchange = async () => {
        if (!jobSel.value) return;
        await loadJobDetail(jobSel.value);
        await loadDeliverablesForBatch((ST.job && ST.job.batch) || bridge().getBatch());
        render();
      };
    }
    const btnNew = $('nsBtnNewJob');
    if (btnNew) btnNew.onclick = createJob;
    const btnDel = $('nsBtnDelJob');
    if (btnDel) btnDel.onclick = deleteCurrentJob;
    const btnSolve = $('nsBtnSolve');
    if (btnSolve) btnSolve.onclick = runSolve;
    const btnSolveSched = $('nsBtnSolveSched');
    if (btnSolveSched) btnSolveSched.onclick = () => runSolveAndSchedule();
    const btnEnrich = $('nsBtnEnrich');
    if (btnEnrich) btnEnrich.onclick = enrichJob;

    const btnParam = $('nsGoParamCenter');
    if (btnParam) {
      btnParam.onclick = () => bridge().switchView('import', ST.tab === 'kitting' ? 'kitting_config' : 'cutting_devices');
    }

    document.querySelectorAll('[data-ns-tab]').forEach(btn => {
      btn.onclick = () => {
        const next = btn.dataset.nsTab;
        ST.tab = next;
        if (next === 'kitting') {
          loadKittingWorkspace();
        } else {
          render();
        }
      };
    });

    const segFile = $('nsSegFile');
    if (segFile) segFile.onchange = () => { if (segFile.files[0]) importExcel('segments', segFile.files[0]); };
    const stkFile = $('nsStkFile');
    if (stkFile) stkFile.onchange = () => { if (stkFile.files[0]) importExcel('stock', stkFile.files[0]); };

    const btnTogSeg = $('nsBtnToggleSegAdd');
    if (btnTogSeg) btnTogSeg.onclick = () => { ST.showSegAdd = !ST.showSegAdd; render(); };
    const btnTogStk = $('nsBtnToggleStkAdd');
    if (btnTogStk) btnTogStk.onclick = () => { ST.showStkAdd = !ST.showStkAdd; render(); };
    const btnAddSeg = $('nsBtnAddSeg');
    if (btnAddSeg) btnAddSeg.onclick = addSegment;
    document.querySelectorAll('[data-del-seg]').forEach(b => {
      b.onclick = () => deleteSegment(Number(b.dataset.delSeg));
    });

    const btnAddStk = $('nsBtnAddStk');
    if (btnAddStk) btnAddStk.onclick = addStock;
    document.querySelectorAll('[data-del-stk]').forEach(b => {
      b.onclick = () => deleteStock(Number(b.dataset.delStk));
    });

    const pushBatchSel = $('nsPushBatchSel');
    if (pushBatchSel) {
      pushBatchSel.onchange = async () => {
        await loadDeliverablesForBatch(pushBatchSel.value);
        render();
      };
    }
    const btnPush = $('nsBtnPushBatch');
    if (btnPush) btnPush.onclick = () => pushToBatch();
    const btnRerun = $('nsBtnRerunStages');
    if (btnRerun) btnRerun.onclick = rerunAllStagesForDispatch;
    const btnRem = $('nsBtnCommitRem');
    if (btnRem) btnRem.onclick = commitRemnants;
    const btnRel = $('nsBtnReleaseInv');
    if (btnRel) btnRel.onclick = releaseReservations;

    // Tab 4: 配料事件
    const kitProj = $('nsKitProjSel');
    if (kitProj) kitProj.onchange = () => { ST.kit.projectNo = kitProj.value; loadKittingWorkspace(); };
    const kitDate = $('nsKitStartDate');
    if (kitDate) kitDate.onchange = () => { ST.kit.startDate = kitDate.value; };
    const kitHor = $('nsKitHorizon');
    if (kitHor) kitHor.onchange = () => { ST.kit.horizonDays = Number(kitHor.value) || 21; };
    const kitRun = $('nsKitRunSel');
    if (kitRun) kitRun.onchange = () => { ST.kit.runId = kitRun.value; loadKittingWorkspace(); };
    const kitGen = $('nsKitBtnGen');
    if (kitGen) kitGen.onclick = generateKittingPlan;
    const kitPub = $('nsKitBtnPub');
    if (kitPub) kitPub.onclick = publishKittingPlan;
    const kitCfg = $('nsKitBtnConfig');
    if (kitCfg) kitCfg.onclick = () => bridge().switchView('import', 'kitting_config');

    const clrCell = $('nsKitClearCell');
    if (clrCell) clrCell.onclick = async () => { ST.kit.filterWc = ''; ST.kit.filterDate = ''; await loadKittingItems(); render(); };
    document.querySelectorAll('[data-kit-cell-wc]').forEach(td => {
      td.onclick = async () => {
        ST.kit.filterWc = td.dataset.kitCellWc;
        ST.kit.filterDate = td.dataset.kitCellDate;
        await loadKittingItems();
        render();
      };
    });

    const kitItemSearch = $('nsKitItemSearch');
    if (kitItemSearch) {
      kitItemSearch.onclick = async () => {
        ST.kit.filterQ = ($('nsKitItemQ') && $('nsKitItemQ').value || '').trim();
        await loadKittingItems();
        render();
      };
    }

    document.querySelectorAll('.kit-btn-move').forEach(btn => {
      btn.onclick = () => {
        const tr = btn.closest('tr[data-kit-item-id]');
        if (!tr) return;
        const d = tr.querySelector('.kit-edit-date')?.value;
        const w = tr.querySelector('.kit-edit-wc')?.value;
        moveKittingItem(tr.dataset.kitItemId, d, w);
      };
    });

    const kitReadyStatus = $('nsKitReadyStatus');
    if (kitReadyStatus) {
      kitReadyStatus.onchange = async () => {
        ST.kit.readinessStatus = kitReadyStatus.value;
        await loadKittingReadiness();
        render();
      };
    }
    const kitReadySearch = $('nsKitReadySearch');
    if (kitReadySearch) {
      kitReadySearch.onclick = async () => {
        ST.kit.readinessQ = ($('nsKitReadyQ') && $('nsKitReadyQ').value || '').trim();
        await loadKittingReadiness();
        render();
      };
    }
    document.querySelectorAll('[data-kit-short-spool]').forEach(btn => {
      btn.onclick = () => toggleShortage(
        btn.dataset.kitShortProj,
        btn.dataset.kitShortSpool,
        btn.dataset.kitShortVal === '1',
        async () => { await loadKittingReadiness(); render(); }
      );
    });
  }

  /* ---------- 6. 排程看板前道配料概览 & 现场报工配料齐套确认 ---------- */
  async function renderDashboardKitting() {
    const host = $('dashKittingBody');
    if (!host) return;
    if (!bridge().cloudAvailable()) {
      host.innerHTML = '<span style="color:var(--ink-3)">未连接云端后端，无法同步配料齐套数据。</span>';
      return;
    }
    try {
      const [ov, rd] = await Promise.all([
        apiFetch('/api/stage-plan/overview').catch(() => null),
        apiFetch('/api/schedule/readiness?status=kitting_ready&page=1&page_size=1').catch(() => null),
      ]);
      const run = ov && ov.active_run;
      const summ = (run && run.summary) || {};
      const counts = (rd && rd.status_counts) || {};
      host.innerHTML = `
        <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:10px">
          <div style="padding:8px 10px;border-radius:8px;background:var(--panel-2,#f8fafc);border:1px solid var(--line,#e2e8f0)">
            <div style="font-size:11px;color:var(--ink-3)">当前配料波次</div>
            <div style="font-size:15px;font-weight:700;margin-top:2px">${run ? esc(run.run_id) : '未生成'}</div>
            <div style="font-size:11px;color:var(--ink-3)">${run ? (run.status === 'published' ? '已发布' : '草稿') : '点击右上角进入配料'}</div>
          </div>
          <div style="padding:8px 10px;border-radius:8px;background:var(--panel-2,#f8fafc);border:1px solid var(--line,#e2e8f0)">
            <div style="font-size:11px;color:var(--ink-3)">已排配料管段</div>
            <div style="font-size:15px;font-weight:700;color:var(--brand,#2563eb);margin-top:2px">${summ.kitting_spools || 0} 根</div>
            <div style="font-size:11px;color:var(--ink-3)">托盘 ${summ.kitting_tech_pallets || summ.kitting_pallets || 0} · 载具 ${summ.kitting_carriers || summ.kitting_pallets || 0}</div>
          </div>
          <div style="padding:8px 10px;border-radius:8px;background:var(--panel-2,#f8fafc);border:1px solid var(--line,#e2e8f0)">
            <div style="font-size:11px;color:var(--ink-3)">可配料就绪池</div>
            <div style="font-size:15px;font-weight:700;color:#16a34a;margin-top:2px">${counts.kitting_ready || 0} 根</div>
            <div style="font-size:11px;color:var(--ink-3)">已满足下料齐套准入</div>
          </div>
          <div style="padding:8px 10px;border-radius:8px;background:var(--panel-2,#f8fafc);border:1px solid var(--line,#e2e8f0)">
            <div style="font-size:11px;color:var(--ink-3)">人工标记缺件</div>
            <div style="font-size:15px;font-weight:700;color:${(counts.shortage || 0) > 0 ? '#dc2626' : '#16a34a'};margin-top:2px">${counts.shortage || 0} 根</div>
            <div style="font-size:11px;color:var(--ink-3)">可在「现场报工」一键核销</div>
          </div>
        </div>`;
    } catch (_) {
      host.innerHTML = '<span style="color:var(--ink-3)">配料齐套概览暂不可用。</span>';
    }
  }

  async function renderReportKitting() {
    const host = $('reportKittingHost');
    if (!host) return;
    if (!bridge().cloudAvailable()) {
      host.innerHTML = '<span style="color:var(--ink-3)">未连接云端后端。</span>';
      return;
    }
    const qs = new URLSearchParams({ page: '1', page_size: '25' });
    if (ST.repKit.status && ST.repKit.status !== 'all') qs.set('status', ST.repKit.status);
    if (ST.repKit.q) qs.set('q', ST.repKit.q);
    try {
      const data = await apiFetch('/api/schedule/readiness?' + qs.toString());
      ST.repKit.data = data;
      const items = data.items || [];
      const counts = data.status_counts || {};
      const editable = canEdit();
      const rows = items.map(r => {
        const isShort = !!r.is_shortage;
        return `
          <tr>
            <td><b>${esc(r.project_no)}</b></td>
            <td><b>${esc(r.spool_no)}</b></td>
            <td>${esc(r.fab_pallet || r.block_no || '-')}</td>
            <td>${esc(r.material || '-')} · DN${esc(r.dn_mm || 0)}</td>
            <td>${isShort ? `<span class="ns-tag ns-tag-scrap">缺件：${esc(r.shortage_reason || '未齐套')}</span>` : `<span class="ns-tag ns-tag-rem">${esc(r.readiness_status || '可配料')}</span>`}</td>
            <td>${editable ? `<button class="ns-btn-xs ${isShort ? 'btn' : 'ns-btn-danger'}" data-rep-short-proj="${esc(r.project_no)}" data-rep-short-spool="${esc(r.spool_no)}" data-rep-short-val="${isShort ? '0' : '1'}" type="button">${isShort ? '已齐套·解除缺件' : '上报缺件'}</button>` : ''}</td>
          </tr>`;
      }).join('');

      host.innerHTML = `
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px">
          <select class="ns-select" id="repKitStatusSel">
            <option value="kitting_ready" ${ST.repKit.status === 'kitting_ready' ? 'selected' : ''}>可配料就绪 (${counts.kitting_ready || 0})</option>
            <option value="shortage" ${ST.repKit.status === 'shortage' ? 'selected' : ''}>缺件待补 (${counts.shortage || 0})</option>
            <option value="all" ${ST.repKit.status === 'all' ? 'selected' : ''}>全部管段</option>
          </select>
          <input class="ns-input ns-input-md" id="repKitQ" placeholder="搜管段号/托盘..." value="${esc(ST.repKit.q)}">
          <button class="btn" id="repKitSearchBtn" type="button">查询</button>
          <span style="margin-left:auto;font-size:12px;color:var(--ink-3)">共 ${data.total || 0} 条（展示前 25 条）</span>
        </div>
        ${items.length ? `
          <div style="max-height:280px;overflow:auto">
            <table class="ns-table">
              <thead><tr><th>项目</th><th>管段号</th><th>托盘/分段</th><th>材质/DN</th><th>齐套状态</th><th>现场反馈</th></tr></thead>
              <tbody>${rows}</tbody>
            </table>
          </div>` : '<div class="ns-empty">当前筛选条件下无管段记录。</div>'}`;

      const sel = $('repKitStatusSel');
      if (sel) sel.onchange = () => { ST.repKit.status = sel.value; renderReportKitting(); };
      const sBtn = $('repKitSearchBtn');
      if (sBtn) sBtn.onclick = () => { ST.repKit.q = ($('repKitQ') && $('repKitQ').value || '').trim(); renderReportKitting(); };
      host.querySelectorAll('[data-rep-short-spool]').forEach(btn => {
        btn.onclick = () => toggleShortage(
          btn.dataset.repShortProj,
          btn.dataset.repShortSpool,
          btn.dataset.repShortVal === '1',
          renderReportKitting
        );
      });
    } catch (e) {
      host.innerHTML = `<span style="color:#dc2626">加载失败：${esc(e.message)}</span>`;
    }
  }

  /* ---------- 7. 监听全局车间切换 ---------- */
  window.addEventListener('aps:workshop-changed', () => {
    if (ST.paramHost && ST.paramGid === 'cutting_devices' && document.body.contains(ST.paramHost)) {
      renderParamCuttingDevices(ST.paramHost);
    }
  });

  window.NESTING_STUDIO = {
    open: openNestingView,
    reload: loadAll,
    renderUnifiedParamTab,
    renderDashboardKitting,
    renderReportKitting,
  };
})();
