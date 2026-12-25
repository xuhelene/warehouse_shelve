import pytest
from ortools.sat.python import cp_model

from tools.deep_hint_audit import audit_hint, put_complete_hint


def test_completes_min_division_and_reified_arithmetic():
    m=cp_model.CpModel()
    x=m.new_bool_var('x'); mixed=m.new_bool_var('mixed')
    cap=m.new_int_var(1,10,'cap'); q=m.new_int_var(0,10,'q'); numerator=m.new_int_var(0,20,'n')
    height=m.new_int_var(0,10,'height')
    m.add_min_equality(cap,[10-6*x]); m.add(q==3*x); m.add(numerator==q+cap-1)
    m.add_division_equality(height,numerator,cap)
    m.add(q>=2).only_enforce_if(mixed); m.add(q<=1).only_enforce_if(mixed.Not())
    m.add_hint(x,1); m.minimize(-q)
    values, info=audit_hint(m)
    assert info['valid'] and values[cap.index]==4 and values[height.index]==1 and values[mixed.index]==1
    assert info['objective']==-3
    put_complete_hint(m,values)
    assert len(m.proto.solution_hint.vars)==len(m.proto.variables)


def test_rejects_inconsistent_primary_hint():
    m=cp_model.CpModel(); x=m.new_bool_var('x'); m.add(x==1); m.add_hint(x,0)
    with pytest.raises(ValueError, match='约束'):
        audit_hint(m)


def test_hint_completion_respects_shared_deadline():
    m=cp_model.CpModel(); x=m.new_bool_var('x'); m.add(x==1); m.add_hint(x,1)
    with pytest.raises(TimeoutError):
        audit_hint(m,deadline=0)
    with pytest.raises(TimeoutError):
        put_complete_hint(m,{x.index:1},deadline=0)
