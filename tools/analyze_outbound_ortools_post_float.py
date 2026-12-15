"""汇总浮点修复后的四组复测，分别报告全量真实波次、慢例及模拟数据。"""
import csv
import hashlib
import json
from math import ceil, fsum, ulp
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'results/testing/outbound_ortools_post_float_comparison_20261215'
REPORT = ROOT / 'doc/ORTools浮点修复后基线与两类优化复测_20261215.md'
VARIANTS = ['baseline', 'budget2', 'adaptive', 'adaptive_budget2']
NAMES = dict(baseline='浮点修复后基线', budget2='仅调整预算分配', adaptive='仅按规模选模型',
             adaptive_budget2='预算分配＋模型选择')


def read(name):
    return json.loads((OUT / name).read_text(encoding='utf-8'))


def proven(row):
    if row['suite'] == 'synthetic_model':
        return row['optimal']
    return bool(row['stages']) and all(s['status'] == 'OPTIMAL' for s in row['stages'])


def no_model(row):
    return row['suite'] != 'synthetic_model' and not row['stages']


def tolerance(a, b):
    terms = max(1, sum(s['nodes'] for s in a.get('profiles', [])), sum(s['nodes'] for s in b.get('profiles', [])))
    return 4 * terms * max(ulp(a['distance']), ulp(b['distance']))


def stats(rows):
    times = sorted(r['seconds'] for r in rows)
    return dict(runs=len(rows), checked=sum(r['checked'] for r in rows), cases=len({r['id'] for r in rows}),
                mean_seconds=mean(times), median_seconds=median(times), p95_seconds=times[ceil(.95 * len(times)) - 1],
                max_seconds=max(times), modeled_runs=sum(not no_model(r) for r in rows),
                proven_runs=sum(proven(r) for r in rows), no_model_runs=sum(no_model(r) for r in rows),
                no_baseline_fallback_runs=sum((r['optimal'] if r['suite'] == 'synthetic_model' else
                     bool(r['stages']) and all(s['status'] == 'OPTIMAL' and not s['used_baseline'] for s in r['stages'])) for r in rows),
                fallback_tasks=sum(r.get('fallback_tasks', int(r.get('used_baseline', False))) for r in rows),
                limited_runs=sum((r['status'] in ['FEASIBLE', 'UNKNOWN', 'BUILD_LIMIT'] if r['suite'] == 'synthetic_model' else
                     any(s['status'] in ['FEASIBLE', 'UNKNOWN', 'time_limit'] for s in r['stages'])) for r in rows),
                mean_distance=mean(r['distance'] for r in rows),
                mean_cp_solve_seconds=mean(r.get('solve_seconds', fsum(s.get('solve_seconds', 0) for s in r.get('stages', []))) for r in rows))


