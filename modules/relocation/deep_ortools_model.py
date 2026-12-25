"""深度移库CP-SAT分组模型：原托不可拆，一层腾位先于复用。"""
from fractions import Fraction
from math import lcm
from time import monotonic

from ortools.sat.python import cp_model

from modules.relocation.deep_model import allowed, packing_summaries, summarize


def build(stock, layout, sources, floors, targets, deadline, *, costs=True):
    model = cp_model.CpModel()
    summaries = {s: summarize(p, stock) for s, p in {**sources, **floors}.items()}
    scale = lcm(*(Fraction(v).denominator for p in summaries.values()
                  for v in [p['boxes'], p['capacity'], *p['quantities'].values()]))
    cap = max((int(Fraction(p['capacity']) * scale) for p in summaries.values()), default=1)
    height = max((p['height'] for p in summaries.values()), default=1)
    per = max((p['per_layer'] for p in summaries.values()), default=1)
    # 目标、界和JSON数字仍可无损表示；不能用舍入换取整数化成功。
    if max(cap, per * scale, height) * max(1, len(summaries), len(targets)) >= 2**50:
        raise ValueError('深度移库箱数或规格的精确整数化范围过大，请核对数量及转换比')
    permissions = {}

    def permitted(s, t):
        key = s, t
        if key not in permissions:
            permissions[key] = allowed(stock, (sources.get(s) or floors[s]), t, layout)
        return permissions[key]

    def integer(expr, upper):
        var = model.new_int_var(0, upper, '')
        model.add(var == expr)
        return var

    boxes_bound = (cap + scale - 1) // scale

    def ceiling(q, denominator, upper=cap, denominator_upper=per * scale, denominator_lower=scale):
        numerator = integer(q + denominator - 1, upper + denominator_upper - 1)
        value = model.new_int_var(0, (upper + denominator_lower - 1) // denominator_lower, '')
        model.add_division_equality(value, numerator, denominator)
        return value

    groups, assignments = [], {s: [] for s in sources}
    decisions, downs, manuals, repacks, distances = [], [], [], [], []
    owners = {owner: i for i, owner in enumerate(sorted(set().union(*(p['owners'] for p in summaries.values()))))}
    single_valid = {s: packing_summaries([summaries[s]]) is not None for s in sources}
    source_rank = {s: i for i, s in enumerate(sources)}
    empty_chains = {}

    def group(floor, include_floor, prerequisite=None):
        if monotonic() >= deadline:
            raise TimeoutError('深度移库建模达到时间上限')
        if (isinstance(prerequisite, int) and prerequisite == 0
                or include_floor and not permitted(floor, floor)):
            return 0
        eligible = [s for s in sources if permitted(s, floor) and (
            packing_summaries([summaries[s], summaries[floor]]) is not None if include_floor else single_valid[s])]
        if not eligible:
            return 0
        active = model.new_bool_var('')
        may_return = (include_floor and len(summaries[floor]['quantities']) == 1
                      and all(len(v) == 1 for v in summaries[floor]['batches'].values()))
        returning = model.new_bool_var('') if may_return else 0
        choices = {s: model.new_bool_var('') for s in eligible}
        decisions.extend([active, *choices.values()])
        if may_return:
            decisions.append(returning)
        model.add(sum(choices.values()) >= active)
        model.add(sum(choices.values()) <= len(choices) * active)
        if prerequisite is not None:
            model.add(active <= prerequisite)
        for s, x in choices.items():
            assignments[s].append(x)
        pallets = [(s, x, summaries[s]) for s, x in choices.items()]
        if include_floor:
            pallets.append((floor, active, summaries[floor]))
        if may_return:
            model.add(returning <= active)

        total = integer(sum(int(p['boxes'] * scale) * x for _, x, p in pallets), cap)
        capacity = model.new_int_var(1, cap, '')
        max_height = model.new_int_var(1, height, '')
        per_layer = model.new_int_var(1, per, '')
        for variable, key, upper, factor in [(capacity, 'capacity', cap, scale),
                                             (max_height, 'height', height, 1),
                                             (per_layer, 'per_layer', per, 1)]:
            model.add_min_equality(variable, [upper - (upper - int(Fraction(p[key]) * factor)) * x
                                              for _, x, p in pallets])
        model.add(total <= capacity)
        owner = model.new_int_var(0, max(0, len(owners) - 1), '')
        sku_choices = {}
        for _, x, p in pallets:
            model.add(owner == owners[next(iter(p['owners']))]).only_enforce_if(x)
            for sku in p['quantities']:
                sku_choices.setdefault(sku, []).append((x, p))
        present = []
        for sku, entries in sku_choices.items():
            if monotonic() >= deadline:
                raise TimeoutError('深度移库建模达到时间上限')
            exists = model.new_bool_var('')
            model.add_max_equality(exists, [x for x, _ in entries])
            present.append(exists)
            batches = set().union(*(p['batches'][sku] for _, p in entries))
            batch = model.new_int_var(0, len(batches), '')
            batch_ids = {b: i for i, b in enumerate(sorted(batches))}
            for x, p in entries:
                if len(p['batches'][sku]) == 1:
                    model.add(batch == batch_ids[next(iter(p['batches'][sku]))]).only_enforce_if(x)
                else:
                    # 已有多批次保留，但不允许再引入任何同SKU原托。
                    model.add(sum(v for v, _ in entries) <= 1).only_enforce_if(x)
        model.add(sum(present) <= 6)
        mixed = model.new_bool_var('')
        model.add(sum(present) >= 2).only_enforce_if(mixed)
        model.add(sum(present) <= 1).only_enforce_if(mixed.Not())
        if may_return:
            model.add(total == capacity).only_enforce_if(returning)
            model.add(mixed == 0).only_enforce_if(returning)
            model.add(total < capacity).only_enforce_if([mixed.Not(), returning.Not()])
        else:
            model.add(total < capacity).only_enforce_if(mixed.Not())
        single_layers = ceiling(total, per_layer * scale)
        model.add(single_layers <= max_height).only_enforce_if(mixed.Not())

        raw_half = model.new_int_var(0, per, '')
        half = model.new_int_var(1, per, '')
        model.add_division_equality(raw_half, per_layer, 2)
        model.add_max_equality(half, [1, raw_half])
        model.add(per_layer >= 2).only_enforce_if(mixed)
        half_counts = []
        for sku, entries in sku_choices.items():
            quantity = integer(sum(int(p['quantities'][sku] * scale) * x for x, p in entries), cap)
            half_counts.append(ceiling(quantity, half * scale))
        final_layers = ceiling(integer(sum(half_counts), 6 * boxes_bound), 2,
                               upper=6 * boxes_bound, denominator_upper=2, denominator_lower=2)
        model.add(final_layers <= max_height).only_enforce_if(mixed)
        repack = manual = 0
        if costs:
            original_layers = []
            for _, x, p in pallets:
                halves = [ceiling(int(q * scale) * x, half * scale) for q in p['quantities'].values()]
                original_layers.append(ceiling(integer(sum(halves), 6 * boxes_bound), 2,
                                               upper=6 * boxes_bound, denominator_upper=2, denominator_lower=2))
            repack = model.new_bool_var('')
            model.add(repack <= mixed)
            model.add(sum(original_layers) > max_height).only_enforce_if([mixed, repack])
            model.add(sum(original_layers) <= max_height).only_enforce_if([mixed, repack.Not()])
            base = model.new_int_var(0, cap, '')
            model.add_max_equality(base, [int(p['boxes'] * scale) * x for _, x, p in pallets])
            manual = model.new_int_var(0, cap, '')
            model.add(manual == total).only_enforce_if(repack)
            model.add(manual == total - base).only_enforce_if(repack.Not())
        down = sum(choices.values())
        if may_return:
            down = model.new_int_var(0, len(choices), '')
            model.add(down == 0).only_enforce_if(returning)
            model.add(down == sum(choices.values())).only_enforce_if(returning.Not())
        origins = {}
        if may_return:
            for source, x in choices.items():
                origin = model.new_bool_var('')
                decisions.append(origin)
                origins[source] = origin
                model.add(origin <= x)
                for s, selected, _ in pallets:
                    if not permitted(s, source):
                        model.add(selected + origin <= 1)
            model.add(sum(origins.values()) == returning)
        transport = 0
        if costs:
            transport = sum(round(layout.leg(s, floor)['distance'] * 1000) * x for s, x in choices.items())
            transport += sum(round(layout.leg(floor, s)['distance'] * 1000) * x for s, x in origins.items())
        data = dict(floor=floor, active=active, returning=returning, choices=choices, origins=origins,
                    include_floor=include_floor)
        if not costs and floor not in floors:
            # 仅数量阶段的同候选初始空位可交换；费用阶段保留真实距离。
            signature = tuple(choices)
            first = model.new_int_var(0, len(sources), '')
            model.add_min_equality(first, [len(sources) - (len(sources) - source_rank[s]) * x
                                           for s, x in choices.items()])
            if signature in empty_chains:
                model.add(empty_chains[signature] <= first)
            empty_chains[signature] = first
            data.update(symmetry_key=signature, first_source=first)
        groups.append(data)
        downs.append(down)
        manuals.append(manual)
        repacks.append(repack)
        distances.append(transport)
        return returning

    for floor in targets:
        freed = group(floor, floor in floors)
        if floor in floors:
            group(floor, False, freed)
    for values in assignments.values():
        model.add(sum(values) <= 1)
    model.add(sum(downs) <= len(sources))
    return model, groups, decisions, [-sum(downs), sum(manuals), sum(repacks), 0, sum(distances)], scale
