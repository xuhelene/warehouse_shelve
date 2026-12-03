# 立体库项目代码 Review

- 日期：2026-12-02
- 代码版本：`codex/inbound-slotting` @ `da290b6`
- 对照需求：`doc/立体库项目需求文档.md` V0.14
- 范围：业务代码 `apps/`、`core/`、`modules/`、`solvers/`（约1.15万行，含前端脚本）；测试代码不在本次范围

## 1. Review 计划

### 1.1 方法

1. 按调用链阅读：HTTP入口 → 数据加载与校验 → 建模 → 三种后端求解 → 结果保存与展示。
2. 每个模块对照需求章节核对业务规则，重点看三种后端是否执行同一套规则。
3. 疑似缺陷用最小数据脚本复现；未复现的标为“潜在”或“需确认”，不当作已确认缺陷。
4. 需求9.3中已登记的未实现项（借用后仍不足整体失败、已有混托追加、6种SKU上限）不重复列为新问题，见测试文档 D-01～D-03。

### 1.2 检查维度

| 维度 | 关注点 |
| --- | --- |
| 需求符合性 | BR-01～BR-10、5.4入库规则、6.2/6.4出库规则、7.1～7.5数据口径 |
| 后端一致性 | 启发式、COPT、OR-Tools 对同一输入是否遵守相同的硬约束和优先级 |
| 数值正确性 | Decimal/Fraction/float 混用、单位换算、容量切分 |
| 异常处理 | 非预期异常是否变成500、失败时结果是否仍落盘 |
| 并发与持久化 | 作用域ContextVar、求解线程、缓存、原子写文件 |
| 可维护性 | 硬编码、重复实现、遗留代码 |
| 前端与安全 | 作用域传递、HTML注入、上传限制 |

### 1.3 执行顺序

| 步骤 | 文件 |
| --- | --- |
| 1 数据加载与校验 | `apps/warehouse_service.py`、`apps/warehouse_data.py`、`core/owner_catalog.py`、`core/location_catalog.py` |
| 2 配置与作用域 | `core/settings_scope.py`、`core/algorithm_settings.py`、`core/business_settings.py`、`core/location_borrowing.py`、`apps/warehouse_config_api.py` |
| 3 入库 | `modules/slotting/planning_service.py`、`inbound_model.py`、`inbound_objectives.py`、`solvers/warehouse_inbound_*.py` |
| 4 出库 | `modules/picking_path/planning_service.py`、`outbound_model.py`、`presentation.py`、`solvers/warehouse_outbound_*.py` |
| 5 周转与其他接口 | `core/sku_turnover.py`、`apps/*_api.py`、`apps/web_portal.py` |
| 6 前端 | `apps/static/slotting.js`、`settings-context.js` 等 |

## 2. 结论摘要

| 级别 | 数量 | 说明 |
| --- | --- | --- |
| 高 | 1 | 出库拣货会拆出非整数主单位（已复现，2026-12-03已修复） |
| 中 | 3 | 后端间入库层位优先级不一致（已复现，2026-12-03已修复）、旧版无货主隔离的接口仍可调用（2026-12-03已删除）、项目编码映射硬编码（2026-12-03部分修复：去掉前端重复） |
| 低 | 9 | 硬编码布局、异常处理、数值容差、死代码等 |
| 需确认 | 3 | 行为可能有意为之，需业务确认 |

## 3. 问题清单

### 3.1 高

**R-01 出库容量切分产生非整数主单位（已复现，全部后端）**

- 位置：`solvers/warehouse_outbound_heuristic.py:74-86`（`_route`）
- 单位口径（2026-12-03用户确认）：瓶、盒、个等主单位是最小单位，不可拆分；件、箱可以拆分。
- 现象：按“剩余容量（箱）× 转换比”计算取货量，没有按主单位取整。合拣时已装载另一转换比SKU的零头（如1/12件），剩余容量变成分数箱，换算后出现非整数瓶。
- 复现数据：`data/testing/r01_fractional_units/`（真实SKU规格取自 `data/sku.xlsx`，货主 WHCP03，老窖城配项目）。
  - A `40016389`：12瓶/件，托含量60；`C14-2-1` 有12瓶，订单需1瓶。
  - B `40015843`：8瓶/件，托含量28；`C14-2-2`、`C14-2-3` 各120瓶，订单需240瓶。
  - 合拣限容为 min(60, 28) = 28件；第1趟装 A 1/12件 + B 15件后，剩余 12又11/12件，× 8 = 103.333瓶。
