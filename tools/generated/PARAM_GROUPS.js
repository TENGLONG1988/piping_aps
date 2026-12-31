const PARAM_GROUPS = [
  {
    id: "cutting_devices", title: "下料设备与工艺", cloudUnified: true,
    desc: "单源维护每台下料设备的管径范围、切缝/修口/夹持/回库阈值与台数/DIN产能/换装时间"
  },
  {
    id: "surface_priority", title: "优先级与表面处理", cloudUnified: true,
    desc: "3 级内表面处理 + 成品管（穿舱件）T1 优先级与防混套规则"
  },
  {
    id: "kitting_config", title: "配料定额与载具", cloudUnified: true,
    desc: "单源管理配料口径分级、大/中/小管标准工时、实体铁托盘/料架/大管地面位台账与配料区班组"
  },
  {
    id: "shift", title: "班次与定员", desc: "随排班制度、加班政策与人员到岗变动",
    params: [
      { key: "shift_hours", label: "每班时长", def: 8, unit: "小时", type: "num", min: 1, max: 24 },
      { key: "shift_overtime", label: "可加班时长", def: 3, unit: "小时", type: "num", min: 0, max: 12 },
      { key: "crew_total", label: "人员总定员", def: 7, unit: "人", type: "int", min: 1, max: 100 },
      { key: "time_granularity", label: "时间粒度", def: 1, unit: "分钟", type: "int", min: 1, max: 60 }
    ]
  },
  {
    id: "target", title: "交付与目标", desc: "随托盘齐套要求、交期权重与优化偏好变动",
    params: [
      { key: "kit_window_h", label: "成品管段齐套窗口", def: 8, unit: "小时", type: "num", min: 1, max: 72, note: "硬约束 C7" },
      { key: "weight_formula", label: "托盘权重公式", def: "K-r_p+1", unit: "", type: "select", options: ["K-r_p+1", "需求计划权重列", "全部等权 1"], note: "w_p=K-r_p+1 为当前口径" },
      { key: "early_kit", label: "启用提前齐套收益", def: false, unit: "", type: "bool", note: "仅当提前齐套有场地/WIP 收益时启用，且不得使 G1-G3 变差" },
      { key: "seq_follow_scope", label: "顺序号遵循率适用范围", def: "同设备/同托盘/同交期组内", unit: "", type: "select", options: ["同设备/同托盘/同交期组内", "全局", "不启用"], note: "原表顺序号列仅作执行稳定性排序依据" },
      { key: "gantt_granularity", label: "甘特图刻度", def: 15, unit: "分钟", type: "int", min: 1, max: 120 }
    ]
  },
  {
    id: "parse", title: "解析与求解", desc: "随项目文件结构、图号编码与求解收敛要求变动",
    params: [
      { key: "sheet_cutting", label: "切割计划子表名", def: "切割计划", unit: "", type: "text" },
      { key: "sheet_tray", label: "托盘需求计划子表名", def: "Sheet1", unit: "", type: "text" },
      { key: "header_row", label: "表头行", def: 3, unit: "行", type: "int", min: 1, max: 20 },
      { key: "data_row", label: "数据起始行", def: 4, unit: "行", type: "int", min: 2, max: 50 },
      { key: "tray_prefix_len", label: "托盘号取图号前几位", def: 4, unit: "位", type: "int", min: 1, max: 20 },
      { key: "spool_separator", label: "成品管段号分隔符", def: "-", unit: "", type: "text" },
      { key: "spool_segment", label: "成品管段号取第几段前", def: 2, unit: "段", type: "int", min: 1, max: 10, note: "取第二个分隔符之前的字符" },
      { key: "nps_fraction", label: "NPS 支持分数形式", def: true, unit: "", type: "bool", note: "NPS 3/4→0.75、NPS 1 1/2→1.5" },
      { key: "excel_epoch", label: "Excel 序列号基准", def: "1899-12-30", unit: "", type: "text" },
      { key: "tray_rank", label: "托盘排名依据", def: "需求日期升序", unit: "", type: "select", options: ["需求日期升序", "需求计划自带排名列", "按托盘号升序"] },
      { key: "ga_generations", label: "遗传算法最大代数", def: 200, unit: "代", type: "int", min: 10, max: 5000 },
      { key: "ga_patience", label: "连续无改进停止代数", def: 25, unit: "代", type: "int", min: 1, max: 500 },
      { key: "ga_population", label: "种群规模", def: 100, unit: "", type: "int", min: 10, max: 2000 },
      { key: "solver_engine", label: "求解引擎", def: "遗传算法", unit: "", type: "select", options: ["遗传算法", "局部搜索", "规则法"] }
    ]
  }
];
