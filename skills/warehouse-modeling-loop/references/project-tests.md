# 本仓库测试与实验配方

核对于2026-12-15。先在项目根运行 `python -m tools.compare_inbound_solvers --help` 验证实际选项。Python可换成客户离线环境的 `../python/bin/python3.11`；换项目需发现对应入口，不能直接套入库命令测出库。

## 1. 本地先跑逻辑和调度回归

```shell
python -m pytest tests/test_inbound_copt.py tests/test_inbound_aggregation.py tests/test_copt_environment_reuse.py tests/test_copt_bulk_read.py tests/test_copt_combined_objectives.py tests/test_copt_distance_cache.py tests/test_inbound_runtime.py tests/test_compare_inbound_solvers.py -q
```

其中模型测试大量使用SCIP适配器，不证明原生COPT性能。临时目录权限或HTTP测试创建本地socket失败与模型错误分开定位。出库或新规则修改再加相关测试，不无差别跑整个仓库。

有真实许可后运行：

```shell
python -m tools.test_inbound_copt --output results/testing/copt_loop_native_01
```

退出码0表示校验通过，合法部分上架/未证明最优仍须看字段。失败保留输出，新目录不覆盖旧实验。

## 2. 组合验收

以下验证整个组合，不作为单变量归因。两次采用同代码、数据、目标和预算；先小批确认，再按预算重复。当前OR-Tools对比强制SCIP，Web可能走最小费用匹配，不能把两种路径直接比较。

```shell
python -m tools.compare_inbound_solvers --backends copt ortools heuristic --model-variant baseline --copt-env fresh --copt-read scalar --copt-objectives sequential --copt-distance-cache off --threads 1 --time-limit 60 --repeats 3 --output results/testing/copt_loop_baseline_01
python -m tools.compare_inbound_solvers --backends copt ortools heuristic --model-variant aggregate --copt-env reuse --copt-read bulk --copt-objectives combined --copt-distance-cache batch --threads 1 --time-limit 60 --repeats 3 --output results/testing/copt_loop_candidate_01
```

聚合影响精确模型，其他COPT开关不影响启发式算法本身。两批仍需关注背景负载及运行顺序；无许可不执行真实求解冒充成功。自定义输入给两条命令均加 `--input data/testing/my_inbound.json`。内置小例用于正确性，真实性能另用实际规模。

客户每日数据入口示例：

```shell
python -m tools.compare_inbound_solvers --data-dir "data/testing/武汉联众_20260901-20261009_每日库存与订单" --specs data/sku.xlsx --start-date 2026-09-01 --end-date 2026-10-10 --backends copt --model-variant aggregate --copt-env reuse --copt-read bulk --copt-objectives combined --copt-distance-cache batch --threads 8 --time-limit 60 --repeats 3 --output results/testing/copt_loop_customer_01
```

先查实际目录；不存在则发现实际路径，不补造日期/SKU。该入口所有SKU为低周转，每日使用独立期初库存，结果不回写次日；与页面重算历史等级可能不同。记录等级口径和加载失败。

## 3. 归因实验仅切一个参数

| 假设 | A | B | 附加验证 |
| --- | --- | --- | --- |
| 等价变量过多 | `--model-variant baseline` | `--model-variant aggregate` | 规模下降、展开、守恒、部分上架 |
| 环境创建贵 | `--copt-env fresh` | `--copt-env reuse` | 同线程、独立模型、重建、最终关闭摊销 |
| 逐值访问贵 | `--copt-read scalar` | `--copt-read bulk` | 读取次数、顺序、值和目标一致 |
| 多次solve贵 | `--copt-objectives sequential` | `--copt-objectives combined` | 两边先均cache off；验证原目标、界和回退 |
| 几何反复重建 | `--copt-distance-cache off` | `--copt-distance-cache batch` | 两边均combined；hit/miss、失效、重新整数化 |

其余参数完全一致，新输出目录。线程实验按可用CPU/预算选点，不无限枚举。没有开关时采用隔离代码版本，记录源码指纹，核对实际加载路径。

## 4. 判读与接受

读取environment、runs、comparison、summary、逐例result，以及客户入口的dataset_report和COPT环境/缓存报告。字段不存在先确认版本，不填0。

- 按场景/日期、轮次、后端一一配对；披露缺失、失败、非共同样本，不只留各自成功子集。
- 核查实际 `model_stats`、`objective_strategy.requested/actual/fallback_reason/solve_calls`、`solution_read`、阶段名、Web有效配置，不能只看开关。
- 原目标/约束一致才比快慢。`left_better/right_better` 是比较名左右算法按比较器业务目标的胜出次数，不是速度胜出次数。
- 同时报均值、中位数/P95、逐例退化、冷暖、最终环境关闭摊销；子项计时不重复加总。
- 未证明最优单列状态/界/gap。等价变换目标变差则停止接受并定位；业务目标变化重建基线。

每个实验目录写决策记录：假设、契约、代码/输入指纹、A/B参数、执行命令、成功/失败分类、配对质量、计时差异、适用边界及接受/回退依据。证实的经验写入lessons，性能数字不硬编码为单元测试时限。
