"""离线复核三份原始模型和结果，与同输入归档比较，不执行求解。"""
import json
from fractions import Fraction
from types import SimpleNamespace

from ortools.sat import cp_model_pb2

from modules.relocation.deep_ortools_hint import audit_hint
from tools.benchmark_deep_relocation import ROOT, digest
from tools.compare_deep_relocation import score, write
from tools.verify_deep_complete_hint import DATES


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def main():
    testing = ROOT/'results/testing'
    root = testing/'deep-set-packing-20261225/runs_30s'
    manifest = read(root/'manifest.json')
    assert manifest['completed_runs'] == 3 and manifest['code_unchanged']
    assert all(digest((ROOT/f).read_bytes()) == h for f, h in manifest['code_sha256'].items())
    cases = read(root/'records.json')
    assert tuple(r['date'] for r in cases) == DATES
    old = read(testing/'deep-cpsat-local-iterative-20261225/runs_30s/records.json')
    vns = read(testing/'deep-ortools-vns-warm-20261224/runs_30s/records.json')
    audit = read(testing/'deep-model-review-20261225/audit.json')['cases']
    comparisons = []
    for r in cases:
        day, stats = r['date'], r['search_stats']
        reference = next(a for a in audit if a['date'] == day)
        assert reference['case_sha256'] == r['case_sha256']
        assert reference['useful_merges'] == stats['patterns'] and stats['variables'] == 1 + stats['patterns']
        assert reference['universal_empty'] == stats['empty']
        assert r['validation']['replay'] and r['validation']['inventory_conserved']
        assert stats['engine'] == 'CP-SAT set packing' and stats['threads'] == 1
        values = list(score(r))
        values[1] *= stats['quantity_scale']
        assert values == stats['objective_values']
        phases = [p for p in stats['phases'] if p['status'] != 'constant']
        checks = []
        for i, (phase, native) in enumerate(zip(phases, r['native'], strict=True), 1):
            path = root/day/f'native_{i}'
            model = cp_model_pb2.CpModelProto.FromString((path/'model.pb').read_bytes())
            response = cp_model_pb2.CpSolverResponse.FromString((path/'response.pb').read_bytes())
            assert native['workers'] == 1 and native['status'] == phase['status']
            assert all(p['proven'] for p in phases[:i-1])
            if i == 1:
                assert not model.solution_hint.vars
            else:
                assert len(model.solution_hint.vars) == len(model.variables)
                assert audit_hint(SimpleNamespace(proto=model))[1]['valid']
            if response.solution:
                assert len(response.solution) == len(model.variables)
                model.ClearField('solution_hint')
                model.solution_hint.vars.extend(range(len(response.solution)))
                model.solution_hint.values.extend(response.solution)
                _, info = audit_hint(SimpleNamespace(proto=model))
                assert info['valid'] and info['objective'] == response.objective_value == phase['value']
                assert response.best_objective_bound == phase['bound']
                assert phase['proven'] == (phase['value'] == phase['bound'])
            checks.append(dict(name=phase['name'], variables=len(model.variables),
                               constraints=len(model.constraints), assignment_checked=bool(response.solution)))
        pair = dict(date=day, checks=checks, budget_elapsed_s=r['prepare_inventory_s']+r['prepare_s']+r['solver_dispatch_s'],
                    quantity_proof_elapsed_s=r['prepare_inventory_s']+r['prepare_s']+phases[0]['elapsed_s']
                    if phases[0]['proven'] else None)
        for name, rows in [('local', old), ('vns', [a for a in vns if a['variant']=='VNS'])]:
            base = next(a for a in rows if a['date'] == day)
            assert base['case_sha256'] == r['case_sha256'] and base['source_count'] == r['source_count']
            assert base['time_limit_s'] == r['time_limit_s'] == 30 and base['threads'] == r['threads'] == 1
            assert base['validation']['replay'] and base['validation']['inventory_conserved']
            pair[name] = dict(run_id=base['run_id'], down=base['down_count'], saved=base['saved_slots'],
                              manual=base['exact_manual_boxes'], plan_s=base['algorithm_s'],
                              delta_down=r['down_count']-base['down_count'], delta_slots=r['saved_slots']-base['saved_slots'],
                              delta_manual=str(Fraction(r['exact_manual_boxes'])-Fraction(base['exact_manual_boxes'])),
                              improved=score(r)<score(base))
        comparisons.append(pair)
        print(pair)
    write(root/'comparison.json', comparisons)


if __name__ == '__main__':
    main()
