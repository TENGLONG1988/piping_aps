/* 碳钢管下料全流程 · APS 工作台
   架构：seed 数据 → state（含本地存储）→ pipeline 注册表 → 各视图渲染
   扩展点：新增工序只需往 PIPELINE 追加一个阶段定义，看板/交付输出/历史记录会自动跟随 */

const SEED = window.APS_SEED || {};
const LS_KEY = 'aps_fullflow_report_v1';
const LS_IMPORT = 'aps_fullflow_import_v1';
const LS_REMNANT = 'aps_fullflow_remnant_v1';
const LS_PARAMS = 'aps_fullflow_params_v1';
function wsParamsKey() {
  let ws;
  try { ws = state.activeWorkshop; } catch (e) { ws = WORKSHOPS[0].id; }
  return LS_PARAMS + '_' + (ws || WORKSHOPS[0].id);
}

/* ---------- 车间与设备注册表：现有参数归为碳钢管车间 ----------
   两层结构：车间 WORKSHOPS → 设备 DEVICES（按设备分类排序）→ 设备专属参数
   新增车间、新增设备都通过注册表操作，设置区与导出配置自动跟随 */
const WORKSHOP_DEFAULT = '碳钢管车间';
const WORKSHOPS = [
  { id: 'ws_carbon', name: '碳钢管车间', note: 'F502 / J001 当前批次所用车间', rules: 'carbon' },
  { id: 'ws_nonferrous', name: '有色金属管车间', note: '独立作用域，暂无排产数据；工艺口径与碳钢管车间不完全一致', rules: 'nonferrous' }
];

/* 工艺硬口径按车间区分：有色金属管车间不完全一致，未确认项明确标注待定 */
const LOCKED_RULES_BY_WS = {
  carbon: [
    'PE 为无坡口直切、BE 为有坡口斜切；无齿锯只能直切，坡口由配套坡口机加工，无齿锯组 BE 按 PE 规则计',
    'd 不超过分流阈值时每实例 DIN=d，不做段序优化；超过阈值才做最少切割次数的段序与朝向重排',
    '首端 PE 免切、尾端必切、PE-PE 连接算给前一根、含 BE 连接两段各一次',
    '硬约束 C0-C8 必须同时满足，冲突输出不可行清单，不得输出违反硬约束的可行方案',
    '软目标 G1 到 G5 严格字典序，不得为交期、齐套、负载增加切割次数',
    'P 列 DIN 预估仅作参考，不参与产能；顺序号仅作执行排序依据，不是日期时间',
    '每根原料只有一根余料，余料入库编号按原料一个，取末刀剩余长度为余料长度'
  ],
  nonferrous: [
    '有色金属管车间的设备分流阈值、端面口径、DIN 折算与碳钢管车间不完全一致，具体口径待确认',
    '硬约束 C0-C8 与软目标 G1 到 G5 是否整体适用待确认；不得直接套用碳钢管车间的段序与端面规则',
    'P 列 DIN 预估仅作参考，不参与产能；顺序号仅作执行排序依据，不是日期时间',
    '每根原料只有一根余料，余料入库编号按原料一个，取末刀剩余长度为余料长度',
    '口径未确认前不得输出该车间的正式排产结论，只能显示空状态或占位数据'
  ]
};
function activeRules() {
  const w = WORKSHOPS.find(x => x.id === state.activeWorkshop) || WORKSHOPS[0];
  return LOCKED_RULES_BY_WS[w.rules] || LOCKED_RULES_BY_WS.carbon;
}
function isCarbon() { return state.activeWorkshop === 'ws_carbon'; }
function workshopName() { return (WORKSHOPS.find(x => x.id === state.activeWorkshop) || WORKSHOPS[0]).name; }
/* 数据层：云端部署优先读取后端实时数据库/排产结果；离线静态演示回退 SEED */
function activeSeed() {
  if (!isCarbon()) return {};
  if (cloudAvailable() && state.liveData) {
    if (state.liveData.source === 'db' || state.liveData.source === 'empty') {
      return state.liveData;
    }
  }
  return SEED;
}
function hasData() {
  if (!isCarbon()) return false;
  if (cloudAvailable() && state.liveData && state.liveData.source === 'empty') return false;
  return true;
}

/* 设备模板：一台设备的参数集合，按设备分类排序展示 */
const DEVICE_FIELDS = [
  { key: 'count', label: '台数', def: 1, unit: '台', type: 'int', min: 0, max: 20 },
  { key: 'dmin', label: '适配 d 下限', def: 0, unit: '吋', type: 'num', min: 0, max: 200 },
  { key: 'dmax', label: '适配 d 上限', def: 200, unit: '吋', type: 'num', min: 0, max: 200 },
  { key: 'rate', label: '8H 产量', def: 600, unit: 'DIN', type: 'int', min: 1 },
  { key: 'crew', label: '定员', def: 1, unit: '人', type: 'int', min: 1, max: 10 },
  { key: 'pref', label: '偏好优先级', def: 9, unit: '', type: 'int', min: 1, max: 20 },
  { key: 'changeover', label: '换模换型时间', def: 0, unit: '分钟', type: 'int', min: 0, max: 240 }
];

/* 现有设备，按设备分类（类别 → 名称）排序 */
const DEVICES = [
  { id: 'dev_saw', ws: 'ws_carbon', cat: '设备', name: '无齿锯',
    vals: { count: 1, dmin: 0, dmax: 2, rate: 350, crew: 1, pref: 1, changeover: 0 } },
  { id: 'dev_small', ws: 'ws_carbon', cat: '设备', name: '小相贯线切割机',
    vals: { count: 1, dmin: 3, dmax: 32, rate: 850, crew: 3, pref: 2, changeover: 0 } },
  { id: 'dev_big', ws: 'ws_carbon', cat: '设备', name: '大相贯线切割机',
    vals: { count: 1, dmin: 8, dmax: 48, rate: 850, crew: 3, pref: 3, changeover: 0 } },
  { id: 'dev_flame', ws: 'ws_carbon', cat: '设备', name: '磁力火焰气割机',
    vals: { count: 1, dmin: 4, dmax: 200, rate: 600, crew: 1, pref: 4, changeover: 0 } },
  { id: 'dev_nf_saw', ws: 'ws_nonferrous', cat: '设备', name: '有色金属专用锯床',
    vals: { count: 1, dmin: 0, dmax: 200, rate: 600, crew: 1, pref: 1, changeover: 0 } },
  { id: 'dev_nf_plasma', ws: 'ws_nonferrous', cat: '设备', name: '有色金属等离子切割机',
    vals: { count: 1, dmin: 0, dmax: 200, rate: 600, crew: 1, pref: 2, changeover: 0 } }
];
function devKey(d, f) { return d.id + '|' + f; }

/* ---------- 参数设置注册表（车间级参数） ----------
   分组：设备与产能 / 班次与人员 / 交付与目标 / 解析规则 / 求解器
   设备与产能分组由 DEVICES 动态生成，按设备分类排序；换模换型时间归入设备字段 */
const PARAM_GROUPS = [
  {
    id: 'cutting_devices', title: '下料设备与工艺', cloudUnified: true,
    desc: '单源维护每台下料设备的管径范围、切缝/修口/夹持/回库阈值与台数/DIN产能/换装时间'
  },
  {
    id: 'surface_priority', title: '优先级与表面处理', cloudUnified: true,
    desc: '3 级内表面处理 + 成品管（穿舱件）T1 优先级与防混套规则'
  },
  {
    id: 'kitting_config', title: '配料定额与载具', cloudUnified: true,
    desc: '单源管理配料口径分级、大/中/小管标准工时、实体铁托盘/料架/大管地面位台账与配料区班组'
  },
  {
    id: 'shift', title: '班次与定员', desc: '随排班制度、加班政策与人员到岗变动',
    params: [
      { key: 'shift_hours', label: '每班时长', def: 8, unit: '小时', type: 'num', min: 1, max: 24 },
      { key: 'shift_overtime', label: '可加班时长', def: 3, unit: '小时', type: 'num', min: 0, max: 12 },
      { key: 'crew_total', label: '人员总定员', def: 7, unit: '人', type: 'int', min: 1, max: 100 },
      { key: 'time_granularity', label: '时间粒度', def: 1, unit: '分钟', type: 'int', min: 1, max: 60 }
    ]
  },
  {
    id: 'target', title: '交付与目标', desc: '随托盘齐套要求、交期权重与优化偏好变动',
    params: [
      { key: 'kit_window_h', label: '成品管段齐套窗口', def: 8, unit: '小时', type: 'num', min: 1, max: 72, note: '硬约束 C7' },
      { key: 'weight_formula', label: '托盘权重公式', def: 'K-r_p+1', unit: '', type: 'select', options: ['K-r_p+1', '需求计划权重列', '全部等权 1'], note: 'w_p=K-r_p+1 为当前口径' },
      { key: 'early_kit', label: '启用提前齐套收益', def: false, unit: '', type: 'bool', note: '仅当提前齐套有场地/WIP 收益时启用，且不得使 G1-G3 变差' },
      { key: 'seq_follow_scope', label: '顺序号遵循率适用范围', def: '同设备/同托盘/同交期组内', unit: '', type: 'select', options: ['同设备/同托盘/同交期组内', '全局', '不启用'],
        note: '原表顺序号列仅作执行稳定性排序依据' },
      { key: 'gantt_granularity', label: '甘特图刻度', def: 15, unit: '分钟', type: 'int', min: 1, max: 120 }
    ]
  },
  {
    id: 'parse', title: '解析与求解', desc: '随项目文件结构、图号编码与求解收敛要求变动',
    params: [
      { key: 'sheet_cutting', label: '切割计划子表名', def: '切割计划', unit: '', type: 'text' },
      { key: 'sheet_tray', label: '托盘需求计划子表名', def: 'Sheet1', unit: '', type: 'text' },
      { key: 'header_row', label: '表头行', def: 3, unit: '行', type: 'int', min: 1, max: 20 },
      { key: 'data_row', label: '数据起始行', def: 4, unit: '行', type: 'int', min: 2, max: 50 },
      { key: 'tray_prefix_len', label: '托盘号取图号前几位', def: 4, unit: '位', type: 'int', min: 1, max: 20 },
      { key: 'spool_separator', label: '成品管段号分隔符', def: '-', unit: '', type: 'text' },
      { key: 'spool_segment', label: '成品管段号取第几段前', def: 2, unit: '段', type: 'int', min: 1, max: 10, note: '取第二个分隔符之前的字符' },
      { key: 'nps_fraction', label: 'NPS 支持分数形式', def: true, unit: '', type: 'bool', note: 'NPS 3/4→0.75、NPS 1 1/2→1.5' },
      { key: 'excel_epoch', label: 'Excel 序列号基准', def: '1899-12-30', unit: '', type: 'text' },
      { key: 'tray_rank', label: '托盘排名依据', def: '需求日期升序', unit: '', type: 'select', options: ['需求日期升序', '需求计划自带排名列', '按托盘号升序'] },
      { key: 'ga_generations', label: '遗传算法最大代数', def: 200, unit: '代', type: 'int', min: 10, max: 5000 },
      { key: 'ga_patience', label: '连续无改进停止代数', def: 25, unit: '代', type: 'int', min: 1, max: 500 },
      { key: 'ga_population', label: '种群规模', def: 100, unit: '', type: 'int', min: 10, max: 2000 },
      { key: 'solver_engine', label: '求解引擎', def: '遗传算法', unit: '', type: 'select', options: ['遗传算法', '局部搜索', '规则法'] }
    ]
  }
];

