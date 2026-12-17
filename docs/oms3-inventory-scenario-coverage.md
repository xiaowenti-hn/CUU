# OMS3 库存场景覆盖矩阵

范围为 OMS3 库存模块及直接影响库存的配置和后台流程。以 SemaCore 空间 19 为目标。业务证据来自前端 `db490fabb1`、后端 `50529ebb08c` 和 `oms3_sit_biz`。仓库版本仅用于定位代码，SIT 实际部署版本、租户菜单和角色开关仍需确认。

版本 100 已发布。当前范围包括 54 个本体、315 个属性、64 条关系。29 个已识别场景中，8 个已覆盖、21 个部分覆盖。

**已覆盖**表示模型能解释该行限定的业务场景。**部分覆盖**表示已有主要本体，但计算、关系或业务流程还缺一环。**待建模**表示已找到场景入口，尚缺可用的语义定义。SemaCore 实际取数统一待验证。平台目录中没有专用的 `oms3_sit_biz` 数据源，共享 BOS 可识别 `sit` 客户，但空间级限制尚未验证。

| 编号 | 场景 | 覆盖状态 | 已表达的内容及剩余缺口 |
|---|---|---|---|
| INV-01 | SKU 在虚拟仓的余额和仓库归属 | 已覆盖 | SKU、虚拟仓、实体仓以及 SKU + 虚拟仓唯一粒度 |
| INV-02 | 虚拟仓可用数与可销数 | 已覆盖 | 标准虚拟仓查询分别扣减状态 3、状态 2 和 3 的占用量。保留原计算定义 |
| INV-03 | 实体仓汇总 | 已覆盖 | 已建实体仓口径。常规按实体仓与 SKU 聚合，SKU 汇总分支按 SKU 聚合。已核实权限范围、占用状态与汇总来源 |
| INV-04 | 虚拟库存设置 | 部分覆盖 | 已核实配置命中的入库扣减、标准虚拟仓计算和上传开关。正数虚拟量及配货设置样本待核实 |
| INV-05 | 组合商品库存 | 部分覆盖 | 已有组合 SKU、组件和每套用量，已记录普通与主商品口径及理论库存公式。SIT 页面回包及缺失组合档案的原因待核实 |
| INV-06 | 采购在途与其他在途 | 部分覆盖 | 普通入库单更新其他在途，页面采购在途读取 transit_quantity。采购、退换货等来源的冲减规则待逐类确认 |
| INV-07 | 快照与历史对比 | 部分覆盖 | 快照明细经非零库存查询导出到对象存储，快照表记录索引。SIT 样本未能验证文件及跨时点可比性 |
| INV-08 | 销售订单占用追溯 | 已覆盖 | 类型 2 从占用记录的主单 ID 找销售订单。已核实代码及 28 个匹配样本 |
| INV-09 | 其他来源占用和释放 | 部分覆盖 | 已补 3、4、6、11、12、16 的来源关系。类型 3、6、11、16 各有 20 条主单匹配样本。活动等其余来源及释放规则待核实 |
| INV-10 | 行锁、锁库单与释放 | 已覆盖 | 已补审核建占用、整单释放和部分释放。74 张已释放锁库单均无正数占用 |
| INV-11 | 安全库存及预警 | 部分覆盖 | 已记录虚拟仓告警和补足计划公式。SIT 样本均为虚拟仓，实体仓分支及客户开关待比对 |
| INV-12 | 库存核对与差异处理 | 部分覆盖 | 已核实 WMS 减 OMS 的差异公式，95 个非空样本均相符。已核对后才可同步，按仓类型的实际调账范围待验 |
| INV-13 | 入库单与明细 | 已覆盖 | 单头、明细、单据状态、入库进度及实际正次品数量 |
| INV-14 | 出库单与明细 | 已覆盖 | 单头、明细、单据状态、出库进度及通知和实际数量 |
| INV-15 | 部分完成、取消及库存变动 | 部分覆盖 | 已补正次品入库、取消冲减在途、实际出库扣实物与占用规则。近期样本未覆盖部分完成和特殊分支 |
| INV-16 | 入库批次与明细 | 部分覆盖 | 已补 501 与 503 的类型限定路径。501 样本 3/3 命中，其他类型及回传分支待核实 |
| INV-17 | 出库批次与明细 | 部分覆盖 | 已补 502 与 504 的类型限定路径。81 条 502 中仅 15 条 ID 与单号均命中，单号补查无新增。缺失原因和明细字段映射待核实 |
| INV-18 | 库存流水与来源单据 | 部分覆盖 | 已补 503、504、602、804 类型路径。501 在未入库时也可存在，需结合进度和记账语义。其余类型及单号歧义待核实 |
| INV-19 | 库存异动日志 | 部分覆盖 | 已确认按 stock-sync 日志索引取数和汇总数量。SIT 索引、日志样本及查询绑定待验证 |
| INV-20 | 虚拟仓调拨 | 已覆盖 | 已补实际调拨量上限、出负入正与 602 流水。44 组样本均为两仓配对且合计为零 |
| INV-21 | 缺货调拨策略 | 部分覆盖 | 已补配货触发、启用条件、配货模式和调入仓配置清单的优先级升序展示。调出仓预留及执行样本待验证 |
| INV-22 | 借出与还入 | 部分覆盖 | 已补 SKU 归还匹配、归还量上限、部分归还和核销的区别。超期及多分支样本待验证 |
| INV-23 | 组装与组件库存变化 | 部分覆盖 | 已补组装、拆分的反向记账及按实际数回传分支。近期样本无 804，ratio_number 仍未在基础 Mapper 映射 |
| INV-24 | 渠道库存余额和占用 | 部分覆盖 | 已补渠道占用按类型和主明细查找的服务语义。各占用类型的来源与异常分支待验证 |
| INV-25 | 渠道调拨与变更记录 | 部分覆盖 | 已补审核时出负入正、仅新建可取消及调拨单号追溯。渠道仓关联异常待核实 |
| INV-26 | 供应商库存 | 部分覆盖 | 已补按分销商汇总、店铺映射和十分钟去重。SIT 尚无取样记录 |
| INV-27 | WMS 对账、库存同步与外部移库 | 部分覆盖 | 已补默认异动回传、外部变动单和盘盈盘亏入口。客户分支、SIT 日志和回传样本待验证 |
| INV-28 | 商品库存同步规则 | 部分覆盖 | 已补店铺、审核、开始时间、上传标记及明细匹配优先级。SIT 样本均未标记上传，执行结果待验证 |
| INV-29 | 平台库存上传、策略和日志 | 部分覆盖 | 已补库存上传的基数与虚拟、在途开关。渠道、阈值、任务和平台结果待核实 |

