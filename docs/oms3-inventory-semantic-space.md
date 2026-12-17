# OMS3 库存语义空间（SIT）

本文记录第一版设计。当时以 `oms3_sit_biz` 为证据来源，梳理库存在哪里、库存数量如何解释、谁占用了库存，以及出入库变动来自哪张单据。Action 不在本期范围。

SemaCore 空间 19 已发布版本 100。当前模型与逐项覆盖、SIT 样本分别见 [库存模型 JSON](oms3-inventory-ontology-draft.json) 和 [库存场景覆盖矩阵](oms3-inventory-scenario-coverage.md)。

## 业务问题

| 编号 | 问题 | 涉及对象与查询路径 |
|---|---|---|
| Q1 | 某个 SKU 在各虚拟仓有多少库存？ | 按 SKU 编码定位 SKU，按 `sku_id` 找库存余额，通过虚拟仓 ID 查看仓库归属。每个虚拟仓单独展示 |
| Q2 | 同一个 SKU 的可用数和可销数为什么不同？ | 在同一 SKU、虚拟仓下，用库存余额和占用状态分别计算两个指标 |
| Q3 | 哪些销售订单占用了库存？ | 按 SKU、虚拟仓定位占用，仅选择销售订单类型，再查来源订单。按状态区分占用是否扣减可用数或可销数 |
| Q4 | 某张出入库单有哪些 SKU 明细，产生了哪些库存流水？ | 单头用 ID 找明细，流水用单据类型和编号追溯。关联不唯一时返回候选和缺口 |

## 三端证据

前端按本机 `oms3-web` 的 `feature/261130`（`70d2e32a6a`）读取，后端按 `oms3-service` 的 `feature/261130`（`17ef5ec772b`）读取。SIT 使用既有结构快照和本轮定向只读样本。目标环境实际部署的前后端版本待确认。

### 前端

| 证据 | 页面与字段 | 查询入口及范围 |
|---|---|---|
| FE-01 | 库存查询展示库存数 `quantity`、可销数 `saleable`、可用数 `available`、采购在途数 `transitQuantity` | `StockApi.list` 访问 `GET /stock/query`。路径为应用 API 相对路径。[列表字段](/Library/dev/oms3-web/src/views/stock/query/index.vue:475) · [API](/Library/dev/oms3-web/src/api/model/stock/stock.query.api.js:13) |
| FE-02 | 实体库存有独立列表，页面存在数量汇总逻辑 | `StockApi.queryWarehouse` 访问 `GET /stock/query/warehouse`。保留独立口径。[实体库存页面](/Library/dev/oms3-web/src/views/stock/query/warehouse/index.vue:192) · [API](/Library/dev/oms3-web/src/api/model/stock/stock.query.api.js:27) |
| FE-03 | 占用库存页展示占用记录与数量 | `OccupancyApi.list` 使用 `/stock/occupancy`。销售占用下钻另有查询入口。[占用库存页](/Library/dev/oms3-web/src/views/stock/query/occupancy/index.vue:182) · [API](/Library/dev/oms3-web/src/api/model/stock/stock.query.api.js:83) |
| FE-04 | 入库、出库各有主列表和明细页签 | 列表支持高级查询。出入库的单据状态分别解读。[入库页](/Library/dev/oms3-web/src/views/stock/in/index.vue:75) · [出库页](/Library/dev/oms3-web/src/views/stock/out/index.vue:89) |
| FE-05 | 库存日志页按虚拟仓查询 | 本期保留为业务入口。该页面调用 `/log/listLogByVirtualWarehouse`，与库存流水物理表的完整调用链待确认。[日志页面](/Library/dev/oms3-web/src/views/stock/log/index.vue:334) · [API](/Library/dev/oms3-web/src/api/model/stock/log.api.js:13) |

### 后端