/* 全部参数项：设备分组按设备分类展开，其余分组取静态 params */
function allParams() {
  const out = [];
  DEVICES.forEach(d => DEVICE_FIELDS.forEach(f => out.push({
    key: devKey(d, f.key), label: d.name + ' · ' + f.label, cat: d.cat, dev: d.name,
    def: d.vals[f.key] !== undefined ? d.vals[f.key] : f.def,
    unit: f.unit, type: f.type, min: f.min, max: f.max, options: f.options
  })));
  PARAM_GROUPS.filter(g => g.id !== 'device').forEach(g => (g.params || []).forEach(p => out.push(Object.assign({ cat: '', dev: '' }, p))));
  return out;
}
function paramsOfGroup(gid) {
  if (gid !== 'device') return ((PARAM_GROUPS.find(g => g.id === gid) || {}).params) || [];
  return allParams().filter(p => p.cat);
}

/* 工艺硬口径：不可在本页设置，改动需走技能口径更新流程 */
const LOCKED_RULES = LOCKED_RULES_BY_WS.carbon;

/* ---------- 工序管道注册表：后续工序 APS 排产扩展的核心 ---------- */
const PIPELINE = [
  {
    id: 'column-prep', name: '列准备', engine: 'prepare_columns.py', order: 1, ws: ['ws_carbon'],
    desc: '从原始套料清单补出 d、托盘号、优先级等追加列：按母料组从 C 列 NPS 提取 d、从 G 列图号取前 4 位得托盘号、按托盘需求计划推优先级。',
    input: ['原始套料清单（切割计划子表 A~N 列）', '托盘需求计划'],
    output: ['列已准备工作簿（O/T/U 已填，P/Q/R/S 留空）'],
    deliverables: [
      { name: 'F502套料清单J001_列已准备.xlsx', desc: '8 个子表，切割计划 211 行 21 列，O/T/U 各 208 行。', tag: '列准备结果',
        ext: '后续工序扩展：列准备阶段的输出即全流程统一中间表，新增工序应在此表上追加字段而非另起表结构。' }
    ]
  },
  {
    id: 'din-calc', name: 'DIN 核算', engine: 'calc_din.py', order: 2, ws: ['ws_carbon'],
    desc: '按最少切割段序口径计算 P 列 DIN，产出逐行核算清单与分组汇总；无齿锯组 BE 按 PE 规则计。',
    input: ['列已准备工作簿'],
    output: ['DIN 已计算工作簿', 'DIN 逐行核算清单'],
    deliverables: [
      { name: 'F502套料清单J001_DIN已计算_直切口径.xlsx', desc: 'P 列已填，DIN 合计 620.0。', tag: 'DIN 结果',
        ext: '后续工序扩展：DIN 是产能折算的工程量基准，新增工序若涉及设备产能，应复用本阶段口径。' },
      { name: 'F502套料清单J001_DIN核算清单_直切口径.xlsx', desc: '含逐行核算与分组汇总两个子表，可反查每行承担次数。', tag: '核算底稿',
        ext: '后续工序扩展：核算清单是审计追溯依据，报工与结算环节建议按原料编号关联。' }
    ]
  },
  {
    id: 'aps-schedule', name: 'APS 排程', engine: '遗传算法 / 局部搜索', order: 3, ws: ['ws_carbon'],
    desc: '设备分流与产能折算，硬约束 C0-C8 全通过，软目标 G1-G5 字典序优化，产出多子表结果文件。',
    input: ['DIN 已计算工作簿', '托盘需求计划', '设备参数'],
    output: ['APS 结果文件（7 子表）'],
    deliverables: [
      { name: 'F502碳钢管下料作业APS.xlsx', desc: '7 子表：排产明细、设备负荷、托盘齐套、约束校验、原料级排程、汇总、不可行清单。', tag: '排产工程师复核底稿',
        ext: '后续工序扩展：排产明细的「实例完工时间」是下游工序的最早可开工时间，新增工序可据此做工序衔接排程。' },
      { name: 'aps_result.json', desc: '结构化求解结果，供网页与后续工序程序直接消费。', tag: '机器可读结果',
        ext: '后续工序扩展：建议把新增工序的约束与目标也序列化到同一结果结构，保持看板字段一致。' }
    ]
  },
  {
    id: 'worker-sheet', name: '工人版派工单', engine: 'J001 式排版规则', order: 4, ws: ['ws_carbon'],
    desc: '两级表头 + 原料块 + 现场签认分组，派工与原料切割卡合并，每台设备一张下发单，规范编号命名。',
    input: ['APS 结果文件'],
    output: ['工人版派工单（下发版）'],
    deliverables: [
      { name: 'F502-C-J001管道下料派工单.xlsx', desc: '最终下发版：23 列、137 条明细行、四张设备派工单 + 托盘齐套交接单 + 使用说明。', tag: '下发版',
        ext: '后续工序扩展：现场签认的回填列（实际开始/结束、完工签字、异常记录）按刀次回填；余料入库编号按原料一根一个，是原料级字段。' },
      { name: 'F502碳钢管下料作业_工人版切割计划_J001式排版.xlsx', desc: '排版演进的中间版本，保留作版式对照。', tag: '版式对照',
        ext: '后续工序扩展：新增工序的下发单建议沿用两级表头与原料块结构，工人无需重新学习。' }
    ]
  }
];

const IMPORT_SOURCES = [
  { id: 'nesting', name: '原始套料清单', file: 'F502套料清单J001.xls',
    desc: '切割计划子表 O 列往后都是后加的、为空。包含零部件、材料表、材料规格、切割计划、切割清单、切割汇总、余料等子表。',
    meta: '关键列位：A 序号 / C 材质（含 NPS）/ G 图号 / H 坡口代码；表头第 3 行，数据第 4 行起。',
    accept: '.xls,.xlsx' },
  { id: 'tray', name: '托盘需求计划', file: 'F502托盘需求计划.xlsx',
    desc: '只有「托盘号 / 需求日期」两列，仅前 4 行有数据；日期为 Excel 序列号，按 1899-12-30 基准换算。',
    meta: 'E201 2026-12-20（权重 3）、L331 2026-12-25（权重 2）、K000 2026-12-30（权重 1）。',
    accept: '.xls,.xlsx' }
];

/* ---------- 状态 ---------- */
function load(key, fallback) { try { return JSON.parse(localStorage.getItem(key)) || fallback; } catch (e) { return fallback; } }
const PARAM_DEFAULTS = (() => {
  const d = {};
  allParams().forEach(p => d[p.key] = p.def);
  return d;
})();
function getParams() {
  const stored = load(wsParamsKey(), {});
  const out = {};
  // 只保留注册表内的键：已取消的参数（如 shift_window）不被旧本地缓存带回来
  Object.keys(PARAM_DEFAULTS).forEach(k => { out[k] = stored[k] !== undefined ? stored[k] : PARAM_DEFAULTS[k]; });
  return out;
}
function paramDiff() {
  const saved = load(wsParamsKey(), {}), out = [];
  allParams().forEach(p => {
    if (Object.prototype.hasOwnProperty.call(saved, p.key) && saved[p.key] !== p.def) {
      out.push({ group: p.cat ? '设备与产能' : '车间级', label: p.label, value: saved[p.key], def: p.def, unit: p.unit });
    }
  });
  return out;
}
/* 车间与设备的自定义新增项，存本地 */
const LS_CUSTOM = 'aps_fullflow_custom_v1';
function loadCustom() {
  const c = load(LS_CUSTOM, { workshops: [], devices: [], deviceVals: {} });
  return { workshops: c.workshops || [], devices: c.devices || [], deviceVals: c.deviceVals || {} };
}
function saveCustom(c) { localStorage.setItem(LS_CUSTOM, JSON.stringify(c)); }
function activeCustom() {
  const c = loadCustom();
  c.workshops.forEach(w => { if (!WORKSHOPS.some(x => x.id === w.id)) WORKSHOPS.push(w); });
  c.devices.forEach(d => {
    if (!DEVICES.some(x => x.id === d.id)) DEVICES.push(Object.assign({}, d, { vals: c.deviceVals[d.id] || {} }));
  });
  return c;
}
activeCustom();
const state = {
  reports: load(LS_KEY, {}),
  remnants: load(LS_REMNANT, {}),
  imports: load(LS_IMPORT, []),
  params: getParams(),
  activeParamGroup: PARAM_GROUPS[0].id,
  activeWorkshop: WORKSHOPS[0].id,
  paramEdit: false,
  activeStage: PIPELINE[0].id,
  reportDevice: '',
  liveData: null,
  cloudEvents: [],
  freezeCompleted: false,
  reportView: (typeof window !== 'undefined' && window.innerWidth <= 900) ? 'card' : 'table',
  reportKeyword: '',
  reportPage: 1,
  reportPageSize: 100,
  scanAutoComplete: true
};