## 证据入口

| 范围 | 前端入口 | 后端与 SIT 证据 |
|---|---|---|
| 余额、分仓、快照、异动（INV-01–07、INV-19） | [库存查询](/Library/dev/oms3-web/src/views/stock/query/index.vue:475)、[实体仓](/Library/dev/oms3-web/src/views/stock/query/warehouse/index.vue:192)、[组合库存页面公式](/Library/dev/oms3-web/src/views/stock/query/combination/index.vue:197)、[库存快照](/Library/dev/oms3-web/src/views/stock/query/stock.snapshot.vue)、[库存异动日志索引](/Library/dev/oms3-web/src/views/stock/turnover/index.vue:190) | [库存查询 Mapper](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/StockMapper.xml:917)、[组合库存 SQL](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/StockMapper.xml:200)、[快照服务入口](/Library/dev/oms3-service/oms-web/src/main/java/com/greatonce/oms/web/controller/stock/StockSnapshotOrderController.java:23)、[异动日志字段](/Library/dev/oms3-service/oms-util/src/main/java/com/greatonce/oms/util/logging/StockSyncLogger.java:57) |
| 占用、锁库、核对（INV-08–12） | [占用库存](/Library/dev/oms3-web/src/views/stock/query/occupancy/index.vue)、[锁库](/Library/dev/oms3-web/src/views/stock/lock/index.vue)、[安全库存](/Library/dev/oms3-web/src/views/stock/safetyStock/index.vue)、[库存核对](/Library/dev/oms3-web/src/views/stock/check/index.vue) | [销售占用 Mapper](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/StockOccupancyMapper.xml:99)、[锁库主明细 Mapper](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/StockLockDetailMapper.xml:56)、[核对写入明细键](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockCheckServiceImpl.java:579) |
| 出入库、流水（INV-13–18） | [入库](/Library/dev/oms3-web/src/views/stock/in/index.vue)、[出库](/Library/dev/oms3-web/src/views/stock/out/index.vue)、[库存日志](/Library/dev/oms3-web/src/views/stock/log/index.vue:334) | [入库批次接口](/Library/dev/oms3-service/oms-web/src/main/java/com/greatonce/oms/web/controller/stock/StockInBatchController.java:44)、[出库批次接口](/Library/dev/oms3-service/oms-web/src/main/java/com/greatonce/oms/web/controller/stock/StockOutBatchController.java:44)、[库存调整写入流水](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockServiceImpl.java:657) |
| 调拨、借还、组装（INV-20–23） | [虚拟调拨](/Library/dev/oms3-web/src/views/stock/virtual/allot/index.vue)、[缺货调拨策略](/Library/dev/oms3-web/src/views/base/setting/inventory/allocation/strategy/index.vue)、[借出](/Library/dev/oms3-web/src/views/stock/loanOut/index.vue)、[还入](/Library/dev/oms3-web/src/views/stock/loanIn/index.vue)、[组装](/Library/dev/oms3-web/src/views/stock/process/index.vue) | [虚拟调拨 Mapper](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/StockVirtualAllotDetailMapper.xml:16)、[借还单号关联](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/StockLoanInDetailMapper.xml:14)、[缺货调拨调出仓 Mapper](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/base/InventoryAllocationOutWarehouseMapper.xml:10) |
| 渠道、供应商和同步（INV-24–29） | [渠道库存](/Library/dev/oms3-web/src/views/stock/channelStock/index.vue)、[渠道调拨](/Library/dev/oms3-web/src/views/stock/channelStock/allot/index.vue)、[供应商库存](/Library/dev/oms3-web/src/views/stock/supplierStock/index.vue)、[同步规则](/Library/dev/oms3-web/src/views/stock/sync/rule/index.vue)、[库存上传](/Library/dev/oms3-web/src/views/stock/upload/index.vue) | [渠道可用量计算](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/ChannelStockServiceImpl.java:154)、[同步规则明细 Mapper](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/ProductStockSyncRuleDetailMapper.xml:23)、[上传策略仓服务](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/base/StockUploadWarehouseServiceImpl.java:66) |