- 复现结果：启发式VNS、ALNS、OR-Tools，按单和按波次共6种组合均输出 B `103.333…瓶` + 下一趟 `16.666…瓶`。COPT 本机无许可证未运行，但它与 OR-Tools 一样直接复用启发式的拣货分段作为节点（`warehouse_outbound_copt.py:16`、`warehouse_outbound_ortools.py:30`），同样受影响。
- 影响：拣货明细、Excel、剩余库存都出现无法执行的分数瓶。
- 处理（2026-12-03已修复）：按用户确认的规则，只调整“因托盘容量拆分”的取货量，订单需求及库存原有零头保持原值。
  - 订单单位为件/箱：向下取整到整箱；待拣数量含零散主单位（如15箱3瓶）时，零散部分能装下就一并带走；待拣为整箱（如15箱）时只出整箱。
  - 订单单位为瓶/盒/个：向下取整到整个主单位。
  - 取整后为0时先送出口再继续。
  - 代码：`solvers/warehouse_outbound_heuristic.py` 的 `_split_boxes`，拣货明细带入订单单位 `order_unit`；COPT、OR-Tools 复用同一拆分结果。
  - 复现数据结果：B 改为第1趟取12件（96瓶），第2趟取3件（24瓶）。
  - 回归测试：`tests/test_outbound_whole_units.py`（拆分规则5例；启发式VNS、ALNS、OR-Tools各1例），修复前3例端到端用例失败、修复后全部通过。
  - 补充（2026-12-03，用户验证时发现）：拣货路径页面显示同一货位 `C14-02-003` 拣12箱+3箱两条，结果页面只显示15箱一条。
    - 原因：OR-Tools、COPT 复用启发式按容量拆好的分段，只重新分趟；重排后两段落在同一趟，分段仍保留，路线中出现0米的同货位重复取货。规划页显示求解器原始明细 `picks`，结果页、Excel 显示按货位、SKU、趟次汇总的 `pick_summary`，因此不一致。另 `pick_summary` 只累加主单位数量和箱数，`quantity` 仍取首行（12）。
    - 处理：`solvers/warehouse_outbound_heuristic.py` 新增 `_merge_trip_rows`，OR-Tools、COPT 重排后在生成路线前，将同一趟内同订单、同货位、同货品、同批次的分段合并为一次拣货（不同批次、不同订单保持分开）；COPT 的路线完整性校验改为按原分段计数。`modules/picking_path/presentation.py` 汇总时同时累加 `quantity`。
    - 复现数据结果：OR-Tools 按单、按波次均为每个B货位一条15箱拣货，两页一致；启发式结果不变。
    - 回归测试：`test_outbound_whole_units.py` 增加合并规则1例、COPT（独立MIP引擎代替）端到端1例，OR-Tools、COPT 断言每个货位一条；修复前这2例失败。`test_picking_summary.py` 增加 `quantity` 汇总1例。

### 3.2 中

**R-02 COPT、OR-Tools 入库未实现“拆零后不足一箱优先占第1层”（已复现）**

