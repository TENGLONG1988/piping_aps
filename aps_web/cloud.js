/* ---------- 写请求统一注入 X-APS-Client ----------
   服务端靠这个头区分「本应用前端」与「别站页面」：别站页面发带自定义头的请求
   必然触发 CORS 预检，本服务不返回 CORS 允许头，预检失败请求根本发不出去。
   在 fetch 层统一注入，避免逐调用点遗漏，后续新增请求自动生效。
   （不依赖部署域名：域名会变，写死域名必然在某次换域名后全站 403） */
(function () {
  const raw = window.fetch.bind(window);
  window.fetch = function (input, init) {
    const isReq = typeof Request !== 'undefined' && input instanceof Request;
    const method = ((init && init.method) || (isReq && input.method) || 'GET').toUpperCase();
    if (method === 'GET' || method === 'HEAD' || method === 'OPTIONS') return raw(input, init);
    const opt = Object.assign({}, init || {});
    const h = new Headers((init && init.headers) || (isReq ? input.headers : undefined));
    h.set('X-APS-Client', '1');
    opt.headers = h;
    return isReq ? raw(new Request(input, opt)) : raw(input, opt);
  };
})();

/* ---------- 云端数据层：所有工作都在网页完成的统一入口 ----------
   部署到带后端的应用时走 /api；本地静态演示自动回退 localStorage。
   契约见 spec/cloud-contract.json，勿在此硬编码业务口径。 */
const CLOUD = {
  enabled: false,
  base: '/api',
  me: null,
  authUser: null,
  authRequired: false,
  batches: [],
  batch: null
};

function cloudAvailable() { return CLOUD.enabled; }

async function api(method, path, body) {
  const opt = { method: method, headers: { 'Content-Type': 'application/json' } };
  if (body !== undefined) opt.body = JSON.stringify(body);
  const res = await fetch(CLOUD.base + path, opt);
  const j = await res.json().catch(() => null);
  if (!res.ok) throw new Error((j && j.error) || ('接口 ' + path + ' 返回 ' + res.status));
  return res.status === 204 ? null : j;
}

/* 启动时探测后端：能取到身份即认为处于云端部署 */
async function initCloud() {
  try {
    const me = await api('GET', '/me');
    CLOUD.enabled = true; CLOUD.authRequired = false; CLOUD.me = me;
    const [bs, authMe] = await Promise.all([
      api('GET', '/batches').catch(() => []),
      api('GET', '/auth/me').catch(() => null)
    ]);
    CLOUD.batches = Array.isArray(bs) ? bs : [];
    CLOUD.authUser = authMe && authMe.user ? authMe.user : null;
    if (CLOUD.authUser && CLOUD.authUser.name) {
      CLOUD.me = Object.assign({}, CLOUD.me, { name: CLOUD.authUser.name });
    }
    const savedBatch = sessionStorage.getItem('aps_active_batch');
    if (savedBatch && CLOUD.batches.some(b => b.id === savedBatch)) {
      CLOUD.batch = savedBatch;
    } else {
      CLOUD.batch = CLOUD.batches.length ? CLOUD.batches[0].id : null;
    }
  } catch (e) {
    CLOUD.enabled = false; CLOUD.me = null; CLOUD.authUser = null;
    CLOUD.batches = []; CLOUD.batch = null;
    try {
      const authMe = await api('GET', '/auth/me');
      if (authMe && !authMe.user) {
        CLOUD.authRequired = true;
        if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
          window.dispatchEvent(new CustomEvent('aps:auth-required'));
        }
      }
    } catch (_) {
      CLOUD.authRequired = false;
    }
  }
  return CLOUD.enabled;
}

/* 批次管理 */
async function createBatchCloud(name, workshop) {
  if (!cloudAvailable()) throw new Error(CLOUD.authRequired ? '请先登录或注册后操作' : '当前为本地演示，需部署到带后端的应用才能新建批次');
  const res = await api('POST', '/batches', { name: name, workshop: workshop || 'ws_carbon' });
  const bs = await api('GET', '/batches').catch(() => CLOUD.batches);
  CLOUD.batches = Array.isArray(bs) ? bs : CLOUD.batches;
  CLOUD.batch = res.id;
  sessionStorage.setItem('aps_active_batch', CLOUD.batch);
  return res;
}

