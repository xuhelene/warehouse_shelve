"""汇总深度/快速配对基准；保留历史与本机复测两个比较口径。"""
import argparse
import csv
import json
from pathlib import Path

from tools.benchmark_deep_relocation import HISTORY, stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--deep', type=Path, required=True)
    parser.add_argument('--quick', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    deep = json.loads((args.deep / 'summary.json').read_text(encoding='utf-8'))
    quick = json.loads((args.quick / 'summary.json').read_text(encoding='utf-8'))
    environment = json.loads((args.deep / 'manifest.json').read_text(encoding='utf-8'))
    records = quick['records'] + deep['records']
    historical = {}
    for backend, folder in HISTORY.items():
        data = json.loads((folder / 'summary.json').read_text(encoding='utf-8'))
        rows = []
        for row in data['records']:
            result = json.loads((folder / 'runs' / row['run_id'] / 'result.json').read_text(encoding='utf-8'))
            summary = result['summary']
            rows.append(dict(mode='historical_' + backend, date=row['date'], sha256=row['sha256'],
                             status=result['status'], algorithm_s=row['algorithm_s'], total_s=row['total_s'],
                             saved_slots=summary['net_saved_slots'], down_count=sum(not t['returns_full_pallet'] for t in result['tasks']),
                             manual_boxes=float(summary['manual_boxes']), distance_m=summary['total_distance']))
        historical[backend] = rows
    records += [r for rows in historical.values() for r in rows]
    modes = sorted({r['mode'] for r in records})
    groups = {}
    for mode in modes:
        rows = [r for r in records if r['mode'] == mode]
        good = [r for r in rows if r['status'] == 'feasible']
        groups[mode] = dict(passed=len(good), failed=len(rows) - len(good),
                            metrics={k: stats([r[k] for r in good]) for k in ('algorithm_s','total_s','saved_slots','down_count','manual_boxes','distance_m')})
    daily, comparisons = [], {}
    for mode in deep['groups']:
        current = {r['date']: r for r in deep['records'] if r['mode'] == mode and r['status'] == 'feasible'}
        for base in ('historical_heuristic', 'historical_ortools', 'historical_copt', 'quick_heuristic', 'quick_ortools'):
            ref = {r['date']: r for r in records if r['mode'] == base and r['status'] == 'feasible'}
            paired = sorted(set(current) & set(ref))
            deltas = []
            for day in paired:
                a, b = current[day], ref[day]
                if a['sha256'] != b['sha256']:
                    raise ValueError('配对文件指纹不一致')
                delta = a['saved_slots'] - b['saved_slots']
                deltas.append(delta)
                daily.append(dict(deep_mode=mode, baseline=base, date=day, deep_saved=a['saved_slots'], quick_saved=b['saved_slots'],
                                  saved_delta=delta, deep_down=a['down_count'], quick_down=b['down_count'],
                                  deep_algorithm_s=a['algorithm_s'], quick_algorithm_s=b['algorithm_s'],
                                  deep_total_s=a['total_s'], quick_total_s=b['total_s']))
            comparisons[mode + '_vs_' + base] = dict(pairs=len(paired), missing_deep=sorted(set(ref)-set(current)),
                                                   missing_baseline=sorted(set(current)-set(ref)),
                                                   saved_more=sum(d > 0 for d in deltas), saved_equal=sum(d == 0 for d in deltas),
                                                   saved_less=sum(d < 0 for d in deltas), saved_delta=stats(deltas))
    analysis = dict(groups=groups, comparisons=comparisons)
    (args.deep / 'comparison.json').write_text(json.dumps(analysis, ensure_ascii=False, indent=2), encoding='utf-8')
    with (args.deep / 'daily_comparison.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, list(daily[0]))
        writer.writeheader(); writer.writerows(daily)
    names = dict(historical_heuristic='快速启发式·历史报告', historical_ortools='快速OR-Tools·历史报告', historical_copt='快速COPT·历史服务器',
                 quick_heuristic='快速启发式·本机复测', quick_ortools='快速OR-Tools·本机复测')
    primary = next(iter(deep['groups']))
    main_group = groups[primary]
    saved_mean = main_group['metrics']['saved_slots']['mean']
    baseline_mean = groups['historical_ortools']['metrics']['saved_slots']['mean']
    lines = ['# 深度移库VNS与快速移库对比测试', '',
             f"深度VNS完成{main_group['passed']}份可行、经复核的方案，失败{main_group['failed']}份。平均每份预计净节省{saved_mean:.2f}个货位，比原快速精确后端平均多{saved_mean-baseline_mean:.2f}个（{(saved_mean/baseline_mean-1)*100:.2f}%）；平均最终下移{main_group['metrics']['down_count']['mean']:.2f}托。", '',
             '本次使用原快速报告的39份客户来源库存快照，逐日独立规划、不回写。数据由客户快照及历史流水回推、归一化而来，适合功能测试，不是现场逐日实盘。', '',
             '深度VNS每份60秒上限、seed=0、单线程，不限制距离或任务数；快速仍为5列（5.75米）、最多20项、60秒上限。层间权重1，规格、借位及业务规则使用对应历史快照的留档值。', '',
             '本机快速复测保留原threads=8配置，但启发式及当前OR-Tools SCIP实现实际为单线程；不将配置线程数当作实际并行度。', '',
             '深度第一目标是最终留一层的原高层尾托数，快速精确后端第一目标为当前局部候选中的任务数。净节省货位作为共同结果指标比较，不将两种业务模式当作相同优化问题，不宣称VNS最优。', '',
             '## 汇总', '',
             '| 模式 | 通过/总数 | 算法均值秒 | 算法中位数秒 | 算法P95秒 | 总体均值秒 | 平均节省货位 | 平均最终下移托数 | 平均人工箱数 |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for mode in ['historical_heuristic','historical_ortools','historical_copt','quick_heuristic','quick_ortools'] + list(deep['groups']):
        g = groups[mode]; m = g['metrics']
        label = names.get(mode, '深度VNS·' + mode.removeprefix('deep_'))
        lines.append(f"| {label} | {g['passed']}/{g['passed']+g['failed']} | {m['algorithm_s']['mean']:.3f} | {m['algorithm_s']['median']:.3f} | {m['algorithm_s']['p95']:.3f} | {m['total_s']['mean']:.3f} | {m['saved_slots']['mean']:.2f} | {m['down_count']['mean']:.2f} | {m['manual_boxes']['mean']:.2f} |")
    lines += ['', '算法时间均指规划函数外部计时，不是优化器内核时间。深度函数额外包含一次库存归一化、动作解码和重放，快速函数包含候选、求解及预计库存校验；总体时间含文件解析、业务准备、规划和保存，不含基准程序额外的独立复核。60秒不是HTTP硬超时。P95采用最近秩法。', '',
              '历史COPT来自服务器，不与本机耗时作速度排名。每份只运行一次，受截止时间控制的VNS可能受系统负载影响；未测方差或置信区间。', '',
              '## 逐日配对', '',
              '| 深度模式 | 快速参照 | 配对数 | 深度多节省/相同/少节省 | 平均节省差 | 最大单日减少 | 最大单日增加 |',
              '|---|---|---:|---:|---:|---:|---:|']
    for key, c in comparisons.items():
        mode, base = key.split('_vs_')
        d = c['saved_delta']
        lines.append(f"| {mode} | {names[base]} | {c['pairs']} | {c['saved_more']}/{c['saved_equal']}/{c['saved_less']} | {d['mean']:+.2f} | {min(0,d['min']):+.0f} | {max(0,d['max']):+.0f} |")
    lines += ['', '各日为独立快照，不能把39天的节省量相加解释为持续腾出的不重复货位。深度下移托数与净节省货位分开统计；独立下移可不节省总货位，合成整托回高层可节省货位但不计最终下移。', '',
              '## 每日结果', '',
              '| 日期 | 深度算法秒 | 深度总体秒 | 深度节省 | 深度下移托数 | 快速启发式节省 | 快速精确后端节省 | 比快速精确后端多节省 |',
              '|---|---:|---:|---:|---:|---:|---:|---:|']
    primary = next(iter(deep['groups']))
    h = {r['date']: r for r in historical['heuristic']}
    exact = {r['date']: r for r in historical['ortools']}
    for row in deep['records']:
        if row['mode'] == primary and row['status'] == 'feasible':
            day = row['date']
            lines.append(f"| {day} | {row['algorithm_s']:.3f} | {row['total_s']:.3f} | {row['saved_slots']} | {row['down_count']} | {h[day]['saved_slots']} | {exact[day]['saved_slots']} | {row['saved_slots']-exact[day]['saved_slots']:+d} |")
    lines += ['', '## 深度计时及实际搜索覆盖', '',
              '| 模式 | 算法最小秒 | 算法最大秒 | 算法合计秒 | 总体合计秒 |',
              '|---|---:|---:|---:|---:|']
    for mode in deep['groups']:
        metrics = groups[mode]['metrics']
        a, t = metrics['algorithm_s'], metrics['total_s']
        lines.append(f"| {mode} | {a['min']:.3f} | {a['max']:.3f} | {a['total']:.3f} | {t['total']:.3f} |")
        rows = [r for r in deep['records'] if r['mode'] == mode and r['status'] == 'feasible']
        coverage = {k: sum(r.get('search_stats', {}).get('neighborhoods', {}).get(k, 0) > 0 for r in rows)
                    for k in ('insert','relocate','swap','position','rebuild')}
        lines += ['', f"{mode}各邻域至少被访问一次的快照数（不是邻域内完整遍历数）：`{json.dumps(coverage, ensure_ascii=False)}`。结果仅反映实际完成的搜索，未访问的邻域不作为本批效果来源。", '']
    lines += ['', '## 验证与证据', '',
              '逐份核对原XLSX指纹及解析库存与历史输入一致；复用历史规格和规则。核对当前布局版本、逐行库存身份与数量、前后占用和下移数；深度还重建动作并独立重放，保存人工量精确分数。失败记录不混入均值，完整逐日CSV包含未配对项所需的原始记录。', '',
              f'- 深度原始输入/结果、环境、代码指纹、逐日汇总：`{args.deep.as_posix()}`。',
              f'- 本机快速复测：`{args.quick.as_posix()}`。',
              f'- 配对明细：`{(args.deep / "daily_comparison.csv").as_posix()}`；统计：`{(args.deep / "comparison.json").as_posix()}`。',
              '- 历史参照：[快速移库三算法测试报告](快速移库三算法测试报告_20261223.md)。', '',
              f"- 本机环境：{environment['platform']}，{environment['processor']}，{environment['logical_cpus']}个逻辑CPU，Python {environment['python']}，OR-Tools {environment['versions']['ortools']}。", '',
              'VNS通常会搜索到截止时间；快速模型会提前结束。因此表中深度耗时是本次60秒预算下的实际耗时，不能解释为必须等60秒才能得到第一个可行方案。', '',
              '未执行真实移库；托盘堆码稳定性、现场过道空间和实际作业工时不在本次验证范围。测试未修改模型、目标或业务配置。']
    args.report.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(json.dumps(dict(report=str(args.report), groups={k: dict(passed=v['passed'], failed=v['failed'],
                     saved=v['metrics']['saved_slots']['mean'], down=v['metrics']['down_count']['mean'],
                     algorithm_s=v['metrics']['algorithm_s']['mean'], total_s=v['metrics']['total_s']['mean'])
                     for k,v in groups.items()}, comparisons=comparisons), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
