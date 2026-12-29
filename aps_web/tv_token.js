/* ==========================================================================
   Piping APS · 电视大屏安全 Token 管理卡片（仅管理员可见）
   挂载位置：系统管理 / 设置 -> 「车间与班长」页签（位于「车间大屏花名册」上方）
   ========================================================================== */
(function () {
  if (window.__apsTvTokenLoaded) return;
  window.__apsTvTokenLoaded = true;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c];
    });
  }

  function showToast(msg, isErr) {
    var t = document.getElementById('toast') || document.getElementById('excToast');
    if (t) {
      t.textContent = msg;
      t.className = 'toast show' + (isErr ? ' err' : '');
      clearTimeout(t._tvTokTimer);
      t._tvTokTimer = setTimeout(function () { t.classList.remove('show'); }, 2600);
    }
  }

  function srcLabel(src) {
    if (src === 'web') return '网站设置';
    if (src === 'env') return '环境变量';
    return '未设置';
  }

  function ensurePanel() {
    var existing = document.getElementById('tvTokenPanel');
    if (existing) return existing;
    var pane = document.querySelector('.set-pane[data-set-pane="workshops"]');
    if (!pane) return null;
    var panel = document.createElement('div');
    panel.id = 'tvTokenPanel';
    panel.className = 'panel';
    panel.style.cssText = 'margin-bottom:14px;display:none';
    panel.innerHTML =
      '<div class="panel-head">' +
        '<h2>电视大屏安全 Token</h2>' +
        '<span class="panel-note">管理只读电视大屏访问口令；网页设置优先于环境变量 APS_TV_TOKEN，轮换或清除后旧链接立即失效</span>' +
      '</div>' +
      '<div class="panel-body" id="tvTokenAdmin"></div>';
    pane.insertBefore(panel, pane.firstChild);
    return panel;
  }

  var state = null;
  var loading = false;
  var currentRole = null;

  function draw(msgText, isErr) {
    var panel = ensurePanel();
    var el = document.getElementById('tvTokenAdmin');
    if (!panel || !el) return;
    if (currentRole !== 'admin') {
      panel.style.display = 'none';
      el.innerHTML = '';
      return;
    }
    panel.style.display = '';
    if (!state) {
      el.innerHTML = '<div style="font-size:12.5px;color:var(--ink-2)">' + esc(msgText || '加载中…') + '</div>';
      return;
    }
    var configured = Boolean(state.configured);
    var source = state.source || 'none';
    var hasEnv = Boolean(state.has_env_fallback);
    var fullUrl = configured && state.entry_path ? (location.origin + state.entry_path) : (location.origin + '/tv.html');
    var badgeStyle = source === 'web'
      ? 'background:rgba(22,163,74,.1);color:#15803d;border:1px solid rgba(22,163,74,.25)'
      : source === 'env'
        ? 'background:rgba(37,99,235,.09);color:#1d4ed8;border:1px solid rgba(37,99,235,.22)'
        : 'background:rgba(100,116,139,.1);color:#475569;border:1px solid rgba(100,116,139,.25)';
    var metaParts = [];
    if (state.updated_at) {
      metaParts.push('最近更新：' + esc(state.updated_at) + (state.updated_by ? ' · ' + esc(state.updated_by) : ''));
    }
    if (source === 'web' && hasEnv) {
      metaParts.push('已检测到环境变量 APS_TV_TOKEN（清除网页设置后自动回退）');
    } else if (source === 'env') {
      metaParts.push('当前来自服务器环境变量 APS_TV_TOKEN');
    } else if (source === 'none') {
      metaParts.push('未设置时，开启访问保护的公网大屏链接将返回 401 未授权');
    }

    el.innerHTML =
      '<div style="display:flex;flex-direction:column;gap:10px">' +
        '<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">' +
          '<span style="display:inline-flex;align-items:center;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:600;' + badgeStyle + '">' +
            '当前来源：' + esc(srcLabel(source)) +
          '</span>' +
          (configured
            ? '<span style="font-size:12.5px;color:var(--ink-2)">脱敏预览：<code style="font-size:12px;padding:2px 6px;border-radius:4px;border:1px solid var(--line);background:var(--surface)">' + esc(state.masked || '已设置') + '</code></span>'
            : '<span style="font-size:12.5px;color:var(--ink-2)">尚未配置任何电视大屏 Token</span>') +
          (metaParts.length ? '<span style="font-size:12px;color:var(--ink-2)">' + metaParts.join(' · ') + '</span>' : '') +
        '</div>' +
        '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
          '<span style="font-size:12.5px;color:var(--ink-2);white-space:nowrap">大屏入口链接：</span>' +
          '<input id="tvTokenEntryUrl" class="nameEdit" style="flex:1;min-width:220px;font-family:monospace;font-size:12px" type="text" readonly value="' + esc(fullUrl) + '">' +
          '<button type="button" class="btn" id="tvTokenCopyBtn"' + (configured ? '' : ' disabled') + '>复制链接</button>' +
        '</div>' +
        '<div style="font-size:12px;line-height:1.5;padding:7px 10px;border-radius:6px;background:rgba(217,119,6,.08);color:#92400e;border:1px solid rgba(217,119,6,.24)">' +
          '安全提示：生成、轮换或清除 Token 后，所有使用旧链接的电视大屏将立即失效（返回 401 未授权），请同步更新车间大屏书签。' +
        '</div>' +
        '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
          '<button type="button" class="btn btn-primary" id="tvTokenGenBtn">生成新 Token</button>' +
          '<input id="tvTokenCustomInput" class="nameEdit" style="width:260px;max-width:100%;font-family:monospace;font-size:12px" type="text" autocomplete="off" spellcheck="false" placeholder="自定义 Token（16～128 位字母/数字/._-）">' +
          '<button type="button" class="btn" id="tvTokenSaveBtn">保存自定义 Token</button>' +
          '<button type="button" class="btn" id="tvTokenClearBtn"' + (source === 'web' ? '' : ' disabled') + '>清除（回退环境变量）</button>' +
        '</div>' +
        '<div id="tvTokenMsg" style="font-size:12px;color:' + (isErr ? '#b91c1c' : 'var(--ink-2)') + '">' + esc(msgText || '') + '</div>' +
      '</div>';

    var copyBtn = document.getElementById('tvTokenCopyBtn');
    if (copyBtn && configured) {
      copyBtn.onclick = function () {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(fullUrl).then(function () {
            showToast('已复制电视大屏链接');
          }, function () {
            fallbackCopy();
          });
        } else {
          fallbackCopy();
        }
      };
    }

    function fallbackCopy() {
      var inp = document.getElementById('tvTokenEntryUrl');
      if (inp) { inp.select(); try { document.execCommand('copy'); } catch (e) {} }
      showToast('已复制电视大屏链接');
    }

    function callPost(body, okMsg) {
      fetch('/api/tv/token', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-APS-Client': '1' },
        body: JSON.stringify(body),
      }).then(function (r) {
        return r.json().catch(function () { return null; }).then(function (j) {
          if (!r.ok || !j || !j.ok) throw new Error((j && j.error) || ('HTTP ' + r.status));
          state = j;
          showToast(okMsg);
          draw(okMsg, false);
        });
      }).catch(function (e) {
        showToast('操作失败：' + e.message, true);
        draw('操作失败：' + e.message, true);
      });
    }

    var genBtn = document.getElementById('tvTokenGenBtn');
    if (genBtn) {
      genBtn.onclick = function () {
        if (configured && !confirm('确定生成并轮换新的电视大屏安全 Token？旧链接将立即失效。')) return;
        callPost({ action: 'generate' }, '已生成新的电视大屏安全 Token，请更新车间大屏书签。');
      };
    }

    var saveBtn = document.getElementById('tvTokenSaveBtn');
    if (saveBtn) {
      saveBtn.onclick = function () {
        var inp = document.getElementById('tvTokenCustomInput');
        var val = (inp ? inp.value : '').trim();
        if (val.length < 16 || val.length > 128) {
          draw('Token 长度须为 16～128 位', true);
          return;
        }
        if (configured && !confirm('确定使用自定义 Token 覆盖当前配置？旧链接将立即失效。')) return;
        callPost({ action: 'set', token: val }, '已保存自定义电视大屏安全 Token。');
      };
    }

    var clearBtn = document.getElementById('tvTokenClearBtn');
    if (clearBtn && source === 'web') {
      clearBtn.onclick = function () {
        var tip = hasEnv
          ? '确定清除网页端 Token？清除后将立即回退使用环境变量 APS_TV_TOKEN。'
          : '确定清除网页端 Token？当前未设置环境变量，清除后大屏专用链接将失效。';
        if (!confirm(tip)) return;
        callPost(
          { action: 'clear' },
          hasEnv ? '已清除网页设置，已回退至环境变量 APS_TV_TOKEN。' : '已清除网页端电视大屏安全 Token。'
        );
      };
    }
  }

  function refresh() {
    if (loading) return;
    loading = true;
    fetch('/api/auth/me', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (me) {
        var u = me && me.user;
        currentRole = u ? u.role : null;
        if (currentRole !== 'admin') {
          state = null;
          draw('', false);
          return null;
        }
        return fetch('/api/tv/token', { credentials: 'same-origin', cache: 'no-store' })
          .then(function (r) {
            return r.json().catch(function () { return null; }).then(function (j) {
              if (!r.ok || !j || !j.ok) throw new Error((j && j.error) || ('HTTP ' + r.status));
              state = j;
              draw('', false);
            });
          });
      })
      .catch(function (e) {
        if (currentRole === 'admin') draw('加载失败：' + (e.message || e), true);
      })
      .finally(function () { loading = false; });
  }

  function bindTriggers() {
    document.addEventListener('click', function (ev) {
      var tab = ev.target && ev.target.closest && ev.target.closest('#setTabWorkshops, [data-set-tab="workshops"]');
      if (tab) setTimeout(refresh, 30);
    });
    var wsTab = document.getElementById('setTabWorkshops');
    if (wsTab && wsTab.style.display !== 'none') refresh();
    else setTimeout(refresh, 800);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bindTriggers);
  } else {
    bindTriggers();
  }
})();