function setCloudBatch(batchId) {
  CLOUD.batch = batchId;
  if (batchId) sessionStorage.setItem('aps_active_batch', batchId);
}
async function archiveBatchCloud(batchId, action) {
  if (!cloudAvailable()) throw new Error(CLOUD.authRequired ? '请先登录或注册后操作' : '当前为本地演示，无法管理云端批次');
  const res = await api('POST', '/batches/archive', { batch: batchId || CLOUD.batch, action: action || 'archive' });
  const bs = await api('GET', '/batches').catch(() => []);
  CLOUD.batches = Array.isArray(bs) ? bs : [];
  CLOUD.batch = CLOUD.batches.length ? CLOUD.batches[0].id : null;
  if (CLOUD.batch) sessionStorage.setItem('aps_active_batch', CLOUD.batch);
  else sessionStorage.removeItem('aps_active_batch');
  return res;
}

/* 实时拉取云端排产看板、派工明细、参数与事件 */
function fetchDashboardCloud(batch) {
  return api('GET', '/dashboard?batch=' + encodeURIComponent(batch || CLOUD.batch || ''));
}
function fetchRowsCloud(batch) {
  return api('GET', '/rows?batch=' + encodeURIComponent(batch || CLOUD.batch || ''));
}
function fetchParamsCloud(workshop) {
  return api('GET', '/params?workshop=' + encodeURIComponent(workshop || 'ws_carbon'));
}
function fetchEventsCloud(batch) {
  return api('GET', '/events?batch=' + encodeURIComponent(batch || CLOUD.batch || ''));
}

/* ---------- 统一读写：云端优先，本地回退 ---------- */
function dataGet(key, fallback) {
  if (!cloudAvailable()) return load(key, fallback);
  return load(key, fallback);
}
function dataSet(key, value) {
  if (!cloudAvailable()) { localStorage.setItem(key, JSON.stringify(value)); return Promise.resolve(); }
  return Promise.resolve();
}

/* 报工 */
function saveReport(k, rec) {
  if (!cloudAvailable()) {
    state.reports[k] = rec;
    localStorage.setItem(LS_KEY, JSON.stringify(state.reports));
    return Promise.resolve();
  }
  return api('POST', '/reports', Object.assign({ batch: CLOUD.batch, key: k }, rec)).then(res => {
    state.reports[k] = rec;
    return res;
  });
}
/* 余料入库编号（每根原料一个） */
function saveRemnant(k, val, remLen) {
  const rec = { '余料入库编号': val, '余料长度': remLen, time: nowStr() };
  if (!cloudAvailable()) {
    state.remnants[k] = rec;
    localStorage.setItem(LS_REMNANT, JSON.stringify(state.remnants));
    return Promise.resolve();
  }
  return api('POST', '/remnants', { batch: CLOUD.batch, key: k, '余料入库编号': val, '余料长度': remLen }).then(res => {
    state.remnants[k] = rec;
    return res;
  });
}
/* 参数 */
function saveParamsCloud(values) {
  if (!cloudAvailable()) return Promise.resolve();
  return api('POST', '/params', { batch: CLOUD.batch, workshop: state.activeWorkshop, values: values });
}
function resetParamsCloud() {
  if (!cloudAvailable()) return Promise.resolve();
  return api('POST', '/params', { batch: CLOUD.batch, workshop: state.activeWorkshop, reset: true });
}
/* 原始表导入：云端上传文件并返回存储路径 */
function importFile(source, file) {
  if (!cloudAvailable()) return Promise.resolve(null);
  const fd = new FormData();
  fd.append('batch', CLOUD.batch || ''); fd.append('source', source); fd.append('file', file);
  return fetch(CLOUD.base + '/import', { method: 'POST', body: fd })
    .then(async r => {
      const j = await r.json().catch(() => null);
      if (!r.ok) throw new Error((j && j.error) || ('上传失败 ' + r.status));
      return j;
    });
}
/* 触发阶段计算（支持 opts，例如 { freeze_completed: true }） */
function runStage(stage, opts) {
  if (!cloudAvailable()) return Promise.reject(new Error(CLOUD.authRequired ? '请先登录或注册后操作' : '当前为本地演示，需部署到带后端的应用才能执行计算'));
  return api('POST', '/run', Object.assign({ batch: CLOUD.batch, stage: stage }, opts || {}));
}
function runAllStages(opts) {
  if (!cloudAvailable()) return Promise.reject(new Error(CLOUD.authRequired ? '请先登录或注册后操作' : '当前为本地演示，需部署到带后端的应用才能执行计算'));
  return api('POST', '/run-all', Object.assign({ batch: CLOUD.batch }, opts || {}));
}
/* 交付表清单与打包下载 */
function deliverablesOf(stage) {
  if (!cloudAvailable()) return Promise.resolve(null);
  return api('GET', '/deliverables?batch=' + encodeURIComponent(CLOUD.batch || '') + '&stage=' + encodeURIComponent(stage || ''));
}
function deliverablesZipUrl(batch) {
  return CLOUD.base + '/deliverables/zip?batch=' + encodeURIComponent(batch || CLOUD.batch || '');
}
function reportsExportUrl(batch) {
  return CLOUD.base + '/reports/export?batch=' + encodeURIComponent(batch || CLOUD.batch || '');
}
/* 事件流水 */
function addEventCloud(type, text) {
  if (!cloudAvailable()) return Promise.resolve();
  return api('POST', '/events', { batch: CLOUD.batch, type: type, text: text }).catch(() => {});
}

