# COPT 出库拣货路径一键性能测试

已增加 COPT 波次模型容量约束强化和新旧版对照。客户服务器更新与复测优先见 [COPT 波次模型强化与服务器复测](COPT波次模型强化与服务器复测.md)。`--model-variant both` 测试同一业务模式的新旧模型；它与 `--mode both` 的按单/按波次选择是两个独立开关。

默认使用当前 COPT 出库实现，对以下数据分别运行**按单**与**按波次**两组，每例 **10 秒、8 线程、3 轮**，观察 **5 秒**算法调用目标：

- 56 个出库需求场景，以及 327 个分布/多 SKU 合成场景，共 383 个。
- `data/武汉联众_20260901-20261009_每日库存与订单/出库订单` 与同日期 `库存快照`，SKU 主数据为 `data/sku.xlsx`。

每组在独立进程中串行运行，批内复用 COPT 环境，每次创建独立模型。脚本运行不会改写源码、原始数据或页面配置，不需要启动 Web 服务。真实求解始终使用 `coptpy`，没有其他后端替代。

## 测试口径

- 按单：`storeBatchFlag=0`，按关联单号规划，不跨订单合托。
- 按波次：`storeBatchFlag=1`，同一天、同仓库、同项目的全部出库订单作为一波；始终隔离货主。
- 每日数据先按仓库、项目拆分。只从本项目库存选货，存于借用货位的本项目库存仍可拣，其他项目库存不作为来源。货位主数据读取规则与现有代码一致。
- 每个日期使用自身期初快照，不将上次拣货后的库存回写到次日或另一测试模式。
- 合成场景保留原始订单、库存及货位，分别覆盖两种模式。原场景中的固定趟次、启发式访问顺序等预期不套用于另一种模式；独立检查 FIFO、数量守恒、载量、路线几何与项目/货主/订单隔离。
- 原波次场景 `wave_same_order_owners_isolated` 含同单号跨货主，按现有规则不适用按单模式。该项在按单组记 `SKIP/not_applicable`，保留原因，不改订单号，不计入耗时或成功样本。真实每日数据中若存在同单号跨货主，按单组按实际输入错误保留。
- 出库没有本次入库那样的“借位开启/关闭”对比。借位上的现存货物保留原项目归属；本次比较的是按单与按波次。

## 已发现的数据问题

本地预检发现：**2026-09-19 的 SKU `52000012`（国窖1573车载香氛套装）缺少有效托含量**。该日会在输入准备阶段失败并继续其他日期，不能计为快速求解成功。

请按业务真实规格维护客户服务器上的 `data/sku.xlsx` 后再测；脚本不会猜测托含量、补数或删除该日。当前数据含 39 个日期，27 天有出库订单，12 天空订单跳过。默认约产生 2460 条重复运行记录，其中包含上述不适用项及输入错误。修正主数据后，以新结果为准。

## 客户 Linux 服务器怎么操作

### 1. 同步完整当前项目

沿用此前入库测试的代码目录和 Python 环境即可。需要包含最新 `tools/`、`apps/`、`core/`、`modules/`、`solvers/`，以及全部测试 JSON、每日数据目录、SKU、货主、货架和布局主数据。

新增入口及校验代码为：

- `tools/benchmark_outbound_copt.py`
- `tools/outbound_customer_cases.py`
- `tools/outbound_benchmark_validation.py`
- `tools/run_outbound_copt_benchmark.sh`

入口复用上次交付的 `tools/benchmark_inbound_copt.py` 中的日志执行和统计函数，以及现有 COPT 环境管理类，因此不能只复制一个 Shell 脚本。完整依赖仍见 `requirements.txt`，不新增依赖。

确认 `data/testing/outbound_requirement_cases.json` 和 `data/testing/outbound_distribution_cases.json` 都已同步。脚本直接读取这两个文件，不会在服务器上重新生成合成数据。

