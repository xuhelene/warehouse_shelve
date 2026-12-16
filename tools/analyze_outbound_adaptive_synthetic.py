"""汇总模拟分布实验，分开报告固定节点模型与完整业务调用。"""
import csv
import hashlib
import json
from math import ceil
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'results/testing/outbound_adaptive_distributions_20261215'
REPORT = ROOT / 'doc/ORTools按规模选择精确模型_数据分布模拟测试_20261215.md'
VARIANTS = ['current', 'capacity_cuts', 'adaptive']
NAMES = dict(current='当前弧模型', capacity_cuts='容量强化弧模型', adaptive='按规模选择精确模型')


def read(name):
    return json.loads((OUT / name).read_text(encoding='utf-8'))


def stats(rows, business=False):
    times = sorted(r['seconds'] for r in rows)
    return dict(runs=len(rows), validated=sum(r['checked' if business else 'validated'] for r in rows),
                mean_seconds=mean(times), median_seconds=median(times), p95_seconds=times[ceil(.95 * len(times)) - 1],
                max_seconds=max(times), proven=sum(r['optimal'] for r in rows),
                all_solver_optimal=sum(bool(r.get('stages')) and all(s['status'] == 'OPTIMAL' for s in r['stages']) for r in rows) if business else sum(r['optimal'] for r in rows),
                optimal_but_baseline_tasks=sum(s['status'] == 'OPTIMAL' and s['used_baseline'] for r in rows for s in r.get('stages', [])),
                reference_optimal=None if business else sum(abs(r['distance'] - r['reference']['optimum']) <= 1e-6 for r in rows))


