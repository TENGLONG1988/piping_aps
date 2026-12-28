/* ==========================================================================
   Piping APS · 项目看板海工差异化增强模块 (project_offshore.js)
   与 project_demand.js 同构按需挂载：
   1. 动态渲染项目级班组/材质/区域/作业阶段筛选器与海工外场/变更阶段选项
   2. 项目总览新增三大差异化视觉板块：
      - 外场吊装与安装全链路进展（KPI条 + 外场施工队对比 + 作业阶段对比）
      - 质检报验、试压与放行报告闭环（报验/报告覆盖率 + 实际试压压力档位）
      - 设计变更 (DCR) 与管段版本追踪（KPI + 版次分布 + Top 10 变更单下钻）
   3. 支持寸径(Inch-Dia)展示、无托盘项目自适应「分段齐套率 / 分段尾项」与分段下钻
   4. 项目特征页在无表面积数据时自动切换为海工专项特征画像与管段版本分布
   ========================================================================== */
(function () {
  if (typeof window === 'undefined' || window._apsProjectOffshoreInited) return;
  window._apsProjectOffshoreInited = true;

  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const fmt = (v, digits) => {
    if (v === null || v === undefined || v === '' || Number.isNaN(Number(v))) return '—';
    const n = Number(v);
    if (digits === 0) return Math.round(n).toLocaleString('zh-CN');
    return n.toLocaleString('zh-CN', { minimumFractionDigits: 0, maximumFractionDigits: digits == null ? 1 : digits });
  };

  let lastOv = null;
  let lastPf = null;
  let lastAn = null;
  let lastSp = null;
  let lastPrev = null;
  let activeBlockFilter = '';
  const fetchSeq = { ov: 0, pf: 0, an: 0, sp: 0, prev: 0 };

  const OFFSHORE_STAGES = [
    { key: 'ndt', label: '已完成NDT检验' },
    { key: 'test', label: '已完成试压' },
    { key: 'hoist', label: '已外场吊装' },
    { key: 'install_done', label: '已安装完成' },
    { key: 'un_hoist', label: '未外场吊装' },
    { key: 'un_install', label: '未安装完成' },
    { key: 'has_dcr', label: '含设计变更(DCR)' },
  ];

  // 拦截 fetch：捕获海工扩展字段并在 spools 请求中注入 block 参数
  const origFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    let url = typeof input === 'string' ? input : (input && input.url) || '';
    if (activeBlockFilter && url.indexOf('/api/project/spools') !== -1 && url.indexOf('block=') === -1) {
      const sep = url.indexOf('?') !== -1 ? '&' : '?';
      url = url + sep + 'block=' + encodeURIComponent(activeBlockFilter);
      if (typeof input === 'string') input = url;
    }
    const p = origFetch(input, init);
    const capture = (pathPart, seqKey, setter) => {
      if (url.indexOf(pathPart) !== -1 && url.indexOf('/export') === -1) {
        const mySeq = ++fetchSeq[seqKey];
        return p.then(async res => {
          if (res && res.ok && mySeq === fetchSeq[seqKey]) {
            try {
              const j = await res.clone().json();
              if (j && j.ok !== false && mySeq === fetchSeq[seqKey]) setter(j);
            } catch (_) {}
          }
          return res;
        });
      }
      return null;
    };
    return capture('/api/project/overview', 'ov', j => { lastOv = j; })
      || capture('/api/project/profile', 'pf', j => { lastPf = j; })
      || capture('/api/project/anomalies', 'an', j => { lastAn = j; })
      || capture('/api/project/spools', 'sp', j => { lastSp = j; })
      || capture('/api/project/preview_xlsx', 'prev', j => { lastPrev = j; })
      || p;
  };

  function drill(opts, fromOverview) {
    const o = Object.assign({}, opts || {});
    if (fromOverview) {
      if (!o.team) {
        const activeTeamBtn = document.querySelector('#pjOvTeamSeg .pj-seg-btn.active');
        const ovTeam = activeTeamBtn && activeTeamBtn.dataset.team;
        if (ovTeam && ovTeam !== 'all') o.team = ovTeam;
      }
      if (!o.material) {
        const ovMat = $('pjOvMatSel') && $('pjOvMatSel').value;
        if (ovMat && ovMat !== 'all') o.material = ovMat;
      }
    }
    activeBlockFilter = o.block || '';
    if (window.PROJECT && typeof window.PROJECT.drillToSpools === 'function') {
      window.PROJECT.drillToSpools(o);
    }
  }

  function ensureOffshoreStageOpts() {
    const sel = $('pjSpStage');
    if (!sel || sel.dataset.offshoreOptsAdded === '1') return;
    sel.dataset.offshoreOptsAdded = '1';
    const grp = document.createElement('optgroup');
    grp.label = '海工质检 / 外场 / 变更';
    OFFSHORE_STAGES.forEach(st => {
      const opt = document.createElement('option');
      opt.value = st.key;
      opt.textContent = st.label;
      grp.appendChild(opt);
    });
    sel.appendChild(grp);
  }

  function syncDynamicFilters(opts) {
    if (!opts) return;
    const teams = opts.teams || [];
    const mats = opts.materials || [];
    const stages = opts.working_stages || [];
    const area1s = opts.areas || opts.area1s || [];

    const fillSel = (id, allLabel, list, extraBase) => {
      const el = $(id);
      if (!el || !list.length) return;
      const cur = el.value || 'all';
      const items = [{ v: 'all', l: allLabel }].concat(extraBase || []);
      const seen = new Set(items.map(x => x.v));
      list.forEach(x => { if (!seen.has(x)) { seen.add(x); items.push({ v: x, l: x }); } });
      const key = items.map(x => x.v).join('|');
      if (el.dataset.dynKey === key) return;
      el.dataset.dynKey = key;
      const next = seen.has(cur) ? cur : 'all';
      el.innerHTML = items.map(o => '<option value="' + esc(o.v) + '"' + (o.v === next ? ' selected' : '') + '>' + esc(o.l) + '</option>').join('');
      if (next !== cur) el.dispatchEvent(new Event('change'));
    };

    fillSel('pjOvMatSel', '全部材质', mats, [{ v: 'C.S', l: '碳钢 (C.S)' }, { v: 'SS_ALL', l: '不锈钢全系 (SS/DSS/316)' }]);
    fillSel('pjSpMat', '全部材质', mats, [{ v: 'C.S', l: 'C.S' }, { v: 'SS_ALL', l: 'SS/DSS/316' }]);
    fillSel('pjOvStageSel', '全部作业阶段', stages);
    fillSel('pjSpArea1', '全部区域', area1s);
    fillSel('pjSpTeam', '全部班组', teams);

    const teamSeg = $('pjOvTeamSeg');
    if (teamSeg && Array.isArray(opts.teams)) {
      const shownTeams = teams.slice(0, 6);
      const key = shownTeams.join('|');
      if (teamSeg.dataset.dynKey !== key) {
        teamSeg.dataset.dynKey = key;
        const activeBtn = teamSeg.querySelector('.pj-seg-btn.active');
        const curTeam = (activeBtn && activeBtn.dataset.team) || 'all';
        const validCur = (curTeam === 'all' || shownTeams.includes(curTeam)) ? curTeam : 'all';
        teamSeg.innerHTML = '<button type="button" class="pj-seg-btn' + (validCur === 'all' ? ' active' : '') + '" data-team="all">全部班组</button>' +
          shownTeams.map(t =>
            '<button type="button" class="pj-seg-btn' + (validCur === t ? ' active' : '') + '" data-team="' + esc(t) + '">' + esc(t) + '</button>'
          ).join('');
        // 点击事件由 project.js 在 #pjOvTeamSeg 上的事件委托统一处理，此处不再重复绑定；
        // 若旧选中班组已不在新项目中，触发一次委托点击以同步重置 ST.ovTeam
        if (validCur !== curTeam) {
          const allBtn = teamSeg.querySelector('.pj-seg-btn[data-team="all"]');
          if (allBtn) allBtn.click();
        }
      }
    }
  }

  function renderFieldPanel(fs, hasInch) {
    const teamRows = (fs.by_install_team || []).map(t =>
      '<tr class="pj-row-click" data-off-q="' + esc(t.team) + '" title="点击穿透查看 ' + esc(t.team) + ' 管段明细">' +
        '<td><b>' + esc(t.team) + '</b></td>' +
        '<td class="num">' + fmt(t.total, 0) + '</td>' +
        (hasInch ? '<td class="num">' + fmt(t.inch, 0) + '</td>' : '') +
        '<td class="num">' + fmt(t.hoist, 0) + ' (' + t.hoist_pct + '%)</td>' +
        '<td class="num"><div class="pj-cell-prog"><span><b>' + fmt(t.install_done, 0) + '</b> (' + t.install_pct + '%)</span><div class="pj-bar-track"><div class="pj-bar-fill purple" style="width:' + Math.min(100, t.install_pct) + '%"></div></div></div></td>' +
      '</tr>'
    ).join('');
    const wsRows = (fs.by_working_stage || []).map(w =>
      '<tr>' +
        '<td><b>' + esc(w.stage) + '</b></td>' +
        '<td class="num">' + fmt(w.total, 0) + '</td>' +
        '<td class="num">' + w.handover_pct + '%</td>' +
        '<td class="num">' + w.hoist_pct + '%</td>' +
        '<td class="num"><div class="pj-cell-prog"><span><b>' + w.install_pct + '%</b></span><div class="pj-bar-track"><div class="pj-bar-fill green" style="width:' + Math.min(100, w.install_pct) + '%"></div></div></div></td>' +
      '</tr>'
    ).join('');
    return '<div class="pj-panel" id="pjOffshoreFieldPanel">' +
      '<div class="pj-panel-head">' +
        '<div class="pj-panel-title">外场吊装与安装全链路进展（海工专项）</div>' +
        '<div style="font-size:var(--fs-xs);color:var(--ink-3)">安装过程报工：组对 <b>' + fmt(fs.install_fit_cnt, 0) + '</b> · 焊接 <b>' + fmt(fs.install_weld_cnt, 0) + '</b> · 安装NDT <b>' + fmt(fs.install_ndt_cnt, 0) + '</b></div>' +
      '</div>' +
      '<div class="pj-field-strip">' +
        '<div class="pj-mini-kpi is-purple clickable" data-off-stage="hoist"><span class="k">已外场吊装</span><span class="v">' + fmt(fs.hoist_cnt, 0) + ' 根 <small style="font-size:12px;font-weight:500;color:var(--ink-3)">(' + fs.hoist_pct + '%)</small></span><span class="sub">' + (hasInch ? (fmt(fs.hoist_inch, 0) + ' 寸 (' + fs.hoist_inch_pct + '%) · ') : '') + fmt(fs.hoist_wt_t, 1) + ' t</span></div>' +
        '<div class="pj-mini-kpi is-green clickable" data-off-stage="install_done"><span class="k">已安装完成</span><span class="v">' + fmt(fs.install_done_cnt, 0) + ' 根 <small style="font-size:12px;font-weight:500;color:var(--ink-3)">(' + fs.install_done_pct + '%)</small></span><span class="sub">' + (hasInch ? (fmt(fs.install_done_inch, 0) + ' 寸 (' + fs.install_done_inch_pct + '%) · ') : '') + fmt(fs.install_done_wt_t, 1) + ' t</span></div>' +
        '<div class="pj-mini-kpi is-blue clickable" data-off-stage="un_hoist"><span class="k">已交接待吊装</span><span class="v">' + fmt(fs.wait_hoist_cnt, 0) + ' 根</span><span class="sub">内场已交接、待外场吊装</span></div>' +
        '<div class="pj-mini-kpi is-orange clickable" data-off-stage="un_install"><span class="k">已吊装待安装</span><span class="v">' + fmt(fs.wait_install_cnt, 0) + ' 根</span><span class="sub">外场已上船/分段、待安装闭环</span></div>' +
      '</div>' +
      '<div class="pj-grid-2" style="margin-bottom:0">' +
        '<div class="pj-subpanel"><div class="pj-subpanel-title">外场安装施工队负荷与进度（点击检索队内管段）</div>' +
          '<div class="pj-table-wrap"><table class="pj-table"><thead><tr><th>安装施工队</th><th class="num">分配根数</th>' + (hasInch ? '<th class="num">寸径</th>' : '') + '<th class="num">已吊装</th><th class="num">已安装进度</th></tr></thead><tbody>' +
          (teamRows || '<tr><td colspan="' + (hasInch ? 5 : 4) + '" class="ctr">暂无数据</td></tr>') + '</tbody></table></div></div>' +
        '<div class="pj-subpanel"><div class="pj-subpanel-title">分作业阶段：预制交接 → 吊装 → 安装对比</div>' +
          '<div class="pj-table-wrap"><table class="pj-table"><thead><tr><th>作业阶段</th><th class="num">有效根数</th><th class="num">交接率</th><th class="num">吊装率</th><th class="num">安装率</th></tr></thead><tbody>' +
          (wsRows || '<tr><td colspan="5" class="ctr">暂无数据</td></tr>') + '</tbody></table></div></div>' +
      '</div>' +
    '</div>';
  }

  function renderQaPanel(qa) {
    const covItems = [
      { lbl: '组对报验覆盖', cur: qa.fit_qc_cnt, tot: qa.fit_total, pct: qa.fit_qc_pct, col: 'blue', st: 'fit' },
      { lbl: '焊接报验覆盖', cur: qa.weld_qc_cnt, tot: qa.weld_total, pct: qa.weld_qc_pct, col: 'blue', st: 'weld' },
      { lbl: 'NDT 无损实检', cur: qa.ndt_cnt, tot: null, pct: qa.ndt_pct, col: 'cyan', st: 'ndt' },
      { lbl: '试压完成进度', cur: qa.test_cnt, tot: null, pct: qa.test_pct, col: 'cyan', st: 'test' },
      { lbl: '试压报告闭环', cur: qa.test_report_cnt, tot: qa.test_cnt, pct: qa.test_report_pct, col: 'green', st: 'test' },
      { lbl: '放行报告闭环', cur: qa.release_report_cnt, tot: qa.release_cnt, pct: qa.release_report_pct, col: 'green', st: 'release' },
    ];
    const covHtml = covItems.map(it =>
      '<div class="pj-hbar-row clickable" data-off-stage="' + esc(it.st) + '">' +
        '<div class="pj-hbar-name">' + esc(it.lbl) + '</div>' +
        '<div class="pj-bar-track"><div class="pj-bar-fill ' + it.col + '" style="width:' + Math.min(100, it.pct || 0) + '%"></div></div>' +
        '<div class="pj-hbar-val">' + fmt(it.cur, 0) + (it.tot != null ? ('/' + fmt(it.tot, 0)) : '根') + ' (<b>' + fmt(it.pct, 1) + '%</b>)</div>' +
      '</div>'
    ).join('');
    const pBands = qa.pressure_bands || [];
    const maxP = Math.max(1, ...pBands.map(x => x.cnt || 0));
    const pHtml = pBands.length
      ? pBands.map(x =>
          '<div class="pj-hbar-row"><div class="pj-hbar-name">' + esc(x.band) + '</div>' +
            '<div class="pj-bar-track"><div class="pj-bar-fill orange" style="width:' + Math.max(3, Math.round(x.cnt * 100 / maxP)) + '%"></div></div>' +
            '<div class="pj-hbar-val"><b>' + fmt(x.cnt, 0) + '</b> 根</div></div>'
        ).join('')
      : '<div style="font-size:var(--fs-xs);color:var(--ink-4);padding:8px 0">暂无实际试压压力数据</div>';
    return '<div class="pj-panel" id="pjOffshoreQaPanel">' +
      '<div class="pj-panel-head"><div class="pj-panel-title">质检报验、试压与放行报告闭环</div></div>' +
      '<div class="pj-qa-grid">' +
        '<div class="pj-subpanel"><div class="pj-subpanel-title">报验与报告签发闭环率</div>' + covHtml + '</div>' +
        '<div class="pj-subpanel"><div class="pj-subpanel-title">实际试压压力档位分布 (bar)</div>' + pHtml + '</div>' +
      '</div></div>';
  }

  function renderDcrPanel(dcr) {
    const top = dcr.top_dcrs || [];
    const maxD = Math.max(1, ...top.map(x => x.cnt || 0));
    const topHtml = top.length
      ? top.map(x =>
          '<div class="pj-dcr-row clickable" data-off-q="' + esc(x.dcr_no) + '" title="点击查看变更单 ' + esc(x.dcr_no) + ' 涉及管段">' +
            '<div class="pj-hbar-name" title="' + esc(x.dcr_no) + '">' + esc(x.dcr_no) + '</div>' +
            '<div class="pj-bar-track"><div class="pj-bar-fill orange" style="width:' + Math.max(3, Math.round(x.cnt * 100 / maxD)) + '%"></div></div>' +
            '<div class="pj-hbar-val"><b>' + fmt(x.cnt, 0) + '根</b> · 交接' + x.handover_pct + '%</div></div>'
        ).join('')
      : '<div style="font-size:var(--fs-xs);color:var(--ink-4);padding:8px 0">暂无变更单号记录</div>';
    const revPills = (dcr.by_revision || []).map(r =>
      '<span class="pj-pill ' + (r.rev === '00' || r.rev === '0' ? 'muted' : 'warn') + '">版次 ' + esc(r.rev) + '：' + fmt(r.cnt, 0) + '根 (' + r.pct + '%)</span>'
    ).join('');
    return '<div class="pj-panel" id="pjOffshoreDcrPanel">' +
      '<div class="pj-panel-head">' +
        '<div class="pj-panel-title">设计变更 (DCR) 与管段版本追踪</div>' +
        '<span class="pj-pill warn pj-pill-click" data-off-stage="has_dcr">查看全部涉变更管段 ↗</span>' +
      '</div>' +
      '<div class="pj-dcr-kpis">' +
        '<div class="pj-mini-kpi is-orange clickable" data-off-stage="has_dcr"><span class="k">涉变更管段</span><span class="v">' + fmt(dcr.dcr_spools, 0) + '</span><span class="sub">占有效盘子 ' + dcr.dcr_pct + '%</span></div>' +
        '<div class="pj-mini-kpi is-blue"><span class="k">独立变更单(DCR)</span><span class="v">' + fmt(dcr.unique_dcrs, 0) + '</span><span class="sub">张设计变更单</span></div>' +
        '<div class="pj-mini-kpi is-purple"><span class="k">升版管段(非00版)</span><span class="v">' + fmt(dcr.revised_spools, 0) + '</span><span class="sub">占比 ' + dcr.revised_pct + '%</span></div>' +
        '<div class="pj-mini-kpi"><span class="k">变更/作废剔除</span><span class="v">' + fmt(dcr.excluded_cnt, 0) + '</span><span class="sub">含根数=0旧版行</span></div>' +
      '</div>' +
      (revPills ? '<div class="pj-rev-pills">' + revPills + '</div>' : '') +
      '<div class="pj-subpanel"><div class="pj-subpanel-title">Top 10 影响管段最多的变更单号（点击穿透明细）</div>' + topHtml + '</div>' +
    '</div>';
  }

  function enhanceOverview() {
    const wrap = $('pjOverviewBody');
    if (!wrap || !lastOv || lastOv.empty) return;
    if (wrap.dataset.offshoreEnhanced === '1') return;
    wrap.dataset.offshoreEnhanced = '1';

    const d = lastOv;
    const k = d.kpi || {};
    const caps = d.capabilities || {};
    if (d.filter_options) syncDynamicFilters(d.filter_options);

    // 1. 寸径口径补充到 KPI 卡
    if (caps.has_inch_dia) {
      const kTot = $('pjKpiTotal');
      if (kTot) {
        const sub = kTot.querySelector('.pj-kpi-sub');
        if (sub && sub.textContent.indexOf('寸径') === -1) {
          sub.innerHTML = '总寸径 <b>' + fmt(k.total_inch, 1) + ' 寸</b> · ' + sub.innerHTML;
        }
      }
      const kHand = $('pjKpiHand');
      if (kHand) {
        const dual = kHand.querySelector('.pj-dual-bars');
        if (dual && dual.textContent.indexOf('寸径') === -1) {
          dual.insertAdjacentHTML('beforeend',
            '<div class="pj-dual-row"><span>寸径</span><div class="pj-bar-track"><div class="pj-bar-fill purple" style="width:' + Math.min(100, k.handover_inch_pct || 0) + '%"></div></div><b>' + fmt(k.handover_inch_pct, 1) + '%</b></div>'
          );
        }
      }
    }

    // 2. 无托盘项目：第 4 张 KPI 卡与尾项督办切换为「分段齐套」并修正点击穿透
    if (caps.has_pallet === false) {
      const kPal = $('pjKpiPal');
      if (kPal) {
        const t = kPal.querySelector('.pj-kpi-title');
        if (t) t.textContent = '分段齐套率';
      }
      wrap.querySelectorAll('.pj-panel-title').forEach(el => {
        if (el.textContent.indexOf('托盘齐套') !== -1) el.textContent = '分段齐套与“临门一脚”尾项督办';
      });
      wrap.querySelectorAll('[data-drill-pallet]').forEach(tr => {
        if (tr.dataset.offBlockBound === '1') return;
        const blk = tr.dataset.drillPallet;
        const clone = tr.cloneNode(true);
        clone.dataset.offBlockBound = '1';
        clone.addEventListener('click', () => drill({ block: blk, stage: 'unfinished' }, true));
        tr.replaceWith(clone);
      });
    }

    // 3. 注入三大海工差异化板块
    const parts = [];
    if (d.field_summary) parts.push(renderFieldPanel(d.field_summary, !!caps.has_inch_dia));
    if (d.qa_summary && d.dcr_summary) {
      parts.push('<div class="pj-grid-2" id="pjOffshoreQaDcrGrid">' + renderQaPanel(d.qa_summary) + renderDcrPanel(d.dcr_summary) + '</div>');
    } else if (d.qa_summary) {
      parts.push(renderQaPanel(d.qa_summary));
    } else if (d.dcr_summary) {
      parts.push(renderDcrPanel(d.dcr_summary));
    }
    if (parts.length && !$('pjOffshoreFieldPanel') && !$('pjOffshoreQaPanel') && !$('pjOffshoreDcrPanel')) {
      const box = document.createElement('div');
      box.innerHTML = parts.join('');
      const funnelRow = wrap.querySelector('.pj-grid-60-40');
      if (funnelRow && funnelRow.parentElement) {
        funnelRow.insertAdjacentElement('beforebegin', box);
      } else {
        wrap.appendChild(box);
      }
      box.querySelectorAll('[data-off-stage]').forEach(el => {
        el.addEventListener('click', () => drill({ stage: el.dataset.offStage }, true));
      });
      box.querySelectorAll('[data-off-q]').forEach(el => {
        el.addEventListener('click', () => drill({ q: el.dataset.offQ }, true));
      });
    }
  }

  function enhanceProfile() {
    const wrap = $('pjProfileBody');
    if (!wrap || !lastPf || lastPf.empty) return;
    if (wrap.dataset.offshoreEnhanced === '1') return;
    wrap.dataset.offshoreEnhanced = '1';

    const d = lastPf;
    const caps = d.capabilities || {};
    const s = d.summary || {};

    if (caps.has_surface_data === false && (caps.has_field_data || caps.has_dcr_data) && !$('pjOffshoreProfPanel')) {
      const mkBars = (arr, col) => {
        if (!arr || !arr.length) return '<div style="font-size:var(--fs-xs);color:var(--ink-4);padding:8px 0">暂无数据</div>';
        return arr.map(x =>
          '<div class="pj-hbar-row"><div class="pj-hbar-name" title="' + esc(x.name) + '">' + esc(x.name) + '</div>' +
            '<div class="pj-bar-track"><div class="pj-bar-fill ' + col + '" style="width:' + Math.max(2, Math.min(100, x.cnt_pct || 0)) + '%"></div></div>' +
            '<div class="pj-hbar-val">' + fmt(x.cnt, 0) + '根 (' + fmt(x.cnt_pct, 1) + '%)</div></div>'
        ).join('');
      };
      const surfPanels = Array.from(wrap.querySelectorAll('.pj-panel')).filter(el => el.textContent.indexOf('表面处理特征对比') !== -1);
      const html = '<div class="pj-panel" id="pjOffshoreProfPanel">' +
        '<div class="pj-panel-head"><div class="pj-panel-title">海工专项特征画像（外场施工队 / 实际试压压力 / 设计变更 DCR）</div>' +
        '<span style="font-size:var(--fs-xs);color:var(--ink-3)">总寸径 <b>' + fmt(s.total_inch, 1) + ' 寸</b> · 均寸径 <b>' + fmt(s.avg_inch, 2) + '</b> · 分段 <b>' + fmt(s.block_cnt, 0) + '</b> 个</span></div>' +
        '<div class="pj-grid-3" style="margin-bottom:0">' +
          '<div class="pj-subpanel"><div class="pj-subpanel-title">外场安装施工队负荷 (Top 10)</div>' + mkBars(d.install_teams, 'violet') + '</div>' +
          '<div class="pj-subpanel"><div class="pj-subpanel-title">实际试压压力档位分布 (bar)</div>' + mkBars(d.pressure_bands, 'cyan') + '</div>' +
          '<div class="pj-subpanel"><div class="pj-subpanel-title">高频设计变更单 Top 10 (DCR)</div>' + mkBars(d.top_dcrs, 'orange') + '</div>' +
        '</div></div>';
      if (surfPanels.length) {
        surfPanels[0].outerHTML = html;
      } else {
        wrap.insertAdjacentHTML('beforeend', html);
      }
    }
  }

  function enhanceAnomalies() {
    const wrap = $('pjAnomaliesBody');
    if (!wrap || !lastAn) return;
    const sel = $('pjAnTeamSel');
    if (sel && Array.isArray(lastAn.teams) && lastAn.teams.length) {
      const cur = sel.value || 'all';
      const opts = ['all'].concat(lastAn.teams);
      const key = opts.join('|');
      if (sel.dataset.dynKey !== key) {
        sel.dataset.dynKey = key;
        sel.innerHTML = '<option value="all">全部班组</option>' +
          lastAn.teams.map(t => '<option value="' + esc(t) + '"' + (t === cur ? ' selected' : '') + '>' + esc(t) + '</option>').join('');
      }
    }
  }

  function enhanceSpools() {
    const wrap = $('pjSpoolsTableWrap');
    if (!wrap || !lastSp) return;
    if (lastSp.filter_options) syncDynamicFilters(lastSp.filter_options);
    if (activeBlockFilter && !$('pjClrBlk')) {
      const pill = document.createElement('span');
      pill.className = 'pj-pill blue';
      pill.style.cssText = 'margin-bottom:8px;margin-right:6px';
      pill.innerHTML = '分段筛选：' + esc(activeBlockFilter) + ' <a href="javascript:void(0)" id="pjClrBlk" style="margin-left:4px;color:inherit">✕</a>';
      wrap.insertAdjacentElement('afterbegin', pill);
      const clr = $('pjClrBlk');
      if (clr) clr.onclick = () => { activeBlockFilter = ''; drill({ mode: 'spool' }); };
    }
  }

  function enhanceImportPreview() {
    const box = $('pjImpPreviewBox');
    if (!box || !lastPrev || box.dataset.offPrevEnhanced === '1') return;
    if (!lastPrev.project_type && !lastPrev.superseded_rows) return;
    box.dataset.offPrevEnhanced = '1';
    const badges = [];
    if (lastPrev.project_type) {
      badges.push('<span class="pj-pill ' + (lastPrev.project_type === '海工' ? 'blue' : 'muted') + '">' + esc(lastPrev.project_type) + '项目</span>');
    }
    if (lastPrev.superseded_rows > 0) {
      badges.push('<span class="pj-pill warn">自动合并旧版(根数=0) ' + lastPrev.superseded_rows + ' 行</span>');
    }
    if (badges.length) {
      box.insertAdjacentHTML('afterbegin', '<div style="margin-bottom:6px;display:flex;gap:6px;flex-wrap:wrap">' + badges.join('') + '</div>');
    }
  }

  function bindObservers() {
    ensureOffshoreStageOpts();
    const bindObs = (id, fn) => {
      const el = $(id);
      if (el && !el._offObsBound) {
        el._offObsBound = true;
        let busy = false;
        const obs = new MutationObserver(() => {
          if (busy) return;
          busy = true;
          try {
            el.dataset.offshoreEnhanced = '0';
            fn();
          } finally {
            obs.takeRecords();
            busy = false;
          }
        });
        obs.observe(el, { childList: true });
        busy = true;
        try { fn(); } finally { obs.takeRecords(); busy = false; }
      }
    };
    bindObs('pjOverviewBody', enhanceOverview);
    bindObs('pjProfileBody', enhanceProfile);
    bindObs('pjAnomaliesBody', enhanceAnomalies);
    bindObs('pjSpoolsTableWrap', enhanceSpools);
    bindObs('pjImpPreviewBox', enhanceImportPreview);

    // 包装 PROJECT.drillToSpools 以支持 opts.block 参数
    if (window.PROJECT && typeof window.PROJECT.drillToSpools === 'function' && !window.PROJECT._offDrillWrapped) {
      window.PROJECT._offDrillWrapped = true;
      const origDrill = window.PROJECT.drillToSpools;
      window.PROJECT.drillToSpools = function (opts) {
        activeBlockFilter = (opts && opts.block) ? String(opts.block) : '';
        return origDrill(opts || {});
      };
    }
  }

  function schedule() {
    bindObservers();
    let tries = 0;
    const t = setInterval(() => {
      tries += 1;
      bindObservers();
      if (($('pjOverviewBody') && $('pjSpoolsTableWrap')) || tries >= 40) clearInterval(t);
    }, 150);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', schedule);
  else schedule();
  window.addEventListener('load', bindObservers);
})();