- 位置：`modules/slotting/inbound_model.py:150-153`（`preferred_levels`）、`solvers/warehouse_inbound_matching.py:48-54`
- 需求：5.4、Q-04“第1层优先给拆零后不足一箱的货物，其次给其他不足一托货物”。
- 现象：启发式按 `boxes < 1` 排序实现了该规则（`warehouse_inbound_heuristic.py:27`）。MIP 和最小费用流只区分尾板与整托，所有尾板的层位代价相同，第1层不足时由谁占用取决于输入顺序。
- 复现：两个不同货主的尾板（0.5箱、10箱），可用货位仅 `C14-1-1`、`C14-1-2`。启发式两种输入顺序都把0.5箱放第1层；OR-Tools 在一种顺序下把10箱放第1层、0.5箱放第2层。COPT 共用同一模型，结论相同。
- 处理（2026-12-03已修复）：按用户确认采用严格优先，与启发式一致。
  - 订单含不足一箱尾板时，在“上架量”“本项目货位”之后、“层位偏好”之前增加 `subbox` 阶段，最大化进入第1层的不足一箱尾板数；不含时阶段与原来相同。
  - 代码：`modules/slotting/inbound_model.py` 的 `is_subbox`；`solvers/warehouse_inbound_copt.py`（顺序及合并目标两种策略）、`solvers/warehouse_inbound_ortools.py`；最小费用流 `solvers/warehouse_inbound_matching.py` 增加同序的严格权重层级。
  - 回归测试：`tests/test_inbound_subbox_priority.py`（启发式、SCIP、COPT顺序、COPT合并 × 两种输入顺序），修复前6例失败、修复后全部通过。
  - 同步调整的既有断言：`test_inbound_aggregation.py`、`test_inbound_copt.py` 的阶段名单，`test_copt_bulk_read.py`、`test_copt_combined_objectives.py` 的求解及读取次数，均改为允许 `subbox` 阶段。

**R-03 旧版任务接口仍挂载，且没有货主、项目隔离**

- 位置：`apps/web_portal.py:45`（`web_router`）→ `apps/web_api.py` 的 `/api/jobs/slotting`、`/api/jobs/picking-path`，以及 `apps/web_jobs.py`、`modules/slotting/service.py`、`modules/slotting/preprocess.py`、`modules/picking_path/service.py`、`solvers/slotting_*_backend.py`、`solvers/picking_path_ortools_backend.py`、`apps/slotting_viewer.py`、`apps/templates/module.html` 等，约2,800行。
- 现象：现有页面已改用 `/api/slotting/plan`、`/api/picking-path/plan`，但旧接口仍可直接调用。旧实现中没有 `owner` 字段，不符合 BR-07、BR-08；也没有项目、借用、业务规则、周转关闭等新规则。
- 影响：通过旧接口得到的结果看起来正常，但违反隔离规则；同一任务两套实现，后续修改容易遗漏。
- 建议：确认是否下线旧接口及对应模块。
- 处理（2026-12-03已修复）：按用户确认彻底删除旧代码。
  - 删除28个文件：`apps/` 的 `web_api`、`web_jobs`、`web_results`、`slotting_viewer`、`run_slotting`、`run_picking_path`、`build_slotting_demo`、`build_picking_points`、`compare_slotting_solutions`；`modules/slotting/` 的 `service`、`preprocess`、`postprocess`；`modules/picking_path/` 的 `service`、`preprocess`；`solvers/` 的 `slotting_*_backend`（3个）、`picking_path_ortools_backend`；`core/` 的 `models`、`io_utils`、`constants`；旧模板 `module.html`、`job.html`、`result_slotting.html`、`result_picking_path.html`、`partials/result_*.html`；`apps/static/viewport.js`。
  - `apps/web_pages.py` 只保留首页渲染及两个模块的标题说明；`apps/web_portal.py` 去掉旧路由，启动时只预热新运行时，`/modules/{key}` 仅接受 slotting、picking-path。
  - `/api/modules`、`/api/jobs/*`、`/jobs/*`、`/results/*` 现返回404；首页、两个模块页、设置、仓库预览正常。
  - `packaging/smoke-docker.py --solvers` 改为检查新入库、出库 OR-Tools 后端；README、分层说明、接口文档、打包说明中的结果路径改为 `results/warehouse/<任务编号>/`。
  - `tests/test_web_prefix.py` 中 `/api/modules` 断言改为404。

**R-04 项目编码映射硬编码且前后端重复**