/* 能源管理模块按需挂载（energy.css + energy.js） */
(function () {
  if (typeof document === 'undefined' || document.getElementById('apsEnergyCss')) return;
  var lnk = document.createElement('link');
  lnk.id = 'apsEnergyCss';
  lnk.rel = 'stylesheet';
  lnk.href = 'energy.css';
  document.head.appendChild(lnk);
  var sc = document.createElement('script');
  sc.defer = true;
  sc.src = 'energy.js';
  document.head.appendChild(sc);
})();

/* 管段台账下钻精准筛选补丁按需挂载（project_drill_fix.js） */
(function () {
  if (typeof document === 'undefined' || document.getElementById('apsProjectDrillFixJs')) return;
  var sc = document.createElement('script');
  sc.id = 'apsProjectDrillFixJs';
  sc.defer = true;
  sc.src = 'project_drill_fix.js';
  document.head.appendChild(sc);
})();

/* 未登录访问引导与状态文案统一优化（auth_gate.js） */
(function () {
  if (typeof document === 'undefined' || document.getElementById('apsAuthGateJs')) return;
  var sc = document.createElement('script');
  sc.id = 'apsAuthGateJs';
  sc.defer = true;
  sc.src = 'auth_gate.js';
  document.head.appendChild(sc);
})();

/* 计划排程输入设置模块按需挂载（schedule_config.css + schedule_config.js） */
(function () {
  if (typeof document === 'undefined' || document.getElementById('apsSchedCfgCss')) return;
  var lnk = document.createElement('link');
  lnk.id = 'apsSchedCfgCss';
  lnk.rel = 'stylesheet';
  lnk.href = 'schedule_config.css';
  document.head.appendChild(lnk);
  var sc = document.createElement('script');
  sc.id = 'apsSchedCfgJs';
  sc.defer = true;
  sc.src = 'schedule_config.js';
  document.head.appendChild(sc);
})();

/* 下料段套料工作台按需挂载（nesting_studio.css + nesting_studio.js） */
(function () {
  if (typeof document === 'undefined' || document.getElementById('apsNestingStudioCss')) return;
  var lnk = document.createElement('link');
  lnk.id = 'apsNestingStudioCss';
  lnk.rel = 'stylesheet';
  lnk.href = 'nesting_studio.css';
  document.head.appendChild(lnk);
  var sc = document.createElement('script');
  sc.id = 'apsNestingStudioJs';
  sc.defer = true;
  sc.src = 'nesting_studio.js';
  document.head.appendChild(sc);
})();

/* 配料与组对计划工作台按需挂载（stage_planner.css + stage_planner.js） */
(function () {
  if (typeof document === 'undefined' || document.getElementById('apsStagePlannerCss')) return;
  var lnk = document.createElement('link');
  lnk.id = 'apsStagePlannerCss';
  lnk.rel = 'stylesheet';
  lnk.href = 'stage_planner.css';
  document.head.appendChild(lnk);
  var sc = document.createElement('script');
  sc.id = 'apsStagePlannerJs';
  sc.defer = true;
  sc.src = 'stage_planner.js';
  document.head.appendChild(sc);
})();

/* 使用帮助菜单模块按需挂载（help.css + help.js） */
(function () {
  if (typeof document === 'undefined' || document.getElementById('apsHelpCss')) return;
  var lnk = document.createElement('link');
  lnk.id = 'apsHelpCss';
  lnk.rel = 'stylesheet';
  lnk.href = 'help.css';
  document.head.appendChild(lnk);
  var sc = document.createElement('script');
  sc.id = 'apsHelpJs';
  sc.defer = true;
  sc.src = 'help.js';
  document.head.appendChild(sc);
})();