| 证据 | 实现与边界 |
|---|---|
| BE-01 | `/stock/query` 在 Controller 追加虚拟仓、商品组等用户范围，Service 调 `dao.queryStock`。Mapper 按 `sku_id + virtual_warehouse_id` 关联余额和占用，计算可用、可销数。实体仓查询另有仓库权限与聚合分支。[Controller](/Library/dev/oms3-service/oms-web/src/main/java/com/greatonce/oms/web/controller/stock/StockController.java:124) · [Service](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockServiceImpl.java:494) · [虚拟仓计算](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/StockMapper.xml:917) · [实体仓查询](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/StockMapper.xml:1190) |
| BE-02 | 占用类型 `2` 为销售订单，销售占用查询用 `main_id` 对应 `sales_order_id`。其他占用类型需要各自验证来源键。占用状态 `1` 不占实物、`2` 未锁定、`3` 已锁定、`4` 忽略。[类型](/Library/dev/oms3-service/oms-domain/src/main/java/com/greatonce/oms/domain/enums/stock/StockOccupancyType.java:12) · [状态](/Library/dev/oms3-service/oms-domain/src/main/java/com/greatonce/oms/domain/enums/stock/StockOccupancyStatus.java:12) · [关联查询](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/StockOccupancyMapper.xml:99) |
| BE-03 | 入库和出库明细分别携带对应单头 ID。两种进度字段均使用 `1/2/3` 表示未完成、部分完成、全部完成。单据状态另外定义，入库状态 `4=已取消，5=推送失败`，出库恰好相反。[入库明细](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/StockInOrderDetailMapper.xml:15) · [出库明细](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/StockOutOrderDetailMapper.xml:36) · [入库状态](/Library/dev/oms3-service/oms-domain/src/main/java/com/greatonce/oms/domain/enums/stock/StockInOrderStatus.java:12) · [出库状态](/Library/dev/oms3-service/oms-domain/src/main/java/com/greatonce/oms/domain/enums/stock/StockOutOrderStatus.java:12) |
| BE-04 | 库存调整按 SKU、虚拟仓归并余额变化，流水保留业务调整项。流水类型 `501` 对应入库单，`502` 对应出库单。手工入库的次品分支可能将数量加到次品虚拟仓。出库确认传入负向变动量。完整变动类型及各路径的写入行为待补齐。[库存调整](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockServiceImpl.java:657) · [入库调整](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockInOrderServiceImpl.java:1253) · [出库调整](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockOutOrderServiceImpl.java:1498) · [流水来源类型](/Library/dev/oms3-service/oms-domain/src/main/java/com/greatonce/oms/domain/enums/OrderType.java:94) |

### SIT 数据库

| 证据 | 元数据或样本 | 观察结果 |
|---|---|---|
| DB-01 | `INFORMATION_SCHEMA.COLUMNS`、`STATISTICS`，以及最近 30 个库存主键对应的记录 | `oms_stock` 主键 `stock_id`。索引 `udx_sku_id_warehouse_id` 的实际列为 `sku_id, virtual_warehouse_id`，两列非空。30 条均可按 ID 匹配 SKU、实体仓、虚拟仓，且实体仓与虚拟仓档案的归属一致 |
| DB-02 | 按占用主键倒序取 30 行，通过 SKU、虚拟仓关联余额。销售订单类型再按 `main_id` 匹配订单 | 30/30 条匹配余额且实体仓一致。销售订单类型 28/28 条匹配来源订单 |
| DB-03 | 从 DB-02 的占用样本范围出发，对 25 个去重后的库存键复算可用、可销数 | 25 个键都有非零的状态 `2` 占用，1 个键还有非零的状态 `3` 占用。25 个键的可用数和可销数不同。本轮以只读 SQL 复算，本地代码公式尚未与实际部署接口返回对照 |
| DB-04 | 入库和出库明细各按主键倒序取 30 行，通过单头 ID 关联 | 两组均 30/30 匹配单头。入库单号有普通索引，出库单号未观察到索引。两者均未观察到单号唯一约束 |
| DB-05 | `oms_stock_change_account` 的列和索引。入库与出库各按主键倒序取 30 个单头，按单号和流水类型查找匹配 | 流水按 `order_code` 有普通索引，以可空的 `sku_code` 和 `quantity` 保存商品规格及数量。该表没有余额前后值列。入库样本 8/30 匹配，其中 4 个单头有正向流水。出库样本 7/30 匹配，匹配的 7 个单头均有负向流水。样本包含不同状态，未匹配的原因尚未逐单确认 |
| DB-06 | `oms_product_sku`、`oms_warehouse`、`oms_virtual_warehouse`、`oms_sales_order` 的结构 | SKU 编码有唯一索引。实体仓和虚拟仓按 ID 识别。销售订单按 `sales_order_id` 识别。业务库未声明物理外键 |

