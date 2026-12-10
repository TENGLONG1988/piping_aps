# -*- coding: utf-8 -*-
"""按 F502 实测样本口径计算每根原料内的段序与承担次数。

口径（spec/rules.json din）：
- 首端 PE 免切、首端 BE 切 1 次、尾端必切 1 次。
- 内部 PE-PE 连接 1 次算给前一根；含 BE 连接 2 次，前段后段各 1 次。
- 承担次数 = 该段作为切割边界的次数，DIN = 承担次数 × d。
- 目标为总切割次数最少；可对调朝向、重排段序。

实测样本口径要点：PE-PE 连续段中，首段承担 2（与前一含 BE 段连接），
后续各段承担 1（PE-PE 连接算给前一根）；全 BE-BE 组每段承担 2。
"""
import itertools


def _seq_load(codes):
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


def best_plan(segs, limit):
    n = len(segs)
    if n == 0:
        return 0, []
    if n <= limit:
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
    # 大组：按端面贪心排段序，PE 尽量连续且靠首端
    ends = [e for seg in segs for e in seg]
    k_pe = sum(1 for e in ends if e == 'PE')
    k_be = 2 * n - k_pe
    seq = ['PE' if k_pe > 0 else 'BE']
    pe_left = k_pe - (1 if k_pe > 0 else 0)
    be_left = k_be
    for _ in range(n - 1):
        if pe_left >= 2:
            seq += ['PE', 'PE']; pe_left -= 2
        elif pe_left == 1 and be_left >= 1:
            seq += ['PE', 'BE']; pe_left -= 1; be_left -= 1
        else:
            seq += ['BE', 'BE']; be_left = max(0, be_left - 2)
    seq = seq[:2 * n]
    while len(seq) < 2 * n:
        seq.append('BE' if be_left > 0 else 'PE')
    codes = [(seq[2 * i], seq[2 * i + 1]) for i in range(n)]
    return _seq_load(codes)
