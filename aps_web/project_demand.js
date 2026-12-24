/* ==========================================================================
   Piping APS · 项目看板扩展：需求计划导入入口 & 管段台账安装需求日期列
   ========================================================================== */
(function () {
  if (typeof window === 'undefined' || window._apsProjectDemandInited) return;
  window._apsProjectDemandInited = true;

  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  let lastSpoolsData = null;

  function canWrite() {
    if (typeof EXC === 'undefined') return false;
    if (EXC.user && (EXC.user.role === 'admin' || EXC.user.role === 'editor')) return true;
    return !!(EXC.perm && (EXC.perm('project_import') || EXC.perm('import')));
  }

  function toast(msg, bad) {
    if (typeof EXC !== 'undefined' && EXC.toast) EXC.toast(msg, bad);
  }

  function currentProjectNo() {
    const sel = $('pjProjSel');
    return (sel && sel.value) ? sel.value.trim() : 'S416-1';
  }

  function syncDemandBtnPerm() {
    const btn = $('pjBtnDemandImport');
    if (!btn) return;
    const ok = canWrite();
    btn.disabled = !ok;
    btn.classList.toggle('pj-btn-disabled', !ok);
    btn.title = ok ? '' : '无「项目看板导入/管理」权限，请联系管理员开通';
  }

  /* 捕获 /api/project/spools 响应，用于向管段明细与托盘聚合表格插入安装需求日期列 */
  const rawFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    const p = rawFetch(input, init);
    if (url.indexOf('/api/project/spools') !== -1 && url.indexOf('/export') === -1) {
      return p.then(res => {
        try {
          res.clone().json().then(d => {
            if (d && d.ok !== false && Array.isArray(d.items)) {
              lastSpoolsData = d;
              injectInstallReqDateColumn();
            }
          }).catch(() => {});
        } catch (_) {}
        return res;
      });
    }
    return p;
  };

  function injectInstallReqDateColumn() {
    const wrap = $('pjSpoolsTableWrap');
    if (!wrap || !lastSpoolsData) return;
    const tbl = wrap.querySelector('table.pj-table');
    if (!tbl || tbl.dataset.demandCol === '1') return;

    const theadTr = tbl.querySelector('thead tr');
    const tbody = tbl.querySelector('tbody');
    if (!theadTr || !tbody) return;

    const isPallet = lastSpoolsData.mode === 'pallet';
    const insertIdx = isPallet ? 2 : 3; // 托盘聚合插在「区域/分段」后；管段明细插在「制作托盘」后
    const ths = theadTr.children;
    if (ths.length < insertIdx) return;

    tbl.dataset.demandCol = '1';

    const th = document.createElement('th');
    th.textContent = '安装需求日期 ↑';
    th.title = '按安装需求日期升序排序（空值置底）';
    theadTr.insertBefore(th, ths[insertIdx] || null);

    const items = lastSpoolsData.items || [];
    const rows = Array.from(tbody.querySelectorAll('tr'));
    if (!items.length) {
      rows.forEach(tr => {
        const td = tr.querySelector('td[colspan]');
        if (td) {
          const cs = parseInt(td.getAttribute('colspan') || '0', 10);
          if (cs > 0) td.setAttribute('colspan', String(cs + 1));
        }
      });
      return;
    }

    rows.forEach((tr, idx) => {
      const item = items[idx];
      if (!item) return;
      const td = document.createElement('td');
      td.style.whiteSpace = 'nowrap';
      const dt = item.install_req_date || '';
      td.innerHTML = dt ? ('<b>' + esc(dt) + '</b>') : '<span style="color:var(--ink-3)">—</span>';
      tr.insertBefore(td, tr.children[insertIdx] || null);
    });
  }

  function openDemandImportModal() {
    if (!canWrite()) { toast('无「项目看板导入/管理」权限', true); return; }
    let selectedFile = null;
    let previewRes = null;

    $('excModalTitle').textContent = '管段需求计划导入（按预制托盘号关联安装需求日期）';
    $('excModalBody').innerHTML =
      '<div class="form-grid">' +
        '<div class="field"><label>项目号</label><input id="pjDemProj" type="text" value="' + esc(currentProjectNo()) + '" placeholder="如 S416-1"></div>' +
        '<div class="field"><label>选择需求计划表 (.xlsx)</label><input id="pjDemFile" type="file" accept=".xlsx,.xlsm"></div>' +
      '</div>' +
      '<div style="margin-top:8px;font-size:12px;color:var(--ink-2)">' +
        '<label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer">' +
          '<input type="checkbox" id="pjDemReplace"> 清空该项目原有需求计划后全量覆盖（默认按预制托盘号合并更新）' +
        '</label>' +
      '</div>' +
      '<div id="pjDemPreviewBox" style="margin-top:10px;font-size:12px;color:var(--ink-3)">支持《管段需求计划.xlsx》（需含「预制托盘号」与「安装需求日期」列），选择文件后点击「第一步：解析并预览匹配」。</div>';
    $('excModalFoot').innerHTML =
      '<button class="btn" id="pjDemCancel">取消</button>' +
      '<button class="btn primary" id="pjDemPreviewBtn">第一步：解析并预览匹配</button>' +
      '<button class="btn primary" id="pjDemCommitBtn" style="display:none">第二步：确认导入需求计划</button>';

    $('pjDemCancel').onclick = () => EXC.closeModal();
    $('pjDemFile').onchange = e => {
      selectedFile = e.target.files && e.target.files[0];
      previewRes = null;
      $('pjDemCommitBtn').style.display = 'none';
    };

    $('pjDemPreviewBtn').onclick = async () => {
      const proj = ($('pjDemProj').value || '').trim();
      if (!proj) { toast('请输入项目号', true); return; }
      if (!selectedFile) { toast('请选择 Excel 文件', true); return; }
      $('pjDemPreviewBox').innerHTML = '正在解析需求计划并匹配库内托盘，请稍候…';
      try {
        const fd = new FormData();
        fd.append('project_no', proj);
        fd.append('file', selectedFile);
        const r = await rawFetch('/api/project/demand/preview_xlsx', {
          method: 'POST', credentials: 'same-origin', headers: { 'X-APS-Client': '1' }, body: fd,
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || !j.ok) throw new Error(j.error || ('预览失败 ' + r.status));
        previewRes = j;

        const rangeStr = (j.date_min && j.date_max) ? (j.date_min + ' ~ ' + j.date_max) : '—';
        const unmHtml = (j.unmatched_samples && j.unmatched_samples.length)
          ? '<div style="margin-top:6px;font-size:12px;color:var(--ink-3)">未在当前管段台账中找到的托盘示例（将仍入库保存，后续导入管段后自动关联）：' + esc(j.unmatched_samples.join('、')) + '</div>'
          : '';
        $('pjDemPreviewBox').innerHTML =
          '<div style="color:var(--ink);font-weight:600">文件：' + esc(j.filename) + ' · 安装需求日期区间：' + esc(rangeStr) + '</div>' +
          '<div class="pj-diff-grid">' +
            '<div class="pj-diff-box"><div class="v">' + j.total_rows + '</div><div class="k">需求托盘数' + (j.dup_merged_cnt ? '(合并重行' + j.dup_merged_cnt + ')' : '') + '</div></div>' +
            '<div class="pj-diff-box"><div class="v" style="color:var(--blue)">' + j.with_date_cnt + '</div><div class="k">含安装需求日期</div></div>' +
            '<div class="pj-diff-box"><div class="v" style="color:var(--green)">' + j.matched_pallets + '</div><div class="k">匹配库内托盘</div></div>' +
            '<div class="pj-diff-box"><div class="v" style="color:var(--green)">' + j.matched_spools + '</div><div class="k">覆盖有效管段</div></div>' +
            '<div class="pj-diff-box"><div class="v" style="color:var(--orange)">' + j.unmatched_pallets + '</div><div class="k">库内暂无托盘</div></div>' +
            '<div class="pj-diff-box"><div class="v">' + j.existing_cnt + '</div><div class="k">库中原有计划数</div></div>' +
          '</div>' +
          unmHtml;
        $('pjDemCommitBtn').style.display = '';
      } catch (e) {
        $('pjDemPreviewBox').innerHTML = '<div class="pj-danger-box">预览失败：' + esc(e.message) + '</div>';
      }
    };

    $('pjDemCommitBtn').onclick = async () => {
      if (!previewRes || !selectedFile) return;
      const replaceMode = !!($('pjDemReplace') && $('pjDemReplace').checked);
      $('pjDemCommitBtn').disabled = true;
      $('pjDemCommitBtn').textContent = '正在导入…';
      try {
        const fd = new FormData();
        fd.append('project_no', previewRes.project_no);
        fd.append('file', selectedFile);
        if (replaceMode) fd.append('replace', '1');
        const r = await rawFetch('/api/project/demand/import_xlsx', {
          method: 'POST', credentials: 'same-origin', headers: { 'X-APS-Client': '1' }, body: fd,
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || !j.ok) throw new Error(j.error || ('导入失败 ' + r.status));
        EXC.closeModal();
        toast('需求计划导入完成：共 ' + j.total_rows + ' 个托盘，匹配 ' + j.matched_pallets + ' 个托盘（覆盖 ' + j.matched_spools + ' 根管段）');
        const refreshBtn = $('pjBtnRefresh');
        if (refreshBtn) refreshBtn.click();
      } catch (e) {
        toast('导入失败：' + e.message, true);
        $('pjDemCommitBtn').disabled = false;
        $('pjDemCommitBtn').textContent = '第二步：确认导入需求计划';
      }
    };

    $('excMask').classList.add('active');
  }

  function mountDemandUi() {
    const impBtn = $('pjBtnImport');
    if (impBtn && !$('pjBtnDemandImport')) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn';
      btn.id = 'pjBtnDemandImport';
      btn.textContent = '需求计划导入';
      btn.addEventListener('click', openDemandImportModal);
      impBtn.insertAdjacentElement('afterend', btn);
      syncDemandBtnPerm();
    }

    const wrap = $('pjSpoolsTableWrap');
    if (wrap && !wrap._demandObsBound) {
      wrap._demandObsBound = true;
      const mo = new MutationObserver(() => injectInstallReqDateColumn());
      mo.observe(wrap, { childList: true });
      injectInstallReqDateColumn();
    }

    if (window.PROJECT && typeof window.PROJECT.applyPerm === 'function' && !window.PROJECT._demandPermWrapped) {
      window.PROJECT._demandPermWrapped = true;
      const origApply = window.PROJECT.applyPerm;
      window.PROJECT.applyPerm = function () {
        origApply();
        syncDemandBtnPerm();
      };
      window.PROJECT.openDemandImportModal = openDemandImportModal;
    }
  }

  function scheduleMount() {
    mountDemandUi();
    if (!$('pjBtnDemandImport') || !$('pjSpoolsTableWrap')) {
      let tries = 0;
      const timer = setInterval(() => {
        tries += 1;
        mountDemandUi();
        if (($('pjBtnDemandImport') && $('pjSpoolsTableWrap')) || tries >= 40) {
          clearInterval(timer);
        }
      }, 150);
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', scheduleMount);
  else scheduleMount();
  window.addEventListener('load', () => { mountDemandUi(); syncDemandBtnPerm(); });
})();