样本只保留聚合结果。排序和数量定义的是本次观察范围，不能用来证明其他记录的关联完整性。

### 交叉核对

| 编号 | 证据 | 结论与范围 |
|---|---|---|
| X-01 | FE-01、BE-01、DB-01、DB-06 | 虚拟仓列表用 SKU 和虚拟仓解释一条库存余额，`warehouse_id` 描述实体归属。实体仓汇总视图另处理 |
| X-02 | FE-01、FE-02、BE-01、BE-02、DB-02、DB-03 | `/stock/query` 的可用数等于库存数减状态 `3` 占用量，可销数等于库存数减状态 `2、3` 占用量。无匹配占用时扣减为零。公式在本机源码和 SIT 样本中已核对，实际页面回包待验 |
| X-03 | FE-03、BE-02、DB-02 | 销售订单类型占用可由 `main_id` 追溯订单。`detail_id` 保留为来源明细标识，实际目标按类型另核实 |
| X-04 | FE-04、BE-03、DB-04 | 单头与明细通过对应单头 ID 关联。状态、实际出入库进度和通知数量分别展示 |
| X-05 | FE-05、BE-04、DB-05 | 流水表可按类型及单号追溯代码所记录的出入库来源。SIT 部分样本匹配，单号歧义和不同状态下是否应有流水仍待验证。日志页面的服务端路径待补齐 |

## 本体清单

下列均为候选业务对象。建模键与物理表同名以便本地核对。已核实的基础字段见映射清单，其余属性暂不进入第一版查询范围。

当前版本的定义、表名和属性见 [库存模型 JSON](oms3-inventory-ontology-draft.json)。`nodes[].properties` 列出各本体的查询字段。`designNotes.derivedProperties` 记录可用数和可销数的定义及待确认的取数方式。

| 本体键 | 业务名称与记录粒度 | 标识及建模要点 | 证据 |
|---|---|---|---|
| `oms_stock` | 库存余额。一个 SKU 在一个虚拟仓的当前库存记录 | `stock_id` 主键，`sku_id + virtual_warehouse_id` 业务唯一键。可用、可销为查询派生指标 | X-01、X-02 |
| `oms_stock_occupancy` | 库存占用。一条业务来源在指定 SKU、虚拟仓上的占用记录 | `stock_occupancy_id`。类型与状态是两个维度 | X-02、X-03 |
| `oms_stock_change_account` | 库存流水。一条库存调整记账记录 | `stock_change_account_id`。来源单号允许为空，变动量的含义结合来源类型解释 | X-05 |
| `oms_stock_in_order` | 入库单。一次入库业务的单头 | `stock_in_order_id`。业务编号供检索，记录单据状态及入库进度 | X-04 |
| `oms_stock_in_order_detail` | 入库明细。一条入库单商品行 | `stock_in_order_detail_id`。区分通知、实入正品与次品数量 | X-04 |
| `oms_stock_out_order` | 出库单。一次出库业务的单头 | `stock_out_order_id`。业务编号供检索，记录单据状态及出库进度 | X-04 |
| `oms_stock_out_order_detail` | 出库明细。一条出库单商品行 | `stock_out_order_detail_id`。记录通知量与实际出库量 | X-04 |
| `oms_product_sku` | 商品规格。库存计量对应的 SKU 档案 | `sku_id` 主键，`sku_code` 唯一 | X-01 |
| `oms_warehouse` | 实体仓。仓库档案中的一条记录 | `warehouse_id`。编码作业务标签 | X-01 |
| `oms_virtual_warehouse` | 虚拟仓。库存按其区分的仓库维度 | `virtual_warehouse_id`。`warehouse_id` 指向实体仓 | X-01 |
| `oms_sales_order` | 销售订单。用于解释库存占用来源的关联对象 | `sales_order_id`。只收录占用追溯需要的订单编号和交易号 | X-03 |

