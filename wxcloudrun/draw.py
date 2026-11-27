"""抽签核心算法（纯函数，无 Flask/DB 依赖，便于单元测试）。

draw_matches 输入参与者行列表 + 互避对集合，输出一个合法配对：
- 均匀随机错排（每个合法配对等概率）
- 不自送（无 1-环）
- 无两人互送（无 2-环）→ 最小三人成环
- 满足互避规则

算法：拒绝采样。每次洗牌生成一个均匀随机排列，检查约束；不满足就重洗。
条件分布的均匀性由「均匀采样 + 条件筛选」保证（不存在修复式偏置）。
"""
import secrets

MIN_CYCLE = 3  # 最小成环长度：3 人（禁止 A↔B 互送、禁止自送）
MAX_ATTEMPTS = 2000  # 拒绝采样上限（正常 9 人约 4-5 次命中；约束极严时快速失败）


def draw_matches(rows, excluded_pairs):
    """抽签核心：均匀随机错排 + 最小三人成环 + 互避规则。

    返回 (pairs, ok)：
    - ok=True 时 pairs 是 [(giver_row, receiver_row), ...]（每人恰好送一份、收一份）
    - ok=False 时 pairs 为空，表示人数/规则无法满足（如 2 人、3 人+互避对）
    """
    n = len(rows)
    if n < MIN_CYCLE:
        return [], False
    # 归一化互避对：调用方传 (u2,u1) 或 (u1,u2) 等价，内部统一为 (min,max)
    excluded = {(min(a, b), max(a, b)) for a, b in excluded_pairs}
    rng = secrets.SystemRandom()
    for _ in range(MAX_ATTEMPTS):
        perm = list(range(n))
        rng.shuffle(perm)  # perm[i] = 第 i 位参与者的收礼人下标
        # ① 禁止自送（1-环）
        if any(perm[i] == i for i in range(n)):
            continue
        # ② 禁止两人互送（2-环）
        if any(perm[perm[i]] == i for i in range(n)):
            continue
        # ③ 互避规则
        blocked = False
        for i in range(n):
            a = rows[i]["user_id"]
            b = rows[perm[i]]["user_id"]
            if (min(a, b), max(a, b)) in excluded:
                blocked = True
                break
        if blocked:
            continue
        return [(rows[i], rows[perm[i]]) for i in range(n)], True
    return [], False


def is_draw_solvable(n, excluded_pairs):
    """预判是否可能无解（供接口返回友好错误，避免无意义的拒绝采样）。

    数学事实（在「最小三人成环」约束下）：
    - n < 3 无解（2 人只能互送，被 2-环规则禁止）
    - n == 3 时存在任意互避对即无解（唯一合法排列只有两个方向的三环，
      任一对互避都会同时破坏两个方向）
    - n >= 4 一般不排除（极紧约束由拒绝采样失败兜底，接口给"互避太严格"提示）
    """
    if n < MIN_CYCLE:
        return False
    if n == 3:
        return len(excluded_pairs) == 0
    return True