/* ---------- 工具 ---------- */
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const num = (v) => { const n = Number(v); return Number.isFinite(n) ? n : 0; };
const fmt = (n, d = 0) => Number(n).toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d });
function toast(msg) { const t = $('#toast'); t.textContent = msg; t.classList.add('show'); clearTimeout(t._t); t._t = setTimeout(() => t.classList.remove('show'), 2200); }
function nowStr() { const d = new Date(); const p = (x) => String(x).padStart(2, '0'); return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`; }
function tag(text, kind) { return `<span class="tag tag-${kind || 'gray'}">${esc(text)}</span>`; }
function table(headers, rows) {
  if (!rows.length) return '<div class="empty">暂无数据</div>';
  return `<table><thead><tr>${headers.map(h => `<th>${esc(h)}</th>`).join('')}</tr></thead><tbody>${rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
}

function renderTopWs() {
  const sel = $('#topWsSelect');
  if (sel) { sel.innerHTML = WORKSHOPS.map(w => `<option value="${esc(w.id)}" ${w.id === state.activeWorkshop ? 'selected' : ''}>${esc(w.name)}</option>`).join(''); }
  else return;
  if (!sel.dataset.bound) {
    sel.dataset.bound = '1';
    sel.addEventListener('change', e => switchWorkshop(e.target.value));
  }
}
function switchWorkshop(id) {
  state.activeWorkshop = id;
  state.params = getParams();
  state.paramEdit = false;
  state.reportDevice = ''; state.reportKeyword = '';
  addParamEvent('切换车间：' + workshopName());
  renderAll();
  try { window.dispatchEvent(new CustomEvent('aps:workshop-changed', { detail: { workshop: id } })); } catch (_) {}
  toast('已切换到 ' + workshopName() + (hasData() ? '' : '（暂无排产数据）'));
}
function renderAll() {
  renderTopWs(); renderDashboard(); renderImport(); renderOutput(); renderPipeline();
  renderHistory(); renderParamForm(); renderLockedRules();
}

function _normCloudRow(r) {
  if (r && r['设备'] !== undefined) return r;
  const ep = String(r.endpoint || '');
  const parts = ep.split('/').map(s => s.trim());
  return {
    '设备': r.device || '',
    '原料编号': r.raw_no || '',
    '刀次': r.cut_no || 0,
    '图号': r.drawing || '',
    '下料长度': r.seg_len || 0,
    '左端': r.left_end || parts[0] || '',
    '右端': r.right_end || parts[1] || '',
    '朝向': r.orient || '',
    '计划开始': r.plan_start || '',
    '计划结束': r.plan_end || '',
    '材质': r.material || '',
    'd': r.d || '',
    '母料长': r.mother_len || 0,
    '剩余长度': r.remain_len !== undefined && r.remain_len !== null ? r.remain_len : 0
  };
}

function renderTopBatch() {
  const wrap = $('#topBatchWrap'), sel = $('#topBatchSelect');
  if (!wrap || !sel) return;
  if (!cloudAvailable()) { wrap.style.display = 'none'; return; }
  wrap.style.display = '';
  const list = CLOUD.batches || [];
  sel.innerHTML = list.map(b => `<option value="${esc(b.id)}" ${b.id === CLOUD.batch ? 'selected' : ''}>${esc(b.name || b.id)}</option>`).join('');
  if (!sel.dataset.bound) {
    sel.dataset.bound = '1';
    sel.addEventListener('change', e => {
      setCloudBatch(e.target.value);
      syncCloudBatch(CLOUD.batch).then(() => toast('已切换至批次 ' + CLOUD.batch));
    });
  }
  const btn = $('#btnNewBatch');
  if (btn && !btn.dataset.bound) {
    btn.dataset.bound = '1';
    btn.addEventListener('click', () => {
      const name = (window.prompt('请输入新批次名称（如 F503-J002）：', '') || '').trim();
      if (!name) return;
      createBatchCloud(name, state.activeWorkshop)
        .then(() => syncCloudBatch(CLOUD.batch))
        .then(() => toast('已创建并切换至批次 ' + CLOUD.batch))
        .catch(e => toast(e.message));
    });
  }
  let btnArch = $('#btnArchiveBatch');
  if (!btnArch && btn && btn.parentElement) {
    btnArch = document.createElement('button');
    btnArch.id = 'btnArchiveBatch';
    btnArch.type = 'button';
    btnArch.className = 'btn';
    btnArch.style.cssText = 'margin-left:4px;padding:3px 8px;font-size:12px';
    btnArch.textContent = '归档';
    btn.parentElement.appendChild(btnArch);
    btnArch.addEventListener('click', () => {
      if (!CLOUD.batch || CLOUD.batch === 'F502-J001') return;
      if (!window.confirm('确认归档批次「' + CLOUD.batch + '」？（归档后将从顶部列表隐藏，数据仍保留在数据库）')) return;
      archiveBatchCloud(CLOUD.batch, 'archive')
        .then(() => syncCloudBatch(CLOUD.batch))
        .then(() => toast('已归档并切换至 ' + (CLOUD.batch || '默认批次')))
        .catch(e => toast(e.message));
    });
  }
  if (btnArch) btnArch.style.display = (CLOUD.batch && CLOUD.batch !== 'F502-J001') ? '' : 'none';
}

async function syncCloudBatch(batchId) {
  if (!cloudAvailable()) return;
  const bid = batchId || CLOUD.batch;
  if (!bid) return;
  try {
    const [dash, rows, params, events] = await Promise.all([
      fetchDashboardCloud(bid),
      fetchRowsCloud(bid),
      fetchParamsCloud(state.activeWorkshop).catch(() => null),
      fetchEventsCloud(bid).catch(() => [])
    ]);
    const normRows = Array.isArray(rows) ? rows.map(_normCloudRow) : [];
    const view = dash && dash.view ? dash.view : null;
    if (dash && dash.source === 'db') {
      const fallbackSummary = {
        '原料数': (dash.kpi && dash.kpi['原料数']) || 0,
        '下料段实例数': normRows.length,
        '总切割次数': (dash.kpi && dash.kpi['刀次数']) || normRows.length,
        '总计算DIN': 0, '总P预估DIN': 0, '计算DIN与P合计差异': 0,
        '总加权逾期分钟': 0, '加权逾期托盘数': 0, '人员峰值': 0, '总加班分钟': 0,
        '最大完工时间': '-', '排程天数': 1
      };
      state.liveData = {
        source: 'db',
        '汇总': (view && view['汇总']) || fallbackSummary,
        '设备负荷': (view && view['设备负荷']) || [],
        '托盘齐套': (view && view['托盘齐套']) || [],
        '约束校验': (view && view['约束校验']) || [],
        '原料级排程': (view && view['原料级排程']) || [],
        '派工明细': normRows
      };
    } else if (dash && dash.source === 'empty') {
      state.liveData = {
        source: 'empty',
        '汇总': {}, '设备负荷': [], '托盘齐套': [], '约束校验': [], '原料级排程': [], '派工明细': []
      };
    } else {
      state.liveData = { source: 'seed' };
    }
    const reps = {};
    ((dash && dash.reports) || []).forEach(r => {
      if (!r || !r.rkey) return;
      reps[r.rkey] = {
        '实际开始': r.actual_start || '',
        '实际结束': r.actual_end || '',
        '完工签字': r.sign || '',
        '异常记录': r.exception || '',
        time: r.created_at || ''
      };
    });
    state.reports = reps;
    const rems = {};
    ((dash && dash.remnants) || []).forEach(r => {
      if (!r || !r.rkey) return;
      rems[r.rkey] = {
        '余料入库编号': r.remnant_no || '',
        '余料长度': r.remnant_len || 0,
        time: r.created_at || ''
      };
    });
    state.remnants = rems;
    if (params && typeof params === 'object' && Object.keys(params).length) {
      const mergedP = Object.assign({}, PARAM_DEFAULTS, params);
      state.params = mergedP;
      localStorage.setItem(wsParamsKey(), JSON.stringify(mergedP));
    }
    state.cloudEvents = Array.isArray(events) ? events : [];
    renderTopBatch();
    renderCloudBar();
    renderAll();
    if (window.UI_PRO && typeof window.UI_PRO.renderGantt === 'function') window.UI_PRO.renderGantt();
    const activeNav = document.querySelector('.tree-l2[data-owner="cutting"] .nav-item.active');
    if (activeNav && activeNav.dataset.view === 'report') renderReport();
  } catch (e) {
    toast('同步批次数据失败：' + e.message);
  }
}

function renderCloudBar() {
  const el = $('#chipCloud');
  if (!el) return;
  if (cloudAvailable()) {
    const srcTag = state.liveData && state.liveData.source === 'db' ? '实时' : (state.liveData && state.liveData.source === 'empty' ? '待排产' : '示例');
    el.textContent = '云端 · ' + ((CLOUD.me && CLOUD.me.name) || '已登录') + ' · 批次 ' + (CLOUD.batch || '未选择') + ' (' + srcTag + ')';
    el.className = 'chip chip-blue';
  } else {
    el.textContent = '本地演示（数据仅存本浏览器）';
    el.className = 'chip';
  }
  renderTopBatch();
}

/* ---------- 导航 ---------- */
const VIEW_TITLES = { dashboard: '排程看板', import: '参数中心', nesting: '套料排产与配料', report: '现场报工', output: '套料排产与配料', history: '运行与事件流水', pipeline: '工序管道' };
function switchView(v, subTab) {
  if (v === 'output') {
    v = 'nesting';
    subTab = subTab || 'result';
  }
  document.querySelectorAll('.tree-l2[data-owner="cutting"] .nav-item').forEach(n => n.classList.toggle('active', n.dataset.view === v));
  document.querySelectorAll('#app-cutting > .main > .view').forEach(s => s.classList.toggle('active', s.id === 'view-' + v));
  $('#viewTitle').textContent = VIEW_TITLES[v] || v;
  $('#crumb').textContent = '下料与配料 / ' + (VIEW_TITLES[v] || v);
  $('#chipStage').textContent = '工序：下料与配料 · ' + workshopName();
  if (v === 'report') {
    renderReport();
    if (window.NESTING_STUDIO && typeof window.NESTING_STUDIO.renderReportKitting === 'function') {
      window.NESTING_STUDIO.renderReportKitting();
    }
  }
  if (v === 'history') renderHistory();
  if (v === 'dashboard') {
    renderDashboard();
    if (window.NESTING_STUDIO && typeof window.NESTING_STUDIO.renderDashboardKitting === 'function') {
      window.NESTING_STUDIO.renderDashboardKitting();
    }
  }
  if (v === 'import') {
    if (subTab && PARAM_GROUPS.some(g => g.id === subTab)) state.activeParamGroup = subTab;
    renderParamForm();
  }
  if (v === 'nesting' && window.NESTING_STUDIO && typeof window.NESTING_STUDIO.open === 'function') {
    window.NESTING_STUDIO.open(subTab || '');
  }
}

/* ---------- 看板 ---------- */
function renderDashboard() {
  const s = activeSeed()['汇总'] || {};
  const kpis = [
    { label: '原料数', value: fmt(s['原料数']), sub: '根母料' },
    { label: '下料段实例数', value: fmt(s['下料段实例数']), sub: '段实例' },
    { label: '总切割次数', value: fmt(s['总切割次数']), sub: '工艺硬约束 C0' },
    { label: '总计算 DIN', value: fmt(s['总计算DIN']), sub: 'P 预估 ' + fmt(s['总P预估DIN']) + '，差异 ' + fmt(s['计算DIN与P合计差异']), accent: true },
    { label: '加权逾期', value: fmt(s['总加权逾期分钟']), sub: '分钟，逾期托盘 ' + fmt(s['加权逾期托盘数']) + ' 个' },
    { label: '人员峰值', value: fmt(s['人员峰值']), sub: '定员 7 人，总加班 ' + fmt(s['总加班分钟']) + ' 分钟' },
    { label: '最大完工', value: ((s['最大完工时间'] || '').length > 11 ? (s['最大完工时间'] || '').slice(11) : (s['最大完工时间'] || '-')), sub: (s['排程天数'] > 1 ? ('跨 ' + s['排程天数'] + ' 天 · ') : '') + (s['最大完工时间'] || '') + (s['已冻结母料数'] > 0 ? (' · 已冻结 ' + s['已冻结母料数'] + ' 根') : '') },
    { label: 'C0-C8 校验', value: (activeSeed()['约束校验'] || []).filter(c => c['结果'] === '通过').length + ' / 9', sub: '九条硬约束' }
  ];
  const dp = paramDiff();
  if (dp.length) kpis.push({ label: '参数偏离默认', value: fmt(dp.length), sub: '项，导入页可设置', custom: true });
  if (!hasData()) {
    const isEmptyBatch = isCarbon() && cloudAvailable() && state.liveData && state.liveData.source === 'empty';
    $('#kpis').innerHTML = isEmptyBatch
      ? `<div class="ws-empty"><div class="ws-empty-icon">◌</div>
      <div class="ws-empty-title">批次 ${esc(CLOUD.batch || '')} · 尚未执行排程</div>
      <div class="ws-empty-desc">请前往「套料排产与配料」导入下料段与母料并一键执行套料与四阶段排程，看板、派工单与现场报工将自动同步实时结果。<div style="margin-top:10px"><button class="btn btn-primary" type="button" onclick="switchView(\'nesting\')">前往「套料排产与配料」→</button></div></div></div>`
      : `<div class="ws-empty"><div class="ws-empty-icon">◌</div>
      <div class="ws-empty-title">${esc(workshopName())} 暂无排产数据</div>
      <div class="ws-empty-desc">该车间为独立作用域，尚未导入原始表或执行 APS 排程；当前不会展示碳钢管车间的数据。</div></div>`;
    $('#deviceLoad').innerHTML = '<div class="empty">暂无设备负荷数据</div>';
    $('#trayStatus').innerHTML = '<div class="empty">暂无托盘齐套数据</div>';
    $('#constraints').innerHTML = '<div class="empty">暂无约束校验结果</div>';
    $('#constraintNote').textContent = '待排产';
    $('#progressPanel').innerHTML = '<div class="empty">暂无报工数据</div>';
    return;
  }
  $('#kpis').innerHTML = kpis.map(k => `<div class="kpi ${k.accent ? 'accent' : ''}${k.custom ? ' custom' : ''}"><div class="kpi-label">${esc(k.label)}</div><div class="kpi-value">${esc(k.value)}</div><div class="kpi-sub">${esc(k.sub)}</div></div>`).join('');
  // 每日可用窗口由「每班时长 + 可加班时长」推导，不单列设置项
  const win = Math.round((num(state.params['shift_hours']) + num(state.params['shift_overtime'])) * 60);
  document.querySelector('#deviceLoad').parentElement.querySelector('.panel-note').textContent = '按计划工时 / ' + fmt(win) + ' 分钟可用';

  $('#deviceLoad').innerHTML = (activeSeed()['设备负荷'] || []).map(d => {
    const util = num(d['利用率']) * 100;
    return `<div class="bar-row"><div class="bar-top"><b>${esc(d['设备'])}</b><span>${fmt(num(d['计划工时(分钟)']))} / ${fmt(num(d['可用工时(分钟/日)']))} 分钟 · ${fmt(util, 1)}%</span></div>
      <div class="bar-track"><div class="bar-fill" style="width:${Math.min(100, util)}%;${util > 85 ? 'background:var(--orange)' : ''}"></div></div>
      <div class="bar-meta">原料 ${fmt(num(d['原料数']))} 根 · 计算 DIN ${fmt(num(d['计算DIN合计']))} · 换模 ${fmt(num(d['换模次数']))} 次 · 并行时段 ${esc(d['并行时段'])}</div></div>`;
  }).join('') || '<div class="empty">暂无数据</div>';

  $('#trayStatus').innerHTML = (activeSeed()['托盘齐套'] || []).map(t => {
    const late = num(t['加权逾期分钟']) > 0;
    return `<div class="bar-row"><div class="bar-top"><b>${esc(t['托盘号'])} ${late ? tag('逾期', 'err') : tag('按期', 'ok')}</b><span>权重 ${fmt(num(t['权重']))}</span></div>
      <div class="bar-meta">需求 ${esc(t['需求时间'])} → 齐套 ${esc(t['齐套时间'])} · 延误 ${fmt(num(t['延误小时']), 1)} 小时 · 加权逾期 ${fmt(num(t['加权逾期分钟']))} 分钟 · 超齐套窗 ${esc(t['是否超齐套窗'])}</div></div>`;
  }).join('') || '<div class="empty">暂无数据</div>';

  const cs = activeSeed()['约束校验'] || [];
  $('#constraintNote').textContent = cs.filter(c => c['结果'] === '通过').length + ' / ' + cs.length + ' 通过';
  $('#constraints').innerHTML = `<div class="table-wrap">${table(['约束', '结果', '内容', '失败位置/说明'], cs.map(c => [
    `<b>${esc(c['约束'])}</b>`, tag(c['结果'], c['结果'] === '通过' ? 'ok' : 'err'), esc(c['内容']), esc(c['失败位置/说明'])
  ]))}</div>`;

  const total = (activeSeed()['派工明细'] || []).length;
  const done = Object.keys(state.reports).length;
  const remTotal = remnantGroups().length, remDone = Object.keys(state.remnants).length;
  const byDev = {};
  (activeSeed()['派工明细'] || []).forEach(r => { byDev[r['设备']] = (byDev[r['设备']] || 0) + 1; });
  const doneDev = {};
  Object.keys(state.reports).forEach(k => { const d = k.split('|')[0]; doneDev[d] = (doneDev[d] || 0) + 1; });
  $('#progressPanel').innerHTML = `<div class="bar-row"><div class="bar-top"><b>整体报工进度</b><span>${done} / ${total} 刀次 · ${fmt(total ? done / total * 100 : 0, 1)}%</span></div>
    <div class="bar-track"><div class="bar-fill" style="width:${total ? done / total * 100 : 0}%"></div></div></div>
    <div class="bar-row"><div class="bar-top"><b>余料入库登记</b><span>${remDone} / ${remTotal} 根原料 · 每根原料一个编号</span></div>
    <div class="bar-track"><div class="bar-fill" style="width:${remTotal ? remDone / remTotal * 100 : 0}%"></div></div></div>` +
    Object.keys(byDev).map(d => `<div class="bar-row"><div class="bar-top"><b>${esc(d)}</b><span>${doneDev[d] || 0} / ${byDev[d]}</span></div>
      <div class="bar-track"><div class="bar-fill" style="width:${(doneDev[d] || 0) / byDev[d] * 100}%"></div></div></div>`).join('');
}

/* ---------- 参数设置 ---------- */
const LS_PARAM_EVENTS = 'aps_fullflow_param_events_v1';
function paramControl(p, val, edit) {
  const common = `data-pkey="${esc(p.key)}"`;
  const dis = edit ? '' : 'disabled';
  if (p.type === 'bool') {
    return `<div class="pf-ctl"><span class="pf-static">${val ? '启用' : '关闭'}</span>
      <input class="${edit ? '' : 'hidden'}" type="checkbox" ${common} ${val ? 'checked' : ''} ${dis}></div>`;
  }
  if (p.type === 'select') {
    return `<div class="pf-ctl"><span class="pf-static ${edit ? 'hidden' : ''}">${esc(val)}</span>
      <select class="${edit ? '' : 'hidden'}" ${common} ${dis}>${p.options.map(o => `<option ${o === val ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select></div>`;
  }
  const isNum = p.type === 'int' || p.type === 'num';
  const attrs = isNum ? `type="number" step="${p.type === 'int' ? '1' : 'any'}"${p.min !== undefined ? ` min="${p.min}"` : ''}${p.max !== undefined ? ` max="${p.max}"` : ''}` : 'type="text"';
  if (!edit) return `<div class="pf-ctl"><span class="pf-static">${esc(val)}</span>${p.unit ? `<span class="pf-unit">${esc(p.unit)}</span>` : ''}</div>`;
  return `<div class="pf-ctl"><input class="pf-input" ${attrs} ${common} value="${esc(val)}">${p.unit ? `<span class="pf-unit">${esc(p.unit)}</span>` : ''}</div>`;
}
function paramItem(p, edit, saved) {
  const v = state.params[p.key], changed = Object.prototype.hasOwnProperty.call(saved, p.key) && saved[p.key] !== p.def;
  return `<div class="pf-item ${changed ? 'changed' : ''}">
    <div class="pf-label"><span>${esc(p.label)}</span><span class="pf-def">默认 ${esc(p.def)}</span></div>
    ${paramControl(p, v, edit)}
    ${p.note ? `<div class="pf-note">${esc(p.note)}</div>` : ''}
  </div>`;
}
function devCell(p, val, edit) {
  const common = `data-pkey="${esc(p.key)}"`;
  if (!edit) return `<span class="dt-val">${esc(val)}${p.unit ? `<span class="dt-unit">${esc(p.unit)}</span>` : ''}</span>`;
  if (p.type === 'bool') return `<input type="checkbox" ${common} ${val ? 'checked' : ''}>`;
  if (p.type === 'select') return `<select class="dt-sel" ${common}>${p.options.map(o => `<option ${o === val ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select>`;
  const isNum = p.type === 'int' || p.type === 'num';
  const attrs = isNum ? `type="number" step="${p.type === 'int' ? '1' : 'any'}"${p.min !== undefined ? ` min="${p.min}"` : ''}${p.max !== undefined ? ` max="${p.max}"` : ''}` : 'type="text"';
  return `<input class="dt-input" ${attrs} ${common} value="${esc(val)}">`;
}
function deviceCats() {
  return [...new Set(DEVICES.filter(d => d.ws === state.activeWorkshop).map(d => d.cat))].sort((a, b) => a.localeCompare(b, 'zh'));
}
function renderParamTabs() {
  $('#paramTabs').innerHTML = PARAM_GROUPS.map(g => `<div class="stage-tab ${g.id === state.activeParamGroup ? 'active' : ''}" data-pgroup="${g.id}">${esc(g.title)}</div>`).join('');
  document.querySelectorAll('[data-pgroup]').forEach(t => t.addEventListener('click', () => { state.activeParamGroup = t.dataset.pgroup; renderParamForm(); }));
}
function renderWorkshopBar() {
  const edit = state.paramEdit;
  $('#workshopBar').innerHTML = `<span class="ws-label">车间</span>
    <select id="wsSelect" ${edit ? '' : 'disabled'}>${WORKSHOPS.map(w => `<option value="${esc(w.id)}" ${w.id === state.activeWorkshop ? 'selected' : ''}>${esc(w.name)}</option>`).join('')}</select>
    <button class="btn ${edit ? '' : 'hidden'}" id="addWorkshop">新增车间</button>
    <button class="btn ${edit ? '' : 'hidden'}" id="addDevice">新增设备</button>
    <span class="ws-note">${esc((WORKSHOPS.find(w => w.id === state.activeWorkshop) || {}).note || '')}</span>`;
  $('#wsSelect').addEventListener('change', e => switchWorkshop(e.target.value));
  const bind = (sel, fn) => { const el = $(sel); if (el) el.addEventListener('click', fn); };
  bind('#addWorkshop', addWorkshop);
  bind('#addDevice', addDevice);
}
function renderParamForm() {
  renderParamTabs(); renderWorkshopBar();
  const edit = state.paramEdit, saved = load(wsParamsKey(), {});
  const gid = state.activeParamGroup;
  const grp = PARAM_GROUPS.find(g => g.id === gid) || PARAM_GROUPS[0];
  const editBarEl = $('#editBar');
  const sumEl = $('#paramSummary');
  const wsBarEl = $('#workshopBar');
  if (grp && grp.cloudUnified) {
    if (editBarEl) editBarEl.style.display = 'none';
    if (sumEl) sumEl.style.display = 'none';
    if (wsBarEl) wsBarEl.style.display = gid === 'cutting_devices' ? '' : 'none';
    const host = $('#paramForm');
    if (window.NESTING_STUDIO && typeof window.NESTING_STUDIO.renderUnifiedParamTab === 'function') {
      window.NESTING_STUDIO.renderUnifiedParamTab(gid, host);
    } else if (host) {
      host.innerHTML = '<div class="empty">正在加载统一参数模块…</div>';
    }
    return;
  }
  if (editBarEl) editBarEl.style.display = '';
  if (sumEl) sumEl.style.display = '';
  if (wsBarEl) wsBarEl.style.display = '';
  const ps = paramsOfGroup(gid);
  $('#paramForm').innerHTML = `<div class="param-form">${ps.map(p => paramItem(p, edit, saved)).join('')}</div>`;
  renderParamSummary();
  renderEditBar();
}
function renderEditBar() {
  const edit = state.paramEdit;
  $('#editBar').innerHTML = edit
    ? `<span class="edit-hint">编辑中：全部参数可修改，可新增车间与设备</span>
       <button class="btn btn-primary" id="paramSave">保存参数</button>
       <button class="btn" id="paramCancel">取消编辑</button>
       <button class="btn" id="paramReset">恢复默认</button>
       <button class="btn" id="paramExport">导出配置</button>`
    : `<span class="edit-hint">只读状态，点击右侧按钮进入整体编辑</span>
       <button class="btn btn-primary" id="paramEdit">修改参数</button>
       <button class="btn" id="paramExport">导出配置</button>`;
  const bind = (sel, fn) => { const el = $(sel); if (el) el.addEventListener('click', fn); };
  if (edit) {
    bind('#paramSave', saveParams); bind('#paramCancel', cancelEdit);
    bind('#paramReset', resetParams);
  } else {
    bind('#paramEdit', enterEdit);
  }
  bind('#paramExport', exportParams);
}
function enterEdit() { state.paramEdit = true; renderParamForm(); addParamEvent('进入参数编辑态'); toast('已进入整体编辑状态'); }
function cancelEdit() { state.paramEdit = false; state.params = getParams(); renderParamForm(); toast('已取消编辑，参数未变更'); }
function readParamForm() {
  const out = {}, ps = allParams();
  document.querySelectorAll('[data-pkey]').forEach(el => {
    const p = ps.find(x => x.key === el.dataset.pkey);
    if (!p) return;
    let v;
    if (p.type === 'bool') v = el.checked;
    else if (p.type === 'int') v = Math.round(Number(el.value));
    else if (p.type === 'num') v = Number(el.value);
    else v = el.value;
    if (p.type === 'int' || p.type === 'num') {
      if (!Number.isFinite(v)) v = p.def;
      if (p.min !== undefined) v = Math.max(p.min, v);
      if (p.max !== undefined) v = Math.min(p.max, v);
    }
    out[p.key] = v;
  });
  return out;
}
function saveParams() {
  const before = paramDiff().length;
  const vals = Object.assign({}, getParams(), readParamForm());
  localStorage.setItem(wsParamsKey(), JSON.stringify(vals));
  state.params = getParams(); state.paramEdit = false;
  addParamEvent('保存参数设置，偏离默认项由 ' + before + ' 项调整为 ' + paramDiff().length + ' 项');
  renderParamForm(); renderDashboard();
  saveParamsCloud(vals)
    .then(() => toast('参数已保存，执行重排后即刻生效'))
    .catch(e => toast('本地已保存，云端同步失败：' + e.message));
}
function resetParams() {
  localStorage.removeItem(wsParamsKey());
  state.params = getParams(); state.paramEdit = false;
  addParamEvent('恢复全部参数为默认值');
  renderParamForm(); renderDashboard();
  resetParamsCloud()
    .then(() => toast('已恢复默认参数'))
    .catch(e => toast('本地已恢复默认，云端同步失败：' + e.message));
}
function exportParams() {
  const cfg = { '批次': 'F502 / J001', '当前车间': workshopName(), '工艺口径版本': (WORKSHOPS.find(w => w.id === state.activeWorkshop) || WORKSHOPS[0]).rules, '车间清单': WORKSHOPS.map(w => w.name), '导出时间': nowStr(),
    '设备': DEVICES.map(d => ({ '车间': (WORKSHOPS.find(w => w.id === d.ws) || {}).name, '名称': d.name, '参数': d.vals })),
    '参数': getParams(), '工艺硬口径': LOCKED_RULES };
  const blob = new Blob([JSON.stringify(cfg, null, 2)], { type: 'application/json;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'aps_params.json';
  a.click();
  URL.revokeObjectURL(a.href);
  addParamEvent('导出参数配置 aps_params.json');
  toast('配置已导出为 aps_params.json');
}
function addWorkshop() {
  const name = prompt('新增车间名称');
  if (!name || !name.trim()) return;
  const id = 'ws_' + Date.now();
  WORKSHOPS.push({ id: id, name: name.trim(), note: '自定义新增车间' });
  const c = loadCustom(); c.workshops.push({ id: id, name: name.trim(), note: '自定义新增车间' }); saveCustom(c);
  state.activeWorkshop = id;
  addParamEvent('新增车间：' + name.trim());
  renderAll(); toast('已新增车间：' + name.trim());
}
function addDevice() {
  const name = prompt('新增设备名称');
  if (!name || !name.trim()) return;
  const id = 'dev_' + Date.now(), vals = {};
  DEVICE_FIELDS.forEach(f => vals[f.key] = f.def);
  const d = { id: id, ws: state.activeWorkshop, cat: '设备', name: name.trim(), vals: vals };
  DEVICES.push(d);
  const c = loadCustom(); c.devices.push({ id: id, ws: d.ws, cat: d.cat, name: d.name }); c.deviceVals[id] = vals; saveCustom(c);
  DEVICE_FIELDS.forEach(f => { const p = allParams().find(x => x.key === devKey(d, f.key)); if (p) PARAM_DEFAULTS[devKey(d, f.key)] = f.def; });
  state.activeParamGroup = 'device';
  addParamEvent('新增设备：' + name.trim());
  renderAll(); toast('已新增设备：' + name.trim());
}
function renderParamSummary() {
  const d = paramDiff();
  $('#paramSummary').innerHTML = d.length
    ? `当前有 <b>${d.length}</b> 项偏离默认值：` + d.map(x => `${esc(x.label)} ${esc(x.value)}${esc(x.unit)}（默认 ${esc(x.def)}）`).join('；')
    : '当前全部使用默认参数；点击「修改参数」进入整体编辑状态后可调整。';
}
function addParamEvent(text) {
  const evs = load(LS_PARAM_EVENTS, []);
  evs.unshift({ text: text, time: nowStr() });
  localStorage.setItem(LS_PARAM_EVENTS, JSON.stringify(evs.slice(0, 200)));
}
function renderLockedRules() {
  const w = WORKSHOPS.find(x => x.id === state.activeWorkshop) || WORKSHOPS[0];
  const flag = w.rules === 'nonferrous' ? '<div class="rules-warn">口径待确认：以下条目未完整确定，不得直接套用碳钢管车间工艺规则输出排产结论。</div>' : '';
  $('#lockedRules').innerHTML = `<div class="locked-list">${flag}${activeRules().map(r => `<div class="locked-item"><span class="lk">🔒</span><span>${esc(r)}</span></div>`).join('')}</div>`;
}

/* ---------- 原始表导入 ---------- */
function renderImport() {
  if (!$('#importGrid')) return;
  $('#importGrid').innerHTML = IMPORT_SOURCES.map(s => `<div class="import-card">
    <h3>${esc(s.name)}</h3>
    <div class="ic-desc">${esc(s.desc)}</div>
    <div class="drop" data-src="${s.id}" tabindex="0">
      <div class="drop-icon">⇩</div>
      <div class="drop-text">点击选择文件，或拖拽到此处　<b>选择文件</b></div>
      <div class="drop-file" id="dropfile-${s.id}">当前样本：${esc(s.file)}</div>
      <input type="file" accept="${s.accept}" hidden id="file-${s.id}">
    </div>
    <div class="ic-meta">${esc(s.meta)}</div>
  </div>`).join('');

  IMPORT_SOURCES.forEach(s => {
    const drop = $(`.drop[data-src="${s.id}"]`), input = $('#file-' + s.id);
    drop.addEventListener('click', () => input.click());
    drop.addEventListener('keydown', e => { if (e.key === 'Enter') input.click(); });
    ['dragenter', 'dragover'].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add('over'); }));
    ['dragleave', 'drop'].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove('over'); }));
    const handle = (f) => {
      if (!f) return;
      $('#dropfile-' + s.id).textContent = '已选：' + f.name;
      state.imports.unshift({ source: s.name, file: f.name, size: f.size, time: nowStr() });
      localStorage.setItem(LS_IMPORT, JSON.stringify(state.imports));
      renderImportLog(); toast(s.name + ' 已登记导入：' + f.name);
      if (cloudAvailable()) {
        importFile(s.id, f).then(r => {
          addEventCloud('导入', s.name + '：' + f.name);
          toast(s.name + ' 已上传，可在「执行」中触发计算');
        }).catch(e => toast('上传失败：' + e.message));
      }
    };
    input.addEventListener('change', e => handle(e.target.files[0]));
    drop.addEventListener('drop', e => handle(e.dataTransfer.files[0]));
  });
  renderImportLog();
}
function renderImportLog() {
  if (!$('#importLog')) return;
  $('#importLog').innerHTML = table(['时间', '原始表', '文件名', '大小', '状态'], state.imports.length
    ? state.imports.map(i => [esc(i.time), esc(i.source), esc(i.file), fmt(i.size / 1024, 1) + ' KB', tag('已登记', 'info')])
    : [['—', '尚未导入新文件', '当前展示为 F502 / J001 样本数据', '—', tag('样本', 'gray')]]);
}

/* ---------- 交付表输出 ---------- */
function renderOutput() {
  $('#outputTabs').innerHTML = PIPELINE.map(p => `<div class="stage-tab ${p.id === state.activeStage ? 'active' : ''}" data-stage="${p.id}">${p.order}. ${esc(p.name)}</div>`).join('');
  document.querySelectorAll('.stage-tab').forEach(t => t.addEventListener('click', () => { state.activeStage = t.dataset.stage; renderOutput(); }));
  const p = PIPELINE.find(x => x.id === state.activeStage) || PIPELINE[0];
  const zipBtnHtml = cloudAvailable()
    ? `<span style="display:inline-flex;gap:8px;flex-wrap:wrap"><button class="btn btn-primary" id="btnRunAllStages" type="button">一键全流程排产（4 阶段）</button><button class="btn" id="btnZipDeliverables" type="button">打包下载本批次全部交付表 (ZIP)</button></span>`
    : '';
  const freezeHtml = `<div style="margin-bottom:10px;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;font-size:13px">`
    + (p.id === 'aps-schedule'
        ? `<label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer"><input type="checkbox" id="chkFreezeCompleted" ${state.freezeCompleted ? 'checked' : ''}> 班中滚动重排：自动冻结已全部完工报工的母料</label>`
        : `<span></span>`)
    + zipBtnHtml + `</div>`;
  $('#outputCards').innerHTML = freezeHtml + `<div class="cards">${p.deliverables.map(d => `<div class="card">
    <div class="card-head"><h3>${esc(d.name)}</h3>${tag(d.tag, 'info')}</div>
    <div class="card-desc">${esc(d.desc)}</div>
    <div class="card-actions"><button class="btn btn-primary" data-act="run" data-name="${esc(d.name)}">执行本阶段</button><button class="btn" data-act="preview" data-name="${esc(d.name)}">查看/下载</button></div>
    <div class="ext-line">扩展点：${esc(d.ext)}</div>
  </div>`).join('')}</div>`;
  const chkFreeze = $('#chkFreezeCompleted');
  if (chkFreeze) chkFreeze.addEventListener('change', e => { state.freezeCompleted = !!e.target.checked; });
  const btnRunAll = $('#btnRunAllStages');
  if (btnRunAll) btnRunAll.addEventListener('click', () => {
    btnRunAll.disabled = true;
    const orig = btnRunAll.textContent;
    btnRunAll.textContent = '全流程计算中...';
    const opts = state.freezeCompleted ? { freeze_completed: true } : {};
    runAllStages(opts)
      .then(r => {
        const extra = (r && r.frozen_count) ? ('，冻结 ' + r.frozen_count + ' 根完工母料') : '';
        toast('四阶段全流程完成（总耗时 ' + ((r && r.total_ms) || 0) + ' ms' + extra + '）');
        return syncCloudBatch(CLOUD.batch);
      })
      .catch(e => toast(e.message))
      .finally(() => { btnRunAll.disabled = false; btnRunAll.textContent = orig; });
  });
  const btnZip = $('#btnZipDeliverables');
  if (btnZip) btnZip.addEventListener('click', () => {
    deliverablesOf('').then(list => {
      if (!list || !list.length) { toast('当前批次尚无交付文件，请先执行阶段计算'); return; }
      window.open(deliverablesZipUrl(CLOUD.batch), '_blank');
    }).catch(e => toast(e.message));
  });
  document.querySelectorAll('[data-act="path"]').forEach(b => b.addEventListener('click', () => { navigator.clipboard.writeText('<APS_PROJECT_DIR>\\' + b.dataset.name); toast('已复制路径：' + b.dataset.name); }));
  document.querySelectorAll('[data-act="preview"]').forEach(b => b.addEventListener('click', () => {
    if (cloudAvailable()) {
      const stageFiles = {
        'column-prep': ['列已准备.xlsx'],
        'din-calc': ['DIN已计算.xlsx', 'DIN核算清单.xlsx'],
        'aps-schedule': ['APS排程复核底稿.xlsx', 'aps_result.json'],
        'worker-sheet': ['工人版派工单.xlsx']
      };
      deliverablesOf('').then(list => {
        const wanted = [b.dataset.name].concat(stageFiles[p.id] || []);
        const hit = (list || []).find(x => wanted.includes(x.name)) || (list || []).find(x => x.name.includes(p.id));
        if (hit && hit.url) window.open(hit.url, '_blank');
        else toast(b.dataset.name + '：当前批次尚无该阶段交付文件，请先点击「执行本阶段」');
      }).catch(e => toast(e.message));
    } else toast(b.dataset.name + '：当前为本地演示，需在带后端的应用中查看或下载');
  }));
  document.querySelectorAll('[data-act="run"]').forEach(b => b.addEventListener('click', () => {
    b.disabled = true;
    const orig = b.textContent;
    b.textContent = '计算中...';
    const opts = p.id === 'aps-schedule' && state.freezeCompleted ? { freeze_completed: true } : {};
    runStage(p.id, opts)
      .then(r => {
        const extra = (r && r.frozen_count) ? ('，已冻结 ' + r.frozen_count + ' 根完工母料') : '';
        toast(p.name + ' 计算完成（' + ((r && r.duration_ms) || 0) + ' ms' + extra + '）');
        return syncCloudBatch(CLOUD.batch);
      })
      .catch(e => toast(e.message))
      .finally(() => { b.disabled = false; b.textContent = orig; });
  }));
}

/* ---------- 工人报工 ---------- */
function reportKey(r) { return r['设备'] + '|' + r['原料编号'] + '|' + r['刀次']; }
function remnantKey(r) { return r['设备'] + '|' + r['原料编号']; }
/* 每根原料只有一根余料：所有下料段切完后剩下的那根，取该原料末刀的剩余长度 */
function remnantGroups() {
  const m = {};
  (activeSeed()['派工明细'] || []).forEach(r => {
    const k = remnantKey(r);
    if (!m[k]) m[k] = { '设备': r['设备'], '原料编号': r['原料编号'], '材质': r['材质'], 'd': r['d'], '母料长': r['母料长'], '刀次数': 0, '余料长度': 0 };
    m[k]['刀次数']++;
    if (num(r['刀次']) >= m[k]['刀次数']) m[k]['余料长度'] = num(r['剩余长度']);
  });
  return Object.keys(m).map(k => ({ ...m[k], key: k }));
}
function _handleBarcodeScan(code) {
  const raw = String(code || '').trim();
  if (!raw) return;
  const all = activeSeed()['派工明细'] || [];
  const low = raw.toLowerCase();
  const hits = all.filter(r => {
    const rk = reportKey(r).toLowerCase();
    return rk === low || String(r['原料编号']).toLowerCase() === low || String(r['图号']).toLowerCase() === low
      || String(r['原料编号']).toLowerCase().includes(low) || String(r['图号']).toLowerCase().includes(low);
  });
  if (!hits.length) {
    toast('未找到匹配条码：' + raw);
    return;
  }
  if (!state.scanAutoComplete) {
    state.reportKeyword = raw;
    state.reportPage = 1;
    const kwEl = $('#fKeyword');
    if (kwEl) kwEl.value = raw;
    renderReportTable();
    toast('已定位 ' + hits.length + ' 条匹配刀次');
    return;
  }
  const target = hits.find(r => !state.reports[reportKey(r)]) || hits[0];
  const k = reportKey(target);
  const d = new Date();
  const t = String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
  const meName = (CLOUD.me && CLOUD.me.name) || '';
  const cur = state.reports[k] || {};
  const rec = {
    '实际开始': cur['实际开始'] || t,
    '实际结束': t,
    '完工签字': cur['完工签字'] || meName,
    '异常记录': cur['异常记录'] || '',
    time: nowStr()
  };
  saveReport(k, rec).then(() => {
    renderReportTable();
    renderDashboard();
    toast('扫码报工成功：' + target['原料编号'] + ' 第 ' + target['刀次'] + ' 刀 (' + target['图号'] + ')');
  }).catch(e => toast('扫码报工失败：' + e.message));
}

function renderReport() {
  const devs = [...new Set((activeSeed()['派工明细'] || []).map(r => r['设备']))];
  $('#reportFilters').innerHTML = `<select id="fDevice"><option value="">全部设备</option>${devs.map(d => `<option ${d === state.reportDevice ? 'selected' : ''}>${esc(d)}</option>`).join('')}</select>
    <input type="text" id="fKeyword" placeholder="按原料编号 / 图号筛选" value="${esc(state.reportKeyword)}">
    <input type="text" id="fScanInput" placeholder="扫码枪输入（扫原料号/图号回车）" style="min-width:210px;border-color:var(--accent,#2563eb)">
    <label style="display:inline-flex;align-items:center;gap:4px;font-size:12px;cursor:pointer;white-space:nowrap"><input type="checkbox" id="chkScanAutoDone" ${state.scanAutoComplete ? 'checked' : ''}> 扫码即完工</label>
    <div class="seg-tabs" id="reportViewToggle">
      <button type="button" class="seg-tab ${state.reportView === 'table' ? 'active' : ''}" data-rview="table">表格视图</button>
      <button type="button" class="seg-tab ${state.reportView === 'card' ? 'active' : ''}" data-rview="card">工位卡片</button>
    </div>
    ${cloudAvailable() ? '<button type="button" class="btn" id="btnExportReports">导出报工与余料台账 (.xlsx)</button>' : ''}
    <span class="chip" id="fCount"></span>`;
  $('#fDevice').addEventListener('change', e => { state.reportDevice = e.target.value; state.reportPage = 1; renderReport(); });
  $('#fKeyword').addEventListener('input', e => { state.reportKeyword = e.target.value; state.reportPage = 1; renderReportTable(); });
  const scanInp = $('#fScanInput');
  if (scanInp) {
    scanInp.addEventListener('keydown', e => {
      if (e.key === 'Enter') {
        e.preventDefault();
        const code = scanInp.value;
        scanInp.value = '';
        _handleBarcodeScan(code);
      }
    });
  }
  const chkScan = $('#chkScanAutoDone');
  if (chkScan) chkScan.addEventListener('change', e => { state.scanAutoComplete = !!e.target.checked; });
  document.querySelectorAll('#reportViewToggle [data-rview]').forEach(btn => btn.addEventListener('click', () => {
    state.reportView = btn.dataset.rview;
    renderReport();
  }));
  const btnExpRep = $('#btnExportReports');
  if (btnExpRep) btnExpRep.addEventListener('click', () => {
    window.open(reportsExportUrl(CLOUD.batch), '_blank');
  });
  renderReportTable();
}
function reportRows() {
  const kw = state.reportKeyword.trim().toLowerCase();
  return (activeSeed()['派工明细'] || []).filter(r =>
    (!state.reportDevice || r['设备'] === state.reportDevice) &&
    (!kw || String(r['原料编号']).toLowerCase().includes(kw) || String(r['图号']).toLowerCase().includes(kw)));
}
function _renderReportPager(total, page, pageSize) {
  const tbl = $('#reportTable');
  if (!tbl || !tbl.parentElement || !tbl.parentElement.parentElement) return;
  let pager = $('#reportPager');
  if (!pager) {
    pager = document.createElement('div');
    pager.id = 'reportPager';
    pager.style.cssText = 'display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-top:8px;font-size:12px;color:var(--muted,#64748b)';
    tbl.parentElement.parentElement.appendChild(pager);
  }
  const pages = pageSize > 0 ? Math.max(1, Math.ceil(total / pageSize)) : 1;
  if (total <= 50 && pageSize > 0) {
    pager.style.display = 'none';
    return;
  }
  pager.style.display = 'flex';
  pager.innerHTML = `<span>共 ${total} 条 · 第 ${page} / ${pages} 页</span>
    <span style="display:inline-flex;align-items:center;gap:6px">
      每页 <select id="repPageSize" style="padding:2px 6px;font-size:12px">
        <option value="50" ${pageSize === 50 ? 'selected' : ''}>50</option>
        <option value="100" ${pageSize === 100 ? 'selected' : ''}>100</option>
        <option value="200" ${pageSize === 200 ? 'selected' : ''}>200</option>
        <option value="0" ${pageSize === 0 ? 'selected' : ''}>全部</option>
      </select>
      <button type="button" class="btn" id="repPrev" style="padding:2px 8px;font-size:12px" ${page <= 1 ? 'disabled' : ''}>上一页</button>
      <button type="button" class="btn" id="repNext" style="padding:2px 8px;font-size:12px" ${page >= pages ? 'disabled' : ''}>下一页</button>
    </span>`;
  $('#repPageSize').addEventListener('change', e => { state.reportPageSize = Number(e.target.value); state.reportPage = 1; renderReportTable(); });
  $('#repPrev').addEventListener('click', () => { if (state.reportPage > 1) { state.reportPage--; renderReportTable(); } });
  $('#repNext').addEventListener('click', () => { if (state.reportPage < pages) { state.reportPage++; renderReportTable(); } });
}

function renderReportTable() {
  const rows = reportRows();
  const pageSize = state.reportPageSize;
  const pages = pageSize > 0 ? Math.max(1, Math.ceil(rows.length / pageSize)) : 1;
  if (state.reportPage > pages) state.reportPage = pages;
  const start = pageSize > 0 ? (state.reportPage - 1) * pageSize : 0;
  const pageRows = pageSize > 0 ? rows.slice(start, start + pageSize) : rows;
  $('#fCount').textContent = '显示 ' + pageRows.length + ' / ' + rows.length + ' 刀次';
  $('#reportCount').textContent = '共 ' + rows.length + ' 条，已报工 ' + rows.filter(r => state.reports[reportKey(r)]).length + ' 条';
  const headers = ['设备', '原料编号', '刀次', '图号', '下料长度', '左端', '右端', '朝向', '计划开始', '计划结束', '实际开始', '实际结束', '完工签字', '异常记录', '操作'];
  const body = pageRows.map(r => {
    const k = reportKey(r), cur = state.reports[k] || {};
    const done = !!state.reports[k];
    const inp = (f, v, type) => `<input class="report-input" type="${type || 'text'}" data-key="${esc(k)}" data-field="${f}" value="${esc(v || '')}" placeholder="${f === '异常记录' ? '选填' : ''}">`;
    return `<tr class="${done ? 'done-row' : ''}" data-row="${esc(k)}">
      <td>${esc(r['设备'])}</td><td>${esc(r['原料编号'])}</td><td>${fmt(num(r['刀次']))}</td><td>${esc(r['图号'])}</td>
      <td>${fmt(num(r['下料长度']))}</td><td>${esc(r['左端'])}</td><td>${esc(r['右端'])}</td><td>${esc(r['朝向'])}</td>
      <td>${esc(r['计划开始'])}</td><td>${esc(r['计划结束'])}</td>
      <td>${inp('实际开始', cur['实际开始'], 'time')}</td><td>${inp('实际结束', cur['实际结束'], 'time')}</td>
      <td>${inp('完工签字', cur['完工签字'])}</td>
      <td>${inp('异常记录', cur['异常记录'])}</td>
      <td><button class="btn ${done ? '' : 'btn-primary'}" data-save="${esc(k)}">${done ? '更新' : '报工'}</button></td></tr>`;
  });
  $('#reportTable').innerHTML = `<thead><tr>${headers.map(h => `<th>${esc(h)}</th>`).join('')}</tr></thead><tbody>${body.join('') || '<tr><td colspan="15" class="empty">没有匹配的刀次</td></tr>'}</tbody>`;
  document.querySelectorAll('[data-save]').forEach(b => b.addEventListener('click', () => {
    const k = b.dataset.save, tr = document.querySelector(`tr[data-row="${CSS.escape(k)}"]`);
    const rec = { time: nowStr() };
    tr.querySelectorAll('input.report-input').forEach(i => rec[i.dataset.field] = i.value);
    saveReport(k, rec).then(() => { renderReportTable(); renderDashboard(); toast('报工已保存'); }).catch(e => toast(e.message));
  }));
  renderReportCards(pageRows);
  _renderReportPager(rows.length, state.reportPage, pageSize);
  renderRemnantTable();
}

function renderReportCards(rows) {
  const tbl = $('#reportTable');
  if (!tbl || !tbl.parentElement) return;
  const wrap = tbl.parentElement;
  let host = $('#reportCards');
  if (!host) {
    host = document.createElement('div');
    host.id = 'reportCards';
    host.className = 'report-cards';
    wrap.parentElement.insertBefore(host, wrap.nextSibling);
  }
  const isCard = state.reportView === 'card';
  wrap.style.display = isCard ? 'none' : '';
  host.style.display = isCard ? '' : 'none';
  if (!isCard) return;
  if (!rows.length) {
    host.innerHTML = '<div class="empty">没有匹配的刀次</div>';
    return;
  }
  const groups = new Map();
  rows.forEach(r => {
    const rk = remnantKey(r);
    if (!groups.has(rk)) {
      groups.set(rk, { key: rk, dev: r['设备'], raw: r['原料编号'], d: r['d'], mlen: r['母料长'], remLen: 0, cuts: [] });
    }
    const g = groups.get(rk);
    g.cuts.push(r);
    g.remLen = num(r['剩余长度']);
  });
  const meName = (CLOUD.me && CLOUD.me.name) || '';
  const hhmmNow = () => { const d = new Date(); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); };
  host.innerHTML = Array.from(groups.values()).map(g => {
    const doneCnt = g.cuts.filter(r => !!state.reports[reportKey(r)]).length;
    const remCur = state.remnants[g.key];
    const cutsHtml = g.cuts.map(r => {
      const k = reportKey(r), cur = state.reports[k] || {}, done = !!state.reports[k];
      return `<div class="rc-cut ${done ? 'rc-cut-done' : ''}" data-card-row="${esc(k)}">
        <div class="rc-cut-top">
          <b>第 ${fmt(num(r['刀次']))} 刀 · ${esc(r['图号'])}</b>
          <span>${fmt(num(r['下料长度']))} mm · ${esc(r['左端'])}/${esc(r['右端'])} · ${esc(r['朝向'])}</span>
        </div>
        <div class="rc-cut-plan">计划：${esc(r['计划开始'] || '-')} ~ ${esc(r['计划结束'] || '-')} ${done ? tag('已报工', 'ok') : tag('待报工', 'gray')}</div>
        <div class="rc-inputs">
          <label><span>实际开始</span><input class="report-input" type="time" data-field="实际开始" value="${esc(cur['实际开始'] || '')}"></label>
          <label><span>实际结束</span><input class="report-input" type="time" data-field="实际结束" value="${esc(cur['实际结束'] || '')}"></label>
          <label><span>完工签字</span><input class="report-input" type="text" data-field="完工签字" value="${esc(cur['完工签字'] || '')}" placeholder="姓名"></label>
          <label><span>异常记录</span><input class="report-input" type="text" data-field="异常记录" value="${esc(cur['异常记录'] || '')}" placeholder="选填"></label>
        </div>
        <div class="rc-actions">
          <button class="btn btn-primary" type="button" data-card-quick="${esc(k)}">${done ? '更新完工' : '一键完工'}</button>
          <button class="btn" type="button" data-card-save="${esc(k)}">保存明细</button>
        </div>
      </div>`;
    }).join('');
    return `<div class="rc-card" data-card-rem="${esc(g.key)}">
      <div class="rc-head">
        <div><b>${esc(g.raw)}</b> ${tag(g.dev, 'info')} ${g.d ? tag('NPS ' + g.d + '"', 'gray') : ''}</div>
        <div class="rc-meta">进度 ${doneCnt}/${g.cuts.length} 刀 · 母料 ${fmt(num(g.mlen))} mm</div>
      </div>
      <div class="rc-body">${cutsHtml}</div>
      <div class="rc-remnant">
        <span>余料入库（末刀剩 ${fmt(num(g.remLen))} mm）</span>
        <div class="rc-rem-row">
          <input class="report-input" data-card-rem-val value="${esc(remCur ? remCur['余料入库编号'] : '')}" placeholder="输入余料入库编号">
          <button class="btn ${remCur ? '' : 'btn-primary'}" type="button" data-card-remsave="${esc(g.key)}">${remCur ? '更新余料' : '登记余料'}</button>
        </div>
      </div>
    </div>`;
  }).join('');
  host.querySelectorAll('[data-card-save]').forEach(b => b.addEventListener('click', () => {
    const k = b.dataset.cardSave, box = host.querySelector(`[data-card-row="${CSS.escape(k)}"]`);
    const rec = { time: nowStr() };
    box.querySelectorAll('input.report-input').forEach(i => rec[i.dataset.field] = i.value);
    saveReport(k, rec).then(() => { renderReportTable(); renderDashboard(); toast('报工已保存'); }).catch(e => toast(e.message));
  }));
  host.querySelectorAll('[data-card-quick]').forEach(b => b.addEventListener('click', () => {
    const k = b.dataset.cardQuick, box = host.querySelector(`[data-card-row="${CSS.escape(k)}"]`);
    const rec = { time: nowStr() };
    box.querySelectorAll('input.report-input').forEach(i => rec[i.dataset.field] = i.value);
    const t = hhmmNow();
    if (!rec['实际开始']) rec['实际开始'] = t;
    if (!rec['实际结束']) rec['实际结束'] = t;
    if (!rec['完工签字'] && meName) rec['完工签字'] = meName;
    saveReport(k, rec).then(() => { renderReportTable(); renderDashboard(); toast('已一键完工报工'); }).catch(e => toast(e.message));
  }));
  host.querySelectorAll('[data-card-remsave]').forEach(b => b.addEventListener('click', () => {
    const k = b.dataset.cardRemsave, card = host.querySelector(`[data-card-rem="${CSS.escape(k)}"]`);
    const val = card.querySelector('[data-card-rem-val]').value.trim();
    if (!val) { toast('请填写余料入库编号'); return; }
    const grp = groups.get(k);
    saveRemnant(k, val, grp ? grp.remLen : 0)
      .then(() => { renderReportTable(); renderDashboard(); toast('余料入库编号已登记'); })
      .catch(e => toast(e.message));
  }));
}

