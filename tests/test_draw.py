"""抽签核心算法单元测试（wxcloudrun/draw.py）

v17 规则：均匀随机错排 + 最小三人成环（禁止自送、禁止两人互送）+ 互避规则。
draw_matches 返回 [(giver_row, receiver_row), ...]（不再假设环形 i→i+1）。
"""
import pytest

from wxcloudrun.draw import draw_matches, is_draw_solvable


def make_rows(n, prefix="u"):
    """构造 n 个参与者行（含 user_id）"""
    return [{"user_id": f"{prefix}{i}", "id": i} for i in range(1, n + 1)]


def cycles_of(nxt):
    """把 mapping 分解成环列表（每个环是 user_id 列表）"""
    seen, out = set(), []
    for start in nxt:
        if start in seen:
            continue
        cyc, p = [], start
        while p not in seen:
            seen.add(p)
            cyc.append(p)
            p = nxt[p]
        out.append(cyc)
    return out


def assert_valid_assignment(pairs, n, excluded_pairs):
    """验证配对合法：每人送一份收一份、不自送、无两人互送、成环长度 ≥3、互避合规"""
    assert len(pairs) == n, f"应有 {n} 条配对"
    givers = [g["user_id"] for g, _ in pairs]
    receivers = [r["user_id"] for _, r in pairs]
    assert len(set(givers)) == n, "giver 重复（有人送多份）"
    assert len(set(receivers)) == n, "receiver 重复（有人收多份）"
    assert set(givers) == set(receivers), "送礼人集合必须等于收礼人集合"

    nxt = {g["user_id"]: r["user_id"] for g, r in pairs}
    for g, r in pairs:
        assert g["user_id"] != r["user_id"], "不能自送"
        pair = (min(g["user_id"], r["user_id"]), max(g["user_id"], r["user_id"]))
        assert pair not in excluded_pairs, f"违反互避: {pair}"

    for cyc in cycles_of(nxt):
        assert len(cyc) >= 3, f"出现在 {len(cyc)} 人环（最小三人成环）: {cyc}"


class TestDrawBasic:
    def test_two_people_rejected(self):
        """2 人只能互送 → 被最小三环规则拒绝"""
        pairs, ok = draw_matches(make_rows(2), set())
        assert ok is False
        assert pairs == []

    def test_three_people(self):
        pairs, ok = draw_matches(make_rows(3), set())
        assert ok is True
        assert_valid_assignment(pairs, 3, set())

    def test_nine_people(self):
        pairs, ok = draw_matches(make_rows(9), set())
        assert ok is True
        assert_valid_assignment(pairs, 9, set())

    def test_ten_people(self):
        pairs, ok = draw_matches(make_rows(10), set())
        assert ok is True
        assert_valid_assignment(pairs, 10, set())

    def test_less_than_three(self):
        for n in (0, 1):
            pairs, ok = draw_matches(make_rows(n), set())
            assert ok is False
            assert pairs == []

    def test_does_not_mutate_input(self):
        rows = make_rows(5)
        before = [r["user_id"] for r in rows]
        draw_matches(rows, set())
        assert [r["user_id"] for r in rows] == before, "不能修改输入列表"

    def test_never_two_cycle_over_many_draws(self):
        """1500 次抽签：不出现自送、不出现两人互送、始终合法"""
        rows = make_rows(9)
        seen_cycle_counts = set()
        for _ in range(1500):
            pairs, ok = draw_matches(rows, set())
            assert ok is True
            assert_valid_assignment(pairs, 9, set())
            nxt = {g["user_id"]: r["user_id"] for g, r in pairs}
            seen_cycle_counts.add(len(cycles_of(nxt)))
        # 9 人最小三环：环数只可能是 1（9） / 2（3+6、4+5） / 3（3+3+3）
        assert seen_cycle_counts <= {1, 2, 3}, seen_cycle_counts
        assert len(seen_cycle_counts) >= 2, "应出现多种环结构（不是恒定单环）"


class TestExcludedPairs:
    def test_single_excluded_pair(self):
        rows = make_rows(4)
        excluded = {("u1", "u2")}
        pairs, ok = draw_matches(rows, excluded)
        assert ok is True
        assert_valid_assignment(pairs, 4, excluded)

    def test_all_excluded_pair(self):
        # 4 人全互避：任意两人都不能有边 → 无解
        rows = make_rows(4)
        excluded = {("u1", "u2"), ("u1", "u3"), ("u1", "u4"),
                    ("u2", "u3"), ("u2", "u4"), ("u3", "u4")}
        pairs, ok = draw_matches(rows, excluded)
        assert ok is False
        assert pairs == []

    def test_dense_exclusion_four(self):
        # 4 人 5 个互避对：可能无解，但绝不能返回非法结果
        rows = make_rows(4)
        excluded = {("u1", "u2"), ("u1", "u3"), ("u1", "u4"),
                    ("u2", "u3"), ("u2", "u4")}
        pairs, ok = draw_matches(rows, excluded)
        if ok:
            assert_valid_assignment(pairs, 4, excluded)
        else:
            assert pairs == []

    def test_three_with_exclusion_is_impossible(self):
        # 3 人 + 1 互避对：唯一合法排列的两个方向都被破坏 → 无解
        pairs, ok = draw_matches(make_rows(3), {("u1", "u2")})
        assert ok is False
        assert pairs == []

    def test_normalized_pair_key(self):
        # 互避对传入顺序无关
        rows = make_rows(6)
        pairs, ok = draw_matches(rows, {("u2", "u1")})
        assert ok is True
        assert_valid_assignment(pairs, 6, {("u1", "u2")})


class TestSolvability:
    def test_impossible_cases(self):
        assert is_draw_solvable(0, set()) is False
        assert is_draw_solvable(1, set()) is False
        assert is_draw_solvable(2, set()) is False  # 2 人只能互送，被最小三环禁止
        assert is_draw_solvable(3, {("a", "b")}) is False

    def test_possible_cases(self):
        assert is_draw_solvable(3, set()) is True
        assert is_draw_solvable(4, {("a", "b")}) is True
        assert is_draw_solvable(10, {("a", "b"), ("c", "d")}) is True


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
