# -*- coding: utf-8 -*-
"""每根原料内的段序与承担次数，按「端面代码只读」的合规口径。

物理口径：一根原料切成 n 段，端面代码（H 列）是设计输出，PE 为不带坡口、
BE 为有坡口，等离子组必须严格遵守，不得在优化中改写。排程可自由决定的
只有段序（哪些段相邻）与朝向（每段两端对调），目标是在这两类自由度内
取总切割次数最少的方案。

计次规则：首端 PE 免切、首端 BE 切 1 次；内部 PE-PE 连接 1 次算给前一根，
含 BE 连接 2 次（前段、后段各 1 次）；尾端必切 1 次。DIN = 承担次数 × d。

无齿锯组（d 不超过分流阈值）不做段序优化，每实例承担次数固定为 1。

求解方式：对 (mask, last, lastR) 做子集动态规划，避免全排列在大组上爆炸；
同时保留 n 不超过枚举上限时的全排列分支作为可复核的独立实现。
"""
import itertools

INF = 10 ** 9


def _seq_load(codes):
    """codes 为按段序排列的 (左端, 右端) 列表，返回总次数与各段承担次数。"""
    n = len(codes)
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
    """子集 DP：状态 (已选集合, 末段下标, 末段右端代码) → 到该状态的最少内部切割次数。"""
    n = len(segs)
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
            for R in ('PE', 'BE'):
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
    # 回溯段序与朝向
    codes = []
    k = end_key
    while True:
        _, last, R = k
        L = None
        p = parent.get(k)
        if p is None:
            # 首段：左端由最少首端切次数决定
            prev, j, L2, R2 = None, None, None, None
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
    """n 较小时用全排列 + 朝向穷举，可独立复核 DP 结果。"""
    n = len(segs)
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


def best_plan(segs, limit):
    """返回 (最少切割次数, 各段承担次数列表)，端面代码全程只读。"""
    n = len(segs)
    if n == 0:
        return 0, []
    if n <= limit:
        return _enum_plan(segs)
    return _dp_plan(segs)