/* ---------- 余料入库（每根原料一根余料，编号只有一个） ---------- */
function renderRemnantTable() {
  const kw = state.reportKeyword.trim().toLowerCase();
  let gs = remnantGroups();
  if (state.reportDevice) gs = gs.filter(g => g['设备'] === state.reportDevice);
  if (kw) gs = gs.filter(g => String(g['原料编号']).toLowerCase().includes(kw));
  const done = gs.filter(g => state.remnants[g.key]).length;
  $('#remnantCount').textContent = '共 ' + gs.length + ' 根原料，已登记 ' + done + ' 个余料编号';
  const headers = ['设备', '原料编号', 'd', '母料长', '刀次数', '末刀剩余长度', '余料入库编号', '操作'];
  const body = gs.map(g => {
    const cur = state.remnants[g.key];
    return `<tr class="${cur ? 'done-row' : ''}" data-rem="${esc(g.key)}">
      <td>${esc(g['设备'])}</td><td>${esc(g['原料编号'])}</td><td>${esc(g['d'])}</td>
      <td>${fmt(num(g['母料长']))}</td><td>${g['刀次数']}</td><td>${fmt(num(g['余料长度']))}</td>
      <td><input class="report-input" data-rem-field="余料入库编号" value="${esc(cur ? cur['余料入库编号'] : '')}" placeholder="一根一个编号"></td>
      <td><button class="btn ${cur ? '' : 'btn-primary'}" data-remsave="${esc(g.key)}">${cur ? '更新' : '登记'}</button></td></tr>`;
  });
  $('#remnantTable').innerHTML = `<thead><tr>${headers.map(h => `<th>${esc(h)}</th>`).join('')}</tr></thead><tbody>${body.join('') || '<tr><td colspan="8" class="empty">没有匹配的原料</td></tr>'}</tbody>`;
  document.querySelectorAll('[data-remsave]').forEach(b => b.addEventListener('click', () => {
    const k = b.dataset.remsave, tr = document.querySelector(`tr[data-rem="${CSS.escape(k)}"]`);
    const val = tr.querySelector('[data-rem-field="余料入库编号"]').value.trim();
    if (!val) { toast('请填写余料入库编号'); return; }
    const grp = gs.find(x => x.key === k);
    saveRemnant(k, val, grp ? grp['余料长度'] : 0)
      .then(() => { renderRemnantTable(); renderDashboard(); toast('余料入库编号已登记'); })
      .catch(e => toast(e.message));
  }));
}

