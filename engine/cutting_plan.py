# -*- coding: utf-8 -*-
"""每根原料内的段序与承担次数，按「端面代码只读」的合规口径。

物理口径：一根原料切成 n 段，端面代码（H 列）是设计输出，PE 为不带坡口、
BE 为有坡口，等离子组必须严格遵守，不得在优化中改写。排程可自由决定的
只有段序（哪些段相邻）与朝向（每段两端对调），目标是在这两类自由度内
取总切割次数最少的方案。

计次规则：首端 PE 免切、首端 BE 切 1 次；内部 PE-PE 连接 1 次算给前一根，
含 BE 连接 2 次（前段、后段各 1 次）；尾端必切 1 次。DIN = 承担次数 × d。

无齿锯组（d 不超过分流阈值）不做段序优化，每实例承担次数固定为 1。

求解方式：按段端面类型 (PE-PE / PE-BE / BE-BE) 做 O(n) 构造求解，
消除 O(n!*2^n) 穷举与 O(2^n*n^2) 指数 DP 的性能瓶颈；保留 _dp_plan 与
_enum_plan 作为小规模单元测试对照基准。
"""
import itertools

INF = 10 ** 9
VALID_CODES = ('PE', 'BE')


def _seq_load(codes):
    """codes 为按段序排列的 (左端, 右端) 列表，返回总次数与各段承担次数。"""
    n = len(codes)
    if n == 0:
        return 0, []
    load = [0] * n
    cuts = 0
    if codes[0][0] != 'PE':
        cuts += 1
        load[0] += 1
    for j in range(n - 1):
        if codes[j][1] == 'PE' and codes[j + 1][0] == 'PE':
            cuts += 1
            load[j] += 1
        else:
            cuts += 2
            load[j] += 1
            load[j + 1] += 1
    cuts += 1
    load[n - 1] += 1
    return cuts, load


def _orientations(segs):
    return [[(a, b), (b, a)] for a, b in segs]


def _dp_plan(segs):
    """子集 DP（仅作小规模对照基准）：状态 (已选集合, 末段下标, 末段右端代码)。"""
    n = len(segs)
    if n == 0:
        return 0, []
    opts = _orientations(segs)
    best = {}
    for i in range(n):
        for L, R in opts[i]:
            key = (1 << i, i, R)
            c = 1 if L != 'PE' else 0
            if key not in best or c < best[key]:
                best[key] = c
    full = (1 << n) - 1
    parent = {}
    for mask in range(1, 1 << n):
        for last in range(n):
            if not (mask >> last) & 1:
                continue
            for R in VALID_CODES:
                key = (mask, last, R)
                if key not in best:
                    continue
                v = best[key]
                for j in range(n):
                    if (mask >> j) & 1:
                        continue
                    for L2, R2 in opts[j]:
                        add = 1 if (R == 'PE' and L2 == 'PE') else 2
                        nm = mask | (1 << j)
                        nk = (nm, j, R2)
                        nv = v + add
                        if nk not in best or nv < best[nk]:
                            best[nk] = nv
                            parent[nk] = (key, j, L2, R2)
    end_key = min((k for k in best if k[0] == full), key=lambda k: best[k])
    codes = []
    k = end_key
    while True:
        _, last, R = k
        L = None
        p = parent.get(k)
        if p is None:
            for a, b in opts[last]:
                if b == R and (1 if a != 'PE' else 0) == best[k]:
                    L = a
                    break
            if L is None:
                L, R = opts[last][0]
            codes.append((L, R))
            break
        prev, j, L2, R2 = p
        codes.append((L2, R2))
        k = prev
    codes.reverse()
    return _seq_load(codes)


def _enum_plan(segs):
    """n 较小时用全排列 + 朝向穷举，仅作测试对照。"""
    n = len(segs)
    if n == 0:
        return 0, []
    best = None
    for order in itertools.permutations(range(n)):
        for flips in itertools.product([0, 1], repeat=n):
            codes = []
            for i in order:
                a, b = segs[i]
                codes.append((b, a) if flips[i] else (a, b))
            cuts, load = _seq_load(codes)
            if best is None or cuts < best[0]:
                best = (cuts, load)
    return best


def _fast_plan_detail(segs):
    """O(n) 精确最优构造：仅依赖 (PE,PE)、(PE,BE)、(BE,BE) 三类段计数。

    上界证明：总 PE 端面数为 2*n_PP + n_PB，每次内部 PE-PE 连接消耗 2 个 PE，
    首端 PE 免切消耗 1 个 PE。令 S 为内部 PE-PE 数、H∈{0,1} 为首端 PE 标志，
    则 2*S + H <= 2*n_PP + n_PB，从而 S + H <= n_PP + (n_PB + 1)//2 (n_PB>=1)
    或 n_PP (n_PB==0)。本构造严格达到该上界。
    """
    n = len(segs)
    if n == 0:
        return 0, [], [], []
    pp, pb, bb = [], [], []
    for idx, seg in enumerate(segs):
        if len(seg) != 2 or seg[0] not in VALID_CODES or seg[1] not in VALID_CODES:
            raise ValueError('非法端面代码: %r' % (seg,))
        a, b = seg
        if a == 'PE' and b == 'PE':
            pp.append(idx)
        elif a == 'BE' and b == 'BE':
            bb.append(idx)
        else:
            pb.append(idx)

    order = []
    flips = []
    codes = []

    def push(idx, want_left):
        a, b = segs[idx]
        if a == want_left:
            order.append(idx)
            flips.append('原向')
            codes.append((a, b))
        else:
            order.append(idx)
            flips.append('对调')
            codes.append((b, a))

    # 1. 所有 PP 段放最前：首端 PE 免切，段间全部 PE-PE
    for idx in pp:
        push(idx, 'PE')
    # 2. 若有 PB 段，首段取 (PE, BE) 与前面的 PE 衔接（或作自由首端 PE）
    rem_pb = list(pb)
    if rem_pb:
        push(rem_pb.pop(0), 'PE')
    # 3. 剩余 PB 两两配对为 (BE, PE) -> (PE, BE)
    while len(rem_pb) >= 2:
        push(rem_pb.pop(0), 'BE')
        push(rem_pb.pop(0), 'PE')
    if rem_pb:
        push(rem_pb.pop(0), 'BE')
    # 4. 所有 BB 段
    for idx in bb:
        push(idx, 'BE')

    cuts, loads_ordered = _seq_load(codes)
    loads = [0] * n
    for pos, orig_idx in enumerate(order):
        loads[orig_idx] = loads_ordered[pos]
    return cuts, loads, order, flips


def best_plan_detail(segs, limit=None):
    """返回 (最少切割次数, 按原索引对齐的承担次数列表, 切割段序原索引列表, 对应朝向列表)。"""
    return _fast_plan_detail(segs)


def best_plan(segs, limit=None):
    """返回 (最少切割次数, 按原索引对齐的各段承担次数列表)，端面代码全程只读。"""
    cuts, loads, _, _ = _fast_plan_detail(segs)
    return cuts, loads