## 关系清单

以下为业务方向，关系谓词等后续转换时按 SemaCore 实际契约选用。只有索引能支持的方向才标明数据库唯一性。关联字段及条件保留在模型设计中，供查询路径使用。

| 起点 → 终点 | 业务关系与关联条件 | 基数与验证 |
|---|---|---|
| 库存 → SKU、虚拟仓、实体仓 | 按对应的 `sku_id`、`virtual_warehouse_id`、`warehouse_id` 关联三个档案 | 各为多对一的逻辑引用。样本 30/30 核实，见 X-01 |
| 虚拟仓 → 实体仓 | 按 `warehouse_id` 归属 | 逻辑多对一。库存样本对照一致，见 X-01 |
| 库存 → 占用记录 | 按 `sku_id + virtual_warehouse_id` 关联。分析指标时再按占用状态筛选 | 一个余额可有多条占用。占用样本反查 30/30，见 X-02 |
| 占用记录 → 销售订单 | `stock_occupancy_type = 2` 且 `main_id = sales_order_id` | 条件引用。每条占用至多匹配一个订单。样本 28/28，见 X-03 |
| 入库单 → 入库明细、出库单 → 出库明细 | 分别通过 `stock_in_order_id`、`stock_out_order_id` 关联 | 各为一对多。两组样本均 30/30，见 X-04 |
| 入库明细、出库明细 → SKU | 各自以非空 `sku_id` 候选关联 SKU 档案 | 逻辑多对一。字段与目标主键已核实，关联样本待验 |
| 库存流水 → 虚拟仓 | 以 `virtual_warehouse_id` 解释记录所影响的虚拟仓 | 逻辑多对一，档案样本待验。次品入库等场景保留流水原仓位 |
| 库存流水 → 入库单或出库单 | `order_type = 501` 或 `502` 时，分别用 `order_code` 对应相应单号 | 类型限定的弱引用。已定位代码写入并验证部分 SIT 样本。匹配不到或匹配到多个单头时保留未确认结果，见 X-05 |

## 字段与数据源映射清单

直接属性的 schema 均为 `oms3_sit_biz`，表名等于本体键。表内用同一行列出具有同类约束的独立属性。`?` 表示允许 `NULL`。标识为 `bigint unsigned` 时，在经过 JSON 或 JavaScript 的交换层按字符串或其他无损方式传递。数量以 SKU 的计数单位解释，包装换算及 `datetime` 的时区待确认。列存在性和类型来自 SIT 元数据。SemaCore 数据源绑定待确认。