### 2. 先跑一天，确认数据和 COPT 集群连接

按上次测试包记录的部署路径和解释器，执行：

```sh
cd /root/test_cmri/warehouse_shelve-clean
PYTHON=/root/miniconda3/envs/cmri_test/bin/python3 \
  sh tools/run_outbound_copt_benchmark.sh \
  --suite daily --start-date 2026-09-01 --end-date 2026-09-01 --repeats 1
```

这会分别测试该日的按单与按波次模式。若服务器目录或环境已改变，替换这两个路径。继续使用服务器现有的 COPT 许可/集群客户端配置；脚本不会覆盖它们。

### 3. 运行完整测试

```sh
cd /root/test_cmri/warehouse_shelve-clean
PYTHON=/root/miniconda3/envs/cmri_test/bin/python3 \
  sh tools/run_outbound_copt_benchmark.sh
```

也可激活环境后直接运行：

```sh
python3 -u -m tools.benchmark_outbound_copt
```

全量测试包含大型多 SKU 场景。如果大量调用耗尽 10 秒预算，总测试可能持续数小时。时限是后端单次调用的搜索预算，不是硬进程超时；连接、清理及输出也可能增加墙钟时间。

远程终端需要退出时，可在后台执行：

```sh
mkdir -p results/testing
nohup env PYTHON=/root/miniconda3/envs/cmri_test/bin/python3 \
  sh tools/run_outbound_copt_benchmark.sh \
  > results/testing/outbound_benchmark_console.log 2>&1 &
tail -f results/testing/outbound_benchmark_console.log
```

不要同时再启动同一套全量测试，以免共享集群负载影响比较。

### 4. 查看结果并打包

控制台会打印实际输出目录，形如：

```text
results/testing/copt_outbound_performance_<运行时间>/
```

以实际目录名替换下列占位符：

```sh
tar -czf copt_outbound_performance_<运行时间>.tar.gz \
  -C results/testing copt_outbound_performance_<运行时间>
```

将整个压缩包传回即可分析，无需只挑汇总文件。

## 可选参数

```sh
# 只测每日数据的波次模式
sh tools/run_outbound_copt_benchmark.sh --suite daily --mode wave

# 只测 56 个需求场景，先不跑分布场景
sh tools/run_outbound_copt_benchmark.sh --suite scenarios --scenarios requirement --repeats 1

# 只测 327 个分布场景
sh tools/run_outbound_copt_benchmark.sh --suite scenarios --scenarios distribution

# 将求解预算调整为 5 秒；线程数、轮次和目标统计阈值可独立设置
sh tools/run_outbound_copt_benchmark.sh --time-limit 5 --threads 8 --repeats 3 --target-seconds 5

# 自定义每日数据、SKU 规格及输出目录（输出目录必须尚不存在）
sh tools/run_outbound_copt_benchmark.sh \
  --data-dir '/customer/data/武汉联众_20260901-20261009_每日库存与订单' \
  --specs /customer/data/sku.xlsx --output results/testing/outbound_server_run1
```

`--input FILE.json` 可替换合成场景，支持单个对象或对象数组。Shell 入口按项目根目录解释相对路径；直接 Python 入口按调用目录解释用户传入的路径。

## 输出文件

| 文件 | 用途 |
| --- | --- |
| 顶层 `summary.json`、`summary.csv` | 四批对比：`scenarios_order`、`scenarios_wave`、`daily_order`、`daily_wave` |
| `<批次>.log` | 含 COPT 原生输出、集群连接、进度和错误的完整日志 |
| `<批次>/summary.json` | 本批及各场景来源的统计；区分需求场景、历史形状合成、多 SKU 多托合成 |
| `<批次>/comparison.csv`、`runs.json` | 每个场景每轮的全部指标 |
| `<批次>/environment.json` | 系统、Python、依赖、参数和计时/最优性口径 |
| `<批次>/copt_environment.json` | 环境创建、复用、关闭、清理错误及包含最终关闭的摊销耗时 |
| `<批次>/dataset_report.json` | 每日文件配对、项目拆分、空订单跳过和加载错误，仅每日批次 |
| `<批次>/<场景序号>/input.json` | 原始场景及本次实际 `benchmark_storeBatchFlag` |
| `<批次>/<场景序号>/<轮次>_copt/result.json`、`metrics.json` | 完整路线、库存、缺货、子模型状态和单次指标 |

