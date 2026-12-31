# -*- coding: utf-8 -*-
"""共享材质族归一化与管段材质-管道等级冲突检测（两级规则：项目显式映射 P0 + 同等级统计离群 P1）。"""
import re
from collections import Counter, defaultdict

DEFAULT_MIN_SAMPLES = 5
DEFAULT_DOMINANT_RATIO = 0.90

# 按特异性从高到低排列，避免例如 SDSS 被 DSS 截胡、CuNi 被 CS 误判
_FAMILY_PATTERNS = (
    ('SDSS', re.compile(r'\b(?:SDSS|2507|S32750|S32760)\b|SUPER\s*DUPLEX|超级双相', re.I)),
    ('DSS', re.compile(r'\b(?:DSS|2205|S31803|S32205)\b|DUPLEX|双相', re.I)),
    ('CuNi', re.compile(r'CU[\s\-/]*NI|\b(?:C70600|C71500|90/10|70/30|B10|B30)\b|铜镍', re.I)),
    ('Ti', re.compile(r'\b(?:TI|GR\.?\s*2|TITANIUM)\b|钛', re.I)),
    ('GRE', re.compile(r'\b(?:GRE|GRP|FRP)\b|玻璃钢', re.I)),
    ('Al', re.compile(r'\b(?:AL|5083|6061|ALUMIN(?:I)?UM)\b|铝合金', re.I)),
    ('SS', re.compile(
        r'\b(?:SS|TP\s*304L?|TP\s*316L?|TP\s*317L?|TP\s*321|TP\s*347|'
        r'304L?(?:/304L?)?|316L?(?:/316L?)?|317L?|321|347|904L|'
        r'254\s*SMO|S30403|S31603|S31254|A312|STAINLESS)\b|不锈钢',
        re.I,
    )),
    ('Alloy', re.compile(r'\b(?:INCONEL|MONEL|HASTELLOY|625|825|ALLOY|A335)\b|合金钢', re.I)),
    ('CS', re.compile(
        r'(?:^|[\s\-_/])C\.?\s*S\.?(?:$|[\s\-_/])|'
        r'\b(?:CS|CARBON\s*STEEL|A106B?|A333(?:-?6)?|A53B?|API\s*5L|Q235B?|Q345[A-E]?|GALV(?:ANIZED)?|HDG)\b|'
        r'20#|碳钢|镀锌',
        re.I,
    )),
)


def normalize_material_family(raw_material):
    """将原始材质文本归一化为标准材质族（CS/SS/DSS/SDSS/CuNi/Ti/GRE/Al/Alloy），无法识别则返回空串。"""
    s = (raw_material or '').strip()
    if not s or s in ('-', '—', 'N/A', 'NA', '无'):
        return ''
    for fam, pat in _FAMILY_PATTERNS:
        if pat.search(s):
            return fam
    return ''


def _normalize_allowed_set(val):
    if val is None:
        return None
    if isinstance(val, str):
        items = [x.strip() for x in re.split(r'[,;/|]+', val) if x.strip()]
    elif isinstance(val, (list, tuple, set)):
        items = list(val)
    else:
        return None
    out = set()
    for item in items:
        fam = normalize_material_family(item) or str(item).strip()
        if fam:
            out.add(fam)
    return out or None


def get_allowed_families(pipe_class, project_pipe_class_map):
    """从可选的项目显式等级映射中查出允许材质族集合；支持精确匹配和前缀通配（如 'PSS2*'）。"""
    if not isinstance(project_pipe_class_map, dict) or not project_pipe_class_map:
        return None
    pc = (pipe_class or '').strip().upper()
    if not pc:
        return None
    # 精确匹配优先
    for k, v in project_pipe_class_map.items():
        ku = str(k or '').strip().upper()
        if ku == pc:
            return _normalize_allowed_set(v)
    # 前缀通配匹配（如 'PSS2*'）
    best_len = -1
    best_val = None
    for k, v in project_pipe_class_map.items():
        ku = str(k or '').strip().upper()
        if ku.endswith('*'):
            pref = ku[:-1]
            if pref and pc.startswith(pref) and len(pref) > best_len:
                best_len = len(pref)
                best_val = v
    if best_val is not None:
        return _normalize_allowed_set(best_val)
    return None


def build_pipe_class_baselines(records, min_samples=DEFAULT_MIN_SAMPLES, dominant_ratio=DEFAULT_DOMINANT_RATIO):
    """按 pipe_class 聚合非剔除管段，构建主导材质族统计基线（零配置跨项目通用）。"""
    buckets = defaultdict(Counter)
    for rec in records or ():
        if rec.get('is_excluded'):
            continue
        pc = (rec.get('pipe_class') or '').strip().upper()
        if not pc or pc in ('-', '—', 'N/A', 'NA'):
            continue
        fam = normalize_material_family(rec.get('material'))
        if not fam:
            continue
        buckets[pc][fam] += 1

    baselines = {}
    for pc, cnt in buckets.items():
        total = sum(cnt.values())
        if total < min_samples:
            continue
        dom_fam, dom_cnt = cnt.most_common(1)[0]
        ratio = dom_cnt / float(total)
        if ratio >= dominant_ratio:
            baselines[pc] = {
                'dominant_family': dom_fam,
                'dominant_cnt': dom_cnt,
                'total': total,
                'ratio': ratio,
            }
    return baselines


def check_material_class_conflict(rec, baselines=None, project_pipe_class_map=None):
    """
    检查单根管段材质与管道等级是否冲突。
    返回 (severity, detail) 或 None：
    - Tier 2（项目显式配置映射）：命中不符返回 ('P0', ...)，显式匹配返回 None（覆盖统计规则）
    - Tier 1（同等级统计离群，N>=5 且主导族>=90%）：少数派返回 ('P1', ...)
    """
    raw_mat = (rec.get('material') or '').strip()
    pclass = (rec.get('pipe_class') or '').strip().upper()
    if not raw_mat or not pclass or pclass in ('-', '—', 'N/A', 'NA'):
        return None
    fam = normalize_material_family(raw_mat)
    if not fam:
        return None

    allowed = get_allowed_families(pclass, project_pipe_class_map)
    if allowed is not None:
        if fam not in allowed:
            exp_txt = '/'.join(sorted(allowed))
            return ('P0', f'配置规则不符：管道等级 {pclass} 限定 {exp_txt}，当前为 {fam} ({raw_mat})')
        return None

    base = (baselines or {}).get(pclass)
    if base:
        dom = base['dominant_family']
        if fam != dom:
            pct = round(base['ratio'] * 100.0, 1)
            pct_s = f'{int(pct)}' if abs(pct - int(pct)) < 0.05 else f'{pct:.1f}'
            return (
                'P1',
                f'疑似材质与等级不符：该等级 {pct_s}% ({base["dominant_cnt"]}/{base["total"]}) 为 {dom}，当前为 {fam} ({raw_mat})',
            )
    return None