| 本体 | 属性与物理列 | 类型、空值及含义 | 证据 |
|---|---|---|---|
| 库存 | `stock_id`、`sku_id`、`warehouse_id`、`virtual_warehouse_id` | `bigint unsigned`。行标识、SKU、实体仓及虚拟仓键 | X-01 |
| 库存 | `sku_code` | `varchar(100)?`。库存记录上的 SKU 编码，库存与 SKU 档案按 `sku_id` 关联 | X-01、DB-01 |
| 库存 | `quantity`、`transit_quantity` | `int`。库存数；后者在该页面显示为采购在途数 | X-01、FE-01、DB-01 |
| 库存 | `is_lock_stock` | `tinyint(1)?`，转换为可空布尔。库存行锁标志，保留 `NULL` | DB-01 |
| 库存 | `available`、`saleable` | 查询派生整数。依赖余额和占用记录，按 X-02 分别计算 | X-02 |
| 库存占用 | `stock_occupancy_id`、`sku_id`、`warehouse_id`、`virtual_warehouse_id`、`main_id`、`detail_id` | `bigint unsigned`。来源单头和明细 ID 的含义由占用类型决定 | X-02、X-03 |
| 库存占用 | `stock_occupancy_type`、`status` | `tinyint unsigned`，枚举。类型解释来源，状态解释是否计入对应扣减 | BE-02、DB-02 |
| 库存占用 | `order_code`、`quantity` | `varchar(100)?` 来源单号，`int` 占用量 | DB-02 |
| 库存流水 | `stock_change_account_id`、`virtual_warehouse_id` | `bigint unsigned`，流水标识与虚拟仓标识 | DB-05 |
| 库存流水 | `order_type`、`order_code`、`sku_code`、`quantity`、`created_time` | `int?`、`varchar(50)?`、`varchar(100)?`、`int?`、`datetime`。保留空值，时间用于观察记账记录 | BE-04、DB-05 |
| 入库单、出库单 | `stock_in_order_id` 或 `stock_out_order_id`，对应 `stock_in_order_code` 或 `stock_out_order_code` | ID 为 `bigint unsigned`，编号为 `varchar(25)`。单号查询可能返回多条 | DB-04 |
| 入库单、出库单 | `status`，`in_status` 或 `out_status` | `tinyint unsigned`。单据状态与出入库进度分别解释 | X-04 |
| 入库单、出库单 | `warehouse_id`、`virtual_warehouse_id`、`from_code` | 两个仓库 ID 为 `bigint unsigned`，来源单号为 `varchar(100)?`。实际变动仓位从流水核对 | BE-04、DB-04 |
| 入库明细 | `stock_in_order_detail_id`、`stock_in_order_id`、`sku_id` | 前两列为 `bigint unsigned`，`sku_id` 同类型可空 | DB-04 |
| 入库明细 | `notice_quantity`、`in_quantity`、`in_substandard_quantity` | `int?`。通知量、实入正品量、实入次品量 | DB-04 |
| 出库明细 | `stock_out_order_detail_id`、`stock_out_order_id`、`sku_id` | 前两列为 `bigint unsigned`，`sku_id` 同类型可空 | DB-04 |
| 出库明细 | `notice_quantity`、`out_quantity` | `int`。通知量、实际出库量 | DB-04 |
| SKU | `sku_id`、`sku_code`、`sku_name` | `bigint unsigned`、`varchar(100)`、`varchar(200)` | DB-06 |
| 实体仓 | `warehouse_id`、`warehouse_code`、`warehouse_name` | `bigint unsigned`、`varchar(50)`、`varchar(50)` | DB-06 |
| 虚拟仓 | `virtual_warehouse_id`、`virtual_warehouse_code`、`virtual_warehouse_name`、`warehouse_id` | 标识和所属仓键为 `bigint unsigned`，编码与名称为 `varchar(50)` | DB-06 |
| 销售订单 | `sales_order_id`、`sales_order_code`、`trade_id` | `bigint unsigned` 主键、`varchar(25)` 业务编号、`varchar(100)` 平台交易号。按主键关联 | DB-06、X-03 |

## 指标口径与验收

以虚拟仓列表 `/stock/query` 的常规查询为口径，同一 SKU 和虚拟仓下：

- **可用数** = `oms_stock.quantity` − 已锁定占用量（`status = 3`）。
- **可销数** = `oms_stock.quantity` − 未锁定和已锁定占用量（`status IN (2, 3)`）。
- 上述口径不扣减状态 `1` 或 `4`。在途、虚拟库存量和库存行锁标志有各自含义。实体仓汇总、组合品、渠道库存与其他查询路径的口径按各自实现另行核实。

| 问题 | 验收依据 | 当前覆盖 |
|---|---|---|
| Q1 | SKU 可定位，按虚拟仓分别返回余额和仓库归属 | 结构、代码与 SIT 样本已核实 |
| Q2 | 给出库存数、分别扣减的占用量及两种结果 | 源码口径与 SIT 复算已核实，部署接口结果待比对 |
| Q3 | 返回该库存的销售订单占用，解释匹配规则与占用状态 | 销售订单类型已核实，其他类型的来源规则留待扩展 |
| Q4 | 返回主单和明细，按类型与单号查流水，歧义时明确指出 | 主单与明细已抽样，部分单头匹配到流水。未匹配原因、单号歧义及日志页面路径待确认 |

进入平台实现前，先核实 Q4 未匹配流水的业务条件和实际接口差异，再确认 SemaCore 的 SIT 数据源及可用查询方式。直接属性可按本体绑定。可用数、可销数需要有经过验证的查询投影或接口，跨本体路径需要确认是分步查询还是由数据源提供。平台写入与联调属于后续阶段。
