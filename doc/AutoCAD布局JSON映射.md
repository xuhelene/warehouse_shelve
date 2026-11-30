# AutoCAD 布局 JSON 映射

以 AutoCAD 导出的模型空间 DXF 为几何输入。转换程序读取 DXF，归一化坐标与单位，再输出项目布局 JSON。CSV、TXT、XLSX 和 MDB 是 AutoCAD 数据提取命令的表格输出，字段由提取模板选择。客户若提供表格，需要另外确认列名及其覆盖的几何信息。[Autodesk DXF 组码](https://help.autodesk.com/cloudhelp/2025/ENU/AutoCAD-DXF/files/GUID-89CB823D-614D-4D1E-8204-568EC72DF869.htm) · [Autodesk 数据提取](https://help.autodesk.com/cloudhelp/2025/ENU/AutoCAD-Core/files/GUID-BA68DD22-A3CD-4538-90A9-6101C33BC963.htm)

[调整后的 JSON 示例](../data/warehouse_layout_autocad_example.json) 使用此前最小示例的几何和业务数据，新增 CAD 来源字段。示例的 DXF 文件名、句柄及图层均为演示值。原版本 1 字段语义保持一致，CAD 来源字段作为可选扩展。CAD 导入产物应填写来源字段，手工创建的旧布局可以省略。

| 新字段 | 类型 | 含义 |
| --- | --- | --- |
| `coordinate_system` | 字符串 | CAD 转换后的业务坐标系，取 `WCS`。顶层 `unit` 仍为 `m`，所有业务坐标和尺寸均已换算。 |
| `cad_source.format` | 字符串 | 来源格式，本映射取 `DXF`。 |
| `cad_source.file_name` | 字符串 | 来源图纸文件名。示例约定一个布局对应一份来源文件。 |
| `cad_source.acadver` | 字符串 | DXF 头部的 `$ACADVER`，保留原值。 |
| `cad_source.insunits` | 整数或 null | DXF 头部的 `$INSUNITS` 原值。缺失时为 null，0 表示无单位。 |
| `cad_source.meters_per_unit` | 正数 | 每个图纸单位对应的米数。毫米为 0.001，厘米为 0.01，米为 1。无单位或单位缺失时由客户确认，记录实际采用的换算系数。 |
| `cad_source.space` | 字符串 | 本映射取 `model`，从模型空间提取仓库实体。 |
| `cad_ref.handle` | 字符串 | 实体句柄，DXF 组码 5，保留十六进制字符串。句柄用于在来源图纸内追溯实体，业务 ID 使用原有字段。 |
| `cad_ref.entity_type` | 字符串 | DXF 实体类型，组码 0，例如 `LINE`、`LWPOLYLINE`、`INSERT`。 |
| `cad_ref.layer` | 字符串 | 来源图层，组码 8。 |
| `cad_ref.segment_index` | 非负整数 | 巷道在来源实体中的原始线段序号，从 0 开始。直线为 0，多段线按顶点顺序编号。一条线段在交叉口拆分后，多个业务巷道可引用同一个序号。 |
| `cad_ref.block_name` | 字符串 | 块引用名称，取 `INSERT` 组码 2。货位和作业口来自块引用时填写。 |

`cad_ref` 放在 `aisles[]`、`slots[]` 和 `ports[]` 中。巷道节点可由端点、拐角和业务接入点合并生成。来源字段依据 DXF 的头部与通用实体字段定义。[DXF HEADER](https://help.autodesk.com/cloudhelp/2023/ENU/AutoCAD-DXF/files/GUID-A85E8E67-27CD-4C59-BE61-4DC9FADBE74A.htm) · [通用实体组码](https://help.autodesk.com/cloudhelp/2024/ENU/AutoCAD-DXF/files/GUID-3610039E-27D1-4E23-B6D3-7E60B22BB5BD.htm)

| DXF 来源 | 提取字段 | 转换到布局 JSON |
| --- | --- | --- |
| `LINE` | 起点 10/20/30，终点 11/21/31，均为 WCS | 将端点换算为米，生成 `nodes` 和 `aisles.from/to`。 |
| `LWPOLYLINE` | 重复的顶点 10/20，高程 38，挤出方向 210/220/230，闭合标志 70，弧度参数 bulge 42，宽度 43 或 40/41 | 将 OCS 顶点转换为 WCS，再按顶点顺序拆段。闭合时包含末点至首点的一段。仅在图纸规范明确将多段线宽度定义为实际巷道宽度时使用其宽度字段。 |
| `INSERT` | 块名 2，插入点 10/20/30，缩放 41/42/43，旋转 50，挤出方向 210/220/230 | 应用块基点、插入变换和 OCS 到 WCS 转换，将约定锚点转换为货位底面中心或作业口节点。插入点恰好是约定锚点时可直接使用其转换后的坐标。 |
| `ATTRIB` | 属性标签 2，属性值 1 | 读取关联块的业务属性，映射货位编号、列层、尺寸和口类型。 |

[LINE](https://help.autodesk.com/cloudhelp/2020/ENU/AutoCAD-DXF/files/GUID-FCEF5726-53AE-4C43-B4EA-C84EB8686A66.htm) · [LWPOLYLINE](https://help.autodesk.com/cloudhelp/2020/ENU/AutoCAD-DXF/files/GUID-748FC305-F3F2-4F74-825A-61F04D757A50.htm) · [INSERT](https://help.autodesk.com/cloudhelp/2017/ENU/AutoCAD-DXF/files/GUID-28FA4CFB-9D5E-4880-9F11-36C97578252F.htm) · [ATTRIB](https://help.autodesk.com/cloudhelp/2024/ENU/AutoCAD-DXF/files/GUID-7DD8B495-C3F8-48CD-A766-14F9D7D0DD9B.htm) · [OCS](https://help.autodesk.com/cloudhelp/2024/ENU/AutoCAD-DXF/files/GUID-D99F1509-E4E4-47A3-8691-92EA07DC88F5.htm)

## 图纸业务约定

以下图层和属性名为示例约定。对接时需用客户的图纸模板或映射表确定实际名称。

- `WH_AISLE_BOTH` 和 `WH_AISLE_FORWARD` 分别映射为双向和单向。单向按直线起终点或多段线顶点顺序通行。实际通行宽度由业务图层配置或约定的宽度字段给出。
- `WH_SLOT` 块的 `SLOT_ID`、`RACK`、`COLUMN`、`LEVEL` 映射到货位字段。可约定 `WIDTH`、`DEPTH`、`HEIGHT` 为插入后的实际尺寸，按图纸单位换算。若尺寸来自块定义，则按块的变换计算一次。
- `WH_PORT` 块的 `PORT_ID`、`PORT_TYPE` 映射到作业口编号和类型。可用 `IS_DEFAULT` 选择各类型的默认口，每类只能有一个默认项。
- 货位和作业口的作业节点按客户提供的接入关系绑定。需要在巷道中间接入时，先在接入点拆段，再引用新节点。交叉口的连通性按图纸业务约定确认。

本项目的业务布局以同一地面上的正交直线巷道和轴对齐货位为范围。转换时应检查非零 bulge、斜向或跨高程巷道、非轴对齐货位，并报告对应实体句柄，供客户确认处理规则。转换后继续校验 ID、引用、单位和有向可达性。原页面所用的 `visualization` 仍是独立绘图数据，CAD 示例可供接口对接，生成当前页面所需的绘图数据和实际 DXF 导入程序属于后续接入工作。