/* ---------- 历史记录 ---------- */
function renderHistory() {
  if (cloudAvailable() && Array.isArray(state.cloudEvents) && state.cloudEvents.length) {
    const all = state.cloudEvents.map(e => ({
      title: (e.type || '事件') + (e.operator ? ' · ' + e.operator : ''),
      meta: e.summary || '',
      time: e.created_at || '',
      dot: e.type === '执行' || e.type === '报工' || e.type === '余料登记' ? 'g' : (e.type === '参数' ? 'o' : '')
    }));
    $('#historyList').innerHTML = `<div class="timeline">${all.map(e => `<div class="tl-item"><div class="tl-dot ${e.dot}"></div>
      <div class="tl-body"><div class="tl-title">${esc(e.title)}</div><div class="tl-meta">${esc(e.meta)}</div></div>
      <div class="tl-time">${esc(e.time)}</div></div>`).join('')}</div>`;
    return;
  }
  const runs = [
    { title: 'F502 / J001 全流程批次完成', meta: '列准备 → DIN 核算 → APS 排程 → 工人版派工单；遗传算法 48 代，连续 25 代无改进停止', time: '2026-12-09 12:15', dot: 'g' },
    { title: '工人版派工单规范化命名', meta: 'F502-C-J001管道下料派工单.xlsx 另存，原精简版保留', time: '2026-12-09 16:05', dot: '' },
    { title: '碳钢管下料全流程技能形成', meta: '四个阶段与两份可执行脚本、四份口径文档合并为单一技能', time: '2026-12-09 16:11', dot: '' },
    { title: '切割寸径口径更正', meta: '无齿锯只能直切，BE 端面按 PE 规则计；DIN 合计 620.0', time: '2026-12-09 11:40', dot: 'o' }
  ];
  const evs = Object.keys(state.reports).map(k => {
    const [dev, mat, cut] = k.split('|'), r = state.reports[k];
    return { title: '报工：' + dev + ' / ' + mat + ' 第 ' + cut + ' 刀',
      meta: '实际 ' + (r['实际开始'] || '—') + '~' + (r['实际结束'] || '—') + ' · 签字 ' + (r['完工签字'] || '—') + (r['异常记录'] ? ' · 异常 ' + r['异常记录'] : ''),
      time: r.time, dot: 'g' };
  }).concat(state.imports.map(i => ({ title: '导入：' + i.source, meta: i.file, time: i.time, dot: '' })))
    .concat(Object.keys(state.remnants).map(k => {
      const [dev, mat] = k.split('|'), r = state.remnants[k];
      return { title: '余料入库：' + dev + ' / ' + mat, meta: '余料入库编号 ' + r['余料入库编号'] + '（每根原料一个编号）', time: r.time, dot: 'g' };
    }))
    .concat(load(LS_PARAM_EVENTS, []).map(e => ({ title: '参数变更', meta: e.text, time: e.time, dot: 'o' })));
  const all = evs.concat(runs).sort((a, b) => String(b.time).localeCompare(String(a.time)));
  $('#historyList').innerHTML = `<div class="timeline">${all.map(e => `<div class="tl-item"><div class="tl-dot ${e.dot}"></div>
    <div class="tl-body"><div class="tl-title">${esc(e.title)}</div><div class="tl-meta">${esc(e.meta)}</div></div>
    <div class="tl-time">${esc(e.time)}</div></div>`).join('')}</div>`;
}

