"""按库存快照逐份测试快速移库，保留生产入口的校验和结果保存。"""
import argparse
import csv
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import re
import sys
from time import perf_counter
from unittest.mock import patch

from apps import relocation_api
from apps.warehouse_data import load_input
from core.algorithm_settings import SolverSettings, read_settings
from core.location_catalog import project_scope
from core.settings_scope import use_scope
from core.warehouse_config import default_warehouse


ROOT = Path(__file__).resolve().parents[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=ROOT / 'data/testing/武汉联众_20260901-20261009_每日库存与订单/库存快照')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--max-columns', type=int, default=5)
    parser.add_argument('--max-tasks', type=int, default=20)
    parser.add_argument('--backend', choices=('heuristic', 'ortools', 'copt'), default='heuristic')
    parser.add_argument('--time-limit', type=float)
    parser.add_argument('--threads', type=int)
    parser.add_argument('--layer-weight', type=float)
    parser.add_argument('--start-date', type=date.fromisoformat)
    parser.add_argument('--end-date', type=date.fromisoformat)
    args = parser.parse_args(argv)
    relocation_api.Workload(max_columns=args.max_columns, max_tasks=args.max_tasks)
    if args.start_date and args.end_date and args.start_date > args.end_date:
        parser.error('开始日期不能晚于结束日期')
    overrides = {key: value for key, value in dict(time_limit_s=args.time_limit, threads=args.threads,
                                                 layer_weight=args.layer_weight).items() if value is not None}
    SolverSettings(**overrides)
    files = sorted(args.input.glob('*.xlsx'))
    if args.start_date or args.end_date:
        files = [file for file in files if
                 (not args.start_date or file_date(file) >= args.start_date) and
                 (not args.end_date or file_date(file) <= args.end_date)]
    if not files:
        parser.error('所选目录及日期范围没有 XLSX 库存文件')
    if args.output is None:
        args.output = ROOT / 'results/testing' / f'quick-relocation-{args.backend}-{datetime.now():%Y%m%d-%H%M%S-%f}'
    args.output.mkdir(parents=True, exist_ok=False)
    print(f'Results: {args.output.resolve()} ({len(files)} snapshots)', flush=True)
    records = []
    original_plan = relocation_api.plan
    warehouse = default_warehouse()
    for file in files:
        started = perf_counter()
        content = file.read_bytes()
        data = load_input('inventory', content, file.name)
        load_s = perf_counter() - started
        projects = {(r['warehouse_code'], r['project_name']) for r in data['rows']}
        if len(projects) != 1:
            raise ValueError(f'{file.name}：本脚本要求单仓库、单项目库存')
        warehouse_code, project = projects.pop()
        scope = dict(org_code=str(warehouse['orgCode']), warehouse_code=warehouse_code,
                     project_code=project_scope(project))
        with use_scope(scope):
            config = {**read_settings()['relocation'], **overrides, 'backend': args.backend}
        algorithm_s = 0

        def timed_plan(*values, **kwargs):
            nonlocal algorithm_s
            begin = perf_counter()
            try:
                return original_plan(*values, **kwargs)
            finally:
                algorithm_s = perf_counter() - begin

        request = relocation_api.Request(inventory=data['rows'], settings_scope=scope,
                                        options=dict(max_columns=args.max_columns, max_tasks=args.max_tasks))
        begin = perf_counter()
        with patch.object(relocation_api, 'read_solver_settings', return_value={'relocation': config}), \
                patch.object(relocation_api, 'plan', side_effect=timed_plan):
            result = relocation_api.generate(request, args.output / 'runs')
        generate_s = perf_counter() - begin
        summary = result.get('summary', {})
        if result['status'] == 'feasible':
            assert summary['task_count'] <= args.max_tasks
            assert summary['occupied_before'] - summary['occupied_after'] == summary['net_saved_slots']
        row = dict(date=str(file_date(file)), filename=file.name,
                   sha256=hashlib.sha256(content).hexdigest(), project=project, status=result['status'],
                   optimality=result.get('optimality'),
                   algorithm_s=round(algorithm_s, 6), load_s=round(load_s, 6),
                   generate_s=round(generate_s, 6), total_s=round(perf_counter()-started, 6),
                   occupied_before=summary.get('occupied_before'), occupied_after=summary.get('occupied_after'),
                   saved_slots=summary.get('net_saved_slots'), task_count=summary.get('task_count'),
                   candidate_count=result.get('candidate_count'), run_id=result['run_id'],
                   message=result.get('message'), import_warnings=data['warnings'], settings=config)
        records.append(row)
        passed = [r for r in records if r['status'] == 'feasible']
        times = [r['algorithm_s'] for r in passed]
        (args.output / 'summary.json').write_text(json.dumps(dict(
            created_at=datetime.now().astimezone().isoformat(), max_columns=args.max_columns,
            max_tasks=args.max_tasks, independent_snapshots=True, records=records,
            overall=dict(expected=len(files), completed=len(records), passed=len(passed), failed=len(records)-len(passed),
                         algorithm_mean_s=sum(times)/len(times) if times else None,
                         algorithm_min_s=min(times, default=None), algorithm_max_s=max(times, default=None),
                         saved_slots_mean=sum(r['saved_slots'] for r in passed)/len(passed) if passed else None)),
            ensure_ascii=False, indent=2), encoding='utf-8')
        headers = dict(date='日期', filename='库存文件', project='项目', status='状态', optimality='最优性',
                       algorithm_s='算法耗时秒', load_s='文件解析耗时秒', generate_s='规划及保存耗时秒',
                       total_s='总耗时秒', occupied_before='移库前占用货位', occupied_after='移库后占用货位',
                       saved_slots='节省货位', task_count='任务数', candidate_count='候选组合数',
                       run_id='结果编号', message='说明')
        with (args.output / 'summary.csv').open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(headers.values())
            writer.writerows([[record[key] for key in headers] for record in records])
        print(json.dumps({k: v for k, v in row.items() if k not in (
            'sha256', 'import_warnings', 'settings')}, ensure_ascii=False), flush=True)
    print(f'Results: {args.output.resolve()} / summary.csv, summary.json', flush=True)
    return int(any(r['status'] != 'feasible' for r in records))


def file_date(file):
    return date.fromisoformat(re.search(r'\d{4}-\d{2}-\d{2}', file.name).group())


if __name__ == '__main__':
    sys.exit(main())