- 位置：`core/location_catalog.py:84-86`（`"老窖城配项目" → "12"`，其他项目用名称），`apps/static/slotting.js:8、35、83、89` 重复同一映射。
- 现象：货位主数据已有“项目编码”列（`location_catalog.py:59`），但不参与映射。设置按页面选择的 `erpId` 保存，规划按 `project_scope(项目名称)` 读取；离线模式下两者恰好一致。
- 影响：平台联调后 `erpId` 改为真实编码时，泸州荆楚项目的算法、业务规则、借用、周转设置会读不到（静默回退默认值），或规划报“订单项目与所选项目不一致”。新增项目时需同时改前后端5处。
- 建议：统一由货位主数据的项目编码提供映射，前端从接口取得，不在JS中重复。
- 处理（2026-12-03部分修复）：平台项目编码形式尚未确定（客户订单、货主信息与主数据中的编码不一致，当前为离线版），经用户确认暂不改映射来源，只去掉重复。
  - 后端 `project_scope` 保持不变，作为唯一映射来源，并注明为离线版临时映射。
  - `apps/static/warehouse-config.js` 在已保存的配置范围中附带同仓库下拉选项的 `{项目名称: 项目编码}`（`project_codes`，来自 `/api/warehouse/config-options`，即 `project_scope` 的结果）；`apps/static/slotting.js` 的4处改为按该表查找，不再写死“老窖城配项目→12”。提交给后端的 `settings_scope` 仍只含三项。
  - 测试：`test_borrowed_preview_ui.js`、`test_slotting_config_ready_ui.js` 的固定数据改为与实际一致（项目名称与编码对应），`test_warehouse_config_ui.js` 增加 `project_codes` 断言。
  - 待办：平台项目编码确定后，`project_scope` 改为读取货位主数据“项目编码”列，并迁移 `config/scopes` 下已按旧编码保存的设置（荆楚目前按项目名称存放）。

### 3.3 低