/* ---------- 工序管道 ---------- */
function renderPipeline() {
  $('#pipelineList').innerHTML = PIPELINE.map(p => `<div class="pipe-item"><div class="pipe-idx">${p.order}</div>
    <div class="pipe-main"><div class="pipe-title">${esc(p.name)} ${tag(p.engine, 'info')}</div>
      <div class="pipe-desc">${esc(p.desc)}</div>
      <div class="pipe-io">输入：${esc(p.input.join('、'))}　→　输出：${esc(p.output.join('、'))}　·　适用车间：${esc((p.ws || []).map(id => (WORKSHOPS.find(w => w.id === id) || {}).name).join('、'))}</div></div></div>`).join('');
  $('#extensionSpec').innerHTML = `<div class="spec">
    新增后续工序（例如坡口、组对、焊接的 APS 排产）只需在 <code>PIPELINE</code> 注册表中追加一个阶段定义，字段为：
    <code>id</code>、<code>name</code>、<code>engine</code>、<code>order</code>、<code>desc</code>、<code>input</code>、<code>output</code>、<code>deliverables</code>。
    追加后，交付表输出口会自动出现新阶段的分页与交付项，看板与历史记录通过 <code>SEED</code> 数据层取数，无需改动页面结构。<br>
    数据约定：全流程以「列已准备工作簿」为统一中间表；APS 结果以 <code>aps_result.json</code> 结构化序列化；
    派工单的现场签认列是工人报工的数据源，报工记录存浏览器本地存储，键为 <code>${LS_KEY}</code>；
    余料入库编号按原料一根一个，存于 <code>${LS_REMNANT}</code>，取该原料末刀的剩余长度作为余料长度。<br>
    口径约定：P 列 DIN 为预估值仅作参考，产能一律用计算 DIN；顺序号仅作执行排序依据，不是日期时间；
    无齿锯段 BE 按 PE 规则计；新增工序若涉及产能折算，应复用同一套端面规则与最少切割段序口径。<br>
    参数约定：车间管预制中会变动的参数集中放在 <code>PARAM_GROUPS</code> 注册表，分组为设备与产能、班次与人员、交付与目标、解析规则、求解器；
    追加一项参数即可在导入页设置区自动生成控件，配置存于 <code>${LS_PARAMS}</code>；不可改的工艺硬口径列在 <code>LOCKED_RULES</code>，改动需走技能口径更新流程。
  </div>`;
}

