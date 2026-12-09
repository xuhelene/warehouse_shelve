# COPT 入库性能一键测试

本入口用于固定输入直接测试当前 COPT 算法，默认串行执行四批测试：两类数据各测“关闭借位”和“开启借位”。

- `scenarios`：`data/testing/inbound_requirement_cases.json` 的全部入库需求场景，加上现有 3 个 COPT 目标优先级场景。
- `daily`：`data/武汉联众_20260901-20261009_每日库存与订单` 中所有日期的入库订单与同日期库存快照。

默认每例 **10 秒、8 线程、重复 3 次**，以 **5 秒**为性能观察目标。复用现有 `tools.compare_inbound_solvers`，只执行真实 COPT，不切换到其他求解器。采用当前 Web COPT 的优化组合：整托聚合、批次复用环境、批量读取解、合并偏好与距离目标、批次距离缓存；不满足安全合并条件时沿用后端的回退逻辑，实际策略记录在结果中。

借位采用已确认的固定口径：`off` 只允许本项目货位；`all` 增加同仓库其他项目的全部空闲正常货位，本项目仍优先。其他项目的库存作为占用屏障，不允许追加或跨项目混托。项目归属来自当前货位主数据（`config/location_catalog.json` 存在时优先，否则读取 `data/货架.xlsx`），有效候选货位逐例保存。

内置合成场景没有项目字段，按老窖城配项目解释；关闭时保留原场景的限制货位，开启时只增加其他项目空位，不开放被场景排除的本项目货位。其 SKU、货主及数量不作改写。每日数据按订单自带项目划分，只求解该项目订单，其他项目库存保留在结果中；不回写到次日，缺省全部低周转等级。

这是独立算法测试，不读取页面的组织/仓库/项目设置、已保存借位范围、业务规则或历史周转配置，不经过 HTTP 或页面的整单失败处理。算法无法全部上架时保留 `partial`，便于比较上架量。原始数据与项目配置不会被修改。按波次拣货属于出库，不在此次测试范围。

## Linux 部署与运行

将**当前完整项目代码和数据**复制到服务器，包括 `apps/`、`core/`、`modules/`、`solvers/`、`tools/`、`data/testing/`、每日数据目录、`data/sku.xlsx`、布局和货主主数据。不能只复制新增的测试脚本。

在应用的 Python 环境中安装项目依赖并配置有效 COPT 许可。已有依赖时无需重新安装；本入口不会自动安装依赖或修改许可。

```sh
cd /path/to/warehouse_shelve
python3 -m pip install -r requirements.txt
sh tools/run_inbound_copt_benchmark.sh
```

客户服务器若使用独立解释器：

```sh
PYTHON=../python/bin/python3.11 sh tools/run_inbound_copt_benchmark.sh
```

也可直接执行跨平台 Python 入口：

```sh
python3 -u -m tools.benchmark_inbound_copt
```

每次自动生成独立结果目录，控制台打印位置及逐例 PASS/FAIL。测试运行期间无需启动 Web 服务。建议在相同服务器负载下测试，记录服务器规格，避免同时运行其他求解任务影响比较。

## 调整测试范围与参数

```sh
# 仅测试每日数据
sh tools/run_inbound_copt_benchmark.sh --suite daily

# 仅运行每日数据的关闭借位组；all 为开启组，默认 both 两组均执行
sh tools/run_inbound_copt_benchmark.sh --suite daily --borrowing off

# 先选一天进行冒烟测试
sh tools/run_inbound_copt_benchmark.sh --suite daily \
  --start-date 2026-09-01 --end-date 2026-09-01 --repeats 1

# 后续验证 5 秒求解预算；报告目标默认仍为 5 秒
sh tools/run_inbound_copt_benchmark.sh --time-limit 5 --threads 8 --repeats 3

# 自定义数据位置与结果目录（输出目录必须尚不存在）
sh tools/run_inbound_copt_benchmark.sh \
  --data-dir '/customer/data/武汉联众_20260901-20261009_每日库存与订单' \
  --specs /customer/data/sku.xlsx --output results/testing/customer_copt_10s
```

`--suite scenarios` 仅运行需求场景；`--input FILE.json` 可替换这批场景。无项目名称的自定义合成场景可通过 `--scenario-project` 指定货位项目，该项目须唯一对应一个仓库，场景限制货位须全部属于该项目。`--mip-gap` 默认 0.005，实际各阶段是否使用该值遵循当前后端逻辑。`--target-seconds` 只改变达标统计阈值，不改变求解预算。Shell 入口以项目根目录解释相对路径；直接 Python 入口以调用目录解释用户传入的相对路径。