## 怎样解读指标

`seconds` 为出库 COPT 后端调用耗时，包括首次导入/连接、FIFO 选货、整托独立直送、初始路线、散货模型建模/求解、读取和本次模型清理。不含文件读取、`prepare_s` 输入准备、`validation_s` 独立校验、结果落盘、HTTP/页面及排队，最终环境关闭另计。

当前出库后端没有入库版的完整分阶段计时接口，脚本不修改求解器，也不填造这些字段。诊断时结合 `prepare_s`、`seconds`、`validation_s`、逐任务 `solver_stages` 和原生 COPT 日志。

| 指标 | 含义 |
| --- | --- |
| `requested_runs` / `skipped_runs` / `runs` | 请求测试条数、不适用跳过数、实际尝试数；输入错误仍属于实际尝试 |
| `business_passed` / `failed` | 独立业务校验通过数 / 输入、求解或校验失败数 |
| `accepted` | 业务校验通过且没有任务回退初始方案；仍可能缺货或未证明最优 |
| `partial_runs` | 缺货但输出可满足部分的完整路线，不等于程序异常 |
| `fallback_runs` | 有任务使用初始方案，保留路径但不计入 `accepted` |
| `timeout_runs` | 后端报告搜索时限；某些结果仍有可行解，也可能回退 |
| `complete_copt_within_target` | 全部满足需求、无回退且算法调用在 5 秒内的次数；需与 `complete_accepted_runs`、失败数共同判断 |
| `accepted_calls` | 无回退有效运行的均值、中位数、P95、最大值 |
| `all_timed_calls` | 所有进入算法的调用，包含求解失败；输入准备失败没有算法时间 |
| `cold_accepted_calls` / `warm_accepted_calls` | 环境首次使用与复用的有效调用分别统计，不删除初始化慢样本 |
| `submodels_optimal_runs` | 至少实际求解一个模型，所有子模型已证明最优，且无回退 |
| `no_model_runs` / `optimization=not_required` | 单点、整托直送或无可拣货等无需路径 MIP 的调用，不能算成优化器证明了复杂路线最优 |
| `not_proven_runs` | 使用了 COPT 可行解但未证明全部子模型最优，和回退单列 |
| `fulfilled_boxes` / `shortage_boxes` | 各行按主单位数量与转换率换算的已拣/缺货箱数，避免跨不同主单位直接求和 |
| `distance` / `initial_distance` / `distance_saved` | 完整往返距离、该模式的初始方案距离、相对初始方案节省距离 |
| `trips` / `visited_slots` / `model_stages` | 卸货趟次、实际取货货位数、COPT 路径子模型数 |

汇总距离、趟次、箱数包含重复轮次，不是去重后的业务量。用逐日期/项目、同一轮次比较两种模式；缺货时先核对满足量，不能把“少拣货导致距离短”当成路线改善。

**最优性只针对固定 FIFO 选货和整托直送规则下的散货路径子模型。** 不宣称整个仓库选货、拆单、波次划分的全局最优。按波次的货主隔离始终保留；出库相对间隙使用当前后端固定的 0。

退出码：0 表示各批有实际样本、业务校验通过、无初始方案回退且环境清理正常；1 表示存在上述问题；顶层参数无效返回 2。未达 5 秒、有缺货或使用了尚未证明最优的 COPT 可行解，不单独改变退出码，须结合指标判断。已知不适用项的 `SKIP` 不导致失败。
