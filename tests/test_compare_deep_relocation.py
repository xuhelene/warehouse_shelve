"""配对统计不把节省货位、人工量或失败样本误当成第一目标。"""
from fractions import Fraction

import pytest

from tools.compare_deep_relocation import comparison


def row(backend, day='2026-09-01', down=2, manual='3', saved=1, **extra):
    return dict(date=day, backend=backend, down_count=down, manual_boxes=float(Fraction(manual)),
                exact_manual_boxes=manual, saved_slots=saved, source_count=3, status='feasible',
                case_sha256='same', validation=dict(replay=True), engine='test', optimality='not_proven',
                regroupings=0, temporary_transfers=0, distance_mm=1000, algorithm_s=30, total_s=32, **extra)


def test_complete_down_count_precedes_boxes_and_saved_slots():
    result = comparison([row('ortools', down=3, manual='100', saved=0), row('heuristic', down=2, manual='1', saved=2)])
    assert result['lexicographic_wins'] == {'ortools': 1}
    assert result['deltas']['saved_slots']['less'] == 1
    assert result['equal_down_manual']['pairs'] == 0


def test_same_down_uses_exact_fraction_for_manual_comparison():
    result = comparison([row('ortools', manual='1/3'), row('heuristic', manual='1/3'),
                         row('ortools', day='2026-09-02', manual='1/7'), row('heuristic', day='2026-09-02', manual='1/6')])
    assert result['equal_down_manual'] == dict(pairs=2, ortools_less=1, equal=1, ortools_more=0)
    assert result['pairs'][1]['delta_manual_exact'] == '-1/42'


def test_failed_and_missing_pairs_are_disclosed():
    failed = row('heuristic')
    failed['status'] = 'failed'
    result = comparison([row('ortools'), failed, row('ortools', day='2026-09-02')])
    assert result['pairs'] == [] and len(result['unpaired']) == 2
    assert result['groups']['heuristic']['failed'] == 1
    assert result['groups']['heuristic']['metrics']['down_count'] is None


def test_mismatched_case_fingerprint_is_rejected():
    other = row('heuristic')
    other['case_sha256'] = 'different'
    with pytest.raises(ValueError, match='输入、规则或源托数不一致'):
        comparison([row('ortools'), other])