## 报告与时间口径

默认输出到 `results/testing/copt_performance_<时间>/`：

| 文件 | 内容 |
| --- | --- |
| `summary.json`、`summary.csv` | 四批分别统计成功、失败、部分分配、未证明最优、5 秒达标情况、用时分布、上架/未上架/借位箱数；JSON 还包含参数及准确执行命令 |
| `<批次>.log` | 包括 COPT 原生输出和异常的完整日志 |
| `<批次>/comparison.csv` | 每场景每轮的用时、上架/未上架箱数、距离、最优性、分阶段耗时、模型规模和缓存指标；可用 Excel 打开 |
| `<批次>/summary.json` | 现有比较工具的详细分阶段汇总 |
| `<批次>/environment.json` | Python、操作系统、依赖版本和实际优化参数 |
| `<批次>/copt_environment.json` | 环境创建/复用/关闭及包含最终关闭的摊销时间 |
| `<批次>/dataset_report.json` | 每日订单与库存文件配对、空订单跳过与输入加载错误（仅 daily） |
| `<批次>/<场景序号>/input.json` | 原始输入快照 |
| `<批次>/<场景序号>/<轮次>_copt/result.json`、`metrics.json` | 完整结果、阶段状态和单次指标 |
| `<批次>/<场景序号>/<轮次>_copt/borrowing.json` | 项目、借位开关及准确的本项目/借位候选货位列表 |

四个批次目录为 `scenarios_borrowing_off`、`scenarios_borrowing_all`、`daily_borrowing_off`、`daily_borrowing_all`。顶层 JSON 的 `suites` 分别汇总四批，`by_borrowing.off` / `by_borrowing.all` 跨数据类型汇总两种开关。CSV 每行对应一个批次，便于直接比较。

**5 秒目标按 `comparison.csv` 的 `seconds` 判断**：从调用 COPT 后端开始，到建模、求解、读取及本次模型清理完成；首个有效调用包括 COPT 导入和环境初始化。它不包含 Excel 读取、输入标准化、独立校验和结果文件写入，也不包含整批最终环境关闭。因此它回答“算法调用能否达到 5 秒”，不代表页面端到端 5 秒。`solve_time_s` 也不是单独的优化器搜索时间，应看 `quantity_solve_s`、`project_solve_s`、`subbox_solve_s`、`combined_solve_s` 等分项定位瓶颈。读取与预处理子项不应重复相加。

顶层 `summary.json` 中：

- `passed` 表示通过现有数量守恒、库存不变、容量、层位、混托及距离等独立校验；不代表全部上架或已证明最优。部分需求场景本身就是容量不足测试，允许 `partial`。
- `complete_within_target` / `complete_runs` 是有效且全部上架的运行中，在目标时间内完成的比例；失败和部分上架另列，不能只看此比例。
- `optimal_complete_within_target` 进一步要求后端证明所有目标最优；`not_proven_runs` 单列尚未证明最优的有效结果。
- `assigned_boxes`、`unassigned_boxes`、`borrowed_boxes` 分别为通过运行的上架、未上架、实际借位箱数之和；`sum_borrowed_used_slots` 为每次运行实际借位货位数之和。这些汇总包含全部重复轮次，不是去重后的业务总量。单次 CSV 另有 `primary_slot_count`、`borrowed_candidate_count`、`borrowed_used_slots`，完整结果保留借位优先级阶段。
- `passed_calls` 给出通过运行的均值、中位数、P95、最大值；`all_timed_calls` 保留已进入算法的失败调用，输入准备失败没有算法时间。
- `cold_passed_calls` 与 `warm_passed_calls` 按环境是否复用分别统计。四批分别启动独立进程，避免开启组继承关闭组的环境或距离缓存；每批第一条有效调用包含环境初始化，后续复用环境，没有预热或删除慢样本。
- `suite_wall_s` 包含子进程启动、数据读取、准备、全部求解与报告写入；不能除以求解次数后当成优化器搜索时间。

空订单日期在数据报告中标记跳过，不作为性能样本。缺少库存、SKU 规格或许可、建模超时等错误会保留并继续测试其余场景；输入不会自动补齐。退出码：0 表示全部已运行调用通过现有校验且环境正常清理，1 表示某批失败或没有可运行样本，2 表示顶层参数错误。**未达到 5 秒或未证明最优不会单独改变退出码**，须查看汇总和逐例指标。

测试后保留整个结果目录。优先用 `daily` 的时间分布评估实际业务负载，再结合需求场景检查边界行为；小型需求场景的平均值会拉低合并均值，不能用总体均值代替每日数据的指标。