| 编号 | 位置 | 问题 | 建议 |
| --- | --- | --- | --- |
| R-05 | `apps/warehouse_data.py:128-139`、`core/location_catalog.py:48-53`、`core/warehouse_layout.py`、`core/location_borrowing.py:14-19`、`core/business_settings.py:17-22` | C14—C16、45列、5层、20—22列通道等布局参数分散硬编码；E001、WH0302djhw 在6个文件中共17处硬编码。Q-13要求“不固化当前货位数” | 布局参数和特殊货位集中到一处。**2026-12-03已修复**，见下文 |
| R-06 | `apps/warehouse_data.py:264-271` | 本次 D-04 修复通过匹配 `normalize_order` 的报错文本识别“无匹配规格”；报错文本改动后会静默退回旧提示 | 由 `normalize_order` 抛出可区分的异常类型，或返回匹配结果。**2026-12-03已修复**：新增 `MissingSpecError`（`ValueError` 子类），规格中完全没有该SKU时抛出，`prepare` 按类型捕获，不再匹配报错文本；其他调用方（周转计算）行为不变。测试 `test_order_units.py::test_missing_spec_is_a_distinct_error_type`（含改写报错文本后仍给主数据提示） |
| R-07 | `apps/warehouse_service.py:329` | `json.dumps` 的 `default` 对非 Decimal 对象原样返回，遇到 Fraction、set 等会报 “Circular reference detected”。该行在 try 之外，接口返回500，且 `result.json` 不落盘（潜在，目前结果中未发现此类对象） | 对未知类型显式抛 `TypeError` 或统一转字符串，并保证失败结果落盘。**2026-12-03已修复**：复核时用样例及R-01数据跑入库、出库各后端，进入 `default` 的只有 `Decimal`，当前无触发路径；按用户确认做最小防护：新增 `_json_value`，`Fraction` 写成十进制字符串、`set` 写成排序列表，其他未知类型抛 `TypeError`，捕获后本次任务判 failed（“结果序列化失败：类型名”），仍写入 `result.json`，接口不再返回500。测试 `tests/test_result_serialization.py`（2例，修复前均失败） |
| R-08 | `apps/warehouse_data.py:343` | 库存行有“可用量(订单单位)”但没有 `quantity` 字段时触发 `KeyError`，不在捕获范围内，接口返回500。文件快照总带 `quantity`，平台接入后才会出现 | 按 `row.get` 处理并给出中文提示。**2026-12-03已修复**：按用户确认以可用量为准（库存总量可能含冻结），有“可用量(订单单位)”时直接按可用量×转换比出库；仅在提供库存总量且与可用量相等时沿用准确主单位数量（防舍入，见需求237行）。无可用量时出库仍报“缺少可用库存数量”，符合需求“库存总量不自动等同于可用量”，用户已确认保持拒绝、不回退到库存总量。测试 `test_special_locations.py::test_available_quantity_used_without_total_quantity`（修复前 KeyError） |
| R-09 | `solvers/warehouse_inbound_copt.py:235`、`solvers/warehouse_inbound_ortools.py:106` | 分阶段求解用浮点等式 `objective == value` 固定前一阶段目标；上架量是小数箱时，可能因容差导致后续阶段不可行，退回“保留前一阶段方案” | 改为带容差的不等式。**2026-12-03已修复**：COPT、OR-Tools 改为按方向固定前一阶段目标（最大化阶段 `>= value - tol`，最小化阶段 `<= value + tol`，`tol = 1e-6×max(1,|value|)`，远小于最小箱数差1/24）。40组随机小数箱数样例未复现；用收紧可行性容差至1e-9、目标值偏差5e-7的替身引擎复现了“后续阶段未找到可行解”，修复后三阶段均完成且证明最优。测试 `tests/test_inbound_stage_tolerance.py`（修复前失败） |
| R-10 | `core/sku_turnover.py:68` | 周转计算总是读取默认 `data/sku.xlsx`，不使用本次规划上传的规格；两者不同时，周转箱数与规划单位换算口径不一致 | 由规划传入本次规格。**2026-12-03已修复**：`calculate`、`calculate_selected` 增加 `specs` 参数，入库规划把本次请求的规格（上传或平台获取）传入周转计算；未提供规格时仍用默认 `data/sku.xlsx`。周转页面单独计算不属于某次规划，仍用默认规格。测试 `tests/test_turnover_run_specs.py`（2例，修复前均失败）；`test_turnover_neutral.py` 的替身函数签名同步增加 `specs` |
| R-11 | `apps/business_settings_api.py:16-30` | `owners_from_orders` 只有测试调用（死代码）；两种编码都失败时 `frame` 未定义，触发 `UnboundLocalError` | 确认后删除。**2026-12-03已删除**：经确认无业务调用，删除 `owners_from_orders` 及随之不再使用的 `pandas`、`default_input_path` 导入；`tests/test_business_settings.py` 中对应的3行断言一并删除 |
| R-12 | `solvers/warehouse_outbound_copt.py:26` | 每个出库任务新建 COPT 模型，未释放，直到请求结束关闭环境；任务多时内存占用偏高 | 每个任务求解后释放模型。**2026-12-03已修复**：按用户确认，出库COPT改为与入库共用 `solvers/warehouse_inbound_runtime.py` 的专属线程、COPT环境及8个排队上限（共用环境后模型必须逐任务释放）；每个出库任务求解后立即释放模型（有 `dispose` 时释放，否则 `clear`）。出库不使用距离缓存（实测最忙一天每次请求距离计算4—6毫秒）；出库OR-Tools调度不变。测试 `tests/test_inbound_runtime.py` 新增2例（共用队列上限；入库、出库共用一个环境且3个模型均释放） |
| R-13 | `apps/turnover_api.py:12-27`、各上传接口 | 周转设置读写接口未捕获配置文件损坏等异常，直接500；上传接口无文件大小限制 | 与其他设置接口保持同样的异常处理；demo外部署时加上传大小限制。**2026-12-03已修复**：`apps/turnover_api.py` 的周转设置读取、保存及最新结果接口捕获 `OSError`、`ValueError`（含配置校验、JSON错误），返回中文提示且不覆盖现有文件；新增 `apps/uploads.py::read_upload`，5处上传读取统一上限20MB，超出返回413“上传文件超过20MB，请拆分或精简后重试”，且最多只读入20MB+1字节。限制作用于读取环节，上传请求体仍由服务框架先暂存（大文件落临时磁盘）；如需在网关层拒绝，另配反向代理请求体上限。测试 `tests/test_api_robustness.py`（6例） |

**R-05 处理（2026-12-03已修复）**

按用户说明：货架信息分两部分，布局（`data/warehouse_layout.json`，提供货位坐标、通道，用于算距离）和货位（`data/货架.xlsx`，提供项目归属、尺寸、承重等），未来对应平台两个接口；E001、WH0302djhw 为客户临时提供的货位，补入货位表。

