"""由生成 SQL 的同一份行数据渲染供人核对的清单。"""

import json
from html import escape

EXPECTED_DATA_FILE = "expected-data.md"
MALL_TYPE_NAMES = {0: "其他", 1001: "淘宝网站"}


def _cell(value) -> str:
    line = " ".join(str(value).splitlines())
    return (escape(line, quote=False).replace("\\", "\\\\").replace("|", "\\|")
            .replace("`", "\\`").replace("[", "\\[").replace("]", "\\]"))


def _markdown_table(headers, rows) -> str:
    return "\n".join(
        "| " + " | ".join(map(_cell, row)) + " |"
        for row in (headers, ("---",) * len(headers), *rows)
    )


def expected_data_tables(snapshot: dict) -> list[dict]:
    rows = snapshot["rows"]
    stores = rows["oms_store"]
    warehouses = rows["oms_warehouse"]
    virtual_warehouses = rows["oms_virtual_warehouse"]
    products = rows["oms_product"]
    skus = rows["oms_product_sku"]
    express_strategies = rows["oms_express_strategy"]
    dispatch_strategies = rows["oms_stock_dispatch_strategy"]
    stock = rows["oms_stock"]
    orders = rows["oms_sales_order"]
    details = rows["oms_sales_order_detail"]
    payments = {row["sales_order_id"]: row for row in rows["oms_sales_order_payment"]}
    order_by_id = {row["sales_order_id"]: row for row in orders}
    strategy_by_id = {row["stock_dispatch_strategy_id"]: row for row in dispatch_strategies}
    mall_app_name = (snapshot.get("store_mall_app") or {}).get("mall_app_name")
    order_items = []
    order_records = []
    for detail in details:
        order = order_by_id[detail["sales_order_id"]]
        payment = payments[order["sales_order_id"]]
        status = "新建" if order["status"] == 1 else f"编码 {order['status']}"
        order_items.append((
            order["sales_order_code"], order["sales_order_id"], order["store_name"],
            detail["sku_code"], detail["quantity"], detail["selling_amount"], order["actual_amount"], status,
        ))
        order_records.append((
            order["sales_order_code"], detail["sales_order_detail_id"], order["sales_order_id"],
            payment["sales_order_payment_id"], payment["actual_amount"],
        ))

    def _table(headers, rows):
        return {"headers": headers, "rows": [[str(value) for value in row] for row in rows]}

    return [
        {"title": "店铺", "tables": [
            _table(("店铺名称", "店铺编码", "店铺 ID", "配货策略", "平台类型", "商城应用", "商城应用 ID"), [
                (row["store_name"], row["store_code"], row["store_id"],
                 strategy_by_id[str(json.loads(row["setting_json"])["stockStrategy"])]["stock_dispatch_strategy_name"],
                 MALL_TYPE_NAMES.get(row.get("mall_type"), row.get("mall_type", "—")),
                 mall_app_name or "—", row.get("mall_app_id") or "—")
                for row in stores
            ]),
        ]},
        {"title": "仓库", "tables": [
            _table(("仓库类型", "仓库名称", "仓库编码", "仓库 ID", "所属实体仓"), [
                ("实体仓", row["warehouse_name"], row["warehouse_code"], row["warehouse_id"], "—")
                for row in warehouses
            ] + [
                ("虚拟仓", row["virtual_warehouse_name"], row["virtual_warehouse_code"],
                 row["virtual_warehouse_id"], row["warehouse_name"])
                for row in virtual_warehouses
            ]),
        ]},
        {"title": "快递与配货", "tables": [
            _table(("快递策略名称", "快递策略 ID", "复用快递", "快递编码", "快递 ID"), [
                (row["express_strategy_name"], row["express_strategy_id"], express["expressName"],
                 express["expressCode"], express["expressId"])
                for row in express_strategies for express in json.loads(row["setting_json"])["expresses"]
            ]),
            _table(("配货策略名称", "配货策略 ID", "实体仓", "虚拟仓", "快递策略"), [
                (row["stock_dispatch_strategy_name"], row["stock_dispatch_strategy_id"], warehouse["warehouseName"],
                 warehouse["virtualWarehouseName"], warehouse["expressStrategyName"])
                for row in dispatch_strategies for warehouse in json.loads(row["setting_json"])["warehouses"]
            ]),
        ]},
        {"title": "商品、SKU 和库存", "tables": [
            _table(("商品名称", "商品编码", "商品 ID"), [
                (row["product_name"], row["product_code"], row["product_id"]) for row in products
            ]),
            _table(("SKU 名称", "SKU 编码", "SKU ID", "所属商品", "销售单价"), [
                (row["sku_name"], row["sku_code"], row["sku_id"], row["product_name"], row["selling_price"])
                for row in skus
            ]),
            _table(("SKU 编码", "虚拟仓", "库存记录 ID", "预期库存余额"), [
                (row["sku_code"], row["virtual_warehouse_name"], row["stock_id"], row["quantity"])
                for row in stock
            ]),
        ]},
        {"title": "新建订单", "tables": [
            _table(("销售单号", "销售单 ID", "店铺名称", "SKU 编码", "数量", "单价", "订单金额", "状态"), order_items),
            _table(("销售单号", "订单明细 ID", "订单副表 ID（同销售单 ID）", "支付记录 ID", "支付金额"), order_records),
        ]},
    ]


def render_expected_data(snapshot: dict) -> str:
    total = sum(map(len, snapshot["rows"].values()))
    order_count = len(snapshot["rows"]["oms_sales_order"])
    sections = [
        "# 预期造数清单",
        f"目标库 `{snapshot['request']['database']}` · 批次 `{snapshot['batch_key']}`",
        f"SQL 已生成，待人工执行。预计新建 {total} 条记录，含 {order_count} 张订单。",
    ]
    for group in expected_data_tables(snapshot):
        sections.append("## " + group["title"])
        sections.extend(_markdown_table(table["headers"], table["rows"]) for table in group["tables"])
    sections.append("执行 [generation.sql](generation.sql) 后，可用 [verify.sql](verify.sql) 核对实际记录。")
    return "\n\n".join(sections) + "\n"
