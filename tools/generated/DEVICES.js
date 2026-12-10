const DEVICES = [
  { id: "dev_saw", ws: "ws_carbon", cat: '设备', name: "无齿锯",
    vals: { count: 1, dmin: 0, dmax: 2, rate: 350, crew: 1, pref: 1, changeover: 0 } },
  { id: "dev_small", ws: "ws_carbon", cat: '设备', name: "小相贯线切割机",
    vals: { count: 1, dmin: 3, dmax: 32, rate: 850, crew: 3, pref: 2, changeover: 0 } },
  { id: "dev_big", ws: "ws_carbon", cat: '设备', name: "大相贯线切割机",
    vals: { count: 1, dmin: 8, dmax: 48, rate: 850, crew: 3, pref: 3, changeover: 0 } },
  { id: "dev_flame", ws: "ws_carbon", cat: '设备', name: "磁力火焰气割机",
    vals: { count: 1, dmin: 4, dmax: 200, rate: 600, crew: 1, pref: 4, changeover: 0 } },
  { id: "dev_nf_saw", ws: "ws_nonferrous", cat: '设备', name: "有色金属专用锯床",
    vals: { count: 1, dmin: 0, dmax: 200, rate: 600, crew: 1, pref: 1, changeover: 0 } },
  { id: "dev_nf_plasma", ws: "ws_nonferrous", cat: '设备', name: "有色金属等离子切割机",
    vals: { count: 1, dmin: 0, dmax: 200, rate: 600, crew: 1, pref: 2, changeover: 0 } }
];