- 货位表：`data/货架.xlsx` 新增两行，项目名称留空。E001 为货位类型“临时货位”、状态“启用”、用途“暂存”；WH0302djhw 为“临时货位”“封锁”“存储”。
- 货位解析 `core/location_catalog.py`：货位类型为“临时货位”的行进入 `special_locations`（封锁的为 `blocked`、不可出库，其余为 `temporary`），均不可入库、可不填项目；立体货位编号按布局中的货位校验，不再写死 C14—C16、45列、5层、通道。去掉原写死的 `special_locations()` 列表。
- 布局 `core/warehouse_layout.py`：`WarehouseLayout` 改为读取 `data/warehouse_layout.json` 的节点、通道和货位（按文件修改时间缓存，各实例复制货位）；新增 `slot_bounds` 返回布局中的排、列、层范围。与原代码生成的布局逐项一致（节点、通道、657个货位、300组随机距离均相同）。
- 引用处改为取自货位表或布局：
  - `apps/warehouse_data.py`：库存货位编号按布局映射，E001/WH0302djhw 按货位表识别；出库时把货位表中的临时货位加入布局（备货区节点）。
  - `core/business_settings.py` 的 `slot_allowed`：非正常货位不可入库。
  - `core/location_catalog.py` 的 `validate_projects`：跳过货位表中的特殊货位。
  - `solvers/warehouse_outbound_heuristic.py`：临时货位按布局中的 `location_type` 判断。
  - `core/business_settings.py`、`core/location_borrowing.py`：排、列、层上下限改为取自布局。
  - 后端代码中不再出现 E001、WH0302djhw 及排列层常量。
- 未改：前端 `business-settings.js`、`location-borrowing.js` 的排列层输入上下限，`slotting.js`、`warehouse-preview.js` 中的 E001/WH0302djhw（用户确认本次前端不动）；`config/location_catalog.json` 与新货位表解析结果一致，无需重新生成。
- 注意：此后上传的货位表若不含“临时货位”行，E001、WH0302djhw 将不再被识别（库存中的这两个货位会提示无法映射）。
- 测试：
  - `test_warehouse_layout_json.py` 改为校验布局取自 JSON 及当前货位数、范围、通道。
  - `test_special_locations.py` 增加2例：特殊货位改名后仍按货位表识别；货位表无临时货位行时不识别。
  - `test_acceptance_requirements.py` 的货位表替身补上 `special_locations`。

### 3.4 需确认

| 编号 | 位置 | 当前行为 | 需确认内容 |
| --- | --- | --- | --- |
| C-01 | `apps/warehouse_data.py:307-309` | 本项目库存中有任一无法映射的货位编码，入库和出库都整体停止 | 7.1只要求“保留原记录并明确提示，不得当作空货位”。是整体停止，还是提示后排除该货位继续规划？ |
| C-02 | `apps/warehouse_data.py:189-192` | 只要订单带仓库、项目、货主，就先查货主资料；未维护时报“未维护货主ID”，即使SKU规格已有能直接匹配的货主id | 货主资料是否为规划的必备前置条件？ |
| C-03 | `modules/slotting/inbound_model.py:135-137`、`solvers/warehouse_inbound_heuristic.py:81` | 本次新增的尾板之间，只有不同SKU能组混托；不同订单的同SKU尾板不能合并到同一货位 | 需求未禁止同SKU尾板合托，是否允许？ |

## 4. 已核对、未发现问题的部分

- 作用域：`ContextVar` + `copy_context()` 传入求解线程，设置读写按组织/仓库/项目隔离；配置文件均为临时文件替换写入。
- 入库：项目货位优先（独立“project”阶段）、其他项目占用货位排除、高层不放混托、第1层不放整托、混托最小托含量限容、借用关闭后已借用库存仍可出库。
- 出库：尾板优先 + 入库时间FIFO + 同时间按距离；E001仅在正常货位不足时补足；WH0302djhw不参与出库；按单模式同订单多货主拒绝；按货主拆分任务；最小托含量随加入SKU降低时先送出口；按单/按波次的展示汇总口径符合6.4。
- 距离：跨列/跨货架按两端层高相加、同列按层高差、连续同货位不重复计升降、备货区高度0，符合6.2。
- 前端：新页面均用 `textContent` 渲染；`innerHTML` 仅出现在旧版模板中（属R-03范围，已随R-03删除）。
- 结果读取：`run_id` 按32位十六进制校验，无路径穿越。
