# SIT 基础测试数据 SQL 生成

本模块支持 SIT 只读采集、按语义模板生成 SQL 和资源清单，以及导入上一批 SQL 生成新批次。生成的写入 SQL 由使用者执行。

造数目标库为 `oms3_sit_biz`。查询脚本默认使用 `~/.codex/skills/query-db/scripts/query.sh`，数据库名始终显式传入。商城应用校验可额外读取 `oms3_sit_admin.admin_mall_app`。每次查询在只读事务中运行，并限制查询范围、函数、语句数量和超时。连接失败会保留失败状态，不用旧元数据冒充实时查询结果。

## 使用

在 `backend/` 下运行：

```sh
.venv/bin/python -m qa_platform.data_builder templates
.venv/bin/python -m qa_platform.data_builder generate --sku-count 3 --order-count 5 --stock 100 --price 10.00
```

第二条命令只查询 SIT，并写出本地文件。默认位置为 `var/data-generations/<generation_id>/`，可以通过 `--output-root` 修改产物根目录。

集中参数也可以放在 JSON 文件中：

```json
{
  "template_id": "sit_basic_order_v1",
  "database": "oms3_sit_biz",
  "prefix": "ATD",
  "sku_count": 3,
  "order_count": 5,
  "line_quantity": 1,
  "stock_quantity": 100,
  "sku_prices": ["19.9000", "29.9000", "39.9000"]
}
```

```sh
.venv/bin/python -m qa_platform.data_builder generate --request request.json
```

可选参数：`express_id`（复用的启用快递 ID，字符串）、`address`（只写明确提供的收货字段）、`initial_values`（按对象别名提供初始字段）。未指定的可空收货字段不写入；副表必填的会员名称使用合成测试值。

`initial_values` 可以补充目标库新增的必填字段，但不能覆盖程序分配的主键、关联、编码及计算金额。未知必填字段不会被猜成空字符串或零。数量、价格、字段长度、数值精度和字段存在性都会在生成前检查。

## 复用上一批 SQL

在 `backend/` 下运行：

```sh
.venv/bin/python -m qa_platform.data_builder reuse --sql /path/to/generation.sql
.venv/bin/python -m qa_platform.data_builder reuse --sql /path/to/generation.sql --overrides overrides.json
```

平台导出的 SQL 自带版本化快照。第二条命令可读入如 `{"order_count": 8, "stock_quantity": 50}` 的 JSON 参数。未修改的设置沿用来源快照。传入 `selling_price` 会对所有 SKU 使用统一售价，传入 `sku_prices` 则逐一指定。修改 SKU 数量时，若原批次有逐 SKU 售价，需要提供匹配新数量的售价。用 `"address": null` 清除上次指定的地址。

复用会生成新批次和编码，重新读取库结构、主键最大值并核对原快递是否仍可复用。结构、语义和模板版本相同时，常用初始字段可直接沿用来源值，减少抽样查询。ID 从各表当前 `MAX(pk)+1000` 起连续分配，遇到来源文件的拟用 ID 时跳过重叠区间。订单副表共享订单 ID。失败或生成成功都不会改动来源文件。

缺少快照注释时，支持恢复本平台基础模板格式的完整 `INSERT ... SELECT ... WHERE @qa_data_ok=1` 导出。这种导入恢复数量、逐 SKU 售价、库存、统一地址及快递，额外的初始字段需通过 `initial_values` 提供。其他 SQL 格式会返回导入错误。平台只提取参数，上传的 SQL 文件不会被送去执行。

## 生成内容

- 店铺、实体仓、虚拟仓、商品各一条，SKU 按参数生成。
- 新建店铺默认平台为淘宝网站。通过 `oms3_sit_admin.admin_mall_app` 只读确认唯一启用的匹配应用，生成 SQL 只写入店铺的平台编码和应用 ID。
- 新建快递策略、配货策略，复用一个启用快递。
- 每个 SKU 准备指定的库存余额，不准备占用或流水。
- 按参数准备新建订单、明细、副表、支付记录；不创建优惠、发票或后续业务单据。
- 各新建表按查询到的 `MAX(pk)+1000` 起连续分配，订单副表复用订单 ID。
- 每张订单引用一个 SKU，轮流使用本批 SKU。明细价格字段为 SKU 单价，订单头和支付金额为单价乘数量；优惠、运费、税费为零。

初始订单状态为新建（1）、创建类型为人工新建（3），来源记录在模板 `initial_values_provenance` 中。支付、明细等部分初始值还会查询当前同类样本；只选择状态等必要字段，不复制真实订单个人信息。客户特定的未知字段可通过 `initial_values` 提供。

## 语义模型

