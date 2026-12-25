"""VNS搜索框架的目标优先级、未安排源托和截止时间。"""
from time import monotonic

from solvers.warehouse_relocation_vns import solve


def test_rebuild_replaces_one_large_source_with_three_small_sources():
    sizes = dict(A=8, B=3, C=3, D=3)

    def evaluate(state):
        used, count = set(), 0
        if len(state) > 1:
            return None
        for _, members in state:
            if used.intersection(members) or sum(sizes[s] for s in members) > 10:
                return None
            used.update(members)
            count += len(members)
        # 同量时距离便宜的大托使初解成为A；拆组必须同时考虑未安排托。
        return dict(score=(-count, 0, 0, 0, 0 if 'A' in used else 1), state=state)

    result, stats = solve(evaluate, sizes, ['F'], monotonic() + .08)
    assert result['score'][0] == -3
    assert set(result['state'][0][1]) == {'B', 'C', 'D'}
    assert stats['neighborhoods']['relocate'] > 0
    assert stats['neighborhood_improvements']['rebuild'] > 0


def test_expired_deadline_returns_checked_empty_solution():
    result, stats = solve(lambda state: dict(score=(0, 0, 0, 0, 0), state=state),
                          ['A'], ['F'], monotonic() - 1)
    assert result['state'] == ()
    assert stats['time_limit_reached']


def test_five_level_comparison_never_trades_box_for_distance():
    def evaluate(state):
        if not state:
            return dict(score=(0, 0, 0, 0, 0))
        if len(state) > 1:
            return None
        floor, members = state[0]
        if len(members) != 1:
            return None
        return dict(score=(-1, 1 if floor == 'far' else 2, 0, 0, 1000 if floor == 'far' else 1))

    result, _ = solve(evaluate, ['A'], ['near', 'far'], monotonic() + .1)
    assert result['score'] == (-1, 1, 0, 0, 1000)


def test_seeded_vns_stops_at_quantity_target_and_preserves_seed():
    seed = (('F', ('A',)),)
    def evaluate(state):
        used = [s for _, members in state for s in members]
        if len(state) > 1 or len(used) != len(set(used)):
            return None
        return dict(score=(-len(used), 0, 0, 0, 0), state=state)
    result, stats = solve(evaluate, ['A', 'B'], ['F'], monotonic()+1,
                          initial_state=seed, stop_down_count=2)
    assert result['score'][0] == -2 and stats['target_reached']
    assert seed == (('F', ('A',)),)
    expired, stats = solve(evaluate, ['A', 'B'], ['F'], monotonic()-1, initial_state=seed)
    assert expired['state'] == seed and stats['time_limit_reached']