/* ---------- 智能排程扩展（可选能力） ----------
   接口：GET /api/calibration、POST /api/nesting/optimize、POST /api/reschedule。
   服务端权限 cut_run；缺 OR-Tools 时套料接口返回 503，重排自动回退默认路径并标注 fallback_reason。 */
function advBatch() { return (typeof CLOUD !== 'undefined' && CLOUD.batch) || 'F502-J001'; }
function advRender(title, lines) {
  const out = $('#advOutput'); if (!out) return;
  out.innerHTML = '<div style="font-weight:600;color:var(--text)">' + esc(title) + '</div>' +
    (lines || []).map(l => '<div>' + esc(l) + '</div>').join('');
}
function advFail(err) {
  const msg = String((err && err.message) || err);
  advRender('执行失败', [msg]);
  toast('执行失败：' + msg);
}
async function advCalibration() {
  if (!cloudAvailable()) { toast('当前为本地演示，需带后端部署'); return; }
  advRender('节拍校准（批次 ' + advBatch() + '）', ['计算中…']);
  try {
    const j = await api('GET', '/calibration?batch=' + encodeURIComponent(advBatch()));
    const lines = (j.devices || []).map(d =>
      d.device + '：理论 8h DIN ' + d.theoretical_8h_din +
      ' · 实测 ' + (d.observed_8h_din == null ? '—' : d.observed_8h_din) +
      '（样本 ' + d.observed_samples + '）· 建议 ' + d.recommended_8h_din +
      ' · 漂移 ' + d.drift_pct + '%');
    advRender('节拍校准（批次 ' + j.batch + '，α=' + j.alpha + '）', lines.length ? lines : ['暂无设备数据']);
    toast('节拍校准完成');
  } catch (e) { advFail(e); }
}
async function advNestingOptimize() {
  if (!cloudAvailable()) { toast('当前为本地演示，需带后端部署'); return; }
  advRender('余料套料优化（批次 ' + advBatch() + '）', ['计算中…']);
  try {
    const j = await api('POST', '/nesting/optimize', { batch: advBatch() });
    if (!j.group_count) {
      advRender('余料套料优化（批次 ' + advBatch() + '）', ['当前批次无可套料段（需提供下料段 segments 才能联合套料）']);
      return;
    }
    advRender('余料套料优化（批次 ' + advBatch() + '）', [
      '分组：' + j.group_count + ' 组 · 状态：' + (j.ok ? '全部最优/可行' : '部分未求解'),
      '需求总长：' + Math.round(j.total_demand_mm) + ' mm',
      '基线新钢：' + Math.round(j.baseline_new_stock_mm) + ' mm → 优化后：' + Math.round(j.optimized_new_stock_mm) + ' mm',
      '节省新钢：' + Math.round(j.new_steel_saved_mm) + ' mm（' + j.new_steel_saving_pct + '%）',
      '使用余料：' + j.used_remnants + ' 根（' + Math.round(j.reused_remnant_mm) + ' mm）· 新料：' + j.new_stock_used + ' 根 · 耗时 ' + j.duration_ms + ' ms'
    ]);
    toast('余料套料优化完成');
  } catch (e) { advFail(e); }
}
function advOpenReschedule() {
  if (!cloudAvailable()) { toast('当前为本地演示，需带后端部署'); return; }
  const mask = $('#excMask');
  if (!mask) { toast('弹窗不可用'); return; }
  $('#excModalTitle').textContent = '异常滚动重排（CP-SAT 精确口径）';
  $('#excModalBody').innerHTML =
    '<div class="exc-form-note">批次「' + esc(advBatch()) + '」· 缺 OR-Tools 或超时会自动回退默认排程</div>' +
    '<label class="full">停机设备（可留空）<input id="rsDevice" placeholder="如 小相贯线切割机"></label>' +
    '<label>停机开始（分钟）<input id="rsStart" type="number" min="0" placeholder="0"></label>' +
    '<label>停机结束（分钟）<input id="rsEnd" type="number" min="0" placeholder="120"></label>' +
    '<label class="full">计划日期（可留空）<input id="rsPlanDate" type="date"></label>' +
    '<label class="full">求解时间上限（秒）<input id="rsLimit" type="number" min="1" max="30" step="1" value="3"></label>' +
    '<div id="rsTip" class="exc-form-note"></div>';
  $('#excModalFoot').innerHTML = '<button class="btn" onclick="EXC.closeModal()">取消</button><button class="btn btn-primary" id="rsGo">开始重排</button>';
  mask.classList.add('active');
  const go = $('#rsGo');
  if (go) go.onclick = async () => {
    const body = { batch: advBatch(), time_limit_sec: Number($('#rsLimit').value) || 3 };
    const dev = ($('#rsDevice').value || '').trim();
    const s = $('#rsStart').value, e = $('#rsEnd').value;
    if (dev && s !== '' && e !== '') body.downtime_windows = [{ device: dev, start: Number(s), end: Number(e) }];
    if ($('#rsPlanDate').value) body.plan_date = $('#rsPlanDate').value;
    go.disabled = true; go.textContent = '求解中…';
    const tip = $('#rsTip'); if (tip) tip.textContent = '正在调用 CP-SAT 滚动重排，请稍候…';
    try {
      const j = await api('POST', '/reschedule', body);
      if (window.EXC && EXC.closeModal) EXC.closeModal();
      advRender('异常滚动重排（批次 ' + (j.batch || body.batch) + '）', [
        '求解状态：' + (j.solver_status || '—') + ' · 口径：' + (j.caliber_used || '—') +
          (j.fallback_reason ? '（回退原因：' + j.fallback_reason + '）' : ''),
        '硬约束：' + (j.constraints_pass ? '全部通过' : '存在冲突') +
          (j.infeasible_reasons && j.infeasible_reasons.length ? ' · ' + j.infeasible_reasons.length + ' 条：' + j.infeasible_reasons.slice(0, 3).join('；') : ''),
        '完工：' + (j.max_finish != null ? j.max_finish : '—') + ' · 天数：' + (j.days_used != null ? j.days_used : '—') +
          ' · 加班：' + (j.overtime_total_min != null ? j.overtime_total_min + ' 分钟' : '—'),
        '原料等待：' + (j.spool_total_wait_min != null ? j.spool_total_wait_min + ' 分钟' : '—') +
          ' · 托盘逾期：' + (j.tray_late_min != null ? j.tray_late_min + ' 分钟' : '—'),
        '明细落库：' + (j.detail_synced ? '已同步' : '未同步') + ' · 耗时：' + (j.duration_ms != null ? j.duration_ms + ' ms' : '—')
      ]);
      toast(j.constraints_pass ? '滚动重排完成：满足全部硬约束' : '滚动重排完成：存在冲突，已输出诊断');
    } catch (err) {
      go.disabled = false; go.textContent = '开始重排';
      const msg = String((err && err.message) || err);
      if (tip) tip.textContent = '重排失败：' + msg;
      advRender('异常滚动重排失败', [msg]);
    }
  };
}
function bindAdvanced() {
  const bind = (sel, fn) => {
    const b = $(sel);
    if (b && !b.dataset.bound) { b.dataset.bound = '1'; b.addEventListener('click', fn); }
  };
  bind('#btnCalib', advCalibration);
  bind('#btnNestOpt', () => switchView('nesting', 'result'));
  bind('#excBtnReschedule', advOpenReschedule);
  bind('#btnShowHistoryView', () => switchView('history'));
  bind('#dashGoKittingLink', () => switchView('nesting', 'kitting'));
}

