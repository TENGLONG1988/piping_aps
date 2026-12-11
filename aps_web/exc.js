/* ---------- 异常管理页：顶部页签切换 + 数据层 ----------
   接口统一走 /api/exc/*，契约见 spec/cloud-contract.json。
   仅有后端时可用；本地静态演示显示提示，不伪造数据。 */
const EXC = (function () {
  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const F2K = {'提出日期':'raise_date','提出人':'raiser','管段号':'pipe_no','异常大类':'cat1',
    '异常小类':'cat2','异常描述':'descr','解决人':'solver','要求完成日期':'due_date',
    '处理状态':'status','实际完成日期':'done_date','解决天数':'solve_days','进展':'progress','备注':'note'};
  const COLS = [
    {k:'_sel',n:'',w:34,ro:true},
    {k:'seq',n:'序号',w:56,ro:true},
    {k:'raise_date',n:'提出日期',w:110},
    {k:'raiser',n:'提出人',w:90},
    {k:'pipe_no',n:'管段号',w:110},
    {k:'cat1',n:'异常大类',w:90,type:'cats'},
    {k:'cat2',n:'异常小类',w:110},
    {k:'descr',n:'异常描述',w:240},
    {k:'solver',n:'解决人',w:100},
    {k:'due_date',n:'要求完成日期',w:118},
    {k:'status',n:'处理状态',w:96,ro:true},
    {k:'done_date',n:'实际完成日期',w:118},
    {k:'solve_days',n:'解决天数',w:88,ro:true},
    {k:'progress',n:'进展',w:220},
    {k:'note',n:'备注',w:160},
    {k:'_op',n:'操作',w:100,ro:true}
  ];
  const EDITABLE = ['提出日期','提出人','管段号','异常大类','异常小类','异常描述',
    '解决人','要求完成日期','实际完成日期','进展','备注'];
  const REQUIRED = ['提出日期','提出人','管段号','异常大类','异常小类','异常描述','解决人','要求完成日期'];
  const ST = {rows:[],meta:{fields:[],cats:[],statuses:[]},sel:new Set(),selCell:null,
    view:'overview',cloud:false,who:'',timer:null,report:null};

  async function api(path, body) {
    const opt = body === undefined ? {} :
      {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};
    const r = await fetch('/api/exc/' + path, opt);
    if (!r.ok) throw new Error('接口 ' + path + ' 返回 ' + r.status);
    return r.json();
  }
  function toast(msg, bad) {
    const t = $('toast'); if (!t) return;
    t.textContent = msg; t.className = 'toast show' + (bad ? ' bad' : '');
    setTimeout(() => t.className = 'toast', 2600);
  }
  function who() {
    ST.who = ($('excWho') && $('excWho').value.trim()) || localStorage.getItem('aps_exc_who') || '未署名';
    return ST.who;
  }
  function statusTag(v) {
    const cls = v === '已关闭' ? 'closed' : (v === '已延期' ? 'late' : 'wait');
    return '<span class="exc-status ' + cls + '">' + esc(v) + '</span>';
  }

  /* ---------- 页签切换 ---------- */
  function switchPage(page) {
    // 一级节点高亮，只展开当前网页的二级条目
    document.querySelectorAll('.tree-l1').forEach(a => a.classList.toggle('active', a.dataset.page === page));
    document.querySelectorAll('.tree-l2').forEach(g => g.classList.toggle('active', g.dataset.owner === page));
    ['cutting','exception'].forEach(k => {
      const el = $('app-' + k); if (el) el.classList.toggle('active', k === page);
    });
    if (page === 'exception') { init(); startTimer(); }
    else stopTimer();
  }
  function switchExcView(v) {
    ST.view = v;
    document.querySelectorAll('.tree-l2[data-owner="exception"] .nav-item').forEach(n => n.classList.toggle('active', n.dataset.excView === v));
    document.querySelectorAll('#app-exception .view').forEach(s => s.classList.toggle('active', s.id === 'exc-view-' + v));
    const titles = {overview:'异常概览',detail:'异常明细',rules:'字段与口径'};
    $('excViewTitle').textContent = titles[v] || v;
    $('excCrumb').textContent = '异常管理 / ' + (titles[v] || v);
    if (v === 'overview') renderOverview();
    if (v === 'detail') renderGrid();
    if (v === 'rules') renderRules();
  }

  /* ---------- 数据 ---------- */
  async function init() {
    const w = $('excWho');
    if (w) { w.value = localStorage.getItem('aps_exc_who') || ''; w.addEventListener('change', e => localStorage.setItem('aps_exc_who', e.target.value.trim())); }
    try {
      ST.meta = await api('meta');
      ST.cloud = true;
      await loadRows();
      fillFilters(); renderOverview(); renderRules();
      $('excSync').textContent = '云端共享';
    } catch (e) {
      ST.cloud = false;
      $('excSync').textContent = '本地演示 · 需带后端应用';
      $('excFootStatus').textContent = '本地演示（数据仅存本浏览器）';
      renderOverview(); renderRules();
    }
  }
  async function loadRows() {
    if (!ST.cloud) { ST.rows = []; return; }
    const q = ($('excQ') && $('excQ').value.trim()) || '';
    const j = await api('list?q=' + encodeURIComponent(q));
    ST.rows = j.rows || [];
  }
  function filtered() {
    const s = ($('excFStatus') && $('excFStatus').value) || '';
    const c = ($('excFCat') && $('excFCat').value) || '';
    const sv = ($('excFSolver') && $('excFSolver').value) || '';
    return ST.rows.filter(r => (!s || r.status === s) && (!c || r.cat1 === c) && (!sv || r.solver === sv));
  }
  function fillFilters() {
    const opts = (sel, vals, label) => {
      const el = $(sel); if (!el) return;
      el.innerHTML = '<option value="">' + label + '</option>' + vals.map(v => '<option value="' + esc(v) + '">' + esc(v) + '</option>').join('');
    };
    opts('excFStatus', ST.meta.statuses || [], '全部处理状态');
    opts('excFCat', ST.meta.cats || [], '全部异常大类');
    opts('excFSolver', [...new Set(ST.rows.map(r => r.solver).filter(Boolean))].sort(), '全部解决人');
  }

  /* ---------- 概览 ---------- */
  function renderOverview() {
    const rows = ST.cloud ? ST.rows : [];
    const cnt = s => rows.filter(r => r.status === s).length;
    const cards = [
      {l:'总数',v:rows.length},{l:'待处理',v:cnt('待处理')},
      {l:'已延期',v:cnt('已延期')},{l:'已关闭',v:cnt('已关闭')},{l:'当前筛选行数',v:filtered().length}
    ];
    $('excCards').innerHTML = cards.map(c =>
      '<div class="kpi' + (c.l === '待处理' ? ' accent' : '') + '"><div class="kpi-label">' + c.l +
      '</div><div class="kpi-value">' + c.v + '</div></div>').join('');
    // 各解决人堆积
    const by = {};
    rows.forEach(r => { const k = r.solver || '未指派'; by[k] = by[k] || {'待处理':0,'已关闭':0,'已延期':0}; by[k][r.status] = (by[k][r.status] || 0) + 1; });
    const names = Object.keys(by).sort();
    const max = Math.max(1, ...names.map(n => Object.values(by[n]).reduce((a,b)=>a+b,0)));
    const colors = {'待处理':'#2B7FFF','已关闭':'#00B42A','已延期':'#FF7D00'};
    $('excChartSolver').innerHTML = names.map(n => {
      const v = by[n]; const tot = Object.values(v).reduce((a,b)=>a+b,0);
      const segs = Object.keys(colors).map(k => '<div class="exc-bar-seg" style="height:' + (v[k]/max*150) + 'px;background:' + colors[k] + '" title="' + k + ' ' + v[k] + '"></div>').join('');
      return '<div class="exc-bar-col"><div style="font-size:11px;color:#86909C">' + tot + '</div><div class="exc-bar-stack">' + segs + '</div><div class="exc-bar-label">' + esc(n) + '</div></div>';
    }).join('') || '<div class="panel-note">暂无数据</div>';
    $('excLegendSolver').innerHTML = Object.keys(colors).map(k => '<span><i style="background:' + colors[k] + '"></i>' + k + '</span>').join('');
    $('excSolverSum').textContent = names.length + ' 位解决人';
    // 近 14 天趋势
    const days = []; const today = new Date();
    for (let i = 13; i >= 0; i--) { const d = new Date(today); d.setDate(d.getDate()-i); days.push(d.toISOString().slice(0,10)); }
    const news = days.map(d => rows.filter(r => (r.raise_date||'').slice(0,10) === d).length);
    const closes = days.map(d => rows.filter(r => (r.done_date||'').slice(0,10) === d).length);
    const m = Math.max(1, ...news, ...closes);
    $('excChartTrend').innerHTML = days.map((d,i) =>
      '<div class="exc-bar-col" title="' + d + ' 提出' + news[i] + ' 关闭' + closes[i] + '">' +
      '<div style="display:flex;gap:2px;align-items:flex-end;height:150px">' +
      '<div style="width:12px;height:' + (news[i]/m*140) + 'px;background:#2B7FFF;border-radius:3px 3px 0 0"></div>' +
      '<div style="width:12px;height:' + (closes[i]/m*140) + 'px;background:#00B42A;border-radius:3px 3px 0 0"></div></div>' +
      '<div class="exc-bar-label">' + d.slice(5) + '</div></div>').join('');
    $('excRange').textContent = days[0] + ' 至 ' + days[13];
    $('excChartSum').textContent = '14 天提出 ' + news.reduce((a,b)=>a+b,0) + ' / 关闭 ' + closes.reduce((a,b)=>a+b,0);
  }
  function renderRules() {
    const el = $('excRules'); if (!el) return;
    const f = ST.meta.fields || Object.keys(F2K);
    el.innerHTML = '<div class="lead" style="margin-bottom:12px">处理状态由日期自动推导：有实际完成日期为已关闭；要求完成日期严格早于服务端当天且无实际完成日期为已延期；其余待处理。解决天数 = 实际完成日期 − 提出日期。导入必填 8 列：' + esc(REQUIRED.join(' / ')) + '。</div>' +
      '<div class="table-wrap"><table><thead><tr><th>字段</th><th>说明</th></tr></thead><tbody>' +
      f.map(k => '<tr><td>' + esc(k) + '</td><td>' + (['处理状态','解决天数'].indexOf(k)>=0 ? '自动推导 / 计算，只读' : (k === '异常大类' ? '枚举：' + esc((ST.meta.cats||[]).join(' / ')) : (REQUIRED.indexOf(k)>=0 ? '导入必填' : '可编辑'))) + '</td></tr>').join('') +
      '</tbody></table></div>';
  }

  /* ---------- 明细表 ---------- */
  function renderGrid() {
    const el = $('excGrid'); if (!el) return;
    const rows = filtered();
    const head = '<thead><tr>' + COLS.map(c =>
      c.k === '_sel' ? '<th style="min-width:34px"><input type="checkbox" id="excSelAll" title="全选本页"></th>'
        : '<th data-k="' + c.k + '" style="min-width:' + c.w + 'px">' + esc(c.n) + '</th>').join('') + '</tr></thead>';
    const body = '<tbody>' + rows.map((r,i) => '<tr data-id="' + esc(r.id) + '">' +
      COLS.map(c => {
        if (c.k === '_sel') return '<td class="ro"><input type="checkbox" class="exc-pick" data-id="' + esc(r.id) + '"' + (ST.sel.has(String(r.id)) ? ' checked' : '') + '></td>';
        if (c.k === '_op') return '<td class="ro"><button class="btn" data-act="edit" style="padding:2px 7px">编辑</button></td>';
        if (c.k === 'status') return '<td class="ro">' + statusTag(r.status) + '</td>';
        if (c.ro) return '<td class="ro">' + esc(r[c.k]) + '</td>';
        return '<td data-k="' + c.k + '" data-f="' + esc(Object.keys(F2K).find(x=>F2K[x]===c.k)||'') + '">' + esc(r[c.k]) + '</td>';
      }).join('') + '</tr>').join('') + '</tbody>';
    el.innerHTML = head + body;
    $('excCount').textContent = '共 ' + rows.length + ' 条' + (ST.cloud ? '' : ' · 本地演示需部署到带后端的应用');
    bindGrid();
    updateButtons();
  }
  function bindGrid() {
    const el = $('excGrid'); if (!el) return;
    el.querySelectorAll('tbody td[data-k]').forEach(td => {
      td.addEventListener('click', () => {
        el.querySelectorAll('td.sel').forEach(x=>x.classList.remove('sel'));
        td.classList.add('sel'); ST.selCell = td;
      });
      td.addEventListener('dblclick', () => beginEdit(td));
    });
    const syncSelAll = () => {
      const box = $('excSelAll'); if (!box) return;
      const rows = [...el.querySelectorAll('tr[data-id]')];
      box.checked = rows.length > 0 && rows.every(r => ST.sel.has(r.dataset.id));
      box.indeterminate = !box.checked && rows.some(r => ST.sel.has(r.dataset.id));
    };
    el.querySelectorAll('input.exc-pick').forEach(cb => cb.addEventListener('change', () => {
      const tr = cb.closest('tr'), id = tr.dataset.id;
      cb.checked ? ST.sel.add(id) : ST.sel.delete(id);
      tr.style.background = cb.checked ? '#E8F3FF' : '';
      updateButtons(); syncSelAll();
    }));
    const selAll = $('excSelAll');
    if (selAll) selAll.addEventListener('change', () => {
      el.querySelectorAll('tr[data-id]').forEach(tr => {
        const id = tr.dataset.id;
        selAll.checked ? ST.sel.add(id) : ST.sel.delete(id);
        const cb = tr.querySelector('input.exc-pick'); if (cb) cb.checked = selAll.checked;
        tr.style.background = selAll.checked ? '#E8F3FF' : '';
      });
      updateButtons(); syncSelAll();
    });
    syncSelAll();
    el.querySelectorAll('button[data-act="edit"]').forEach(b => b.addEventListener('click', () => {
      const id = b.closest('tr').dataset.id;
      openForm(ST.rows.find(r => String(r.id) === id), true);
    }));
    el.querySelectorAll('th[data-k]').forEach(th => th.addEventListener('click', () => {
      const k = th.dataset.k; if (k === 'seq' || k === '_op') return;
      const f = Object.keys(F2K).find(x => F2K[x] === k);
      const vals = [...new Set(ST.rows.map(r => r[k]).filter(v => v !== '' && v != null))].sort();
      const cur = prompt('筛选 ' + f + '（留空取消）：\n' + vals.join(' / '), '');
      if (cur === null) return;
      const map = {status:'excFStatus',cat1:'excFCat',solver:'excFSolver'};
      if (map[k]) { $(map[k]).value = cur; }
      else if (cur) { $('excQ').value = cur; }
      loadRows().then(() => renderGrid());
    }));
  }
  function beginEdit(td) {
    if (!ST.cloud) return;
    const f = td.dataset.f, k = td.dataset.k;
    const old = td.textContent;
    const opts = ST.meta.cats || [];
    td.innerHTML = f === '异常大类'
      ? '<select>' + opts.map(o => '<option' + (o===old?' selected':'') + '>' + esc(o) + '</option>').join('') + '</select>'
      : '<input value="' + esc(old) + '">';
    const inp = td.firstChild; inp.focus();
    const done = async () => {
      const v = inp.value;
      if (v !== old) {
        try { await api('update', {id: td.closest('tr').dataset.id, patch: {[f]: v}}); await loadRows(); toast('已保存 ' + f); }
        catch (e) { toast('保存失败：' + e.message, true); }
      }
      renderGrid();
    };
    inp.addEventListener('blur', done, {once:true});
    inp.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); inp.blur(); } if (e.key === 'Escape') renderGrid(); });
  }
  function updateButtons() {
    ['excBtnClose','excBtnDel'].forEach(id => { const b = $(id); if (b) b.disabled = ST.sel.size === 0; });
  }

  /* ---------- 弹窗 ---------- */
  function closeModal() { $('excMask').classList.remove('active'); }
  function openForm(rec, edit) {
    const f = ST.meta.fields || Object.keys(F2K);
    $('excModalTitle').textContent = edit ? '编辑异常' : '登记异常';
    $('excModalBody').innerHTML = f.map(k => {
      const v = rec ? (rec[F2K[k]] || '') : (k === '提出日期' ? new Date().toISOString().slice(0,10) : (k === '提出人' ? who() : ''));
      const ro = ['处理状态','解决天数'].indexOf(k) >= 0;
      const req = REQUIRED.indexOf(k) >= 0;
      const lab = k + (req ? ' *' : '');
      if (k === '异常大类') return '<label>' + lab + '<select data-f="' + esc(k) + '">' + (ST.meta.cats||[]).map(o => '<option' + (o===v?' selected':'') + '>' + esc(o) + '</option>').join('') + '</select></label>';
      if (k === '异常描述' || k === '进展' || k === '备注') return '<label class="full">' + lab + '<textarea data-f="' + esc(k) + '"' + (ro?' readonly':'') + '>' + esc(v) + '</textarea></label>';
      return '<label>' + lab + '<input data-f="' + esc(k) + '" value="' + esc(v) + '"' + (ro?' readonly':'') + '></label>';
    }).join('');
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="excSaveBtn">' + (edit?'保存':'登记') + '</button>';
    $('excSaveBtn').onclick = async () => {
      const rec2 = {};
      $('excModalBody').querySelectorAll('[data-f]').forEach(x => rec2[x.dataset.f] = x.value.trim());
      const miss = REQUIRED.filter(k => !rec2[k]);
      if (miss.length) { toast('缺少必填：' + miss.join('、'), true); return; }
      try {
        await api(edit ? 'update' : 'create', edit ? {id: rec.id, patch: rec2} : {rec: rec2});
        closeModal(); await loadRows(); fillFilters(); renderGrid(); renderOverview(); toast(edit?'已保存':'已登记');
      } catch (e) { toast('操作失败：' + e.message, true); }
    };
    $('excMask').classList.add('active');
  }
  function showImportResult(j) {
    ST.report = j.report || null;
    const fails = j.failed || [];
    let html = '<div>成功导入 ' + j.added + ' 行；失败 ' + fails.length + ' 行。</div>';
    if (fails.length) {
      html += '<div class="exc-fail-list">' + fails.map(f =>
        '<div>第 ' + f.row + ' 行 ' + esc(f.pipe_no||'') + '：' + esc((f.errs||[]).join('、')) + '</div>').join('') + '</div>';
    }
    if (ST.report && (ST.report.rows||[]).length) {
      html += '<div class="exc-report-bar"><button class="btn" id="excReportBtn">导出报错详表</button></div>';
    }
    $('excFail').innerHTML = html;
    const btn = $('excReportBtn');
    if (btn) btn.onclick = downloadReport;
    toast('导入完成');
  }
  async function downloadReport() {
    if (!ST.report) { toast('暂无报错详表', true); return; }
    try {
      const r = await fetch('/api/exc/report_xlsx', {method:'POST',
        headers:{'Content-Type':'application/json'}, body: JSON.stringify({report: ST.report})});
      if (!r.ok) { const j = await r.json().catch(()=>({})); throw new Error(j.error || ('HTTP ' + r.status)); }
      const blob = await r.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a'); a.href = url; a.download = '异常导入报错详表.xlsx'; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast('已导出报错详表');
    } catch (e) { toast('导出失败：' + e.message, true); }
  }
  function openImport() {
    $('excModalTitle').textContent = '粘贴 Excel 批量导入';
    $('excModalBody').innerHTML = '<div class="lead" style="margin-bottom:8px">从 Excel 复制含表头的整块区域粘贴到下方（制表符分隔）。填写规范启用时，大类+小类组合须符合规范（可点「填写规范设置」查看）；管段号+解决人组合不允许重复。</div><label class="full">粘贴区域<textarea id="excPaste" style="min-height:180px"></textarea></label><div class="exc-fail" id="excFail"></div>';
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="excImportGo">导入</button>';
    $('excImportGo').onclick = async () => {
      const txt = $('excPaste').value.replace(/\r/g,'').trim();
      if (!txt) { toast('请先粘贴数据', true); return; }
      const lines = txt.split('\n').filter(Boolean).map(l => l.split('\t'));
      const head = lines.shift().map(x=>x.trim());
      const rows = lines.map(l => head.map((_, i) => (l[i]||'').trim()));
      const recs = rows.map(cells => { const o = {}; head.forEach((h, i) => { if (F2K[h]) o[h] = cells[i]; }); return o; });
      try {
        const j = await api('import', {recs: recs, head: head, rows: rows});
        await loadRows(); fillFilters(); renderGrid(); renderOverview();
        showImportResult(j);
      } catch (e) { toast('导入失败：' + e.message, true); }
    };
    $('excMask').classList.add('active');
  }
  function openUpload() {
    $('excModalTitle').textContent = '上传填写好的 Excel 导入';
    $('excModalBody').innerHTML = '<div class="lead" style="margin-bottom:12px">先点「导出全表头空表」，在「异常明细」表填好数据行后上传。按表头名匹配，8 列必填；处理状态、解决天数自动推导，无需填写。填写规范启用时，大类+小类组合须符合规范（可点「填写规范设置」查看）；管段号+解决人组合不允许重复。</div>' +
      '<label class="full">选择 xlsx 文件<input type="file" id="excFile" accept=".xlsx"></label><div class="exc-fail" id="excFail"></div>';
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="excUploadGo">上传并导入</button>';
    $('excUploadGo').onclick = async () => {
      const f = $('excFile').files[0];
      if (!f) { toast('请先选择 xlsx 文件', true); return; }
      $('excFail').innerHTML = '<div>正在解析并导入…</div>';
      const fd = new FormData(); fd.append('file', f);
      try {
        const r = await fetch('/api/exc/import_xlsx', {method:'POST', body: fd});
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
        await loadRows(); fillFilters(); renderGrid(); renderOverview();
        showImportResult(j);
      } catch (e) { $('excFail').innerHTML = '<div class="exc-fail-list">导入失败：' + esc(e.message) + '</div>'; toast('导入失败', true); }
    };
    $('excMask').classList.add('active');
  }
  function openRules() {
    (async () => {
      let cur = {rules: [], enabled: false};
      try {
        const r = await fetch('/api/exc/rules');
        if (r.ok) cur = await r.json();
      } catch (e) { /* 静态演示无后端，展示空规范 */ }
      const catOpts = (v) => (ST.meta.cats || []).map(c =>
        '<option' + (c === v ? ' selected' : '') + '>' + esc(c) + '</option>').join('');
      const rowHtml = (a, b) => '<tr>' +
        '<td><select class="ruleCat">' + catOpts(a) + '</select></td>' +
        '<td><input class="ruleSub" value="' + esc(b || '') + '" placeholder="异常小类"></td>' +
        '<td class="ro"><button class="btn ruleDel" style="padding:2px 7px">删</button></td></tr>';
      const rows = cur.rules.map(p => rowHtml(p[0], p[1])).join('');
      $('excModalTitle').textContent = '填写规范设置';
      $('excModalBody').innerHTML =
        '<div class="lead" style="margin-bottom:10px">设置「异常大类→允许的异常小类」组合。保存后新导入的表格必须遵循：' +
        '组合不在规范内的行会导入失败，并提示联系余振华在设置中添加；另外管段号+解决人组合不允许重复导入。' +
        (cur.enabled ? '<b style="color:var(--danger,#f53f3f)">当前规范已启用。</b>' : '当前未设置规范，导入不限制小类。') + '</div>' +
        '<table class="exc-grid" id="ruleTable" style="width:100%"><thead><tr><th>异常大类</th><th>异常小类</th><th class="ro">操作</th></tr></thead><tbody>' +
        (rows || '') + '</tbody></table>' +
        '<div style="margin-top:10px"><button class="btn" id="ruleAdd">＋ 添加规范项</button></div>' +
        '<div class="exc-fail" id="ruleMsg"></div>';
      $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="ruleSave">保存规范</button>';
      const tb = $('ruleTable').querySelector('tbody');
      $('ruleAdd').onclick = () => tb.insertAdjacentHTML('beforeend', rowHtml('', ''));
      tb.addEventListener('click', e => {
        if (e.target.classList.contains('ruleDel')) e.target.closest('tr').remove();
      });
      $('ruleSave').onclick = async () => {
        const rules = [...tb.querySelectorAll('tr')].map(tr => [
          tr.querySelector('.ruleCat').value.trim(),
          tr.querySelector('.ruleSub').value.trim()
        ]).filter(p => p[0] && p[1]);
        try {
          const r = await fetch('/api/exc/rules', {method:'POST', headers:{'Content-Type':'application/json'},
            body: JSON.stringify({rules})});
          const j = await r.json();
          if (!r.ok) throw new Error((j.errs || [j.error || 'HTTP ' + r.status]).join('、'));
          $('ruleMsg').innerHTML = '<div style="color:var(--ok,#00b42a)">' + esc(j.note || '已保存') + '</div>';
          toast('填写规范已保存');
          setTimeout(closeModal, 800);
        } catch (e) { $('ruleMsg').innerHTML = '<div class="exc-fail-list">保存失败：' + esc(e.message) + '</div>'; }
      };
      $('excMask').classList.add('active');
    })();
  }

  function openClose() {
    $('excModalTitle').textContent = '批量处理关闭';
    $('excModalBody').innerHTML = '<label>统一解决人<input id="excOwner" placeholder="可留空"></label><label class="full">统一进展说明<textarea id="excNote"></textarea></label>';
    $('excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="excCloseGo">确认关闭</button>';
    $('excCloseGo').onclick = async () => {
      try {
        const j = await api('close', {ids:[...ST.sel], note:$('excNote').value.trim(), owner:$('excOwner').value.trim()});
        ST.sel.clear(); closeModal(); await loadRows(); renderGrid(); renderOverview(); toast('已关闭 ' + j.closed + ' 条');
      } catch(e) { toast('关闭失败：' + e.message, true); }
    };
    $('excMask').classList.add('active');
  }

  /* ---------- 事件 ---------- */
  function bind() {
    document.querySelectorAll('.tree-l1').forEach(a => a.addEventListener('click', () => switchPage(a.dataset.page)));
    // 下料作业二级条目由 app.js 绑定，异常管理二级条目在此绑定
    document.querySelectorAll('.tree-l2[data-owner="exception"] .nav-item').forEach(a => a.addEventListener('click', () => {
      switchPage('exception'); switchExcView(a.dataset.excView);
    }));
    const on = (id, fn) => { const e = $(id); if (e) e.addEventListener('click', fn); };
    on('excBtnNew', () => openForm(null, false));
    on('excBtnImport', openImport);
    on('excBtnUpload', openUpload);
    on('excBtnRules', openRules);
    on('excBtnClose', openClose);
    on('excBtnDel', async () => {
      if (!confirm('确认删除选中的 ' + ST.sel.size + ' 条异常记录？删除后不可恢复。')) return;
      try { await api('delete', {ids:[...ST.sel]}); ST.sel.clear(); await loadRows(); renderGrid(); renderOverview(); toast('已删除'); }
      catch(e) { toast('删除失败：' + e.message, true); }
    });
    ['excQ','excFStatus','excFCat','excFSolver'].forEach(id => {
      const e = $(id); if (e) e.addEventListener(id==='excQ'?'input':'change', () => {
        if (id === 'excQ') loadRows().then(() => { renderGrid(); renderOverview(); });
        else { renderGrid(); renderOverview(); }
      });
    });
    const dl = (path, name) => { const a = document.createElement('a'); a.href = '/api/exc/' + path; a.download = name; a.click(); };
    on('excBtnExport', () => dl('export','异常明细.xlsx'));
    on('excBtnTemplate', () => dl('template','异常全表头空表.xlsx'));
    const q = $('excQ');
    if (q) q.addEventListener('keydown', e => { if (e.key === 'Escape') { q.value=''; loadRows().then(renderGrid); } });
    document.addEventListener('keydown', e => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'v' && ST.view === 'detail' && ST.selCell) {
        e.preventDefault(); openImport();
        setTimeout(() => { const t = $('excPaste'); if (t) { navigator.clipboard.readText().then(x => { t.value = x; }); } }, 60);
      }
    });
    const mask = $('excMask');
    if (mask) mask.addEventListener('click', e => { if (e.target === mask) closeModal(); });
  }
  function startTimer() { if (!ST.timer) ST.timer = setInterval(() => { if (ST.cloud && ST.view !== 'detail') loadRows().then(renderOverview); }, 8000); }
  function stopTimer() { if (ST.timer) { clearInterval(ST.timer); ST.timer = null; } }

  return {bind, switchPage, switchExcView, closeModal, init, toast, api};
})();

document.addEventListener('DOMContentLoaded', function () {
  EXC.bind();
  // 默认展示下料作业页，保留原有启动顺序：同步渲染后异步更新云端状态条
  EXC.switchPage('cutting');
});
