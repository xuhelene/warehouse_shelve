"""只读取CP-SAT原始约束，补全并逐条核验已有hint；不执行Solve。"""
from collections import Counter
from time import monotonic


def inside(value, domain):
    return any(a <= value <= b for a, b in zip(domain[::2], domain[1::2]))


def audit_hint(model, deadline=float('inf')):
    proto = model.proto
    values = {}
    original = list(zip(proto.solution_hint.vars, proto.solution_hint.values))
    duplicates = len(original) - len({i for i, _ in original})

    def assign(index, value):
        if not inside(value, proto.variables[index].domain):
            raise ValueError(f'变量{index}的值{value}超出定义域')
        if index in values and values[index] != value:
            raise ValueError(f'变量{index}存在冲突赋值')
        values[index] = value

    for index, value in original:
        assign(index, value)
    for index, var in enumerate(proto.variables):
        if var.domain[0] == var.domain[-1]:
            assign(index, var.domain[0])

    def literal(ref):
        index = ref if ref >= 0 else -ref - 1
        if index not in values:
            return None
        return values[index] if ref >= 0 else 1 - values[index]

    def set_literal(ref, value):
        assign(ref if ref >= 0 else -ref-1, value if ref >= 0 else 1-value)

    def expression(expr):
        if any(i not in values for i in expr.vars):
            return None
        return expr.offset + sum(c * values[i] for i, c in zip(expr.vars, expr.coeffs))

    def target(expr, result, propagate):
        unknown = [(i, c) for i, c in zip(expr.vars, expr.coeffs) if i not in values and c]
        known = expr.offset + sum(c * values[i] for i, c in zip(expr.vars, expr.coeffs) if i in values)
        if propagate and len(unknown) == 1:
            index, coefficient = unknown[0]
            if (result-known) % coefficient:
                return False
            assign(index, (result-known)//coefficient)
            return True
        return known == result if not unknown else None

    def body(constraint, propagate):
        kind = constraint.WhichOneof('constraint')
        if kind == 'linear':
            data = constraint.linear
            missing = [(i, c) for i, c in zip(data.vars, data.coeffs) if i not in values and c]
            known = sum(c * values[i] for i, c in zip(data.vars, data.coeffs) if i in values)
            if not missing:
                return inside(known, data.domain)
            if propagate and len(missing) == 1:
                index, coefficient = missing[0]
                if len(data.domain) == 2 and data.domain[0] == data.domain[1]:
                    remainder = data.domain[0] - known
                    if remainder % coefficient:
                        return False
                    assign(index, remainder//coefficient)
                    return True
                if proto.variables[index].domain[0] == 0 and proto.variables[index].domain[-1] == 1:
                    candidates = [v for v in (0, 1) if inside(known + coefficient*v, data.domain)]
                    if not candidates:
                        return False
                    if len(candidates) == 1:
                        assign(index, candidates[0])
                        return True
            return None
        if kind in ('lin_max', 'int_div'):
            data = getattr(constraint, kind)
            arguments = [expression(e) for e in data.exprs]
            if any(v is None for v in arguments):
                return None
            if kind == 'lin_max':
                result = max(arguments)
            else:
                a, b = arguments
                if not b:
                    return False
                result = (abs(a)//abs(b)) * (1 if (a >= 0) == (b >= 0) else -1)
            return target(data.target, result, propagate)
        if kind in ('bool_or', 'bool_and', 'at_most_one', 'exactly_one'):
            refs = getattr(constraint, kind).literals
            bits = [literal(ref) for ref in refs]
            if kind == 'bool_or':
                if any(v == 1 for v in bits):
                    return True
                if propagate and bits.count(None) == 1:
                    set_literal(refs[bits.index(None)], 1)
                    return True
                return False if None not in bits else None
            if kind == 'bool_and':
                if 0 in bits:
                    return False
                if propagate:
                    for ref, bit in zip(refs, bits):
                        if bit is None:
                            set_literal(ref, 1)
                    return True
                return True if None not in bits else None
            if None in bits:
                return None
            return sum(bits) <= 1 if kind == 'at_most_one' else sum(bits) == 1
        raise ValueError(f'未支持的原始约束类型：{kind}')

    for iteration in range(30):
        previous = len(values)
        for index, constraint in enumerate(proto.constraints):
            if index % 128 == 0 and monotonic() >= deadline:
                raise TimeoutError('深度移库完整hint核验达到时间上限')
            guards = [literal(ref) for ref in constraint.enforcement_literal]
            if 0 in guards:
                continue
            result = body(constraint, None not in guards)
            if result is False:
                if guards.count(None) == 1:
                    set_literal(constraint.enforcement_literal[guards.index(None)], 0)
                elif None not in guards:
                    raise ValueError(f'约束{index}无法满足（{constraint.WhichOneof("constraint")}）')
        if len(values) == previous:
            break
    defaulted = [i for i in range(len(proto.variables)) if i not in values]
    for index in defaulted:
        assign(index, proto.variables[index].domain[0])
    violations = []
    for index, constraint in enumerate(proto.constraints):
        if index % 128 == 0 and monotonic() >= deadline:
            raise TimeoutError('深度移库完整hint核验达到时间上限')
        if all(literal(ref) for ref in constraint.enforcement_literal) and body(constraint, False) is not True:
            violations.append(dict(index=index, kind=constraint.WhichOneof('constraint')))
    objective = proto.objective.offset + sum(c * values[i] for i, c in zip(proto.objective.vars, proto.objective.coeffs))
    info = dict(original_hint=len(original), variables=len(proto.variables), duplicates=duplicates,
                original_coverage=len({i for i, _ in original})/max(1,len(proto.variables)),
                completed=len(values), defaulted=len(defaulted), defaulted_indices=defaulted[:40],
                iterations=iteration+1, violations=violations[:30], valid=not violations and not duplicates,
                objective=objective, constraint_types=dict(Counter(c.WhichOneof('constraint') for c in proto.constraints)))
    return values, info


def put_complete_hint(model, values, deadline=float('inf')):
    model.clear_hints()
    for index, value in sorted(values.items()):
        if index % 128 == 0 and monotonic() >= deadline:
            raise TimeoutError('深度移库完整hint写入达到时间上限')
        model.add_hint(model.get_int_var_from_proto_index(index), value)