window.APS_CUTTING_BRIDGE = {
  getWorkshop: () => state.activeWorkshop,
  getBatch: () => (typeof CLOUD !== 'undefined' && CLOUD.batch) || '',
  getBatches: () => (typeof CLOUD !== 'undefined' && CLOUD.batches) || [],
  cloudAvailable: () => typeof cloudAvailable === 'function' && cloudAvailable(),
  syncBatch: (b) => {
    if (typeof setCloudBatch === 'function' && b) setCloudBatch(b);
    if (typeof syncCloudBatch === 'function') return syncCloudBatch(b || (CLOUD && CLOUD.batch));
    return Promise.resolve();
  },
  switchView: (v, sub) => switchView(v, sub),
  deliverablesOf: (b) => (typeof deliverablesOf === 'function' ? deliverablesOf(b || '') : Promise.resolve([])),
  deliverablesZipUrl: (b) => (typeof deliverablesZipUrl === 'function' ? deliverablesZipUrl(b || (CLOUD && CLOUD.batch)) : ''),
  runAllStages: (opts) => (typeof runAllStages === 'function' ? runAllStages(opts || {}) : Promise.reject(new Error('后端未连接'))),
  runStage: (stg, opts) => (typeof runStage === 'function' ? runStage(stg, opts || {}) : Promise.reject(new Error('后端未连接'))),
};

/* ---------- 启动 ---------- */
document.querySelectorAll('.tree-l2[data-owner="cutting"] .nav-item').forEach(n => n.addEventListener('click', () => switchView(n.dataset.view)));
renderAll(); renderCloudBar(); bindAdvanced();
initCloud().then(ok => {
  renderCloudBar();
  if (ok) {
    syncCloudBatch(CLOUD.batch);
    if (CLOUD.authUser && CLOUD.authUser.using_default_password) {
      toast('安全提醒：当前管理员仍在使用默认初始密码，请尽快修改密码');
    }
  }
}).catch(() => {});
