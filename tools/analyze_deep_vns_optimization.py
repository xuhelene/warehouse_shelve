"""逐项优化的等价性、回退决定及39日10秒/旧60秒配对复核。"""
import csv
import json
from pathlib import Path
from statistics import mean

from apps.warehouse_service import _json_value
from modules.relocation.deep_planning import replay
from tools.benchmark_deep_relocation import stats
from tools.experiment_deep_vns import ROOT, BASE, case


def main():
    target = Path('results/testing/deep-vns-optimized-10s-20261223')
    old = json.loads((BASE/'summary.json').read_text(encoding='utf-8'))['records']
    new = json.loads((target/'summary.json').read_text(encoding='utf-8'))['records']
    assert len(old) == len(new) == 39
    old_by_date = {r['date']:r for r in old}
    pairs = []
    for row in new:
        reference = old_by_date[row['date']]
        assert row['sha256'] == reference['sha256'] and row['status'] == 'feasible'
        result = json.loads((target/'runs/deep_10s'/row['run_id']/'result.json').read_text(encoding='utf-8'))
        with case(reference) as (_, original, layout, stock, _):
            _, before = replay(stock, original['tasks'], layout)
            _, after = replay(stock, result['tasks'], layout)
        trace = result['search_stats']['best_trace']
        canonical = json.loads(json.dumps(after,default=_json_value))
        arrived = [t['elapsed_s'] for t in trace if t['score'] == canonical]
        pairs.append(dict(date=row['date'],old_algorithm_s=reference['algorithm_s'],new_algorithm_s=row['algorithm_s'],
                          old_total_s=reference['total_s'],new_total_s=row['total_s'],
                          old_saved=reference['saved_slots'],new_saved=row['saved_slots'],
                          old_down=reference['down_count'],new_down=row['down_count'],
                          old_manual=reference['manual_boxes'],new_manual=row['manual_boxes'],
                          objective_not_worse=after<=before, saved_not_worse=row['saved_slots']>=reference['saved_slots'],
                          old_score=[str(v) for v in before],new_score=[str(v) for v in after],
                          final_best_arrival_s=min(arrived) if arrived else None,
                          first_exceeded_old_down_s=next((t['elapsed_s'] for t in trace if t['score'][0]<before[0]),None)))
    metrics = {variant:{k:stats([r[variant+'_'+k] for r in pairs]) for k in
                       ('algorithm_s','total_s','saved','down','manual')} for variant in ('old','new')}
    summary = dict(metrics=metrics,pairs=pairs,objective_not_worse=sum(r['objective_not_worse'] for r in pairs),
                   saved_more=sum(r['new_saved']>r['old_saved'] for r in pairs),saved_equal=sum(r['new_saved']==r['old_saved'] for r in pairs),
                   saved_less=sum(r['new_saved']<r['old_saved'] for r in pairs),
                   final_best_arrival=stats([r['final_best_arrival_s'] for r in pairs if r['final_best_arrival_s'] is not None]))
    (target/'optimization_comparison.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    with (target/'optimization_daily.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,list(pairs[0]));writer.writeheader();writer.writerows(pairs)
    replay_times={name:sum(r['elapsed_s'] for r in json.loads((ROOT/name/'replay/summary.json').read_text(encoding='utf-8')))
                  for name in ('stage0','stage1','stage2','stage3')}
    m=metrics
    lines=['# 深度移库VNS逐项优化与复测报告','','## 结果','',
           f"同一批39份客户来源回推库存快照，均通过库存和动作复核。新版10秒预算对旧版60秒预算，{summary['objective_not_worse']}/39份完整五级目标不退化；净节省更多/相同/更少为{summary['saved_more']}/{summary['saved_equal']}/{summary['saved_less']}。",'',
           '| 版本 | 搜索预算 | 平均规划秒 | 平均整体秒 | 平均最终下移托数 | 平均净节省位 | 平均人工箱数 |',
           '|---|---:|---:|---:|---:|---:|---:|']
    for version,label,budget in [('old','优化前',60),('new','优化后',10)]:
        v=m[version]
        lines.append(f"| {label} | {budget}秒 | {v['algorithm_s']['mean']:.3f} | {v['total_s']['mean']:.3f} | {v['down']['mean']:.2f} | {v['saved']['mean']:.2f} | {v['manual']['mean']:.2f} |")
    lines += ['',f"规划函数均值耗时下降{(1-m['new']['algorithm_s']['mean']/m['old']['algorithm_s']['mean'])*100:.2f}%；整体流程均值下降{(1-m['new']['total_s']['mean']/m['old']['total_s']['mean'])*100:.2f}%。规划函数中位数/P95由{m['old']['algorithm_s']['median']:.3f}/{m['old']['algorithm_s']['p95']:.3f}秒变为{m['new']['algorithm_s']['median']:.3f}/{m['new']['algorithm_s']['p95']:.3f}秒。",'',
              '五级目标仍是最终下移托数→人工搬箱→重新组托→散箱中转→距离。下移数增加时允许后续成本增加，不能把“词典序更优”说成每个成本分项都更低。净节省货位另外逐日核对。全部均为启发式可行建议，未证明最优，也未实际执行移库。','',
              '## 逐项决定','',
              '| 阶段 | 试验 | 决定及依据 |','|---|---|---|',
              '| 1 | 整方案LRU缓存、重复检查消除 | 整方案缓存回退：固定轨迹命中56/6125（0.91%），无稳定提速；保留复用已检查候选，避免进入修复后立即再检查。 |',
              '| 2 | 组合缓存与最长有效前缀增量复用 | 保留：源托顺序、原一层是否仍存在纳入缓存键；全体源托重复、占用和时限检查仍执行。 |',
              '| 3 | 原托精确统计、批次集合、合法目标及权限预计算 | 保留：只过滤静态货位规则明确禁止的目标，不限近邻、不截断合法范围；共同半层容量变化仍重算全组。 |',
              '| 4 | 为各邻域预留固定比例时间 | 回退：虽全部进入五种邻域，4个代表样本的完整目标均劣于阶段3，其中3份下移数下降。 |','',
              '缓存全部属于单次规划，有界且不跨输入或项目；最后选择的任务复制后再解码，防止修改缓存对象。新增最好解到达时间、评估次数、缓存命中和容量统计。','',
              '## 固定候选轨迹与代表快照','',
              '使用冻结旧代码在9/1、9/4、9/12、10/9生成共6125条候选记录，逐条核对完整任务明细及精确目标。前三阶段的评估输出等价检查通过；第四阶段只调整搜索策略，按同预算实际方案比较。固定轨迹只计评估调用，初始化和真实搜索另由实际规划测试计量；不将微基准倍率解释为端到端倍率。','',
              '| 阶段 | 固定轨迹评估秒 |','|---|---:|']
    for name,t in replay_times.items():
        lines.append(f'| {name} | {t:.6f} |')
    lines += ['', '阶段2在4份10秒代表样本上均优于旧60秒结果；阶段3对阶段2的4份目标与净节省均不退化。阶段3固定轨迹的额外速度收益不明显，保留依据主要是原托预计算及合法目标过滤后实际搜索结果改善。阶段4失败方案和回退前源码保留，不混入最终均值。','',
              '## 逐日对照','',
              '| 日期 | 旧规划秒 | 新规划秒 | 旧下移 | 新下移 | 旧净节省 | 新净节省 | 五级目标不退化 |',
              '|---|---:|---:|---:|---:|---:|---:|---|']
    for r in pairs:
        lines.append(f"| {r['date']} | {r['old_algorithm_s']:.3f} | {r['new_algorithm_s']:.3f} | {r['old_down']} | {r['new_down']} | {r['old_saved']} | {r['new_saved']} | {'通过' if r['objective_not_worse'] else '失败'} |")
    lines += ['', '## 证据和边界','',
              '- 原60秒基线：`results/testing/deep-comparison-vns-60s-20261223/`。',
              '- 阶段源码、候选轨迹、等价检查和接受/回退决定：`results/testing/deep-vns-optimization-20261223/`。',
              '- 最终39日输入/输出、校验及代码指纹：`results/testing/deep-vns-optimized-10s-20261223/`。',
              '- 精确五级目标配对：同目录`optimization_comparison.json`；逐日CSV为`optimization_daily.csv`。',
              '','沿用原来的组织12、WH01、项目、规格、借位范围、布局及层间权重；输入XLSX指纹和标准化库存逐日匹配历史归档。没有修改目标、堆码、批次或库存可用性规则。每份只跑一次、seed=0，没有置信区间；旧基线与新测试运行时间段不同，截止时间搜索仍受系统负载影响。','',
              '10秒是搜索时限，解码、独立校验、主数据准备和保存还有额外耗时。原页面已默认10秒，本次没有改变API或用户自选时限。暂未启用停滞提前停止；结果日志的best_trace仅供后续研究到达时间，不作为最优证明。']
    report=Path('doc/深度移库VNS逐项优化与复测报告_20261223.md');report.write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in summary.items() if k!='pairs'},ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
