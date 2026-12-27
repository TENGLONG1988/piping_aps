/* ==========================================================================
   Piping APS · 未登录访问引导与状态文案统一优化 (AUTH_GATE)
   解决 APS_REQUIRE_AUTH_READ=1 返回 401 时，前端误报「未连接后端服务 / 本地演示」的问题：
   1. 自动区分「后端在线但未登录 (401)」与「真正断网/后端故障」；
   2. 在首页、项目看板、异常/计划/待办/能源等视图统一展示「登录 / 注册后查看」引导卡片；
   3. 自动将顶栏/页脚误导性的「本地演示 / 需带后端应用」替换为准确的「需登录访问 / 已开启访问保护」；
   4. 在 tv.html 未带有效口令返回 401 时提示「未授权」而非「离线」。
   ========================================================================== */
(function () {
  if (window.__apsAuthGateLoaded) return;
  window.__apsAuthGateLoaded = true;

  var $ = function (id) { return document.getElementById(id); };
  var authRequired = false;
  var isTvPage = /\/tv\.html(?:$|[?#])/i.test(location.pathname + location.search);

  function markAuthRequired() {
    authRequired = true;
    if (window.CLOUD) window.CLOUD.authRequired = true;
    applyAllGates();
  }

  function clearAuthRequired() {
    authRequired = false;
    if (window.CLOUD) window.CLOUD.authRequired = false;
    document.querySelectorAll('.aps-auth-gate-card').forEach(function (el) { el.remove(); });
  }

  function openAuthModal(registerMode) {
    var btn = $('siteBtnLogin');
    if (btn) {
      btn.click();
      if (registerMode) {
        setTimeout(function () {
          var tog = $('authToggle');
          if (tog && /没有账号/.test(tog.textContent || '')) tog.click();
        }, 40);
      }
      return;
    }
    var m = $('excMask');
    if (m) m.classList.add('active');
  }

  function injectStyles() {
    if ($('apsAuthGateStyle')) return;
    var st = document.createElement('style');
    st.id = 'apsAuthGateStyle';
    st.textContent =
      '.aps-auth-gate-card{display:flex;flex-direction:column;align-items:center;justify-content:center;' +
      'text-align:center;padding:56px 24px;margin:16px auto;max-width:560px;' +
      'background:var(--surface, #fff);border:1px solid var(--line, #e2e8f0);border-radius:12px;' +
      'box-shadow:0 4px 16px rgba(15,23,42,.05)}' +
      '.aps-auth-gate-badge{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;' +
      'border-radius:999px;font-size:12px;font-weight:600;margin-bottom:14px;' +
      'background:rgba(37,99,235,.08);color:#2563eb;border:1px solid rgba(37,99,235,.18)}' +
      '.aps-auth-gate-title{font-size:20px;font-weight:700;color:var(--ink, #0f172a);margin:0 0 10px}' +
      '.aps-auth-gate-desc{font-size:13.5px;line-height:1.65;color:var(--ink-3, #475569);margin:0 0 22px;max-width:440px}' +
      '.aps-auth-gate-actions{display:flex;gap:10px;flex-wrap:wrap;justify-content:center}' +
      '.aps-auth-gate-actions .btn{min-width:112px;height:36px;padding:0 18px;font-size:13.5px;font-weight:600;border-radius:8px;cursor:pointer}' +
      '.aps-auth-gate-actions .btn-gate-primary{background:#2563eb;color:#fff;border:1px solid #2563eb}' +
      '.aps-auth-gate-actions .btn-gate-primary:hover{background:#1d4ed8}' +
      '.aps-auth-gate-actions .btn-gate-ghost{background:transparent;color:var(--ink, #0f172a);border:1px solid var(--line, #cbd5e1)}' +
      '.aps-auth-gate-actions .btn-gate-ghost:hover{background:var(--surface-2, #f8fafc)}' +
      '.aps-auth-gate-foot{margin-top:16px;font-size:12px;color:var(--ink-4, #64748b)}';
    document.head.appendChild(st);
  }

  function buildGateCard(areaLabel) {
    var box = document.createElement('div');
    box.className = 'aps-auth-gate-card';
    box.innerHTML =
      '<div class="aps-auth-gate-badge">🔒 企业内部访问保护</div>' +
      '<h2 class="aps-auth-gate-title">请登录或注册后查看' + (areaLabel ? areaLabel : '') + '</h2>' +
      '<p class="aps-auth-gate-desc">系统运行正常。为保护内部生产计划、管段台账与车间执行数据，未登录访问已自动拦截。</p>' +
      '<div class="aps-auth-gate-actions">' +
      '<button type="button" class="btn btn-gate-primary" data-gate-act="login">立即登录</button>' +
      '<button type="button" class="btn btn-gate-ghost" data-gate-act="register">注册账号</button>' +
      '</div>' +
      '<div class="aps-auth-gate-foot">仅限 @wison.com 邮箱注册；注册后审批期间可浏览，获批后可编辑。</div>';
    box.querySelector('[data-gate-act="login"]').addEventListener('click', function () { openAuthModal(false); });
    box.querySelector('[data-gate-act="register"]').addEventListener('click', function () { openAuthModal(true); });
    return box;
  }

  function replaceMisleadingChips() {
    if (!authRequired) return;
    var map = [
      ['chipCloud', /本地演示|未连接/, '需登录访问'],
      ['excSync', /本地演示|带后端/, '登录后同步'],
      ['excFootStatus', /本地演示|本浏览器/, '已开启访问保护 · 请登录'],
      ['planSync', /本地演示|带后端/, '登录后同步'],
      ['planFootStatus', /本地演示/, '已开启访问保护 · 请登录'],
    ];
    for (var i = 0; i < map.length; i++) {
      var el = $(map[i][0]);
      if (el && map[i][1].test(el.textContent || '')) {
        el.textContent = map[i][2];
      }
    }
    var excCnt = $('excCount');
    if (excCnt && /本地演示需部署到带后端的应用/.test(excCnt.textContent || '')) {
      excCnt.textContent = (excCnt.textContent || '').replace(/本地演示需部署到带后端的应用/g, '登录后查看完整数据');
    }
  }

  function replaceMisleadingHomeError() {
    var homeBody = $('homeBody');
    if (!homeBody) return;
    var txt = homeBody.textContent || '';
    if (authRequired && (/未连接后端服务/.test(txt) || /HTTP 401/.test(txt) || /python -m server/.test(txt) || !homeBody.children.length)) {
      if (!homeBody.querySelector('.aps-auth-gate-card')) {
        homeBody.innerHTML = '';
        homeBody.appendChild(buildGateCard('首页看板'));
      }
    }
  }

  function replaceProjectOrEnergyEmpty() {
    if (!authRequired) return;
    var targets = [
      ['pjOverviewBody', '项目总览'],
      ['pjProfileBody', '项目特征'],
      ['pjAnomBody', '数据异常'],
      ['pjSpoolsTableWrap', '管段台账'],
      ['energyBody', '能源看板'],
    ];
    for (var i = 0; i < targets.length; i++) {
      var el = $(targets[i][0]);
      if (!el) continue;
      if (el.querySelector('.aps-auth-gate-card')) continue;
      var txt = (el.textContent || '').trim();
      if (!txt || /请先登录|HTTP 401|未连接后端|加载失败/.test(txt)) {
        el.innerHTML = '';
        el.appendChild(buildGateCard(targets[i][1]));
      }
    }
  }

  function applyTvGate() {
    if (!isTvPage || !authRequired) return;
    var banner = $('tvBanner');
    if (banner) {
      banner.hidden = false;
      banner.textContent = '访问未授权：请使用带有效 ?tv_token=... 参数的大屏专用链接，或先登录后查看。';
    }
    var syncTxt = $('tvSyncText');
    if (syncTxt && /离线|加载/.test(syncTxt.textContent || '')) {
      syncTxt.textContent = '需授权';
    }
  }

  var isApplying = false;
  function applyAllGates() {
    if (!authRequired || isApplying) return;
    isApplying = true;
    try {
      injectStyles();
      if (isTvPage) {
        applyTvGate();
        return;
      }
      replaceMisleadingChips();
      replaceMisleadingHomeError();
      replaceProjectOrEnergyEmpty();
    } finally {
      isApplying = false;
    }
  }

  /* 监听 fetch：识别 401 need_login，并在登录/注册成功后清除门禁状态 */
  if (typeof window.fetch === 'function') {
    var rawFetch = window.fetch.bind(window);
    window.fetch = function (input, init) {
      var url = typeof input === 'string' ? input : (input && input.url) || '';
      var isApi = url.indexOf('/api/') !== -1;
      var isAuthEndpoint = url.indexOf('/api/auth/login') !== -1 || url.indexOf('/api/auth/register') !== -1;
      return rawFetch(input, init).then(function (res) {
        if (isApi && !isAuthEndpoint && res && res.status === 401) {
          markAuthRequired();
        } else if (isAuthEndpoint && res && res.ok) {
          clearAuthRequired();
        }
        return res;
      });
    };
  }

  window.addEventListener('aps:auth-required', function () {
    markAuthRequired();
  });

  function initObserver() {
    if (isTvPage || !document.body || document.body._authGateObs) return;
    document.body._authGateObs = true;
    var mo = new MutationObserver(function () {
      if (authRequired) applyAllGates();
    });
    mo.observe(document.body, { childList: true, subtree: true });
    if (window.CLOUD && window.CLOUD.authRequired) {
      markAuthRequired();
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initObserver);
  else initObserver();
  window.addEventListener('load', function () {
    if (window.CLOUD && window.CLOUD.authRequired) markAuthRequired();
  });

  window.APS_AUTH_GATE = {
    isRequired: function () { return authRequired; },
    markRequired: markAuthRequired,
    clear: clearAuthRequired,
    openLogin: function () { openAuthModal(false); },
    openRegister: function () { openAuthModal(true); },
  };
})();
