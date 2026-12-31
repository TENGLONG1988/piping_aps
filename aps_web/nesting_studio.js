/* ==========================================================================
   下料段套料工作台（nesting_studio.js）
   挂载于「下料作业 -> 工艺准备 -> 下料段套料」
   支持通用 2A Excel 导入、不定尺母料池 + 车间余料联动、按下料设备可配工艺参数、
   1D-CSP 可视化排料图、标准套料清单(.xlsx)导出与一键推送至下料批次。
   ========================================================================== */
(function () {
  'use strict';

  const ST = {
    mounted: false,
    tab: 'segments', // segments | stock | result | devices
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
  };

  function $(id) { return document.getElementById(id); }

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
    el._t = setTimeout(() => { el.className = 'toast'; }, 3000);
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

  /* ---------- 1. 菜单与视图挂载（第一性原理：下料作业 -> 工艺准备） ---------- */
  function injectNavAndView() {
    if (ST.mounted) return;
    const cutMain = document.querySelector('#app-cutting > .main');
    if (!cutMain) return;
    ST.mounted = true;

    // 1) 在所有侧边栏的「下料作业」二级菜单最顶部插入「工艺准备 -> 下料段套料」
    document.querySelectorAll('.tree-l2[data-owner="cutting"]').forEach(menu => {
      if (menu.querySelector('[data-view="nesting"]')) return;
      const grp = document.createElement('div');
      grp.className = 'nav-group';
      grp.textContent = '套料与排产';
      const a = document.createElement('a');
      a.className = 'nav-item';
      a.dataset.view = 'nesting';
      a.innerHTML =
        '<span class="ni"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
        '<rect x="3" y="4" width="18" height="5" rx="1"/><rect x="3" y="11" width="12" height="5" rx="1"/>' +
        '<rect x="17" y="11" width="4" height="5" rx="1"/><line x1="3" y1="20" x2="21" y2="20"/></svg></span>' +
        '<span>套料与排产</span>';
      a.addEventListener('click', e => {
        e.preventDefault();
        e.stopPropagation();
        openNestingView();
      });
      menu.insertBefore(a, menu.firstChild);
      menu.insertBefore(grp, a);

      // 统一重构下料作业侧边栏：「原始表导入」升级为「参数中心」，点击时加载套料工艺与表面处理规则
      const impNav = menu.querySelector('.nav-item[data-view="import"]');
      if (impNav) {
        const sp = impNav.querySelector('span:last-child');
        if (sp) sp.textContent = '参数中心';
        if (!impNav._nsParamHooked) {
          impNav._nsParamHooked = true;
          impNav.addEventListener('click', () => {
            setTimeout(() => {
              const vt = $('viewTitle');
              if (vt) vt.textContent = '下料参数中心';
              const cr = $('crumb');
              if (cr) cr.textContent = '下料作业 / 参数中心';
              loadParamCenter();
            }, 40);
          });
        }
      }
    });

    // 统一参数中心改造：隐藏已废弃的手工原始表上传卡片(#importGrid)，注入统一工艺与表面处理规则面板
    const viewImport = $('view-import');
    if (viewImport && !$('nsParamCenterHost')) {
      const impGrid = $('importGrid');
      if (impGrid) impGrid.style.display = 'none';
      const banner = document.createElement('div');
      banner.className = 'ns-info-banner';
      banner.innerHTML =
        '<b>下料作业已全面整合：</b>排产优先级统一以 <b>项目看板需求计划</b> 为唯一数据源，下料段与母料在 ' +
        '<a href="javascript:void(0)" id="nsGoNestingLink" style="color:var(--brand,#2563eb);font-weight:600">「套料与排产」</a> ' +
        '统一导入并一键驱动四阶段排程，原手工「套料清单 / 托盘需求计划」上传入口已取消。下方集中管理车间排班、下料设备工艺与 3 级内表面处理优先级规则。';
      viewImport.insertBefore(banner, viewImport.firstChild);
      const goLink = $('nsGoNestingLink');
      if (goLink) goLink.onclick = openNestingView;

      const host = document.createElement('div');
      host.id = 'nsParamCenterHost';
      viewImport.appendChild(host);
    }

    // 2) 在 #app-cutting > .main 创建 #view-nesting 容器
    if (!$('view-nesting')) {
      const sec = document.createElement('section');
      sec.className = 'view';
      sec.id = 'view-nesting';
      sec.innerHTML = '<div class="ns-wrap" id="nsRoot"></div>';
      cutMain.appendChild(sec);
    }

    // 3) 拦截旧版看板上的「余料套料优化」按钮，直接引导进入完整套料工作台
    const oldBtn = $('btnNestOpt');
    if (oldBtn && !oldBtn._nsHooked) {
      oldBtn._nsHooked = true;
      oldBtn.addEventListener('click', e => {
        e.preventDefault();
        e.stopImmediatePropagation();
        openNestingView();
      }, true);
    }
  }

  function openNestingView() {
    if (window.EXC && typeof window.EXC.switchPage === 'function') {
      window.EXC.switchPage('cutting');
    } else {
      document.querySelectorAll('.app').forEach(el => el.classList.toggle('active', el.id === 'app-cutting'));
    }
    document.querySelectorAll('.tree-l2[data-owner="cutting"] .nav-item').forEach(n => {
      n.classList.toggle('active', n.dataset.view === 'nesting');
    });
    document.querySelectorAll('#app-cutting .view').forEach(s => {
      s.classList.toggle('active', s.id === 'view-nesting');
    });
    const vt = $('viewTitle');
    if (vt) vt.textContent = '套料与排产';
    const cr = $('crumb');
    if (cr) cr.textContent = '下料作业 / 套料与排产';
    loadAll();
  }

  /* ---------- 2. 数据加载 ---------- */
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

  async function loadParamCenter() {
    try {
      const [devRes, surfRes] = await Promise.all([
        apiFetch('/api/nesting/devices'),
        apiFetch('/api/nesting/surface-rules').catch(() => ({ rules: null })),
      ]);
      ST.devices = devRes.devices || [];
      if (surfRes && surfRes.rules) ST.surfaceRules = surfRes.rules;
      if (surfRes && surfRes.tier_labels) ST.tierLabels = surfRes.tier_labels;
      renderParamCenterHost();
    } catch (e) {
      toast(e.message || '加载参数中心失败', true);
    }
  }

  /* ---------- 3. 业务操作 ---------- */
  async function createJob() {
    const name = window.prompt('请输入新套料任务名称（如：S416-第12批碳钢套料）：', '套料任务-' + new Date().toISOString().slice(5, 10));
    if (name === null) return;
    try {
      const batch = (window.CLOUD && window.CLOUD.batch) ? window.CLOUD.batch : '';
      const pno = ($('nsProjSel') && $('nsProjSel').value) || (ST.projects[0] ? ST.projects[0].project_no : '');
      const r = await apiFetch('/api/nesting/jobs/create', { name: name.trim(), batch: batch, project_no: pno });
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
      // 自动创建一个任务再导入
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
      (window.CLOUD && window.CLOUD.batch) ||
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
      ST.tab = 'result';
      const util = r.summary ? r.summary.overall_utilization_pct : 0;
      toast(`一键套料与四阶段排程完成（批次 ${r.batch} · 利用率 ${util}%），可直接前往「交付表输出」查看派工单`);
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

  async function saveSurfaceRules(scopePrefix) {
    const pfx = scopePrefix || 'ns';
    const t1 = ($(pfx + 'SurfT1') && $(pfx + 'SurfT1').value || '').trim();
    const t2 = ($(pfx + 'SurfT2') && $(pfx + 'SurfT2').value || '').trim();
    const t1st = ($(pfx + 'SurfT1Types') && $(pfx + 'SurfT1Types').value || '').trim();
    const allow = $(pfx + 'SurfCrossMix') ? !!$(pfx + 'SurfCrossMix').checked : false;
    const winDays = Number($(pfx + 'SurfDueWin') && $(pfx + 'SurfDueWin').value || 3);
    try {
      const r = await apiFetch('/api/nesting/surface-rules', {
        tier1_keywords: t1,
        tier2_keywords: t2,
        tier1_spool_types: t1st,
        allow_cross_tier_mix: allow,
        due_window_days: winDays,
      });
      ST.surfaceRules = r.rules;
      toast('已保存 3 级内表面处理优先级规则');
      render();
      renderParamCenterHost();
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function pushToBatch(overrideBatch) {
    if (!ST.activeJobId) return;
    const batch = (typeof overrideBatch === 'string' && overrideBatch) ? overrideBatch : (
      ($('nsPushBatchSel') && $('nsPushBatchSel').value) ||
      (window.CLOUD && window.CLOUD.batch) || 'F502-J001'
    );
    try {
      const r = await apiFetch('/api/nesting/push-to-batch', { job_id: ST.activeJobId, batch });
      toast('已推送「' + r.filename + '」至批次 ' + r.batch + '，可直接去下料看板/交付表输出运行四阶段排程');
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
    const batch = (ST.job && ST.job.batch) || (window.CLOUD && window.CLOUD.batch) || ST.activeJobId;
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

  async function saveDevice() {
    const code = ($('nsDevCode') && $('nsDevCode').value || '').trim().toUpperCase();
    const name = ($('nsDevName') && $('nsDevName').value || '').trim();
    const d_min = Number($('nsDevDmin') && $('nsDevDmin').value || 0.5);
    const d_max = Number($('nsDevDmax') && $('nsDevDmax').value || 60);
    const kerf_mm = Number($('nsDevKerf') && $('nsDevKerf').value || 3);
    const trim_head_mm = Number($('nsDevTrimH') && $('nsDevTrimH').value || 0);
    const trim_tail_mm = Number($('nsDevTrimT') && $('nsDevTrimT').value || 0);
    const min_reusable_mm = Number($('nsDevMinR') && $('nsDevMinR').value || 500);
    const tray_mix_penalty = Number($('nsDevMixP') && $('nsDevMixP').value || 500);
    const default_stock_lengths = ($('nsDevDefLen') && $('nsDevDefLen').value || '6000,12000').trim();
    const note = ($('nsDevNote') && $('nsDevNote').value || '').trim();
    if (!code || !name) {
      toast('设备代码与名称必填', true);
      return;
    }
    try {
      const machine_count = Number($('nsDevMachines') && $('nsDevMachines').value || 1);
      const din_per_hour = Number($('nsDevDinH') && $('nsDevDinH').value || 15);
      const setup_min = Number($('nsDevSetupM') && $('nsDevSetupM').value || 8);
      const r = await apiFetch('/api/nesting/devices/save', {
        code, name, d_min, d_max, kerf_mm, trim_head_mm, trim_tail_mm,
        min_reusable_mm, tray_mix_penalty, default_stock_lengths,
        machine_count, din_per_hour, setup_min, enabled: 1, note,
      });
      ST.devices = r.devices || [];
      ST.editingDevCode = '';
      toast('已保存下料设备参数：' + name);
      render();
      renderParamCenterHost();
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function deleteDevice(code) {
    if (!window.confirm('确认删除下料设备配置「' + code + '」？')) return;
    try {
      const r = await apiFetch('/api/nesting/devices/delete', { code });
      ST.devices = r.devices || [];
      toast('已删除设备配置');
      render();
    } catch (e) {
      toast(e.message, true);
    }
  }

  /* ---------- 4. 视图渲染 ---------- */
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
          ${canEdit() ? `<button class="btn" id="nsBtnSolve" type="button" ${ST.solving || ST.scheduling ? 'disabled' : ''}>${ST.solving ? '套料中…' : '⚡ 仅套料求解'}</button>` : ''}
          ${canEdit() ? `<button class="btn primary" id="nsBtnSolveSched" type="button" ${ST.solving || ST.scheduling ? 'disabled' : ''}>${ST.scheduling ? '排程执行中…' : '🚀 一键套料并生成下料排程'}</button>` : ''}
        </div>
      </div>`;
  }

  function renderTabs() {
    const resGroups = (ST.job && ST.job.result && ST.job.result.groups) ? ST.job.result.groups.length : 0;
    const totalSegQty = ST.segments.reduce((a, b) => a + (Number(b.qty) || 1), 0);
    const totalStkQty = ST.stock.reduce((a, b) => a + (Number(b.qty) || 1), 0);
    const tabs = [
      { id: 'segments', label: '下料段明细', badge: totalSegQty },
      { id: 'stock', label: '不定尺母料池', badge: totalStkQty },
      { id: 'result', label: '套料方案与排料图', badge: resGroups ? (resGroups + '组') : '未算' },
      { id: 'devices', label: '下料设备工艺参数', badge: ST.devices.length },
    ];
    return `
      <div class="ns-tabs">
        <div class="ns-tab-list">
          ${tabs.map(t => `<button class="ns-tab ${ST.tab === t.id ? 'active' : ''}" data-ns-tab="${t.id}" type="button">${t.label}<span class="ns-tab-badge">${t.badge}</span></button>`).join('')}
        </div>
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
      warnParts.push(`⚠ <b>${unmCnt} 条下料段未匹配到项目管段台账（project_spools）</b>，当前按 T3 暂定，请核对管段号/图号避免涂塑/酸洗件误降级：${esc(unmList.join('、'))}${unmCnt > unmList.length ? ' 等' : ''}`);
    }
    if (ST.segments.length > 0 && noDueCnt > 0) {
      warnParts.push(`⚠ <b>${noDueCnt} 条下料段尚未匹配到项目需求交期（project_demand_plans）</b>，排程时将自动排在有交期托盘之后（不阻断排程）：${esc(noDueList.join('、'))}${noDueList.length >= 8 ? ' 等' : ''}`);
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
          <option value="BE-BE">BE-BE</option>
          <option value="BE-PE">BE-PE</option>
          <option value="PE-PE">PE-PE</option>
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

  function renderResultTab() {
    const res = ST.job && ST.job.result ? ST.job.result : null;
    if (!res || !res.groups || !res.groups.length) {
      return `<div class="ns-scroll-pane"><div class="ns-empty">尚未执行联合套料。请先确认下料段明细与设备参数，点击右上角 <b>「⚡ 执行联合套料」</b>。</div></div>`;
    }

    const batches = (window.CLOUD && Array.isArray(window.CLOUD.batches) && window.CLOUD.batches.length)
      ? window.CLOUD.batches
      : [{ id: (ST.job && ST.job.batch) || 'F502-J001', name: (ST.job && ST.job.batch) || 'F502-J001' }];
    const batchOpts = batches.map(b => `<option value="${esc(b.id)}">${esc(b.name || b.id)}</option>`).join('');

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
      <div class="ns-warn-banner" style="margin-bottom:10px;padding:10px 12px;border-radius:8px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;font-size:12px">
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
      <div class="ns-toolbar">
        <div class="ns-toolbar-group">
          <a class="btn primary" href="/api/nesting/export?job_id=${encodeURIComponent(ST.activeJobId)}" download>⬇ 导出标准套料清单 (.xlsx)</a>
          <a class="btn" href="/api/nesting/export-picking?job_id=${encodeURIComponent(ST.activeJobId)}" download>📦 导出领料与余料回库单 (.xlsx)</a>
          ${canEdit() ? `
            <select class="ns-select" id="nsPushBatchSel" style="min-width:140px">${batchOpts}</select>
            <button class="btn" id="nsBtnPushBatch" type="button">🚀 一键推送至下料批次</button>
            <button class="btn" id="nsBtnCommitRem" type="button">♻ 完工回库与核销</button>
            <button class="btn" id="nsBtnReleaseInv" type="button" title="释放当前任务预占的余料与不定尺母料">🔓 释放库存占用</button>
          ` : ''}
        </div>
        <div style="font-size:12px;color:var(--muted)">导出文件严格对齐切割计划 A–N 列，可直接进入四阶段排程</div>
      </div>
      <div class="ns-scroll-pane">
        <div class="ns-plan-inner">${groupsHtml}</div>
      </div>`;
  }

  function renderSurfaceRulesCard(scopePrefix) {
    const pfx = scopePrefix || 'ns';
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
    return `
      <div class="ns-param-card">
        <h3>🎯 3 级优先级（内表面处理 + 成品管/穿舱件）与防混套规则（同托盘/同分段内生效）</h3>
        <div class="ns-surf-grid">
          <div class="ns-surf-field">
            <label>第一优先级 T1 内表面处理（涂塑 / FBE 等，逗号分隔）</label>
            <textarea id="${pfx}SurfT1" rows="2">${esc(t1Str)}</textarea>
          </div>
          <div class="ns-surf-field">
            <label>第一优先级 T1 管段类型（成品管 / 穿舱件等，逗号分隔）</label>
            <textarea id="${pfx}SurfT1Types" rows="2">${esc(t1StStr)}</textarea>
          </div>
          <div class="ns-surf-field">
            <label>第二优先级 T2 内表面处理（内环氧 / 镀锌 / 酸洗大类，逗号分隔）</label>
            <textarea id="${pfx}SurfT2" rows="2">${esc(t2Str)}</textarea>
          </div>
          <div class="ns-surf-field">
            <label>混套与交期窗口控制（其余未命中归入第三优先级 T3 常规直发）</label>
            <div style="display:flex;align-items:center;gap:12px;margin-top:6px;flex-wrap:wrap">
              <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;margin:0;color:var(--text)">
                <input type="checkbox" id="${pfx}SurfCrossMix" ${r.allow_cross_tier_mix ? 'checked' : ''}>
                允许不同表面处理档位混套同一根母管（默认关闭）
              </label>
              <span style="display:inline-flex;align-items:center;gap:4px">
                交期窗口(天):
                <input id="${pfx}SurfDueWin" type="number" min="0" max="30" value="${Number(r.due_window_days ?? 3)}" style="width:68px">
              </span>
            </div>
          </div>
        </div>
        ${canEdit() ? `<button class="btn primary" id="${pfx}BtnSaveSurf" type="button">💾 保存表面处理优先级规则</button>` : ''}
      </div>`;
  }

  function renderDevicesTab() {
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
            <button class="ns-btn-xs btn" data-edit-dev="${esc(d.code)}" type="button">编辑</button>
            <button class="ns-btn-xs ns-btn-danger" data-del-dev="${esc(d.code)}" type="button">删</button>
          ` : ''}
        </td>
      </tr>`).join('');

    return `
      ${renderSurfaceRulesCard('ns')}
      <div class="ns-param-card">
        <h3>⚙ 下料设备物理工艺与产能参数（统一配置）</h3>
        ${canEdit() ? `
        <div class="ns-add-form">
          <input class="ns-input ns-input-sm" id="nsDevCode" placeholder="代码如 SAW2" value="${esc(editDev ? editDev.code : '')}" ${editDev ? 'readonly' : ''}>
          <input class="ns-input ns-input-md" id="nsDevName" placeholder="设备名称" value="${esc(editDev ? editDev.name : '')}">
          <input class="ns-input" id="nsDevDmin" type="number" step="0.5" style="width:68px" title="最小管径(NPS)" value="${editDev ? editDev.d_min : 0.5}">
          <input class="ns-input" id="nsDevDmax" type="number" step="0.5" style="width:68px" title="最大管径(NPS)" value="${editDev ? editDev.d_max : 12}">
          <input class="ns-input" id="nsDevKerf" type="number" step="0.5" style="width:72px" title="切缝(mm)" value="${editDev ? editDev.kerf_mm : 3}">
          <input class="ns-input" id="nsDevTrimH" type="number" step="1" style="width:74px" title="前端修口(mm)" value="${editDev ? editDev.trim_head_mm : 15}">
          <input class="ns-input" id="nsDevTrimT" type="number" step="1" style="width:74px" title="后端夹持(mm)" value="${editDev ? editDev.trim_tail_mm : 25}">
          <input class="ns-input" id="nsDevMinR" type="number" step="50" style="width:78px" title="回库阈值(mm)" value="${editDev ? editDev.min_reusable_mm : 500}">
          <input class="ns-input" id="nsDevMixP" type="number" step="50" style="width:72px" title="混盘权重" value="${editDev ? editDev.tray_mix_penalty : 500}">
          <input class="ns-input" id="nsDevMachines" type="number" min="1" max="20" style="width:64px" title="台数" value="${editDev ? (editDev.machine_count || 1) : 1}">
          <input class="ns-input" id="nsDevDinH" type="number" step="0.5" style="width:76px" title="产能(DIN/h)" value="${editDev ? (editDev.din_per_hour || 15) : 15}">
          <input class="ns-input" id="nsDevSetupM" type="number" step="1" style="width:72px" title="换装(min)" value="${editDev ? (editDev.setup_min || 8) : 8}">
          <input class="ns-input ns-input-md" id="nsDevDefLen" placeholder="默认定尺 6000,12000" value="${esc(editDev ? (editDev.default_stock_lengths_list || []).join(',') : '6000,12000')}">
          <input class="ns-input ns-input-md" id="nsDevNote" placeholder="工艺说明" value="${esc(editDev ? (editDev.note || '') : '')}">
          <button class="btn primary" id="nsBtnSaveDev" type="button">${editDev ? '保存修改' : '+ 保存设备'}</button>
          ${editDev ? `<button class="btn" id="nsBtnCancelDev" type="button">取消</button>` : ''}
        </div>` : ''}
        <div class="ns-scroll-pane">
          <table class="ns-table">
            <thead>
              <tr>
                <th>代码</th><th>下料设备名称</th><th class="ns-num">适配管径</th>
                <th class="ns-num">切缝(kerf)</th><th class="ns-num">前修/后夹</th>
                <th class="ns-num">回库阈值</th><th class="ns-num">产能/换装</th><th>补料定尺(mm)</th><th>工艺说明</th><th>操作</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </div>`;
  }

  function renderParamCenterHost() {
    const host = $('nsParamCenterHost');
    if (!host) return;
    host.innerHTML = renderSurfaceRulesCard('pc');
    const btnPc = $('pcBtnSaveSurf');
    if (btnPc) btnPc.onclick = () => saveSurfaceRules('pc');
  }

  function render() {
    const root = $('nsRoot');
    if (!root) return;
    if (ST.loading && !ST.jobs.length && !ST.devices.length) {
      root.innerHTML = '<div class="ns-empty">正在加载下料段套料工作台…</div>';
      return;
    }
    let tabBody = '';
    if (ST.tab === 'segments') tabBody = renderSegmentsTab();
    else if (ST.tab === 'stock') tabBody = renderStockTab();
    else if (ST.tab === 'result') tabBody = renderResultTab();
    else tabBody = renderDevicesTab();

    root.innerHTML = renderJobBar() + renderTabs() + `<div class="ns-body">${tabBody}</div>`;
    bindEvents();
  }

  function bindEvents() {
    const jobSel = $('nsJobSel');
    if (jobSel) {
      jobSel.onchange = async () => {
        if (!jobSel.value) return;
        await loadJobDetail(jobSel.value);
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
    const btnSaveSurf = $('nsBtnSaveSurf');
    if (btnSaveSurf) btnSaveSurf.onclick = () => saveSurfaceRules('ns');

    document.querySelectorAll('[data-ns-tab]').forEach(btn => {
      btn.onclick = () => {
        ST.tab = btn.dataset.nsTab;
        render();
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

    const btnPush = $('nsBtnPushBatch');
    if (btnPush) btnPush.onclick = () => pushToBatch();
    const btnRem = $('nsBtnCommitRem');
    if (btnRem) btnRem.onclick = commitRemnants;
    const btnRel = $('nsBtnReleaseInv');
    if (btnRel) btnRel.onclick = releaseReservations;

    const btnSaveDev = $('nsBtnSaveDev');
    if (btnSaveDev) btnSaveDev.onclick = saveDevice;
    const btnCancelDev = $('nsBtnCancelDev');
    if (btnCancelDev) btnCancelDev.onclick = () => { ST.editingDevCode = ''; render(); };
    document.querySelectorAll('[data-edit-dev]').forEach(b => {
      b.onclick = () => { ST.editingDevCode = b.dataset.editDev; render(); };
    });
    document.querySelectorAll('[data-del-dev]').forEach(b => {
      b.onclick = () => deleteDevice(b.dataset.delDev);
    });
  }

  /* ---------- 5. 启动挂载 ---------- */
  function boot() {
    injectNavAndView();
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
  // 兼容异步侧边栏渲染
  setTimeout(injectNavAndView, 500);

  window.NESTING_STUDIO = { open: openNestingView, reload: loadAll };
})();
