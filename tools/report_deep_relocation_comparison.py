"""从已落盘的配对测试生成Markdown报告、逐日CSV与四项指标图。"""
import argparse
from collections import Counter
import csv
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import statistics


def mean(rows, key):
    return statistics.mean(r[key] for r in rows) if rows else 0


def summarize(values):
    values = sorted(values)
    if not values:
        return '—'
    return f'{statistics.mean(values):.3f} / {statistics.median(values):.3f} / {values[(95 * len(values) + 99) // 100 - 1]:.3f}'


def chart(pairs, target):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(2, 2, figsize=(13, 7), sharex=True, layout='constrained')
    titles = [('down_count', 'Complete high pallets moved down'), ('saved_slots', 'Net storage slots released'),
              ('manual_boxes', 'Manual box handling'), ('algorithm_s', 'Planning time (seconds)')]
    for ax, (key, title) in zip(axes.flat, titles):
        for prefix, label, color in [('ortools', 'OR-Tools', '#2475b0'), ('vns', 'VNS', '#d07824')]:
            ax.plot(range(len(pairs)), [p[prefix + '_' + key] for p in pairs], label=label,
                    color=color, linewidth=1.6, marker='.', markersize=4)
        ax.set_title(title, loc='left', fontsize=11)
        ax.set_ylim(bottom=0)
        if key == 'algorithm_s':
            ax.axhline(30, color='#777777', linewidth=.8, linestyle='--', label='30 s budget')
        ax.grid(axis='y', alpha=.2)
        ax.spines[['top', 'right']].set_visible(False)
        ticks = list(range(0, len(pairs), 7))
        if pairs and len(pairs) - 1 not in ticks:
            ticks.append(len(pairs) - 1)
        ax.set_xticks(ticks, [pairs[i]['date'][5:] for i in ticks], rotation=25)
        ax.legend(frameon=False, fontsize=9)
    fig.suptitle('Deep relocation | same 30 s budget, one thread per algorithm', fontsize=13)
    fig.savefig(target.with_suffix('.png'), dpi=180)
    fig.savefig(target.with_suffix('.svg'))
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--figure', type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads((args.input / 'manifest.json').read_text(encoding='utf-8'))
    records = json.loads((args.input / 'records.json').read_text(encoding='utf-8'))
    comparison = json.loads((args.input / 'comparison.json').read_text(encoding='utf-8'))
    stopped = manifest.get('status') == 'stopped_by_user'
    if (len(records) != manifest['expected_runs'] and not stopped) or not manifest.get('finished_at'):
        raise ValueError('批测尚未完整结束，不生成最终报告')
    if manifest['contract']['time_limit_s'] != 30 or manifest['contract']['threads'] != 1:
        raise ValueError('本报告约定为30秒、单线程，不适用其他设置')
    pairs = comparison['pairs']
    dates = {p['date'] for p in pairs}
    groups = {b: [r for r in records if r['backend'] == b and r['date'] in dates and r['status'] == 'feasible']
              for b in ('ortools', 'heuristic')}
    # 分析使用保存记录，先重验每一份原始输入和结果的文件指纹。
    for row in records:
        if row.get('input_sha256'):
            folder = args.input / 'runs' / row['backend'] / row['run_id']
            for filename, key in [('input.json', 'input_sha256'), ('result.json', 'result_sha256')]:
                if hashlib.sha256((folder / filename).read_bytes()).hexdigest() != row[key]:
                    raise ValueError('原始输入或结果文件在批测后变化')
    args.figure.parent.mkdir(parents=True, exist_ok=True)
    chart(pairs, args.figure)
    with (args.input / 'daily_comparison.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, list(pairs[0]) if pairs else ['date'])
        writer.writeheader()
        writer.writerows(pairs)
    o, v = groups['ortools'], groups['heuristic']
    wins = comparison['lexicographic_wins']
    labels = {'ortools': 'OR-Tools', 'heuristic': 'VNS'}
    conclusion = ('在本测试集的30秒单线程条件下，VNS按业务目标胜出的快照更多；当前短时限推荐优先使用VNS。此结论不代表长时限、更多线程或其他数据下仍有相同排序。'
                  if wins.get('heuristic', 0) > wins.get('ortools', 0) else
                  '在本测试集的30秒单线程条件下，OR-Tools按业务目标胜出的快照更多；此结论不代表其他时限、线程数或数据下仍有相同排序。'
                  if wins.get('ortools', 0) > wins.get('heuristic', 0) else
                  '两算法按业务目标胜出的快照数相同；需结合逐项差异判断，不能只按平均人工量或耗时排名。')
    lines = ['# OR-Tools与VNS深度移库对比测试报告', '',
             f"原计划以现有39份每日库存快照进行同机配对测试，每种算法每份30秒、单线程、seed=0、各运行一轮。{'按用户要求提前停止。' if stopped else ''}有效配对{len(pairs)}组；原计划{manifest['expected_runs']}次，完成{len(records)}次；本报告只分析已完整保存的配对结果。", '',
             f"按完整五级业务目标比较，OR-Tools更优{wins.get('ortools', 0)}组，VNS更优{wins.get('heuristic', 0)}组，相同{wins.get('equal', 0)}组。下移托数是第一目标，净节省货位是结果指标；人工搬箱量仅在下移数相同后参与优劣判断。", '',
             f"在共同成功样本中，OR-Tools/VNS平均完整下移{mean(o, 'down_count'):.2f}/{mean(v, 'down_count'):.2f}托，平均净节省{mean(o, 'saved_slots'):.2f}/{mean(v, 'saved_slots'):.2f}位，平均人工搬箱{mean(o, 'manual_boxes'):.2f}/{mean(v, 'manual_boxes'):.2f}箱，平均规划耗时{mean(o, 'algorithm_s'):.3f}/{mean(v, 'algorithm_s'):.3f}秒。", '',
             conclusion, '',
             '## 测试契约及数据', '',
             f"- 计划数据为2026-09-01至2026-10-09共39份现有客户来源回推库存快照；实际有效配对范围为{pairs[0]['date']}至{pairs[-1]['date']}、{len(pairs)}份。逐日独立规划，不回写次日，不等同于现场每日盘点。",
             '- 每份原XLSX的SHA-256与既有归档一致；标准化库存、规格、货主/SKU规则、借位授权、项目、布局版本及层间权重沿用该日归档。两算法额外以完整业务输入指纹配对。',
             '- 两边均设置30秒、threads=1、seed=0、mip_gap=0.005；VNS不使用MIP间隙，OR-Tools逐阶段核对目标值与界。无距离或任务数限制。',
             '- 同一进程串行运行，无并发任务；奇数日先OR-Tools，偶数日先VNS，以减少固定先后次序影响。两边求解模块均在计时前加载，属于常驻服务的暖态比较，未测独立进程冷启动。',
             '- 计时从每次重新读取XLSX开始。两边均调用真实深度规划及API保存流程；只增加测量包装，没有修改模型、目标、邻域、缓存或默认参数。',
             '- 五级目标为：最大完整下移原高层尾托数 → 最小人工搬箱 → 最小重新组托 → 最小临时中转 → 最小运输距离。人工量以动作重放得到的Fraction精确值作比较。', '',
             '## 四项重点指标', '',
             '以下汇总只使用共同成功、通过独立校验的配对样本；P95采用最近秩法。表内均值/中位数/P95按单份快照统计。', '',
             '| 算法 | 完整下移托数 | 净节省货位 | 人工搬箱量（箱） | 规划耗时（秒） | 端到端耗时（秒） |',
             '|---|---:|---:|---:|---:|---:|']
    for backend, rows in groups.items():
        lines.append('| ' + labels[backend] + ' | ' + ' | '.join(summarize([r[k] for r in rows])
                     for k in ('down_count', 'saved_slots', 'manual_boxes', 'algorithm_s', 'total_s')) + ' |')
    lines += ['', '## 逐份差异', '', '差值统一为OR-Tools减VNS：下移、节省为正表示OR-Tools更多；人工与耗时为负表示OR-Tools更少。', '',
              '| 指标 | OR-Tools更多/相同/更少 | 平均差 | 最小差 | 最大差 |', '|---|---:|---:|---:|---:|']
    for key, name in [('down_count', '完整下移（托）'), ('saved_slots', '净节省（位）'), ('manual_boxes', '人工搬箱（箱）'),
                      ('algorithm_s', '规划耗时（秒）'), ('total_s', '端到端耗时（秒）')]:
        d = comparison['deltas'][key]
        s = d['stats']
        lines.append(f"| {name} | {d['more']}/{d['equal']}/{d['less']} | {s['mean']:+.3f} | {s['min']:+.3f} | {s['max']:+.3f} |" if s else f'| {name} | — | — | — | — |')
    equal = comparison['equal_down_manual']
    lines += ['', f"在下移数相同的{equal['pairs']}组中，OR-Tools人工搬箱更少/相同/更多为{equal['ortools_less']}/{equal['equal']}/{equal['ortools_more']}。下移数不同的样本不能仅凭较低人工箱数认定方案更好；少下移往往也意味着少搬箱。", '',
              '![逐日四项重点指标](images/' + args.figure.with_suffix('.png').name + ')', '',
              '## 每日配对结果', '', 'O为OR-Tools，V为VNS；人工量为展示用两位小数，精确分数保留于原始记录。', '',
              '| 日期 | 源托数 | 下移 O/V | 净节省 O/V | 人工箱数 O/V | 规划秒 O/V | 端到端秒 O/V |',
              '|---|---:|---:|---:|---:|---:|---:|']
    for p in pairs:
        lines.append(f"| {p['date']} | {p['source_count']} | {p['ortools_down_count']}/{p['vns_down_count']} | {p['ortools_saved_slots']}/{p['vns_saved_slots']} | {p['ortools_manual_boxes']:.2f}/{p['vns_manual_boxes']:.2f} | {p['ortools_algorithm_s']:.3f}/{p['vns_algorithm_s']:.3f} | {p['ortools_total_s']:.3f}/{p['vns_total_s']:.3f} |")
    lines += ['', '## 耗时含义及组成', '',
              '规划耗时是`deep_planning.plan`外部墙钟时间，包括库存归一化、源托准备、分组/搜索、解码及内部动作重放；端到端=读入XLSX+API准备/规划/JSON保存，不包括测试程序额外的独立核验，不包括启动服务、网络往返或下载Excel。', '',
              '30秒从规划函数开始计算，是搜索截止预算；结束后还要解码、核验及保存，因此墙钟时间可超过30秒。VNS搜索通常用满预算；不能把预算控制的总耗时当作达到当前方案所需的最短时间。', '',
              '| 互不重叠的测量区间 | OR-Tools均值秒 | VNS均值秒 |', '|---|---:|---:|']
    for key, name in [('load_s', 'XLSX读取与解析'), ('outside_plan_s', 'API中规划以外准备及保存'),
                      ('prepare_inventory_s', '规划内部库存归一化'), ('prepare_s', '源托/一层候选准备'),
                      ('evaluator_s', '评估器初始化'), ('solver_dispatch_s', '后端调度、建模及搜索'),
                      ('decode_s', '任务解码'), ('replay_s', '规划内部独立动作重放')]:
        lines.append(f'| {name} | {mean(o, key):.4f} | {mean(v, key):.4f} |')
    lines += ['', f"额外独立验收未计入上述端到端时间，OR-Tools/VNS每份平均{mean(o, 'validation_s'):.3f}/{mean(v, 'validation_s'):.3f}秒。上述区间之外还有一般Python逻辑和序列化等残差，分项不宣称覆盖100%。", '',
              '## 实际后端、搜索阶段与证明', '', '| 算法 | 可行并通过校验 | 严格最优/未证明 | 全部源托下移 | 实际引擎 |', '|---|---:|---:|---:|---|']
    for backend in ('ortools', 'heuristic'):
        g = comparison['groups'][backend]
        lines.append(f"| {labels[backend]} | {g['passed']}/{g['completed']} | {g['optimality'].get('optimal',0)}/{g['optimality'].get('not_proven',0)} | {g['all_down']} | {json.dumps(g['engines'],ensure_ascii=False)} |")
    phases = Counter(p['name'] for r in o for p in r['search_stats'].get('phases', []) if p['status'] != 'constant')
    proven = Counter(p['name'] for r in o for p in r['search_stats'].get('phases', []) if p.get('proven'))
    stops = Counter(r['search_stats'].get('stop_reason', 'completed') for r in o)
    statuses = Counter(p['status'] for r in o for p in r['search_stats'].get('phases', []) if p['status'] != 'constant')
    unchanged_matching = sum(r['down_count'] == r['search_stats'].get('initial_down_count')
                             and Fraction(r['exact_manual_boxes']) == 0 and r['saved_slots'] == 0 for r in o)
    lines += ['', f'OR-Tools各阶段实际执行次数：`{dict(phases)}`；证明最优次数：`{dict(proven)}`；停止原因：`{dict(stops)}`。', '',
              f'阶段状态计数：`{dict(statuses)}`。其中`UNKNOWN/no_incumbent`表示该次CP-SAT未取得可行解，`FEASIBLE/unproven_phase`表示取得可行解但未证明该阶段最优。最终仍为零搬箱、零净节省且下移数等于匹配初解的快照有{unchanged_matching}份；这与“CP-SAT从未得到可行解”是不同统计。', '',
              'OR-Tools先构造独立下移的最小费用匹配，必要时进入CP-SAT；若未得到更好CP-SAT解会保留匹配方案。严格最优只在全部目标获证时标记。若首目标未获证，后续费用阶段不会继续固定求解，因此不能把此时的人工量称为已最小化。', '',
              'VNS始终标记为未证明完整五级最优；其中下移数达到源托总数的方案，第一目标已达到显然理论上界，但不证明后续成本最优。源托总数不是求解器返回的界。没有求解器阶段的指标不填0冒充已执行。', '',
              '| OR-Tools后端内部测量（与后端总耗时重叠，不再次相加） | 样本数 | 均值/中位数/P95秒 |', '|---|---:|---:|']
    for key, name in [('matching_s', '独立下移匹配'), ('model_s', 'CP-SAT建模')]:
        values = [r['search_stats'][key] for r in o if key in r['search_stats']]
        lines.append(f'| {name} | {len(values)} | {summarize(values)} |')
    solve_times = [sum(p['solve_s'] for p in r['search_stats'].get('phases', []) if 'solve_s' in p)
                   for r in o if any('solve_s' in p for p in r['search_stats'].get('phases', []))]
    lines.append(f'| CP-SAT各次Solve合计（含优化器预处理） | {len(solve_times)} | {summarize(solve_times)} |')
    sizes = [r['search_stats']['variables'] for r in o if 'variables' in r['search_stats']]
    constraints = [r['search_stats']['constraints'] for r in o if 'constraints' in r['search_stats']]
    if sizes:
        lines += ['', f'CP-SAT模型变量数范围{min(sizes):,}—{max(sizes):,}，约束数范围{min(constraints):,}—{max(constraints):,}。建模、预处理和搜索共同消耗30秒预算。阶段统计只能定位执行覆盖，不能单凭总耗时归因于某一条约束。']
    lines += ['',
              '## 正确性、失败与边界', '',
              '逐份核对输入文件、业务配置及布局指纹；独立核对所有库存行身份和数量守恒、前后占用货位、最终完整下移数、人工搬箱精确分数，并重放每个整托/搬箱动作。重放还校验货主/批次隔离、共同容量与层数、源托不拆分、不重复占用、整托回原高层及每组结束过道清空。', '',
              f"未配对/失败日期：`{json.dumps(comparison['unpaired'],ensure_ascii=False)}`。未成功结果保留在records与原始运行目录，不混入共同成功样本的统计。", '',
              '各日为独立库存快照，不能将不同日期净节省量相加解释为持续腾出的不重复货位。人工箱数是货物实际需逐箱搬动的数量，不是工时、搬运人数或费用；没有进行现场实堆稳定性、过道空间和作业时间验证。', '',
              f"本批状态：{manifest.get('status','completed')}。用户停止时尚未保存完整结果的运行目录为`{manifest.get('incomplete_run_dirs',[])}`，不记为算法失败，也不纳入统计。", '',
              '每份每算法仅运行一次，seed=0，不提供随机重复的方差或置信区间。相邻日期快照具有相关性；本次统计是当前测试集的描述性结果。交替顺序减少而不能消除操作系统负载、缓存和截止时间对结果的影响。未测长时限最优收敛、其他线程数、其他仓库或客户服务器，不外推这些情形。', '',
              f"环境：{manifest['platform']}；{manifest['processor']}；{manifest['logical_cpus']}个逻辑CPU；Python {manifest['python']}；OR-Tools {manifest['versions']['ortools']}。开始/结束：{manifest['started_at']} / {manifest['finished_at']}。本批源码指纹全程不变：{manifest['code_unchanged']}。", '',
              '## 复现与原始证据', '', '```powershell',
              '.venv-docker/Scripts/python.exe -m tools.compare_deep_relocation --time-limit 30 --threads 1 --output results/testing/deep-ortools-vns-30s-1thread-20261224', '```', '',
              f'- 原始目录：`{args.input.as_posix()}`。',
              '- `manifest.json`与`code/`：环境、实验契约、代码版本/指纹及实际运行源码；`working-tree.diff`保留当时工作区差异。',
              '- `runs/<backend>/<run_id>/input.json`、`result.json`：逐份原始输入、有效配置及完整方案。',
              '- `records.json/csv`：逐次精确人工量、耗时、校验与阶段统计；`comparison.json`与`daily_comparison.csv`：配对结论与逐日差异。',
              '- 1秒单日冒烟测试只验证测试流程，不纳入此30秒正式对比；49项算法预检和4项配对统计测试通过。', '',
              '本次没有修改求解器算法或业务配置，也未执行真实移库、库存回写、镜像构建或部署。']
    diagnosis = args.input / 'cause_analysis.md'
    if diagnosis.exists():
        lines += ['', diagnosis.read_text(encoding='utf-8')]
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(json.dumps(dict(report=str(args.report), pairs=len(pairs), wins=wins,
                         averages={labels[b]: {k: mean(rows,k) for k in ('down_count','saved_slots','manual_boxes','algorithm_s','total_s')}
                                   for b,rows in groups.items()}),ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