def main():
    rows = read('runs.json')
    env = read('environment.json')
    expected = dict(real_wave=26 * 4 * env['real_repeats'], synthetic_business=7 * 4 * env['synthetic_repeats'],
                    synthetic_model=30 * 4 * env['synthetic_repeats'])
    assert all(sum(r['suite'] == suite for r in rows) == count for suite, count in expected.items()), expected
    assert len(rows) == len({(r['suite'], r['id'], r['variant'], r['repeat']) for r in rows})
    assert all(r['checked'] for r in rows)
    for name, digest in env['source_hashes'].items():
        assert hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == digest, name
    subsets = dict(real_all=[r for r in rows if r['suite'] == 'real_wave'],
                   real_slow=[r for r in rows if r['suite'] == 'real_wave' and r['id'] in env['slow_dates']],
                   synthetic_business=[r for r in rows if r['suite'] == 'synthetic_business'],
                   synthetic_model=[r for r in rows if r['suite'] == 'synthetic_model'])
    summary = {name: {v: stats([r for r in values if r['variant'] == v]) for v in VARIANTS}
               for name, values in subsets.items()}
    pairs = []
    for row in rows:
        if row['variant'] == 'baseline':
            continue
        base = next(r for r in rows if r['suite'] == row['suite'] and r['id'] == row['id'] and
                    r['repeat'] == row['repeat'] and r['variant'] == 'baseline')
        delta = row['distance'] - base['distance']
        error = tolerance(row, base)
        pairs.append(dict(suite=row['suite'], id=row['id'], repeat=row['repeat'], variant=row['variant'],
                          baseline_seconds=base['seconds'], seconds=row['seconds'], seconds_delta=row['seconds'] - base['seconds'],
                          baseline_distance=base['distance'], distance=row['distance'], distance_delta=delta,
                          distance_tolerance=error, quality_worse=delta > error, quality_better=delta < -error,
                          baseline_proven=proven(base), proven=proven(row)))
    quality = {name: {v: dict(worse=sum(p['quality_worse'] for p in pairs if p['variant'] == v and
                       any(r['suite'] == p['suite'] and r['id'] == p['id'] for r in values)),
                       better=sum(p['quality_better'] for p in pairs if p['variant'] == v and
                       any(r['suite'] == p['suite'] and r['id'] == p['id'] for r in values)))
                     for v in VARIANTS[1:]} for name, values in subsets.items()}
    save = lambda path, value: path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    save(OUT / 'summary.json', dict(metrics=summary, paired_quality=quality, effective_runs=len(rows),
                                   input_rejections=read('input_rejections.json')))
    with (OUT / 'paired_comparison.csv').open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(pairs[0]))
        writer.writeheader()
        writer.writerows(pairs)
    lines = ['# OR-Tools 浮点修复后：基线、预算分配与精确模型选择复测', '',
             '日期：2026-12-15。全部结果为浮点修复后的新运行，历史结果未复用或覆盖。三种主方案独立比较，第四组补测两种优化叠加。', '',
             '## 四组定义', '',
             '| 组别 | 路径模型 | CP-SAT时间分配 |', '| --- | --- | --- |',
             '| 基线 | 原弧模型；包含本次稳定求和和ULP比较修复 | 当前任务使用请求剩余时间，波次整体共享10秒 |',
             '| 仅调整预算分配 | 与基线相同 | 每个任务/货主的求解调用最多2秒，且不超过请求剩余时间 |',
             '| 仅按规模选模型 | 最多14节点、完整合法单托候选不超过1000时选完整路线组合，否则容量强化弧模型 | 与基线相同 |',
             '| 两者叠加 | 与模型选择组相同 | 与2秒预算组相同 |', '',
             '四组均为8线程、请求共享10秒，保留最优性标准，不放宽间隙。2秒上限只限制CP-SAT求解调用；选货、建模、枚举和解码仍计入请求总预算。模型选择没有吸收上轮报告提出的改进建议，仍冻结原实验规则。实验替换仅限独立进程，正式默认配置不变。', '',
             '## 测试环境与数据', '',
             f"- Python {env['python'].splitlines()[0]}；OR-Tools {env['ortools']}；{env['platform']}；{env['processor']}，8线程。详细版本和源码SHA-256见environment.json。",
             f"- 实际数据：重放武汉联众历史原始请求快照，2026-09-01至10-09，共26个有效非空波次日期，每组每日期{env['real_repeats']}次，即每组260次；六个原慢日期作为子集单列，不重复计入总量。",
             '- 09-19的SKU 52000012仍缺有效托含量，在预检时拒绝一次，四组各10次计划运行均跳过，不调用求解器、不进入计时统计；不把40次计划运行记为40次实际求解。历史12个无出库日期不调用求解器。未编造托含量。',
             f"- 模拟数据：7个完整业务场景和30个固定节点分布场景，每组每场景{env['synthetic_repeats']}次，分别为每组21次和90次。",
             '- 同一场景、同一轮次轮换四个版本顺序，所有求解顺序串行执行；未并行跑其他性能测试。真实输入及有效布局另存结果目录。',
             '- 原始请求快照可能保留历史1线程等参数，本轮统一覆盖为上表参数；每次实际CP-SAT时限和线程数由观测类记录在solver_limits中，已断言检查。',
             '- 实际/完整业务计时为完整后端调用，含FIFO、整托直送、枚举、建模、求解和重建；固定节点模型计时仅含枚举、建模、提示、求解及解码。排除读取、独立最优值计算、验证和写盘。两类口径分开，不混合求平均。',
             '- 10秒和2秒是搜索时间预算，不是整次调用的硬响应上限；退出与结果重建仍有开销。最慢耗时保留原始测量值，不按时限截断。',
             '- P95采用最近秩法。多线程搜索有随机波动；不将差异解释为统计显著性。', '',
             '## 指标含义', '',
             '“证明最优”按求解器实际状态统计：一次调用的全部实际建模任务均为OPTIMAL。无需建模的直送请求另计，既不作为证明失败，也不作为CP-SAT证明成功。证明范围为固定选货/原始节点下的分托路径模型，不是整个仓库库存选择的全局最优。', '',
             '“回退任务”是使用基线路线的任务数，与未证明最优不是同一指标。基线与重建距离使用修复后的稳定求和及机器精度比较规则；质量配对比较也使用随数量和ULP缩放的容差。', '']
    real, slow, business = summary['real_all'], summary['real_slow'], summary['synthetic_business']
    lines += ['## 主要结论', '',
              f"在全部真实波次上，修复后基线平均{real['baseline']['mean_seconds']:.3f}秒，预算分配{real['budget2']['mean_seconds']:.3f}秒，独立模型选择{real['adaptive']['mean_seconds']:.3f}秒；证明最优为{real['baseline']['proven_runs']}/{real['baseline']['modeled_runs']}、{real['budget2']['proven_runs']}/{real['budget2']['modeled_runs']}、{real['adaptive']['proven_runs']}/{real['adaptive']['modeled_runs']}。",
              f"与先前约2.3秒/0.8秒/0.37秒的讨论对应的是六个慢日期子集，本轮新值分别为{slow['baseline']['mean_seconds']:.3f}/{slow['budget2']['mean_seconds']:.3f}/{slow['adaptive']['mean_seconds']:.3f}秒，不能与26日总体均值混比。",
              '预算分配仍是减少长任务搜索时间的策略；修复浮点误差并不会消除它对最优性证明及路线质量的取舍。模型选择在本次真实集保持了最优性证明，但不构成对全部分布的保证。', '',
              f"在模拟完整业务上，基线平均{business['baseline']['mean_seconds']:.3f}秒，预算组{business['budget2']['mean_seconds']:.3f}秒，模型选择{business['adaptive']['mean_seconds']:.3f}秒，叠加组{business['adaptive_budget2']['mean_seconds']:.3f}秒。真实集上的收益不能直接推广至模拟分布。", '']
    for v in VARIANTS[1:]:
        bad = [pair for pair in pairs if pair['variant'] == v and pair['quality_worse']]
        if bad:
            groups = sorted({(r['suite'], r['id']) for r in bad})
            lines.append(f"- {NAMES[v]}有{len(bad)}次配对距离变差，最大增加{max(r['distance_delta'] for r in bad):.3f}；发生在{groups}。详见配对CSV，不能宣称该策略始终保持路线质量。")
    lines += ['', '叠加组与独立模型选择组是不同方案；若两者耗时接近，应结合重复波动阅读，不能仅据微小均值差就认定叠加更优。本轮没有据结果重新调整策略。', '']
    titles = dict(real_all='全部有效实际波次', real_slow='六个原慢日期子集', synthetic_business='模拟完整业务', synthetic_model='模拟固定节点模型')
    for name, values in summary.items():
        lines += [f'## {titles[name]}', '',
                  '| 方案 | 次数 | 平均/秒 | 中位数/秒 | P95/秒 | 最慢/秒 | 证明最优/实际建模 | 无需建模 | 回退任务 |',
                  '| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |']
        for v in VARIANTS:
            s = values[v]
            lines.append(f"| {NAMES[v]} | {s['runs']} | {s['mean_seconds']:.3f} | {s['median_seconds']:.3f} | {s['p95_seconds']:.3f} | {s['max_seconds']:.3f} | {s['proven_runs']}/{s['modeled_runs']} | {s['no_model_runs']} | {s['fallback_tasks']} |")
        lines += ['', '| 方案 | 相对基线平均耗时变化 | 平均完整路线距离 | 距离变好次数 | 距离变差次数 |',
                  '| --- | ---: | ---: | ---: | ---: |']
        lines.append(f"| {NAMES['baseline']} | — | {values['baseline']['mean_distance']:.3f} | — | — |")
        for v in VARIANTS[1:]:
            s, baseline = values[v], values['baseline']
            q = quality[name][v]
            lines.append(f"| {NAMES[v]} | {(s['mean_seconds']/baseline['mean_seconds']-1)*100:+.1f}% | {s['mean_distance']:.3f} | {q['better']} | {q['worse']} |")
        lines += ['']
    lines += ['## 实际波次逐日对照', '',
              '每格为10次均值秒数；括号为证明最优次数。直送且无需建模的日期不显示为CP-SAT证明成功。', '',
              '| 日期 | 基线 | 仅预算 | 仅模型选择 | 两者叠加 |', '| --- | ---: | ---: | ---: | ---: |']
    per_case = []
    for day in dict.fromkeys(r['id'] for r in subsets['real_all']):
        values = {v: stats([r for r in subsets['real_all'] if r['id'] == day and r['variant'] == v]) for v in VARIANTS}
        lines.append(f"| {day} | " + ' | '.join(f"{values[v]['mean_seconds']:.3f} ({values[v]['proven_runs']}/{values[v]['modeled_runs']})" for v in VARIANTS) + ' |')
        per_case.append(dict(suite='real_wave', id=day, variants=values))
    for suite in ['synthetic_business', 'synthetic_model']:
        lines += ['', f'## {titles[suite]}逐场景对照', '',
                  '| 场景 | 基线均值/秒 | 仅预算/秒 | 仅模型选择/秒 | 两者叠加/秒 |',
                  '| --- | ---: | ---: | ---: | ---: |']
        for name in dict.fromkeys(r['id'] for r in subsets[suite]):
            values = {v: stats([r for r in subsets[suite] if r['id'] == name and r['variant'] == v]) for v in VARIANTS}
            lines.append(f"| {name} | " + ' | '.join(f"{values[v]['mean_seconds']:.3f}" for v in VARIANTS) + ' |')
            per_case.append(dict(suite=suite, id=name, variants=values))
    save(OUT / 'case_summary.json', per_case)
    lines += ['', '## 核验与归档', '',
              f"四组共{len(rows)}次有效运行均通过独立可行性/业务检查。固定节点模型另核对独立动态规划/解析最优值；返回FEASIBLE但恰好达到参考最优值，仍不改记为已证明最优。",
              '实际数据包含历史真实缺货日期，缺货按业务规则保留，能够正常规划的部分进入计时；缺规格而未调用求解器的输入不进入计时。', '',
              '结果目录：results/testing/outbound_ortools_post_float_comparison_20261215/。environment.json记录源码和参数，runs.json记录每次调用，summary.json为汇总，case_summary.json为逐场景统计，paired_comparison.csv为配对时间/距离差；各次result.json和metrics.json保留阶段状态、回退原因及实际CP-SAT时限。', '',
              '复现命令（已有同源成功记录会续跑；全新测量应另建结果目录）：', '',
              '```powershell', '.\\.venv-docker\\Scripts\\python.exe tools/benchmark_outbound_ortools_post_float.py',
              '.\\.venv-docker\\Scripts\\python.exe tools/analyze_outbound_ortools_post_float.py', '```', '',
              '本专项报告与历史正式报告分开归档；源码、线程数和计时口径不同的历史耗时不作为本轮对照。文档不进入Docker离线交付。', '']
    REPORT.write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps(dict(metrics=summary, paired_quality=quality), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