新增节点的 Mapper、SIT 物理字段、主键、类型与可空性保存在 [模型 JSON 的本地设计记录](oms3-inventory-ontology-draft.json)。模型中的定义和关系可直接阅读，取证编号保留在本地。

## SIT 样本核对

2026-12-08 按四批计划补充了以下核对。计数来自定向抽样，样本按所列来源的主键倒序截取，实际环境为 `oms3_sit_biz`。

| 核对项 | 证据与观察 | 结论边界 |
|---|---|---|
| 占用来源及释放 | 类型 3、6、11、16 各取 20 条占用，80 条均匹配各自来源主单，状态均为 3。锁库单样本中已释放 74 张均无正数占用，已审核 23 张中有 22 张有正数占用。[锁库审核及释放代码](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockLockServiceImpl.java:173) | 未将审核状态视为所有场景下正占用的充分条件 |
| 单据进度与流水 | 最近 100 张入库单中，15 张全部入库且已完结的单据都有 501 流水。部分尚未入库的审核、通知失败或取消单据也有 501。最近 100 张出库单中，7 张全部出库且已完结的单据都有 502，93 张新建且未出库的单据均无 502。[在途初始化与记账](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockServiceImpl.java:837) | 501 存在不能单独作为入库完成证据。样本未出现部分出入库 |
| 批次来源 | 最近 100 条入库批次中，501 的 3 条均匹配当前入库单。最近 100 条出库批次中，502 有 81 条，其中 15 条通知单 ID 与编号均匹配，剩余 66 条也没有按编号新增匹配。[入库批次来源类型写入](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockInBatchServiceImpl.java:247) · [出库批次来源类型写入](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockOutBatchServiceImpl.java:137) | 当前出库单不匹配的原因未确定，不能归因为归档或数据缺陷 |
| 实体仓与在途 | 最近 300 条库存汇成 299 个实体仓与 SKU 组，其中一个组有多个虚拟仓。最近 200 行样本有 3 条正数其他在途，无正数采购在途及虚拟库存。[实体仓汇总 SQL](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/StockMapper.xml:1278) · [入库与虚拟库存扣减配置](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockServiceImpl.java:826) | 汇总粒度得到样本支持，权限回包和配置启用分支仍需验证 |
| 核对差异和调拨 | 最近 100 条核对明细中，95 条差异非空，全部等于 WMS 数量减 OMS 数量。最新 2500 条流水中的类型 602 按单号与 SKU 分组，44 组均为两个虚拟仓各一条，数量合计为零。[差异计算](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockCheckUtil.java:51) · [调拨双向记账](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockVirtualAllotServiceImpl.java:192) | 样本支持当前公式，核对同步的各仓调整分支仍待验证 |
| 安全库存和同步规则 | 查询到 33 条安全库存配置，均指定虚拟仓。抽样查询获取 34 条同步规则，12 条已审核，样本全部 `has_upload = 0`。[预警 Mapper](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/SafetyStockMapper.xml:60) · [同步规则筛选](/Library/dev/oms3-service/oms-dao-impl/src/main/resources/mappers/stock/extend/ProductStockSyncRuleDetailMapper.xml:23) | 安全阈值实体仓样本及同步规则实际上传结果待确认 |
| 外部与上传 | 代码确认 WMS 库存异动可建外部变动单并写日志。上传计算所用基数带虚拟库存、在途开关。供应商库存按分销商及商品条件汇总。[WMS 回传处理](/Library/dev/oms3-service/oms-api/src/main/java/com/greatonce/oms/api/data/qimen/wms/impl/DefaultStockChangeHandler.java:773) · [上传基数](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/stock/StockUploadUtil.java:34) · [供应商刷新](/Library/dev/oms3-service/oms-biz-impl/src/main/java/com/greatonce/oms/biz/impl/purchase/SupplierStockServiceImpl.java:187) | 外部日志、平台上传回包和供应商库存样本仍待核对 |

- 锁库、核对、虚拟仓调拨、借出、还入、组装、入库批次、出库批次、渠道调拨、外部变动、同步规则共 11 组。每组按明细主键倒序选 20 条，再用对应标识连接主单，合计 220/220 匹配。
- 虚拟调拨的调入、调出仓各 20/20 匹配虚拟仓。安全库存和在途记录各 20/20 匹配 SKU。渠道余额、渠道占用、渠道流水各抽查 20 条，均能匹配其渠道仓。渠道调拨的调入、调出仓各 18/20 匹配，未匹配原因待确认。库存快照和供应商库存的定向样本查询返回 0 条。
- 组合商品组成按明细主键倒序抽取 20 条，组件档案 20/20 命中，组合档案 19/20 命中，20 条每套用量均大于零。该抽样验证组成关系，页面计算结果仍待对照。
- 关系样本是本次限定范围的观察。SIT 没有声明这些物理外键，对新关系以代码、字段结构和样本共同支持。

还有几类入口待收口。需以 SIT 实际菜单和客户配置补查角色差异。FBA 库存同步快照列为外部专项候选，通用库存模型尚未纳入。平台上传队列作为任务实现线索，需确认业务上是否要独立查询。覆盖范围得到这些证据后再封版。
