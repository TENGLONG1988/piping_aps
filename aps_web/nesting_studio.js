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
    workshopRemnantCount: 0,
    loading: false,
    solving: false,
    editingDevCode: '',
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
      grp.textContent = '工艺准备';
      const a = document.createElement('a');
      a.className = 'nav-item';
      a.dataset.view = 'nesting';
      a.innerHTML =
        '<span class="ni"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
        '<rect x="3" y="4" width="18" height="5" rx="1"/><rect x="3" y="11" width="12" height="5" rx="1"/>' +
        '<rect x="17" y="11" width="4" height="5" rx="1"/><line x1="3" y1="20" x2="21" y2="20"/></svg></span>' +
        '<span>下料段套料</span>';
      a.addEventListener('click', e => {
        e.preventDefault();
        e.stopPropagation();
        openNestingView();
      });
      menu.insertBefore(a, menu.firstChild);
      menu.insertBefore(grp, a);
    });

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
    if (vt) vt.textContent = '下料段套料';
    const cr = $('crumb');
    if (cr) cr.textContent = '下料作业 / 工艺准备 / 下料段套料';
    loadAll();
  }

  /* ---------- 2. 数据加载 ---------- */
  async function loadAll() {
    ST.loading = true;
    render();
    try {
      const [devRes, jobsRes] = await Promise.all([
        apiFetch('/api/nesting/devices'),
        apiFetch('/api/nesting/jobs'),
      ]);
      ST.devices = devRes.devices || [];
      ST.jobs = jobsRes.jobs || [];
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

  /* ---------- 3. 业务操作 ---------- */
  async function createJob() {
    const name = window.prompt('请输入新套料任务名称（如：S416-第12批碳钢套料）：', '套料任务-' + new Date().toISOString().slice(5, 10));
    if (name === null) return;
    try {
      const batch = (window.CLOUD && window.CLOUD.batch) ? window.CLOUD.batch : '';
      const r = await apiFetch('/api/nesting/jobs/create', { name: name.trim(), batch: batch });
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
    if (!drawing_no || !nps_raw || !(len_mm > 0)) {
      toast('请填写图号、管径(NPS)与有效下料长度', true);
      return;
    }
    try {
      await apiFetch('/api/nesting/segments/save', {
        job_id: ST.activeJobId, drawing_no, material, nps_raw, wall_thk, len_mm, qty, bevel_code, tray,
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

    ST.solving = true;
    render();
    try {
      const r = await apiFetch('/api/nesting/solve', {
        job_id: ST.activeJobId,
        device_mode,
        device_code,
        fallback_lengths,
        use_remnants,
      });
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

  async function pushToBatch() {
    if (!ST.activeJobId) return;
    const batch = ($('nsPushBatchSel') && $('nsPushBatchSel').value) ||
      (window.CLOUD && window.CLOUD.batch) || 'F502-J001';
    try {
      const r = await apiFetch('/api/nesting/push-to-batch', { job_id: ST.activeJobId, batch });
      toast('已推送「' + r.filename + '」至批次 ' + r.batch + '，可直接去下料看板/交付表输出运行四阶段排程');
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function commitRemnants() {
    if (!ST.activeJobId) return;
    const batch = (window.CLOUD && window.CLOUD.batch) || ST.activeJobId;
    try {
      const r = await apiFetch('/api/nesting/commit-remnants', { job_id: ST.activeJobId, batch });
      toast('已将 ' + r.committed_count + ' 根可复用余料回库至车间余料库');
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
      const r = await apiFetch('/api/nesting/devices/save', {
        code, name, d_min, d_max, kerf_mm, trim_head_mm, trim_tail_mm,
        min_reusable_mm, tray_mix_penalty, default_stock_lengths, enabled: 1, note,
      });
      ST.devices = r.devices || [];
      ST.editingDevCode = '';
      toast('已保存下料设备参数：' + name);
      render();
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

    return `
      <div class="ns-jobbar">
        <div class="ns-jobbar-left">
          <select class="ns-select" id="nsJobSel" title="切换套料任务">
            ${jobOpts || '<option value="">暂无套料任务，请新建</option>'}
          </select>
          ${canEdit() ? `<button class="btn" id="nsBtnNewJob" type="button">+ 新建任务</button>` : ''}
          ${canEdit() && ST.activeJobId ? `<button class="ns-btn-xs ns-btn-danger" id="nsBtnDelJob" type="button">删除</button>` : ''}
          <span class="ns-roadmap">车间预制链路：<b>下料(套料/排程)</b> → 配料 → 组对 → 焊接 → (当晚NDT/次日14:00) → 试压 → 放行 → 交接</span>
        </div>
        <div class="ns-jobbar-right">
          <select class="ns-select" id="nsDevModeSel" style="min-width:170px">${devOpts}</select>
          <input class="ns-input ns-input-md" id="nsFallbackInp" value="${esc(fbStr)}" title="当不定尺库存不足时，允许补领的候选定尺(mm)，逗号分隔" placeholder="补料定尺如 6000,12000">
          <label style="font-size:12.5px;display:inline-flex;align-items:center;gap:4px;cursor:pointer">
            <input type="checkbox" id="nsUseRemChk" ${useRem ? 'checked' : ''}> 优先消化余料(${ST.workshopRemnantCount})
          </label>
          ${canEdit() ? `<button class="btn primary" id="nsBtnSolve" type="button" ${ST.solving ? 'disabled' : ''}>${ST.solving ? '求解中…' : '⚡ 执行联合套料'}</button>` : ''}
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

  function renderSegmentsTab() {
    const rows = ST.segments.map((s, i) => `
      <tr>
        <td class="ns-num">${i + 1}</td>
        <td><b>${esc(s.drawing_no)}</b></td>
        <td>${esc(s.material)}</td>
        <td>${esc(s.nps_raw)} <span style="color:var(--muted)">(d=${s.d})</span></td>
        <td>${esc(s.wall_thk || '-')}</td>
        <td class="ns-num"><b>${Number(s.len_mm).toFixed(0)}</b></td>
        <td class="ns-num">${s.qty}</td>
        <td>${esc(s.bevel_code)}</td>
        <td>${esc(s.tray || '-')}</td>
        <td>${esc(s.note || '')}</td>
        <td>${canEdit() ? `<button class="ns-btn-xs ns-btn-danger" data-del-seg="${s.id}" type="button">删</button>` : ''}</td>
      </tr>`).join('');

    return `
      <div class="ns-toolbar">
        <div class="ns-toolbar-group">
          <a class="btn" href="/api/nesting/template" download>⬇ 下载通用导入模板 (.xlsx)</a>
          <a class="btn" href="/api/nesting/template-cut-segments" download="1、下料段模板.xlsx">⬇ 1、下料段模板 (.xlsx)</a>
          ${canEdit() ? `<label class="btn primary" style="cursor:pointer">⬆ 导入下料段 Excel<input type="file" id="nsSegFile" accept=".xlsx,.xlsm" style="display:none"></label>` : ''}
          <span style="font-size:12px;color:var(--muted)">兼容通用表头及《1、下料段模板.xlsx》（材料编码/材料描述/管段号/下料段号/坡口形式/长度；材料描述须含如 NPS 6 / DN150 / 6"）</span>
        </div>
      </div>
      ${canEdit() ? `
      <div class="ns-add-form">
        <input class="ns-input ns-input-md" id="nsSegDraw" placeholder="图号如 K001-101-P1">
        <input class="ns-input ns-input-md" id="nsSegMat" placeholder="材质如 ASTM A106B" value="ASTM A106B">
        <input class="ns-input ns-input-sm" id="nsSegNps" placeholder="管径如 NPS 6">
        <input class="ns-input ns-input-sm" id="nsSegThk" placeholder="壁厚 SCH40">
        <input class="ns-input ns-input-sm" id="nsSegLen" type="number" placeholder="长度(mm)">
        <input class="ns-input" id="nsSegQty" type="number" value="1" min="1" style="width:62px" title="数量">
        <select class="ns-select" id="nsSegBevel" style="min-width:92px">
          <option value="BE-BE">BE-BE</option>
          <option value="BE-PE">BE-PE</option>
          <option value="PE-PE">PE-PE</option>
        </select>
        <input class="ns-input ns-input-sm" id="nsSegTray" placeholder="托盘号">
        <button class="btn" id="nsBtnAddSeg" type="button">+ 快速录入</button>
      </div>` : ''}
      <div class="ns-scroll-pane">
        ${ST.segments.length ? `
          <table class="ns-table">
            <thead>
              <tr>
                <th class="ns-num">#</th><th>图号/管段号</th><th>材质</th><th>管径</th><th>壁厚</th>
                <th class="ns-num">下料长度(mm)</th><th class="ns-num">数量</th><th>端面代码</th><th>托盘号</th><th>备注</th><th>操作</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>` : `<div class="ns-empty">暂无下料段明细。请先下载通用模板或直接上传 Excel 表格，也可在上方快速录入。</div>`}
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
          <a class="btn" href="/api/nesting/stock-template" download>⬇ 下载不定尺母料模板 (.xlsx)</a>
          <a class="btn" href="/api/nesting/template-raw-materials" download="2、原材料模板.xlsx">⬇ 2、原材料模板 (.xlsx)</a>
          ${canEdit() ? `<label class="btn primary" style="cursor:pointer">⬆ 导入不定尺母料 Excel<input type="file" id="nsStkFile" accept=".xlsx,.xlsm" style="display:none"></label>` : ''}
          <span style="font-size:12px;color:var(--muted)">${remNote}</span>
        </div>
      </div>
      ${canEdit() ? `
      <div class="ns-add-form">
        <input class="ns-input ns-input-md" id="nsStkNo" placeholder="母料编号如 STK-6-01">
        <input class="ns-input ns-input-md" id="nsStkMat" placeholder="材质如 ASTM A106B" value="ASTM A106B">
        <input class="ns-input ns-input-sm" id="nsStkNps" placeholder="管径如 NPS 6">
        <input class="ns-input ns-input-sm" id="nsStkLen" type="number" placeholder="实际长度(mm)">
        <input class="ns-input" id="nsStkQty" type="number" value="1" min="1" style="width:62px" title="根数">
        <input class="ns-input ns-input-sm" id="nsStkHeat" placeholder="炉批号">
        <button class="btn" id="nsBtnAddStk" type="button">+ 添加不定尺母料</button>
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

    const groupsHtml = res.groups.map(grp => {
      const pu = grp.params_used || {};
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
          const wPct = ((Number(seg.len_mm || 0) + Number(pu.kerf_mm || 0)) / L) * 100;
          const cls = 'c' + ((idx % 5) + 1);
          const tip = `${seg.id} | 长度 ${seg.len_mm}mm | 坡口 ${seg.h} | 托盘 ${seg.tray}`;
          return `<div class="ns-bar-seg ${cls}" style="width:${wPct.toFixed(3)}%" title="${esc(tip)}">${esc(seg.id)} (${seg.len_mm})</div>`;
        }).join('');

        return `
          <div class="ns-bin-row">
            <div class="ns-bin-head">
              <div>
                <b>${esc(bn.bin_id)}</b> ${srcBadge}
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
            <div><b>${esc(grp.mat || '未指定材质')} · NPS ${grp.d}</b></div>
            <div class="ns-group-meta">
              <span>匹配设备：<b>${esc(grp.device_name || grp.device_code || '默认')}</b></span>
              <span>切缝 ${pu.kerf_mm || 0}mm · 修口/夹持 ${(pu.trim_head_mm || 0) + (pu.trim_tail_mm || 0)}mm · 回库阈值 ${pu.min_reusable_mm || 500}mm</span>
              <span>求解器：${esc(grp.solver || '-')} (${grp.solve_time_ms || 0}ms)</span>
              <span>利用率：<b>${Number(grp.utilization_pct || 0).toFixed(2)}%</b></span>
            </div>
          </div>
          ${errHtml || binsHtml}
        </div>`;
    }).join('');

    return `
      ${kpisHtml}
      <div class="ns-toolbar">
        <div class="ns-toolbar-group">
          <a class="btn primary" href="/api/nesting/export?job_id=${encodeURIComponent(ST.activeJobId)}" download>⬇ 导出标准套料清单 (.xlsx)</a>
          ${canEdit() ? `
            <select class="ns-select" id="nsPushBatchSel" style="min-width:140px">${batchOpts}</select>
            <button class="btn" id="nsBtnPushBatch" type="button">🚀 一键推送至下料批次</button>
            <button class="btn" id="nsBtnCommitRem" type="button">♻ 可复用余料回库</button>
          ` : ''}
        </div>
        <div style="font-size:12px;color:var(--muted)">导出文件严格对齐切割计划 A–N 列，可直接进入四阶段排程</div>
      </div>
      <div class="ns-scroll-pane">
        <div class="ns-plan-inner">${groupsHtml}</div>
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
        <td class="ns-num">${d.trim_head_mm} mm</td>
        <td class="ns-num">${d.trim_tail_mm} mm</td>
        <td class="ns-num">${d.min_reusable_mm} mm</td>
        <td class="ns-num">${d.tray_mix_penalty}</td>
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
      ${canEdit() ? `
      <div class="ns-add-form">
        <input class="ns-input ns-input-sm" id="nsDevCode" placeholder="代码如 SAW2" value="${esc(editDev ? editDev.code : '')}" ${editDev ? 'readonly' : ''}>
        <input class="ns-input ns-input-md" id="nsDevName" placeholder="设备名称" value="${esc(editDev ? editDev.name : '')}">
        <input class="ns-input" id="nsDevDmin" type="number" step="0.5" style="width:74px" placeholder="最小d" title="最小管径(NPS)" value="${editDev ? editDev.d_min : 0.5}">
        <input class="ns-input" id="nsDevDmax" type="number" step="0.5" style="width:74px" placeholder="最大d" title="最大管径(NPS)" value="${editDev ? editDev.d_max : 12}">
        <input class="ns-input" id="nsDevKerf" type="number" step="0.5" style="width:78px" placeholder="切缝mm" title="每刀切缝损耗(mm)" value="${editDev ? editDev.kerf_mm : 3}">
        <input class="ns-input" id="nsDevTrimH" type="number" step="1" style="width:82px" placeholder="前端修口" title="前端修口余量(mm)" value="${editDev ? editDev.trim_head_mm : 15}">
        <input class="ns-input" id="nsDevTrimT" type="number" step="1" style="width:82px" placeholder="后端夹持" title="后端夹持/修口余量(mm)" value="${editDev ? editDev.trim_tail_mm : 25}">
        <input class="ns-input" id="nsDevMinR" type="number" step="50" style="width:86px" placeholder="回库阈值" title="最小可回库余料(mm)" value="${editDev ? editDev.min_reusable_mm : 500}">
        <input class="ns-input" id="nsDevMixP" type="number" step="50" style="width:78px" placeholder="混盘惩罚" title="托盘混套惩罚权重" value="${editDev ? editDev.tray_mix_penalty : 500}">
        <input class="ns-input ns-input-md" id="nsDevDefLen" placeholder="默认定尺 6000,12000" value="${esc(editDev ? (editDev.default_stock_lengths_list || []).join(',') : '6000,12000')}">
        <input class="ns-input ns-input-md" id="nsDevNote" placeholder="工艺说明" value="${esc(editDev ? (editDev.note || '') : '')}">
        <button class="btn primary" id="nsBtnSaveDev" type="button">${editDev ? '保存修改' : '+ 保存设备参数'}</button>
        ${editDev ? `<button class="btn" id="nsBtnCancelDev" type="button">取消</button>` : ''}
      </div>` : ''}
      <div class="ns-scroll-pane">
        <table class="ns-table">
          <thead>
            <tr>
              <th>代码</th><th>下料设备名称</th><th class="ns-num">适配管径</th>
              <th class="ns-num">切缝(kerf)</th><th class="ns-num">前端修口</th><th class="ns-num">后端夹持</th>
              <th class="ns-num">回库阈值</th><th class="ns-num">混盘权重</th><th>候选补料定尺(mm)</th><th>工艺说明</th><th>操作</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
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
    if (btnPush) btnPush.onclick = pushToBatch;
    const btnRem = $('nsBtnCommitRem');
    if (btnRem) btnRem.onclick = commitRemnants;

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
