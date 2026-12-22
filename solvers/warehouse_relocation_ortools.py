"""快速移库局部候选的互斥选择，OR-Tools SCIP固定单线程。"""
from time import monotonic

from modules.relocation.quick_model import build_selection
from modules.relocation.planning_service import costs


def solve(pairs, options, deadline):
    from ortools.linear_solver import pywraplp
    model = pywraplp.Solver.CreateSolver('SCIP')
    if model is None:
        raise RuntimeError('OR-Tools SCIP不可用')
    x = build_selection(model.BoolVar,model.Add,model.Sum,pairs,options['max_tasks'])
    selected, optimality = [], 'optimal'
    for phase,coefficients in enumerate(costs(pairs)):
        remaining = deadline-monotonic()
        if remaining<=0:
            optimality = 'not_proven'
            break
        model.SetTimeLimit(max(1,int(remaining*1000)))
        expr = model.Sum(c*v for c,v in zip(coefficients,x))
        (model.Maximize if phase==0 else model.Minimize)(expr)
        status = model.Solve()
        if status not in (model.OPTIMAL,model.FEASIBLE):
            if not selected:
                raise TimeoutError('OR-Tools未在时限内得到移库方案')
            optimality = 'not_proven'
            break
        selected = [i for i,v in enumerate(x) if v.solution_value()>.5]
        if status!=model.OPTIMAL:
            optimality = 'not_proven'
            break
        model.Add(expr==round(model.Objective().Value()))
    return selected,optimality
