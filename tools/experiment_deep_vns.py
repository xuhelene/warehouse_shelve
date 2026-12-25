"""深度VNS逐项优化：冻结候选轨迹等价检查与客户快照短时限验证。"""
import argparse
from contextlib import contextmanager
from functools import lru_cache
import hashlib
import importlib.util
import json
from pathlib import Path
from time import monotonic, perf_counter

from apps.warehouse_service import _json_value
from core.settings_scope import use_scope
from core.warehouse_layout import WarehouseLayout
from core.location_catalog import validate_projects
from core.location_borrowing import BorrowingSettings
from core.business_settings import BusinessSettings, apply_rules
from modules.relocation import deep_model, deep_planning
from modules.relocation.quick_model import prepare_inventory
from tools.benchmark_deep_relocation import validate

ROOT = Path('results/testing/deep-vns-optimization-20261223')
BASE = Path('results/testing/deep-comparison-vns-60s-20261223')
FILES = ['solvers/warehouse_relocation_vns.py','modules/relocation/deep_planning.py','modules/relocation/deep_model.py']
DATES = ['2026-09-01','2026-09-04','2026-09-12','2026-10-09']


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=_json_value), encoding='utf-8')


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=_json_value).encode()).hexdigest()


def frozen(file):
    path = ROOT / 'stage0' / file
    spec = importlib.util.spec_from_file_location('frozen_' + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextmanager
def case(record):
    folder = BASE / 'runs/deep_60s' / record['run_id']
    payload = json.loads((folder/'input.json').read_text(encoding='utf-8'))
    original = json.loads((folder/'result.json').read_text(encoding='utf-8'))
    with use_scope(payload['settings_scope']):
        layout = WarehouseLayout(payload['effective_options']['layer_weight'])
        project = original['project_name']
        selected = [r for r in payload['inventory'] if r['project_name'] == project]
        validate_projects(payload['inventory'], selected[:1], layout)
        borrowing = BorrowingSettings.model_validate(payload['location_borrowing'])
        layout.borrowed_slots = {s for s,v in layout.slots.items() if v['project_name'] != project and borrowing.enabled
                                 and any(r.contains(v) for r in borrowing.ranges)}
        layout.inbound_allowed = {s for s,v in layout.slots.items() if v['project_name'] == project} | layout.borrowed_slots
        stock = prepare_inventory(payload['inventory'], payload['specs'], layout, project)
        apply_rules(layout, [r for r in stock if r['project_name'] == project], BusinessSettings.model_validate(payload['business_settings']))
        yield payload, original, layout, stock, deep_model.prepare(stock, layout, project)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=['trace','replay','solve'])
    parser.add_argument('--stage', required=True)
    parser.add_argument('--time-limit', type=float, default=2)
    parser.add_argument('--all', action='store_true')
    parser.add_argument('--dates', nargs='+', default=DATES)
    args = parser.parse_args()
    records = json.loads((BASE/'summary.json').read_text(encoding='utf-8'))['records']
    records = [r for r in records if args.all or r['date'] in args.dates]
    output = ROOT / args.stage / (args.phase + (f'_{args.time_limit:g}s' if args.phase == 'solve' else ''))
    output.mkdir(parents=True, exist_ok=False)
    for file in FILES:
        destination = output/'code'/file
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(Path(file).read_bytes())
    old = frozen('modules/relocation/deep_planning.py')
    old_model = frozen('modules/relocation/deep_model.py')
    old.packing, old.allowed = old_model.packing, old_model.allowed
    results = []
    for record in records:
        with case(record) as (payload, original, layout, stock, prepared):
            sources, floors, targets, _ = prepared
            if args.phase == 'trace':
                states = []
                raw = old.evaluator(stock, layout, sources, floors, targets, monotonic()+120)

                def capture(state):
                    value = raw(state)
                    states.append(dict(state=state, expected=fingerprint(value)))
                    return value

                solver = frozen('solvers/warehouse_relocation_vns.py')
                small = sorted(sources, key=lambda s:(sum(stock[i]['boxes'] for i in sources[s]),s))
                solver.solve(capture, sources, targets, monotonic()+args.time_limit, seed=0, source_orders=[small])
                write(output/(record['date']+'.json'), states)
                row = dict(date=record['date'], states=len(states))
            elif args.phase == 'replay':
                states = json.loads((ROOT/'stage0/trace'/(record['date']+'.json')).read_text(encoding='utf-8'))
                factory = old.evaluator if args.stage == 'stage1' else deep_planning.evaluator
                raw = factory(stock,layout,sources,floors,targets,monotonic()+600)
                evaluate = lru_cache(maxsize=512)(raw)
                elapsed = 0
                for item in states:
                    state = tuple((floor,tuple(members)) for floor,members in item['state'])
                    start = perf_counter()
                    value = evaluate(state) if args.stage == 'stage1' else raw(state)
                    elapsed += perf_counter()-start
                    if fingerprint(value) != item['expected']:
                        raise AssertionError(f"{record['date']}候选评分或任务明细不等价")
                row = dict(date=record['date'], states=len(states), elapsed_s=elapsed, equivalent=True,
                           state_cache=evaluate.cache_info()._asdict(), evaluator=getattr(raw,'cache_stats',lambda:{})())
            else:
                options = {**payload['effective_options'], 'time_limit_s':args.time_limit}
                start = perf_counter()
                result = deep_planning.plan(payload['inventory'],payload['specs'],layout,original['project_name'],options)
                elapsed = perf_counter()-start
                result.update(warehouse=original['warehouse'],project_name=original['project_name'])
                checked = validate({**payload,'effective_options':options},result,original['warehouse']['layout_revision'])
                _, score = deep_planning.replay(stock,result['tasks'],layout)
                _, baseline_score = deep_planning.replay(stock,original['tasks'],layout)
                summary = result['summary']
                row = dict(date=record['date'], algorithm_s=elapsed, score=[str(v) for v in score],
                           baseline_score=[str(v) for v in baseline_score], objective_not_worse=score<=baseline_score,
                           saved_not_worse=summary['net_saved_slots']>=original['summary']['net_saved_slots'],
                           saved_slots=summary['net_saved_slots'], baseline_saved=original['summary']['net_saved_slots'],
                           down_count=summary['down_count'], baseline_down=original['summary']['down_count'],
                           validation=checked, stats=result['search_stats'])
                write(output/(record['date']+'_result.json'),result)
            results.append(row)
            write(output/'summary.json',results)
            print(json.dumps({k:v for k,v in row.items() if k not in ('stats','validation')},ensure_ascii=False),flush=True)


if __name__ == '__main__':
    main()
