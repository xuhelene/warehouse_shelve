# COPT 波次模型强化与客户服务器复测

本轮只强化 COPT 出库路线模型，优先验证是否减少最优性证明耗时。保持 FIFO、项目/货主隔离、订单与批次数量、整托直送、拆箱规则、原始节点和运输目标；仍要求相对间隙为 0。

## 改了什么

- 增加最低运输趟数：`备货区出发弧数 ≥ ceil(所有节点箱数 / 最大单托容量)`。
- 对货位集合增加容量切割：`离开集合的弧数 ≥ ceil(集合箱数 / 集合内最大单托容量)`。
- 这些是合法整数路线必须满足的条件，增强连续松弛，不新增路线变量，也不合并原订单明细。
- 货位数不超过 8 时枚举非空货位子集；更多货位时只取单货位与双货位集合。每个子模型最多 255 条，包含优先生成的总集合约束，并遵循现有建模截止时间。
- 页面 COPT **按波次**默认使用增强模型；页面按单仍沿用原模型。命令行可明确选择新旧模型。OR-Tools、启发式及入库不受本轮模型改动影响。
- 同时为两版记录相同的模型规模、建模/求解耗时和回退前距离差。原有距离回退判断没有放宽，浮点容差问题单独处理，避免与此次强化混在一起。

本机不能用有效 COPT 许可验证服务器提速。自动检查使用独立引擎验证约束合法性、最优值与业务结果；秒级收益必须以客户服务器 COPT 复测为准。

## 正式项目接入与验收

容量约束增强已接入正式业务链路，不仅用于测试脚本：

`/api/picking-path/plan → picking_path.planning_service → warehouse_inbound_runtime.solve_outbound → warehouse_outbound_copt.solve → outbound_model.build_model`

在页面算法设置选择 COPT，并选择按波次拣货，即默认使用 `capacity_cuts`，不需要新增页面参数。按单默认仍为 `baseline`；测试入口保留明确指定新旧模型的能力。

部署上述代码后，按现有方式重启 Web 应用进程。正式结果保存在 `results/warehouse/<run_id>/result.json`：顶层 `model_variant` 应为 `capacity_cuts`；实际建模的 `solver_stages` 也记录版本和 `capacity_cuts` 条数。没有需要优化的多节点任务时，允许没有模型阶段，不能据此判断增强未生效。

`tests/test_outbound_copt.py` 覆盖正式规划入口、COPT 线程调度和结果落盘，核对波次默认增强、按单默认原模型，以及明确指定原模型的回归行为。测试使用独立 MIP 引擎验证模型与接入，不将其用时当作 COPT 性能。

客户六日对照已验证第一轮约束：两版各 18 次，全部调用平均用时从 7.825 秒降至 2.437 秒，5 秒内完成从 3/18 增至 15/18。9 月 15 日仍需进一步强化不同 SKU 容量约束；该下一轮方案尚未纳入当前生产模型。

正式部署小包为 `results/testing/copt_wave_capacity_cuts_integrated_20261207.tar.gz`，包含三个代码文件及本说明。如果服务器已经替换上一轮相同的三个文件，第一轮增强逻辑已经具备，页面使用前重启应用即可；本次补充的入口回归测试不要求服务器重复进行性能测试。

## 1. 更新服务器文件

本轮相对上一版出库测试，只需更新以下三个代码文件，另附本说明：

```text
modules/picking_path/outbound_model.py
solvers/warehouse_outbound_copt.py
tools/benchmark_outbound_copt.py
```

已生成 `results/testing/copt_wave_capacity_cuts_update.tar.gz`，按项目相对路径打包这三个代码文件与本说明。其他依赖、Shell 入口、数据、许可和 COPT 集群配置沿用上次出库测试环境。该小包适用于已经部署上次完整出库测试代码的目录。

上传小包到服务器 `/root/test_cmri/copt_wave_capacity_cuts_update.tar.gz`，然后执行：

```sh
cd /root/test_cmri/warehouse_shelve-clean
mkdir -p results/testing

# 先备份当前三个文件
tar -czf "results/testing/copt_wave_code_backup_$(date +%Y%m%d_%H%M%S).tar.gz" \
  modules/picking_path/outbound_model.py \
  solvers/warehouse_outbound_copt.py \
  tools/benchmark_outbound_copt.py

# 在项目根目录覆盖更新这三个文件，并解出本说明
tar -xzf /root/test_cmri/copt_wave_capacity_cuts_update.tar.gz
```

CLI 每次启动新进程，直接加载新代码，不要求启动或重启 Web 服务。页面如需采用新代码，再按现有部署方式重启应用进程。

## 2. 先对照六个日期

六个日期含 5 个慢例与 1 个快例，避开已知 9 月 19 日主数据缺失。**先保持 10 秒、8 线程、3 轮，观察新模型能否自然在 5 秒内结束，不先改时限。**

