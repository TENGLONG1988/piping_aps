/* ==========================================================================
   Piping APS · 使用帮助（帮助菜单，help.js）
   面向全体登录用户与演示用户开放，无需额外权限门控。
   特性：
     - 实时关键词检索（覆盖分类名、标题、摘要、操作步骤、同义词/关键词与注意事项）
     - 分类快捷筛选与跳转
     - 所有规则与注意事项均与当前代码真实行为严格对齐
   ========================================================================== */
(function () {
  if (window.__apsHelpLoaded) return;
  window.__apsHelpLoaded = true;

  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  const CATEGORIES = [
    { id: 'all', name: '全部' },
    { id: 'quick', name: '快速入门' },
    { id: 'project', name: '项目看板' },
    { id: 'plan', name: '计划与排程' },
    { id: 'exc', name: '异常管理' },
    { id: 'cutting', name: '下料与套料' },
    { id: 'energy', name: '能源管理' },
    { id: 'todo', name: '待办与协作' },
    { id: 'admin', name: '系统与权限' },
    { id: 'io', name: '导入导出' },
    { id: 'faq', name: '常见问题' }
  ];

  const TOPICS = [
    {
      cat: 'quick',
      title: '首页看板：三种管理视角',
      entry: '左侧菜单 → 首页看板',
      jump: { page: 'home', label: '前往首页' },
      summary: '聚合全厂计划、异常与下料批次数据，右上角可切换视角并手动刷新。',
      steps: [
        '在右上角切换「经营总览」「车间调度」「我的工作台」三种视角。',
        '查看顶栏「周周期」标签了解当前统计周期。',
        '点击「刷新」立即拉取最新聚合数据。'
      ],
      keywords: ['首页', '总览', '看板', '经营总览', '车间调度', '我的工作台', '周周期', '刷新']
    },
    {
      cat: 'quick',
      title: '全局快捷跳转与主题切换',
      entry: '顶栏 → 快速跳转 (Ctrl+K / ⌘K) / 主题按钮',
      summary: '通过命令面板快速定位页面或检索原料，支持日间与夜间中控主题切换。',
      steps: [
        '按 Ctrl+K（Mac 按 ⌘K）或点击顶栏检索框，输入页面名、原料编号、托盘号或操作。',
        '用 ↑↓ 选择，Enter 执行，Esc 关闭。',
        '点击顶栏月亮图标可在日间 / 夜间中控主题间切换。'
      ],
      keywords: ['快捷键', 'Ctrl+K', '搜索', '命令面板', '夜间', '日间', '主题', '暗色', '深色']
    },
    {
      cat: 'project',
      title: '项目看板四大视图与数据更新时间戳',
      entry: '左侧菜单 → 项目看板',
      summary: '按项目维度跟踪进度、特征分布、数据异常与管段台账，并展示数据新鲜度。',
      steps: [
        '包含「项目总览」「项目特征」「数据异常」「管段台账」四个子视图。',
        '关注顶部同步条中的两个时间戳：「全量导入更新」与「需求计划导入更新」。',
        '核对数据是否最新时，先看导入更新时间再对照现场报工或外场反馈。'
      ],
      caveat: '若某项目尚未导入对应数据，同步条会自动隐藏（空态折叠不占空间）。需求计划导入与全量台账导入相互独立，请分别核对时间戳。',
      caveatType: 'info',
      keywords: ['项目看板', '项目总览', '项目特征', '数据异常', '管段台账', '时间戳', '全量导入更新', '需求计划导入更新', '数据新鲜度', '更新时间']
    },
    {
      cat: 'project',
      title: '海工项目兼容（F502HULL 专项面板）',
      entry: '项目看板 → 切换到海工/F502HULL 项目',
      summary: '针对海工无托盘或含外场/质检/变更单字段的台账，自动挂载专项分析面板。',
      steps: [
        '「外场吊装与安装全链路进展（海工专项）」展示施工队负荷与分阶段交接/吊装/安装率。',
        '「质检报验、试压与放行报告闭环」展示报验签发闭环率与实际试压压力档位分布 (bar)。',
        '「设计变更 (DCR) 与管段版本追踪」列出影响管段最多的 Top 10 变更单号，点击可穿透明细。',
        '在「项目特征」中补充「海工专项特征画像」（施工队 / 试压压力 / 高频 DCR）。'
      ],
      caveat: '海工专项面板仅在数据包含对应字段时自动出现；点击变更单号或施工队穿透台账时，请注意顶栏激活的筛选标签。',
      caveatType: 'info',
      keywords: ['F502HULL', '海工', '外场', '吊装', '安装', '施工队', '试压', 'DCR', '设计变更', '质检', '报验', '分段聚合']
    },
    {
      cat: 'project',
      title: '管段台账下钻筛选保留规则',
      entry: '项目看板 → 管段台账（从托盘聚合 / 分段聚合点击未完成工序）',
      summary: '从聚合表下钻到管段明细时，系统会自动保留当前筛选条件，避免数据范围突跳。',
      steps: [
        '在「托盘聚合」或海工「分段聚合」点击未完成工序数量即可下钻到明细。',
        '下钻时会继续保留当前的区域、班组、材质、口径、在制超时、不制作与搜索关键词等筛选条件。',
        '海工项目从「分段聚合」下钻时，会自动带上分段 (block) 筛选标签，可点击标签右侧「✕」清除。'
      ],
      caveat: '下钻后若看到条数偏少，请先检查是否叠加了区域、班组或「分段筛选」等条件，按需点「✕」或重置筛选。',
      caveatType: 'info',
      keywords: ['下钻', '筛选', '托盘聚合', '分段聚合', 'block', '保留筛选', '区域', '班组', '材质', '口径', '不制作']
    },
    {
      cat: 'plan',
      title: '计划管理：看板、日计划与周计划',
      entry: '左侧菜单 → 计划管理',
      jump: { page: 'plan', label: '前往计划管理' },
      summary: '集中维护日计划与周计划，按权限控制新增、导入、完成与删除。',
      steps: [
        '「计划看板」汇总当前计划达成与分布情况。',
        '「日计划明细」查看和更新单条日计划进度、负责人与实际完成日期。',
        '「周计划明细」支持勾选及表头全选（覆盖当前筛选全部结果），有删除权限者可通过「删除所选」批量删除。'
      ],
      caveat: '编辑/导入/完成需 plan_edit 权限，删除日/周计划需 plan_delete 权限；无权限时按钮会自动隐藏或置灰。',
      caveatType: 'info',
      keywords: ['计划管理', '计划看板', '日计划明细', '周计划明细', 'plan_edit', 'plan_delete', '批量删除']
    },
    {
      cat: 'plan',
      title: '配料与组对计划（前道精排 + 后道顺流推演）',
      entry: '计划管理 → 配料与组对计划',
      summary: '前道（下料→配料→组对）排到班组/工位组日负荷；后道按工艺节拍自动顺流推演。',
      steps: [
        '先在排程输入设置中核对班组产能、日历例外与准入策略。',
        '点击「一键生成计划」，系统自动读取双条件准入管段与车间日历，生成配料波次与组对班组日负荷热力图。',
        '微调计划后，后道「焊接 → NDT 次日 14:00 闸门 → 试压 → 放行交接」日期会自动联动重算。',
        '可在滞留预警区调整「组对未焊≥N 天」等阈值查看在制积压风险。'
      ],
      caveat: 'NDT 闸门按「当晚 NDT / 次日 14:00」规则推演；组对计划只排到班组/工位组，不锁死具体工人或胎架。',
      caveatType: 'info',
      keywords: ['配料与组对计划', '排产', '排程', 'NDT', '14:00', '次日14:00', '组对', '配料波次', '焊接', '试压', '放行交接', '滞留预警', '双条件准入', '工艺流程']
    },
    {
      cat: 'plan',
      title: '排程输入设置中心',
      entry: '计划排布 / 侧边栏 → 排程输入设置',
      summary: '统一配置排产准入、全局优化策略、工厂日历与各工序产能参数。',
      steps: [
        '「排产准入与全局优化策略」：配料与组对排程引擎共用一套规则。',
        '「工厂日历与停机/加班例外」：默认工作日 8h，在此登记停机或加班例外。',
        '「下料工序参数」与「项目需求数据源」分别与「下料作业」「项目看板」自动同步。'
      ],
      caveat: '修改排程参数或日历例外后，需回到「配料与组对计划」重新点击「一键生成计划」才会按新规则重算。',
      caveatType: 'info',
      keywords: ['排程输入设置', '工厂日历', '加班', '停机', '准入', '优化策略', '产能', '工作日', '8h']
    },
    {
      cat: 'exc',
      title: '异常管理：看板、登记、修改与关闭',
      entry: '左侧菜单 → 异常管理（异常看板 / 异常明细）',
      jump: { page: 'exception', label: '前往异常管理' },
      summary: '跟踪现场生产阻塞，支持单条登记、表格检索、关闭及批量导入。',
      steps: [
        '「异常看板」按项目与分类统计未闭环问题，点击可下钻到「异常明细」。',
        '修改他人异常受归属保护：仅记录的「主管 (solver)」或「提出人 (raiser)」本人（或管理员）可修改。',
        '关闭异常时，已存在实际关闭日期的历史记录会被跳过，不会被新日期覆盖。'
      ],
      caveat: '非管理员修改或删除前，系统会校验账号「姓名」是否与记录中的「主管」或「提出人」一致；若账号未填姓名，请联系管理员补全。',
      caveatType: 'info',
      keywords: ['异常管理', '异常看板', '异常明细', '登记异常', '关闭异常', '主管', '提出人', 'solver', 'raiser', '归属']
    },
    {
      cat: 'exc',
      title: '异常删除规则（权限位 + 归属双校验）',
      entry: '异常管理 → 异常明细 → 删除',
      summary: '删除异常同时受权限位与记录归属双重保护，防止误删他人记录。',
      steps: [
        '第一步（权限位）：账号必须具备异常删除权限（delete）；无此权限时按钮置灰锁定，接口返回 403。',
        '第二步（归属校验）：非管理员删除时，所选的每一条记录都必须满足「主管 = 本人姓名」或「提出人 = 本人姓名」。',
        '若批量选择中混入他人记录，整批删除会被拦截并提示具体冲突的「主管」「提出人」。'
      ],
      caveat: '务必注意：即使拥有 delete 权限，非管理员也不能删除主管和提出人都不是本人的记录；若账号未填写姓名，系统也会拒绝删除以防越权。',
      caveatType: 'danger',
      keywords: ['删除异常', 'delete', '权限', '403', '误删', '主管', '提出人', 'raiser', 'solver', '归属校验', '无权删除']
    },
    {
      cat: 'exc',
      title: '异常与计划的单向同步（阻塞解耦规则）',
      entry: '异常管理 ↔ 计划管理',
      summary: '异常新增/变更可按定位键同步计划明细的相关异常字段，但二者完工状态严格单向解耦。',
      steps: [
        '新增或更新异常时，系统按定位键（管段号 + 主管）同步更新计划明细的异常大类、小类与描述等列。',
        '异常关闭、改期、重导或回退仅表示「阻塞解除」。',
        '计划明细的「实际完成日期 (actual_date)」必须由计划侧真实完工操作维护。'
      ],
      caveat: '重要：异常关闭 / 改期 / 重导 / 回退绝不会自动覆写计划明细的 actual_date（实际完成日期），避免“问题解除”被误标为“管段已完工”。',
      caveatType: 'danger',
      keywords: ['单向同步', '单向解耦', 'actual_date', '实际完成日期', '异常关闭', '计划明细', '定位键', '阻塞解除', '同步']
    },
    {
      cat: 'cutting',
      title: '下料作业与下料段套料工作台',
      entry: '左侧菜单 → 下料作业',
      jump: { page: 'cutting', label: '前往下料作业' },
      summary: '覆盖从原始表导入、套料优化、交付表输出到工人报工与历史记录的全流程。',
      steps: [
        '工作台：「看板」「原始表导入」「交付表输出」「下料段套料工作台」。',
        '套料模板：支持在套料工作台直接下载标准《1、下料段模板.xlsx》与《2、原材料模板.xlsx》（兼容原有通用导入模板与不定尺母料模板）。',
        '执行：「工人报工」（支持余料入库编号登记）、「历史记录」。',
        '扩展：「工序管道」查看工序流转结构。'
      ],
      caveat: '云端部署时，新建批次、上传导入、触发阶段计算需后端在线且账号具备相应权限（cut_params / cut_import / cut_run / cut_report）。',
      caveatType: 'info',
      keywords: ['下料作业', '套料工作台', 'nesting', '原始表导入', '交付表输出', '工人报工', '余料', '历史记录', '工序管道', '批次', '下料段模板', '原材料模板', '坡口形式', '优先顺序']
    },
    {
      cat: 'energy',
      title: '能源管理',
      entry: '左侧菜单 → 能源管理（位于「设置」上方）',
      jump: { page: 'energy', label: '前往能源管理' },
      summary: '按需挂载的车间能源台账与统计分析模块。',
      steps: [
        '从左侧菜单进入「能源管理」查看能耗台账与统计视图。',
        '如需录入或导出，请先确认已登录且具备相应权限。'
      ],
      keywords: ['能源管理', '能耗', '台账', '电力', '燃气', '水电']
    },
    {
      cat: 'todo',
      title: '我的待办与批量处理',
      entry: '左侧菜单 → 我的待办',
      jump: { page: 'todo', label: '前往我的待办' },
      summary: '按「工程师」姓名自动汇总当前用户名下未完成的异常与计划事项。',
      steps: [
        '截止日期、进展、备注可直接在表格单元格中修改。',
        '勾选多条记录后，可填写「完成日期」并点击「批量完成」，或点「批量编辑…」。',
        '顶栏右侧待办角标会随切换页面自动刷新。'
      ],
      caveat: '批量完成/编辑同样受异常与计划各自权限位约束；若待办列表为空，请核对账号姓名是否与台账中的工程师/主管姓名完全一致。',
      caveatType: 'info',
      keywords: ['我的待办', '待办', '批量完成', '批量编辑', '角标', '工程师', '截止日期', '进展']
    },
    {
      cat: 'admin',
      title: '系统管理 / 设置与权限管理',
      entry: '左侧菜单 → 设置（系统管理 / 设置）',
      jump: { page: 'rules', label: '前往设置' },
      summary: '集中维护业务规则、车间大屏花名册、用户审批与细粒度权限。',
      steps: [
        '「业务配置」：维护项目号（含海工/商船类型）与异常分类规范，计划管理与异常管理共用。',
        '「车间与班长」（管理员可见）：维护车间大屏花名册（以项目号+工程师为定位键）与电视大屏安全 Token。',
        '「用户与权限」（管理员可见）：审批注册账号（批准/拒绝）、调整角色预设，点「权限」按全站权限类目逐项授权。'
      ],
      caveat: '普通用户仅可见「业务配置」页签；「车间与班长」与「用户与权限」仅对管理员显示。',
      caveatType: 'info',
      keywords: ['系统管理', '设置', '业务配置', '车间与班长', '用户与权限', '角色', '审批', '权限', '海工', '商船', '花名册']
    },
    {
      cat: 'admin',
      title: '电视大屏安全 Token（优先级与入口 URL）',
      entry: '系统管理 / 设置 → 车间与班长 → 电视大屏安全 Token',
      summary: '管理车间只读电视大屏 (/tv.html) 的访问口令，支持网页端一键轮换或自定义。',
      steps: [
        '管理员进入「设置 → 车间与班长」，在「车间大屏花名册」上方找到「电视大屏安全 Token」卡片。',
        '点击「生成/轮换」随机生成新口令，或输入自定义 Token 保存，页面会显示完整入口 URL（格式：<站点域名>/tv.html?token=… 或系统返回路径）。',
        '更新 Token 后，请立即同步更新车间电视大屏的浏览器书签。'
      ],
      caveat: '优先级规则：网页端设置的 Token 优先于环境变量 APS_TV_TOKEN。轮换或覆盖保存后，旧链接立即失效；若清除网页端设置且服务端配置了 APS_TV_TOKEN，将自动回退到环境变量口令。',
      caveatType: 'danger',
      keywords: ['电视大屏', 'TV', 'tv.html', 'Token', '口令', 'APS_TV_TOKEN', '轮换', '优先级', '车间与班长', '安全', '大屏链接', '书签']
    },
    {
      cat: 'io',
      title: '导入导出安全机制与重导保护',
      entry: '各模块「原始表导入」「导入」「导出」按钮',
      summary: '所有写请求自动携带 CSRF 防护头，导出再导入具备差异比对保护。',
      steps: [
        '写请求（POST/PUT/DELETE 等）由前端统一注入 X-APS-Client: 1 请求头，防止跨站伪造请求。',
        '异常全表导出后再导入时，系统会自动比对字段差异，智能跳过他人未改动行，减少权限冲突。',
        '导出文件与交付表打包下载均走受控后端接口。'
      ],
      caveat: '导入前请核对表头与模板一致；上传成功后请检查页面反馈的新增/更新/跳过条数，避免重复导入错误批次。',
      caveatType: 'info',
      keywords: ['导入', '导出', '重导', 'X-APS-Client', 'CSRF', '差异比对', '交付表', '模板', '批量上传']
    },
    {
      cat: 'faq',
      title: '提示「请登录或注册后查看」（401 鉴权拦截）',
      entry: '任意页面顶栏 / 居中引导卡片',
      summary: '当服务端开启读访问保护 (APS_REQUIRE_AUTH_READ=1) 时，未登录请求会返回 401。',
      steps: [
        '看到「请登录或注册后查看」卡片时，说明后端运行正常，仅因当前未登录被自动拦截。',
        '直接点击卡片内的登录 / 注册按钮完成身份认证，成功后页面会自动清除门禁并恢复加载。',
        '若电视大屏 (tv.html) 提示未授权 (401)，请向管理员索取最新的带口令入口链接。'
      ],
      caveat: '请勿把 401 登录提示误判为「服务器宕机/未连接后端」；真正断网或后端未启动时才会提示连接失败。',
      caveatType: 'info',
      keywords: ['401', '未登录', '请先登录', 'APS_REQUIRE_AUTH_READ', '未连接后端', '未授权', '登录', '注册', '断网', '离线']
    },
    {
      cat: 'faq',
      title: '按钮置灰 / 看不到 / 提示无权限怎么办？',
      entry: '全站操作按钮',
      summary: '系统按角色与单项权限位自动控制功能可见性与可点击状态。',
      steps: [
        '将鼠标悬停在置灰按钮上，可查看缺少的具体权限名称。',
        '检查顶部用户名旁显示的角色；如需开通某项操作，联系管理员在「设置 → 用户与权限」中按类目勾选授权。',
        '若处于「本地演示」状态（未连接后端），批次新建、云端导入与周计划删除等能力会被禁用。'
      ],
      keywords: ['置灰', '禁用', '无权限', 'perm', '看不到', '隐藏', '本地演示', '角色', '授权']
    },
    {
      cat: 'faq',
      title: '如何确认数据是不是最新的？',
      entry: '各看板顶部时间戳 / 刷新按钮',
      summary: '不同模块的数据源独立更新，排错时请按对应更新时间核对。',
      steps: [
        '项目看板：看顶部同步条的「全量导入更新」和「需求计划导入更新」。',
        '首页看板：点击右上角「刷新」重新拉取全厂聚合数据。',
        '排程结果：在「排程输入设置」修改参数后，必须回到「配料与组对计划」重新点「一键生成计划」。'
      ],
      keywords: ['数据最新', '新鲜度', '没更新', '缓存', '刷新', '导入时间', '不准确', '不同步']
    }
  ];

  const ST = {
    cat: 'all',
    q: ''
  };

  function normText(s) {
    return String(s == null ? '' : s).toLowerCase();
  }

  function highlight(text, q) {
    const raw = String(text == null ? '' : text);
    if (!q) return esc(raw);
    const ql = q.trim();
    if (!ql) return esc(raw);
    const escaped = ql.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp('(' + escaped + ')', 'gi');
    return esc(raw).replace(re, '<mark class="help-mark">$1</mark>');
  }

  function topicMatches(t, cat, ql) {
    if (cat && cat !== 'all' && t.cat !== cat) return false;
    if (!ql) return true;
    const catObj = CATEGORIES.find(c => c.id === t.cat);
    const catName = catObj ? catObj.name : '';
    const hay = [
      catName,
      t.title,
      t.entry || '',
      t.summary || '',
      (t.steps || []).join(' '),
      t.caveat || '',
      (t.keywords || []).join(' ')
    ].join(' ').toLowerCase();
    return ql.split(/\s+/).filter(Boolean).every(tok => hay.indexOf(tok) !== -1);
  }

  function countForCat(catId, ql) {
    let n = 0;
    for (let i = 0; i < TOPICS.length; i++) {
      if (topicMatches(TOPICS[i], catId, ql)) n++;
    }
    return n;
  }

  function renderChips() {
    const wrap = $('helpChips');
    if (!wrap) return;
    const ql = normText(ST.q).trim();
    wrap.innerHTML = CATEGORIES.map(c => {
      const cnt = countForCat(c.id, ql);
      const active = ST.cat === c.id ? ' active' : '';
      return '<button type="button" class="help-chip' + active + '" data-help-cat="' + esc(c.id) + '">' +
        esc(c.name) + '<span class="help-chip-count">' + cnt + '</span></button>';
    }).join('');
    wrap.querySelectorAll('[data-help-cat]').forEach(btn => {
      btn.addEventListener('click', () => {
        ST.cat = btn.dataset.helpCat || 'all';
        render();
      });
    });
  }

  function render() {
    const body = $('helpBody');
    const stat = $('helpMatchStat');
    const clearBtn = $('helpSearchClear');
    if (!body) return;

    const rawQ = String(ST.q || '');
    const ql = normText(rawQ).trim();
    if (clearBtn) clearBtn.classList.toggle('visible', rawQ.length > 0);

    renderChips();

    const matched = TOPICS.filter(t => topicMatches(t, ST.cat, ql));
    if (stat) {
      if (ql || ST.cat !== 'all') {
        const catSet = new Set(matched.map(t => t.cat));
        stat.textContent = '命中 ' + matched.length + ' 条 · ' + catSet.size + ' 个分类';
      } else {
        stat.textContent = '共 ' + TOPICS.length + ' 条帮助 · ' + (CATEGORIES.length - 1) + ' 个分类';
      }
    }

    if (!matched.length) {
      body.innerHTML =
        '<div class="help-empty">' +
          '<div class="help-empty-title">未找到匹配的帮助条目</div>' +
          '<div>试试更短的关键词（如：<code>NDT</code>、<code>删除</code>、<code>Token</code>、<code>401</code>、<code>F502</code>）或切换为「全部」分类。</div>' +
          '<button type="button" class="btn" id="helpEmptyReset">清空筛选与检索</button>' +
        '</div>';
      const rb = $('helpEmptyReset');
      if (rb) {
        rb.addEventListener('click', () => {
          ST.q = '';
          ST.cat = 'all';
          const inp = $('helpSearchInput');
          if (inp) { inp.value = ''; inp.focus(); }
          render();
        });
      }
      return;
    }

    const byCat = {};
    matched.forEach(t => {
      if (!byCat[t.cat]) byCat[t.cat] = [];
      byCat[t.cat].push(t);
    });

    const orderedCats = CATEGORIES.filter(c => c.id !== 'all' && byCat[c.id] && byCat[c.id].length);
    body.innerHTML = orderedCats.map(c => {
      const items = byCat[c.id];
      const cards = items.map(t => {
        const jumpHtml = t.jump
          ? '<button type="button" class="help-jump-btn" data-help-jump="' + esc(t.jump.page) + '">' + esc(t.jump.label) + ' →</button>'
          : '';
        const entryHtml = t.entry
          ? '<div class="help-card-entry">入口：<code>' + highlight(t.entry, rawQ.trim()) + '</code></div>'
          : '';
        const stepsHtml = (t.steps && t.steps.length)
          ? '<ul class="help-steps">' + t.steps.map(s => '<li>' + highlight(s, rawQ.trim()) + '</li>').join('') + '</ul>'
          : '';
        const caveatCls = t.caveatType ? (' ' + t.caveatType) : '';
        const caveatHtml = t.caveat
          ? '<div class="help-caveat' + caveatCls + '"><strong>注意事项：</strong>' + highlight(t.caveat, rawQ.trim()) + '</div>'
          : '';
        return '<article class="help-card">' +
          '<div class="help-card-head"><h3 class="help-card-title">' + highlight(t.title, rawQ.trim()) + '</h3>' + jumpHtml + '</div>' +
          entryHtml +
          '<p class="help-card-summary">' + highlight(t.summary, rawQ.trim()) + '</p>' +
          stepsHtml +
          caveatHtml +
        '</article>';
      }).join('');
      return '<section class="help-group" data-help-group="' + esc(c.id) + '">' +
        '<div class="help-group-head">' +
          '<h2 class="help-group-title">' + esc(c.name) + '<span class="help-group-badge">' + items.length + '</span></h2>' +
        '</div>' +
        '<div class="help-grid">' + cards + '</div>' +
      '</section>';
    }).join('');

    body.querySelectorAll('[data-help-jump]').forEach(btn => {
      btn.addEventListener('click', () => {
        const pg = btn.dataset.helpJump;
        if (!pg) return;
        if (window.EXC && typeof window.EXC.switchPage === 'function') {
          window.EXC.switchPage(pg);
        }
      });
    });
  }

  function makeNavItemHtml() {
    return '<div class="tree-l1" data-page="help">' +
      '<span class="ni"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">' +
        '<circle cx="12" cy="12" r="9"/>' +
        '<path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3"/>' +
        '<line x1="12" y1="17" x2="12.01" y2="17"/>' +
      '</svg></span>' +
      '<span>帮助</span>' +
    '</div>';
  }

  function bindNavEl(el) {
    if (!el || el._helpBound) return;
    el._helpBound = true;
    el.addEventListener('click', () => {
      if (window.EXC && typeof window.EXC.switchPage === 'function') {
        window.EXC.switchPage('help');
      }
    });
  }

  function injectNavIntoSidebars() {
    const html = makeNavItemHtml();
    document.querySelectorAll('.side-tree').forEach(nav => {
      if (nav.querySelector('.tree-l1[data-page="help"]')) {
        bindNavEl(nav.querySelector('.tree-l1[data-page="help"]'));
        return;
      }
      const permsEl = nav.querySelector('.tree-l1[data-page="perms"]');
      const todoEl = nav.querySelector('.tree-l1[data-page="todo"]');
      if (permsEl) {
        permsEl.insertAdjacentHTML('beforebegin', html);
      } else if (todoEl) {
        todoEl.insertAdjacentHTML('afterend', html);
      } else {
        nav.insertAdjacentHTML('beforeend', html);
      }
      bindNavEl(nav.querySelector('.tree-l1[data-page="help"]'));
    });
  }

  function mountDom() {
    injectNavIntoSidebars();
    if ($('app-help')) return;

    const homeSidebar = document.querySelector('#app-home .sidebar');
    if (!homeSidebar) return;

    const sbClone = homeSidebar.cloneNode(true);
    const footEl = sbClone.querySelector('#homeFootBatch');
    if (footEl) {
      footEl.id = 'helpFootBatch';
      footEl.textContent = '使用指南';
    }
    sbClone.querySelectorAll('.tree-l1').forEach(x => {
      x.classList.toggle('active', x.dataset.page === 'help');
    });
    sbClone.querySelectorAll('.tree-l2').forEach(x => x.classList.remove('active'));
    sbClone.querySelectorAll('.nav-item').forEach(x => x.classList.remove('active'));

    // 绑定克隆侧边栏内的一级与二级导航跳转
    sbClone.querySelectorAll('.tree-l1').forEach(a => {
      a.addEventListener('click', () => {
        const pg = a.dataset.page;
        if (!pg) return;
        if (window.EXC && typeof window.EXC.switchPage === 'function') {
          window.EXC.switchPage(pg);
        }
      });
    });
    sbClone.querySelectorAll('[data-plan-view]').forEach(n => {
      n.addEventListener('click', () => {
        if (window.EXC) window.EXC.switchPage('plan');
        if (window.PLAN && window.PLAN.switchView) window.PLAN.switchView(n.dataset.planView);
      });
    });
    sbClone.querySelectorAll('[data-exc-view]').forEach(n => {
      n.addEventListener('click', () => {
        if (window.EXC) {
          window.EXC.switchPage('exception');
          if (window.EXC.switchExcView) window.EXC.switchExcView(n.dataset.excView);
        }
      });
    });
    sbClone.querySelectorAll('[data-view]').forEach(n => {
      n.addEventListener('click', () => {
        if (window.EXC) window.EXC.switchPage('cutting');
        if (typeof window.switchView === 'function') window.switchView(n.dataset.view);
      });
    });

    const appDiv = document.createElement('div');
    appDiv.className = 'app';
    appDiv.id = 'app-help';
    appDiv.appendChild(sbClone);

    const main = document.createElement('main');
    main.className = 'main';
    main.innerHTML =
      '<header class="topbar help-topbar">' +
        '<div>' +
          '<div class="crumb">工作台 / 使用帮助</div>' +
          '<h1>使用帮助</h1>' +
        '</div>' +
        '<div class="help-topbar-right">' +
          '<span class="help-match-stat" id="helpMatchStat">共 ' + TOPICS.length + ' 条帮助</span>' +
        '</div>' +
      '</header>' +
      '<section class="view active help-view" id="help-view-main">' +
        '<div class="help-toolbar">' +
          '<div class="help-search-row">' +
            '<div class="help-search-box">' +
              '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>' +
              '<input type="search" class="help-search-input" id="helpSearchInput" placeholder="搜索功能、规则或报错（如：删除异常、Token、NDT、401、F502HULL）…" autocomplete="off" aria-label="搜索使用帮助">' +
              '<button type="button" class="help-search-clear" id="helpSearchClear" title="清空搜索" aria-label="清空搜索">×</button>' +
            '</div>' +
          '</div>' +
          '<div class="help-chips" id="helpChips" role="tablist" aria-label="帮助分类筛选"></div>' +
        '</div>' +
        '<div id="helpBody"></div>' +
      '</section>';
    appDiv.appendChild(main);

    const anchor = $('app-todo') || $('app-rules') || document.body.lastElementChild;
    if (anchor && anchor.parentNode) {
      anchor.parentNode.insertBefore(appDiv, anchor.nextSibling);
    } else {
      document.body.appendChild(appDiv);
    }

    const inp = $('helpSearchInput');
    const clearBtn = $('helpSearchClear');
    if (inp) {
      inp.addEventListener('input', () => {
        ST.q = inp.value || '';
        render();
      });
      inp.addEventListener('keydown', e => {
        if (e.key === 'Escape' && inp.value) {
          e.preventDefault();
          inp.value = '';
          ST.q = '';
          render();
        }
      });
    }
    if (clearBtn) {
      clearBtn.addEventListener('click', () => {
        ST.q = '';
        if (inp) { inp.value = ''; inp.focus(); }
        render();
      });
    }

    render();
  }

  function wireSwitchPage() {
    if (!window.EXC || typeof window.EXC.switchPage !== 'function') return false;
    if (window.EXC.switchPage._helpWrapped) return true;
    const orig = window.EXC.switchPage;
    const wrapped = function (page) {
      orig(page);
      injectNavIntoSidebars();
      const el = $('app-help');
      if (el) el.classList.toggle('active', page === 'help');
      if (page === 'help') {
        render();
        const inp = $('helpSearchInput');
        if (inp) setTimeout(() => { try { inp.focus(); } catch (_) {} }, 30);
      }
    };
    wrapped._helpWrapped = true;
    window.EXC.switchPage = wrapped;
    return true;
  }

  function boot() {
    mountDom();
    if (!wireSwitchPage()) {
      let tries = 0;
      const timer = setInterval(() => {
        tries++;
        injectNavIntoSidebars();
        if (wireSwitchPage() || tries > 40) clearInterval(timer);
      }, 150);
    }
    // 兼容后续按需挂载模块（如项目看板 / 能源管理）克隆侧边栏后自动补齐入口
    setTimeout(injectNavIntoSidebars, 800);
    setTimeout(injectNavIntoSidebars, 2000);
  }

  window.APS_HELP = {
    open: function (query, cat) {
      if (typeof query === 'string') {
        ST.q = query;
        const inp = $('helpSearchInput');
        if (inp) inp.value = query;
      }
      if (typeof cat === 'string') ST.cat = cat;
      if (window.EXC && typeof window.EXC.switchPage === 'function') {
        window.EXC.switchPage('help');
      } else {
        render();
      }
    },
    categories: CATEGORIES,
    topics: TOPICS
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
