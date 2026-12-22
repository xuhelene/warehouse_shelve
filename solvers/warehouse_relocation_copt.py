"""COPT快速移库候选选择，不复用入库任务的求解环境。"""
from time import monotonic

from modules.relocation.quick_model import build_selection
from modules.relocation.planning_service import costs
from solvers.copt_runtime import load_copt, create_env


def solve(pairs, options, deadline):
    try:
        return _solve(pairs,options,deadline)
    except (ValueError,RuntimeError,TimeoutError):
        raise
    except Exception as error:
        raise RuntimeError(f'快速移库COPT求解失败：{error}') from error


def _solve(pairs, options, deadline):
    cp,COPT = load_copt()
    env,model = None,None
    try:
        env = create_env(cp)
        model = env.createModel('quick_relocation')
        model.setParam(COPT.Param.Threads,options['threads'])
        model.setParam(COPT.Param.RelGap,0)
        x = build_selection(lambda name:model.addVar(vtype=COPT.BINARY,name=name),model.addConstr,
                            cp.quicksum,pairs,options['max_tasks'])
        selected,optimality = [],'optimal'
        for phase,coefficients in enumerate(costs(pairs)):
            remaining = deadline-monotonic()
            if remaining<=0:
                optimality = 'not_proven'
                break
            model.setParam(COPT.Param.TimeLimit,remaining)
            expr = cp.quicksum(c*v for c,v in zip(coefficients,x))
            model.setObjective(expr,COPT.MAXIMIZE if phase==0 else COPT.MINIMIZE)
            model.solve()
            if not model.hasmipsol:
                if not selected:
                    raise TimeoutError('COPT未在时限内得到移库方案')
                optimality = 'not_proven'
                break
            selected = [i for i,v in enumerate(x) if v.x>.5]
            if model.status!=COPT.OPTIMAL:
                optimality = 'not_proven'
                break
            model.addConstr(expr==round(model.objval))
        return selected,optimality
    finally:
        if model is not None:
            dispose = getattr(model,'dispose',None)
            dispose() if dispose else model.clear()
        if env is not None:
            from solvers.warehouse_inbound_copt import close_environment
            close_environment(env)