`catalog/semantic.json` 是从既有空间 15、18、19 及 SIT 字段映射草案整理的模型快照，已发布到 SemaCore 空间 24「OMS3 SIT 测试数据生成」。`catalog/basic_order.json` 注册基础模板、语义依赖路径和初始规则。

规划器从订单明细、副表、支付和库存这些目标展开依赖，检查每条依赖所引用的语义关系，输出拓扑顺序。缺少本体、表绑定、关系或出现依赖循环时，会拒绝生成。数据库列与主键始终实时读取，不把语义快照视为当前数据库结构。

新建或复用 SQL 时，平台使用 `~/.codex/config.toml` 中的 `semacore-write` 连接实时调用 `get_space_graph`。远端读取失败或语义路径不完整时停止生成。每批记录远端空间 ID 及图谱内容摘要。已生成批次仍可按各自快照下载和只读核验。

平台使用现有 DeepSeek 配置，将基础模板、本体定义和关系、当前 SIT 表的主键及必填列交给模型。模型返回结构化的对象准备顺序，后端校验对象范围和语义依赖后才生成 SQL。收货信息、已有业务记录、数据库连接凭据和写入 SQL 均不发送给模型。模型失败或方案无效时保留错误，待重试。

## 产物

| 文件 | 内容 |
|---|---|
| `request.json` | 集中参数 |
| `plan.json` | 模板、语义版本、对象和依赖 |
| `evidence.json` | 当前库结构、最大 ID、初始样本、冲突检查和只读查询记录 |
| `generation.sql` | 供使用者执行的完整 SQL |
| `expected-data.md` | 预期造数清单，列出店铺、仓库、策略、商品、SKU、库存及订单的名称、编号和关联 |
| `verify.sql` | 执行后的只读核验查询 |
| `manifest.json` | 资源别名、真实拟用 ID、编码和表记录数 |
| `snapshot.json` | 结构化快照，供下一批 SQL 复用功能使用 |
| `instructions.txt` | 执行说明及范围 |
| `state.json` | 生成状态 |

生成状态 `generated` 表示文件生成成功，核验状态固定为 `generated_not_executed`，不代表写入已经成功。

下载 SQL 后，可以先打开 `expected-data.md` 确认本批准备的数据。清单和 SQL 使用同一份生成结果。

生成 SQL 包含数据库、ID、业务编码及复用资源的前置检查。全部 INSERT 使用同一个批次开关；前置条件不满足时不插入。每行插入后检查行数，最终通过固定的 COMMIT/ROLLBACK 选择结束事务。请在同一 MySQL 会话中执行完整文件。使用者执行后，可以运行 `verify.sql`，核对 `matched_rows` 和 `expected_rows`。

SQL 自带版本化快照注释，可用来生成下一批。复用来源、源文件摘要和初始值来源保存在本次产物中。

## 测试数据页面

打开验收平台的「测试数据」，可新建批次或导入旧 SQL、查看预期数据、下载产物和浏览历史批次。用户执行下载的 SQL 后，点击「只读核验」可查看每张表的预期、匹配、缺失和有差异的记录数量。最近一次核验结果保存为 `verification.json`，可从历史批次重新打开。

新建批次默认前缀为 `ATD`。显示名称使用「ATD 测试店铺 · 批次号」「ATD 测试 SKU 01 · 批次号」等格式，编码和 ID 单独显示。复用旧批次时可通过 `{"prefix": "ATD"}` 更新前缀。

## 后端接口

沿用平台现有的 `X-QA-Token`、Origin 和本机 Host 校验，无需配置 Git、云效或浏览器：

| 方法与路径 | 用途 |
|---|---|
| `GET /api/data-templates` | 列出模板、参数默认值与语义版本 |
| `POST /api/data-generations` | 使用 `GenerateRequest` 参数只读查询并生成文件 |
| `POST /api/data-generations/reuse` | 以 `application/sql` 提交原 SQL，或以 JSON 提交 `sql` 文本及可选 `overrides`。请求上限 8 MiB |
| `GET /api/data-generations` | 查看批次历史，支持 `limit` 和 `offset` |
| `GET /api/data-generations/{id}` | 查看生成状态 |
| `GET /api/data-generations/{id}/expected` | 获取预期数据表格 |
| `POST /api/data-generations/{id}/verify` | 只读核验本批预期记录并保存结果 |
| `GET /api/data-generations/{id}/artifacts/{name}` | 下载产物 |

失败任务保留只读查询及错误信息，不保留可下载的半成品写入 SQL。下载仅限固定文件名，不能读取任务目录之外的文件。

## 验证边界

单元测试通过模拟数据库查询验证金额、关联、SQL 字符转义、语义依赖、只读边界和接口鉴权。真实 SIT 验收仅生成 SQL 和查询证据，不执行 INSERT，也不通过写入后回滚进行验证。数据库行完整不表示审核、配货、消息或缓存等后续业务已经完成。
