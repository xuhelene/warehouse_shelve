# 深度移库VNS实现与验证

日期：2026-12-23。本次交付为VNS启发式，不包含深度COPT或OR-Tools后端，不证明全局最优。

## 已实现

- 移库作业页增加“深度移库·VNS”模式和求解时限，无距离或任务数上限；保留快速模式。
- `modules/relocation/deep_model.py`负责原托分组、容量、批次、SKU数量、追加及重新摆放检查。
- `solvers/warehouse_relocation_vns.py`实现多起点、插入、移动/替换、交换、改位置与顺序、拆组重装及扰动。
- `modules/relocation/deep_planning.py`负责五级评分、过道串行步骤、逐段流转和独立库存重放。
- `POST /whshelve/api/relocation/deep/plan`接收库存、settings_scope及options。options只接受heuristic后端；可以设置time_limit_s、seed和layer_weight。VNS单线程，threads和mip_gap不生效，有明确提示。
- 输入、有效规格及规则、参数和结果保存到`results/relocation/<run_id>/`，通过现有结果读取/下载接口查看。

## 动作和计量

严格按最终留一层的原高层尾托数、人工箱数、重新组托数、散箱临时中转次数、主运输距离依次比较。

参与托盘整体进入过道作业点后，货物直接追加到最终底托，或直接重新码到新底托；不设置散箱中间托。直接追加不计重新组托，实际拆开重排的组合计1；独立整体下移的人工搬箱为0。散箱中转固定为0，过道同时摆放托盘数另列，不等同于散箱中转。重新摆放需要空托时，过道托盘数包含该空托。

每组以首个高层源托的原位作为固定回位，并在任务中保留return_origin；不按距离另选高层位。其他高层源托可追加进入此组合；同SKU合成整托后，组合内所有原高层源托均不计入最终下移数。

页面展示高层原位→一层作业位，整托回高层时再展示一层作业位→原高层位。深度Excel按相同步骤展开SKU/批次明细，追加步骤号与初始货位，避免把回位表示成高层→高层。快速Excel原有格式保留，快速结果页也增加逐段流转表。

每组结束清空过道，系统输出所需托盘数，由现场选定容得下的作业点；并未测量或验证现场实际空间。主运输距离不包含未指定坐标的过道内部搬运。输出仍是建议，不回写库存。

## 验证证据

Python环境为项目`.venv-docker/Scripts/python.exe`，Python 3.10.20。相关104项测试通过，包含深度模型/搜索/规划/接口、原快速移库、Excel和API健壮性。JUnit保存在`results/testing/deep_vns_final/junit.xml`。

```powershell
.venv-docker/Scripts/python.exe -m pytest tests/test_deep_relocation_model.py tests/test_deep_relocation_planning.py tests/test_deep_relocation_vns_search.py tests/test_deep_relocation_api.py tests/test_quick_relocation.py tests/test_relocation_export.py tests/test_api_robustness.py -q --basetemp=results/testing/deep_vns_verify --junitxml=results/testing/deep_vns_verify/junit.xml
node tests/test_deep_relocation_ui.js
node tests/test_quick_relocation_ui.js
node tests/test_relocation_clearing_preview_ui.js
```

覆盖三托合一、独立下移但不节省货位、避免因凑满回高层降低下移数、重新摆放、回高层后跨货主复用腾空一层位、批次隔离、其他项目占用、无货架ID的备货区、混托原托边界、动作篡改、超时回退、严格目标比较及拆组重装改进。

三个Node交互回归脚本通过。Taste Skill进行了1440和390像素检查：真实作业页基础访问，以及使用测试接口结果的本地结果渲染与深度表单。结果页流转表已人工查看；这是界面检查，不代替真实浏览器上传完整作业链。检查产物位于`.taste-skill/look/deep-vns-*`，旧页面的部分文字对比度提示未扩展到本次任务之外修订。

## 实际库存快照检查

使用2026-09-01期初库存测试文件（SHA256 `c6a6520c728c076ff5a571098f155eb0ab2959c743484c50bae64f07aa706ebc`），组织12、WH01、老窖城配项目。文件属于已有功能测试快照，不能视作作业后盘点；本次只测一日，不是39日性能基准。

最终版本采用2秒规划预算、seed=0，找到43个原高层尾托最终留一层、净节省12个货位的方案，人工搬箱约93.667箱，重新组托1组，无散箱中转。实际进入插入邻域10次，其中9次接受改进；时限内未进入后续邻域，未证明最优。所有选中动作通过独立重放。

原始输入/结果保存在`results/relocation/271ec0fdc75d4fa18fc5b7875d7f0bc4/`；摘要见`results/testing/deep_vns_customer_smoke/summary_reserved_budget.json`。API解析、规格准备、最终校验、序列化和保存还需额外耗时，本次整体约4.33秒；2秒不是HTTP硬超时。

早期检查发现备货区空货架ID排序、重放时原一层托盘集合被联合修改两个问题，已修复并补测试；失败记录及修复前不同搜索版本的结果保留在同一testing目录，不与最终版本合并成性能对比。旧10秒检查结果也不作为最终版本的性能证据。

## 边界

短时限可能只完成部分构造或较小邻域。构造阶段预留其余时间给邻域搜索，单次修复也分配局部预算；总搜索仍共用截止时间。运行输出的search_stats记录实际访问及改进次数，不声称每次都遍历全部邻域。

第一版将摆放模式限制为原托直接追加和全部直接重排两类，没有穷举所有部分翻托策略。拆组重装保留前缀并重建后继，防止错误保留已撤销的腾空货位。一层已有尾托之间的独立合并、普通整托调整与多组并发均未开放。