```sh
cd /root/test_cmri/warehouse_shelve-clean
PYTHON=/root/miniconda3/envs/cmri_test/bin/python3 \
  sh tools/run_outbound_copt_benchmark.sh \
  --suite daily --mode wave --model-variant both \
  --dates 2026-09-11 2026-09-15 2026-09-16 2026-09-23 2026-09-24 2026-09-30 \
  --time-limit 10 --threads 8 --repeats 3
```

`both` 在同一命令中启动两个独立测试进程：

- `daily_wave_baseline`：旧约束，不增加容量切割。
- `daily_wave_capacity_cuts`：本轮增强约束。

每版各 18 次调用，使用相同快照、订单、参数和校验。输出根目录自动生成时间戳；两版各自创建并复用 COPT 环境，不继承另一版的环境。先运行原版，再运行增强版，不并行运行，以免竞争集群资源。

首次只想检查连接和新开关时，可把日期缩为 `--dates 2026-09-16`、重复数改为 `--repeats 1`。

## 3. 再对照整个数据范围

```sh
PYTHON=/root/miniconda3/envs/cmri_test/bin/python3 \
  sh tools/run_outbound_copt_benchmark.sh \
  --suite daily --mode wave --model-variant both \
  --time-limit 10 --threads 8 --repeats 3
```

仍使用 `data/武汉联众_20260901-20261009_每日库存与订单`、`data/sku.xlsx`。已知 9 月 19 日 SKU `52000012` 缺托含量时，两版都会保留该日失败，不能计入耗时成功率。若维护 SKU 主数据，必须让两版共同使用维护后的同一文件，不要在两版之间改数据。

若还要对 383 个合成场景做波次回归：

```sh
PYTHON=/root/miniconda3/envs/cmri_test/bin/python3 \
  sh tools/run_outbound_copt_benchmark.sh \
  --suite scenarios --mode wave --model-variant both \
  --time-limit 10 --threads 8 --repeats 3
```

两版完整合成场景可能耗时较久。只测增强版可用 `--model-variant capacity_cuts`，只测原版用 `--model-variant baseline`。新版测试入口的默认值为 `capacity_cuts`，默认单版目录名称仍为 `daily_wave` 等，实际版本见 JSON/CSV 中的 `model_variant`。

## 4. 看哪些指标

控制台打印输出目录，例如 `results/testing/copt_outbound_performance_<时间>/`。顶层 `summary.csv` 对照两版，`summary.json` 保存完整汇总与命令。

优先检查：

1. `all_timed_calls_mean_s / p95_s / max_s`：全部已进入后端调用的用时，**包含回退和求解失败**，不要只看筛选后的 `accepted_calls`。
2. `business_within_target / business_over_target`：业务校验通过的结果中，不超过 / 超过 5 秒的次数，包含有效回退路线。
3. `timeout_runs / fallback_runs / not_proven_runs`：是否减少时限耗尽、回退和未证最优。
4. `business_passed / failed`：数量、库存、FIFO、容量和隔离校验是否保持。
5. 对同一日期、项目和轮次核对满足量与缺货量；已知最优小例核对目标值。原来未证明最优的任务可能出现更优路线，不要求其路线与旧版完全一致。

逐次 `comparison.csv` 和每次 `metrics.json` 新增：

| 字段 | 含义 |
| --- | --- |
| `model_variant` | 实际模型版本 |
| `max_task_nodes / max_task_arcs` | 单次调用中最大的货主子模型节点数 / 二元弧数 |
| `capacity_cuts` | 本次调用各子模型新增容量切割数之和；原版为 0 |
| `modeling_s` | 各子模型 `build_model` 用时之和，包含新增切割及目标构造 |
| `optimizer_s` | 各次 `model.solve()` 调用用时之和，包含远程调用影响，不是纯服务器 CPU 时间 |
| `model_release_s` | 各子模型释放用时之和 |

完整结果的 `solver_stages` 还记录每个货主的 `pick_nodes`、`physical_slots`、`binary_arcs`、`capacity_cuts`、实际剩余 `time_limit_s`、目标、界和间隙。距离保护回退时记录 `reason=distance_worse_than_baseline` 及 `baseline_distance / reconstructed_distance / distance_delta`。这只是增加诊断信息，两版沿用同一回退判断。

`modeling_s` 等是 `seconds` 内部的部分耗时，不要再加到总时间上。首次环境创建、模型创建、参数设置、结果读取等仍包含在 `seconds` 中，未被全部细分。阶段计时和模型版本即使无回退也保留；无需 MIP 的调用可能为零。

测试入口的时间口径仍是后端算法调用，不含 Excel 加载、输入准备、独立校验、落盘、HTTP、页面和排队。退出码 1 可能由已知输入错误或回退触发，并不表示整个命令没有运行；以逐例结果和日志为准。

## 5. 打包返回

将输出目录完整打包，两版结果都要保留。以下时间目录名须替换为控制台打印的实际值：

```sh
tar -czf copt_wave_ab_result.tar.gz \
  -C results/testing copt_outbound_performance_<时间>
```

先分析六日对照，再分析全范围对照。模型切割本身不承诺固定的提速倍数；若个别场景变慢，应结合新增切割数、建模时间和优化器时间定位，而不是只比较全体平均值。
