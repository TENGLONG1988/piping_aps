const DEVICE_FIELDS = [
  { key: "count", label: "台数", def: 1, unit: "台", type: "int", min: 0, max: 20 },
  { key: "dmin", label: "适配 d 下限", def: 0, unit: "吋", type: "num", min: 0, max: 200 },
  { key: "dmax", label: "适配 d 上限", def: 200, unit: "吋", type: "num", min: 0, max: 200 },
  { key: "rate", label: "8H 产量", def: 600, unit: "DIN", type: "int", min: 1 },
  { key: "crew", label: "定员", def: 1, unit: "人", type: "int", min: 1, max: 10 },
  { key: "pref", label: "偏好优先级", def: 9, unit: "", type: "int", min: 1, max: 20 },
  { key: "changeover", label: "换模换型时间", def: 0, unit: "分钟", type: "int", min: 0, max: 240 }
];