def main():
    models, business = read('model_runs.json'), read('business_runs.json')
    cases = json.loads((ROOT / 'data/testing/outbound_adaptive_distributions_20261215.json').read_text(encoding='utf-8'))['model_cases']
    assert len(models) == len(cases) * 9 and len(business) == 7 * 9
    assert len({(r['id'], r['variant'], r['repeat']) for r in models}) == len(models)
    assert len({(r['id'], r['variant'], r['repeat']) for r in business}) == len(business)
    assert all(r['validated'] for r in models) and all(r['checked'] for r in business)
    summaries = {suite: {v: stats([r for r in rows if r['variant'] == v], suite == 'business') for v in VARIANTS}
                 for suite, rows in [('models', models), ('business', business)]}
    paired = []
    for suite, rows in [('models', models), ('business', business)]:
        for a in [r for r in rows if r['variant'] == 'adaptive']:
            b = next(r for r in rows if r['id'] == a['id'] and r['repeat'] == a['repeat'] and r['variant'] == 'current')
            proven = lambda r: bool(r['stages']) and all(s['status'] == 'OPTIMAL' for s in r['stages']) if suite == 'business' else r['optimal']
            paired.append(dict(suite=suite, id=a['id'], repeat=a['repeat'], current_seconds=b['seconds'],
                               adaptive_seconds=a['seconds'], seconds_delta=a['seconds'] - b['seconds'],
                               distance_delta=a['distance'] - b['distance'], current_proven=proven(b),
                               adaptive_proven=proven(a)))
    summary = dict(suites=summaries, quality_regressions=[r for r in paired if r['distance_delta'] > 1e-6],
                   proof_regressions=[r for r in paired if r['current_proven'] and not r['adaptive_proven']])
    case_means = {c['id']: {v: mean(r['seconds'] for r in models if r['id'] == c['id'] and r['variant'] == v)
                             for v in VARIANTS} for c in cases}
    summary['model_cases_faster_over_10pct'] = [name for name, values in case_means.items() if values['adaptive'] < .9 * values['current']]
    summary['model_cases_slower_over_10pct'] = [name for name, values in case_means.items() if values['adaptive'] > 1.1 * values['current']]
    (OUT / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    environment = read('environment.json')
    sources = [ROOT / name for name in environment['source_hashes']]
    sources.append(Path(__file__))
    environment['final_source_hashes'] = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources}
    for name, digest in environment['source_hashes'].items():
        if not name.startswith('tools'):
            assert environment['final_source_hashes'][name] == digest, name
    inputs = [ROOT / 'data/testing/outbound_adaptive_distributions_20261215.json',
              *sorted((ROOT / 'data/testing/outbound_adaptive_business_20261215').glob('*.json'))]
    environment['input_hashes'] = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}
    environment['logical_processors'] = 16
    environment['completed_cases'] = dict(models=30, business=7)
    environment['completed_runs'] = dict(models=len(models), business=len(business))
    (OUT / 'environment.json').write_text(json.dumps(environment, ensure_ascii=False, indent=2), encoding='utf-8')
    with (OUT / 'paired_comparison.csv').open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(paired[0]))
        writer.writeheader()
        writer.writerows(paired)
    lines = ['# OR-Tools 按规模选择精确模型：数据分布分析与模拟测试', '',
             '日期：2026-12-15。固定上轮14节点、1000条候选阈值，本轮没有重新调阈值，没有修改正式求解器、默认配置或历史综合报告。', '',
             '## 方法适用性分析', '',
             '“规模”应指完成FIFO选货、整托直送和基线分托之后，实际进入每个货主路径子问题的节点及合法单托子集数量，不是原始订单行数。相同节点数可能有完全不同的计算难度。', '',
             '| 数据分布 | 预期表现与风险 |', '| --- | --- |',
             '| 中小节点数、容量适度紧、合法组合较少 | 路线枚举可压缩路线排序搜索；容量差异导致原弧模型证明困难时可能收益明显。 |',
             '| 容量宽松、每条明细只占很小容量 | 合法子集趋近2^n−1；10节点已可能有1023条候选，超过阈值。枚举后切换仍有额外开销。 |',
             '| 999/1000/1001条候选的阈值附近 | 仅差一条候选即可切换模型，但求解难度并不随候选数单调变化；阈值内也可能选到较慢模型。 |',
             '| 同货位、同容量、大量等价节点 | 多个子集可能对应相同成本；路线变量多于原弧变量，枚举不能消除所有等价组合，可能退化。 |',
             '| 节点很多但每个节点几乎占满一托 | 合法组合虽少，14节点上限仍直接使用弧模型；原弧模型可能已极快，新增容量约束反而增加开销。 |',
             '| 距离平坦、同货位、聚集或分散 | 相同候选数仍有不同的成本结构、对称性及下界，不能仅凭数量预测快慢。 |',
             '| 混合SKU容量、大小尾托混合 | 单托受其最小SKU容量约束，组合结构不规则；精确路线模型可能改善证明，也可能因候选膨胀而切换。 |',
             '| 小数数量、恰好满托与微量超限 | 合法子集数量可能突变，应使用精确数量；本轮不放宽容量容差。 |',
             '| 多货主/多订单共享请求预算 | 逐任务枚举和切换的时间会累积，影响后续货主；单个模型的收益不能直接代表完整请求收益。 |', '',
             '等箱量q、等容量C时，最多同托节点数为k=floor(C/q)，合法候选数为sum(C(n,j), j=1..min(n,k))。例如12节点最多同托4个时是793条，最多同托5个时变为1585条。枚举开销还与访问的子集、子集内部路线排序计算有关，候选上限不能等同于时间上限。', '',
             '完整路线模型对每个合法节点子集只保留最短闭合路线；固定节点覆盖关系、容量和距离可加时保留最优值。这个结论不自动覆盖增加时窗、跨路线依赖或整托等业务规则变更后的新问题。本轮沿用现有规则。', '',
             '## 环境和测试设计', '',
             '- Windows 10.0.26300，AMD64 Family 25 Model 117，16逻辑处理器；Python 3.10.20、OR-Tools 9.14.6206。机器和源码摘要见environment.json。',
             '- 30个固定节点模型用例×3版×3轮=270次；7个完整业务用例×3版×3轮=63次。三版为当前弧模型、容量强化弧模型和按规模选择精确模型。',
             '- 每模型或完整请求10秒共享预算、8线程，轮换版本执行顺序。没有放宽间隙或缩短单货主搜索上限。P95使用最近秩法，重复3轮，未计算统计置信区间。',
             '- 模型计时含枚举、建模、相同贪心初解提示、求解和路线解码；不含输入读取、独立最优值计算、校验和写盘。完整业务计时另含FIFO、整托直送及结果重建，两种口径不合并。',
             '- 模型用例覆盖2～32节点；999/1000/1001候选用10个箱量为2^i的节点和相应同容量构造。顺序扰动同时重排节点标识及箱量，保证对应同一个问题。距离用固定整数度量，包含直线、网格、平坦距离和固定种子聚集/随机坐标。',
             '- 所有模型用例有独立最优值：独立子集最短路线和集合分割动态规划；32节点互不兼容例用独立单托距离求和，15节点宽松直线例用2×最远距离。独立参考计算不调用被测枚举器或CP-SAT。',
             '- 完整业务用例检验数量守恒、FIFO、容量、缺货、路线完整性和货主/订单隔离；不将按单和按波次的距离互比。完整业务的OPTIMAL仅指固定选货与基线拆分后的路径模型。', '',
             '## 汇总结果', '']
    for suite, title in [('models', '固定节点模型'), ('business', '完整业务调用')]:
        lines += [f'### {title}', '', '| 版本 | 通过 | 平均/秒 | P95/秒 | 最慢/秒 | 模型均OPTIMAL | OPTIMAL且无回退 |',
                  '| --- | ---: | ---: | ---: | ---: | ---: | ---: |']
        for variant in VARIANTS:
            s = summaries[suite][variant]
            lines.append(f"| {NAMES[variant]} | {s['validated']}/{s['runs']} | {s['mean_seconds']:.3f} | {s['p95_seconds']:.3f} | {s['max_seconds']:.3f} | {s['all_solver_optimal']}/{s['runs']} | {s['proven']}/{s['runs']} |")
        lines += ['']
    lines += [f"按同用例同轮次配对，组合方法返回距离变差{len(summary['quality_regressions'])}次，当前版证明最优而组合版未证明最优{len(summary['proof_regressions'])}次。完整明细见paired_comparison.csv；这些结果不能解释成对任意输入的保证。", '',
              '### 测试后的判断', '',
              f"固定节点平均耗时从{summaries['models']['current']['mean_seconds']:.3f}秒降至{summaries['models']['adaptive']['mean_seconds']:.3f}秒，但完整业务均值从{summaries['business']['current']['mean_seconds']:.3f}秒升至{summaries['business']['adaptive']['mean_seconds']:.3f}秒。前者主要受少数难例收益影响，不能替代后者的结论。", '',
              f"30个固定节点场景中，按3轮平均耗时比较，组合方法快于当前模型10%以上的有{len(summary['model_cases_faster_over_10pct'])}个，慢10%以上的有{len(summary['model_cases_slower_over_10pct'])}个。这是观察性计数，不是统计显著性检验；毫秒级差异应看绝对耗时。", '',
              f"混合容量例：当前{case_means['mixed_capacity']['current']:.3f}秒、组合{case_means['mixed_capacity']['adaptive']:.3f}秒；同货位例：当前{case_means['same_slot']['current']:.3f}秒、组合{case_means['same_slot']['adaptive']:.3f}秒。候选数999/1000/1001三例，组合耗时依次为{case_means['columns_999']['adaptive']:.3f}/{case_means['columns_1000']['adaptive']:.3f}/{case_means['columns_1001']['adaptive']:.3f}秒，直接展示了阈值两侧的不连续性。", '',
              '因此，精确模型之间切换在数学上可保持问题最优值，但14节点和1000候选这两个阈值不足以保证性能优势。适合优先继续验证容量混合、原弧模型下界较弱且合法组合较少的任务；对原模型已很快、距离高度对称、候选数贴近上限和共享预算接近耗尽的输入，应保留原模型作为对照。尚不建议把当前阈值作为所有业务输入的统一默认规则。', '',
              '后续改进应单独验证三件事：超阈值时以原弧模型兜底，避免自动叠加容量约束；选择条件加入最大同托节点数、货位重复比例和容量分布等简单特征；共享预算不足时跳过枚举直接建原模型。它们仍应保持原有求解预算和最优性标准，不能用缩短搜索或放宽间隙代替性能验证。本轮只提出建议，未实现或宣称这些改动已经有效。', '',
              '## 固定节点用例明细', '',
              '各耗时为3轮均值。“证明”为当前/容量强化/组合三版的证明次数，各自分母为3。', '',
              '| 用例 | 节点 | 合法单托候选 | 当前/秒 | 容量强化/秒 | 组合/秒 | 证明 | 独立最优距离 |',
              '| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: |']
    case_rows = []
    for case in cases:
        rows = [r for r in models if r['id'] == case['id']]
        values = [stats([r for r in rows if r['variant'] == v]) for v in VARIANTS]
        ref = rows[0]['reference']
        lines.append(f"| {case['id']} | {len(case['boxes'])} | {ref['columns']} | " +
                     ' | '.join(f"{v['mean_seconds']:.3f}" for v in values) +
                     f" | {'/'.join(str(v['proven']) for v in values)} | {ref['optimum']} |")
        case_rows.append(dict(id=case['id'], group=case['group'], nodes=len(case['boxes']), columns=ref['columns'],
                              stats=dict(zip(VARIANTS, values))))
    (OUT / 'case_summary.json').write_text(json.dumps(case_rows, ensure_ascii=False, indent=2), encoding='utf-8')
    lines += ['', '## 完整业务用例明细', '',
              '| 用例 | 当前/秒 | 容量强化/秒 | 组合/秒 | OPTIMAL且无回退次数（当前/强化/组合） | 实际建模节点（当前版首轮） |',
              '| --- | ---: | ---: | ---: | --- | --- |']
    for name in dict.fromkeys(r['id'] for r in business):
        rows = [r for r in business if r['id'] == name]
        values = [stats([r for r in rows if r['variant'] == v], True) for v in VARIANTS]
        current = next(r for r in rows if r['variant'] == 'current' and r['repeat'] == 1)
        nodes = [s.get('nodes', 'limit') for s in current['stages']]
        lines.append(f"| {name} | " + ' | '.join(f"{s['mean_seconds']:.3f}" for s in values) +
                     f" | {'/'.join(str(s['proven']) for s in values)} | {nodes} |")
    lines += ['', '## 判读与限制', '',
              '应同时看耗时、独立最优值、求解器证明状态及共享预算下后续任务的回退。找到独立最优值但求解器仍为FEASIBLE时，属于质量已达最优但没有完成最优性证明；不把它改记为OPTIMAL。相对慢几倍的毫秒级场景也应连同绝对耗时阅读。', '',
              '现有14节点和1000候选阈值来自上轮六个真实慢日期，本轮冻结阈值作分布外模拟验证。测试不证明最优阈值，不保证所有随机实例、机器或大规模输入有相同效果。完整业务只有7个构造场景，并非全日期复测。', '',
              '完整业务汇总将“模型均OPTIMAL”和“OPTIMAL且无回退”分开：现有后端用严格大于判断重建距离是否比基线差，多个小任务中出现69.1与69.09999999999998这样的浮点差异，导致求解器OPTIMAL仍使用基线。本轮保留现有逻辑，未把此类回退等同于CP-SAT证明失败，也未修改状态掩盖问题。', '',
              '两条初始顺序扰动用例曾只重排箱量而未同步货位，实际构成不同问题，已剔除并以保持节点身份的版本重测；弃用记录保留在retired_quantity_only_permutation.json，不进入本报告统计。', '',
              '共享预算压力场景首次生成时货主货位发生重叠，被输入校验拦截，未进入求解；已改为不重叠货位并重测。拦截日志保留在budget_input_validation_failure.log，不计入63次有效业务调用。', '',
              '## 文件与复现', '',
              '- 模型输入：data/testing/outbound_adaptive_distributions_20261215.json。',
              '- 完整业务输入：data/testing/outbound_adaptive_business_20261215/，7个JSON。',
              '- 结果：results/testing/outbound_adaptive_distributions_20261215/，含model_runs.json、business_runs.json、references.json、summary.json、case_summary.json、paired_comparison.csv和各次阶段记录。',
              '- 输入使用固定种子20261215，候选阈值不调优。默认模型测试会复用同目录已有成功记录；要全新测量需先选择独立结果目录。', '',
              '```powershell',
              '.\\.venv-docker\\Scripts\\python.exe tools/benchmark_outbound_adaptive_synthetic.py generate',
              '.\\.venv-docker\\Scripts\\python.exe tools/benchmark_outbound_adaptive_synthetic.py models',
              '.\\.venv-docker\\Scripts\\python.exe tools/benchmark_outbound_adaptive_synthetic.py business',
              '.\\.venv-docker\\Scripts\\python.exe tools/analyze_outbound_adaptive_synthetic.py',
              '```', '',
              '本报告为专项模拟实验，不替换历史综合测试报告；文档不进入Docker离线交付。', '']
    REPORT.write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(REPORT)


if __name__ == '__main__':
    main()
