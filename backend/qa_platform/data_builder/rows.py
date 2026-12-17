import hashlib
import json
from collections import defaultdict

from .errors import DataBuilderError
from .models import GenerateRequest, TableSchema
from .sql_values import NOW, checked_value

DISPLAY_NAMES = {
    "store": "测试店铺",
    "warehouse": "测试实体仓",
    "virtual_warehouse": "测试虚拟仓",
    "product": "测试商品",
    "express_strategy": "测试快递策略",
    "dispatch_strategy": "测试配货策略",
    "member": "测试会员",
}

class RowBuilder:
    def __init__(self, request: GenerateRequest, plan: dict, schemas: dict[str, TableSchema],
                 maximums: dict[str, int], samples: dict, express: dict, batch: str,
                 *, previous_ids: dict[str, set[int]] | None = None):
        self.request = request
        self.plan = plan
        self.schemas = schemas
        self.maximums = maximums
        self.samples = samples
        self.express = express
        self.batch = batch
        self.previous_ids = previous_ids or {}
        self.specs = {o["alias"]: o for o in plan["objects"]}
        self.ids: dict[str, list[int]] = {}
        self.by_alias: dict[str, list[dict]] = {}
        self.by_table: dict[str, list[dict]] = defaultdict(list)
        self.resources: list[dict] = []

    def code(self, alias: str, index: int = 0) -> str:
        return f"{self.request.prefix}{self.batch}{self.specs[alias]['code_suffix']}{index + 1:03d}"

    def identity(self, alias: str, index: int = 0) -> int:
        return self.ids[alias][index]

    def name(self, alias: str, index: int = 0) -> str:
        label = f"测试 SKU {index + 1:02d}" if alias == "sku" else DISPLAY_NAMES[alias]
        return f"{self.request.prefix} {label} · {self.batch}"

    def allocate(self, obj: dict):
        alias, table = obj["alias"], obj["table"]
        if self.schemas[table].primary_key != obj["primary_key"]:
            raise DataBuilderError(f"{table} 主键与模板绑定不同")
        if obj["mode"] == "reuse":
            self.ids[alias] = [int(self.express["express_id"])]
        elif obj.get("shared_identity"):
            self.ids[alias] = list(self.ids[obj["shared_identity"]])
        else:
            if table not in self.maximums:
                raise DataBuilderError(f"{table} 未取得最大 ID")
            base = self.maximums[table] + 1000
            # 未执行的来源 SQL 也可能已分配相同 ID。找到首段与来源不重叠的连续区间。
            for old_id in sorted(self.previous_ids.get(alias, ())):
                if base <= old_id < base + obj["count"]:
                    base = old_id + 1
            self.ids[alias] = list(range(base, base + obj["count"]))
        if len(self.ids[alias]) != obj["count"]:
            raise DataBuilderError("共享主键的记录数量不匹配")

    def fields(self, alias: str, index: int) -> dict:
        req = self.request
        store_name = self.name("store") if "store" in self.ids else ""
        if alias == "warehouse":
            return {"warehouse_code": self.code(alias), "warehouse_name": self.name(alias), "is_enable": 1,
                    "is_match_region": 0, "is_stock_available": 1, "is_can_stock_upload": 0,
                    "is_has_group_connected": 0, "is_sort_express_by_cost": 0}
        if alias == "virtual_warehouse":
            return {"virtual_warehouse_code": self.code(alias), "virtual_warehouse_name": self.name(alias),
                    "warehouse_id": self.identity("warehouse"), "warehouse_name": self.name("warehouse"), "is_enable": 1}
        if alias == "product":
            return {"product_code": self.code(alias), "product_name": self.name(alias), "is_enable": 1}
        if alias == "sku":
            return {"sku_code": self.code(alias, index), "sku_name": self.name(alias, index), "is_enable": 1,
                    "product_id": self.identity("product"), "product_code": self.code("product"),
                    "product_name": self.name("product"), "selling_price": req.prices()[index]}
        if alias == "express_strategy":
            setting = {"expresses": [{"expressId": self.identity("express"), "expressCode": self.express["express_code"],
                                      "expressName": self.express["express_name"], "priorityNo": 1}]}
            return {"express_strategy_name": self.name(alias), "setting_json": json.dumps(setting, ensure_ascii=False),
                    "creator": "QA", "modifier": "QA"}
        if alias == "dispatch_strategy":
            setting = {"warehouses": [{"enable": True, "priorityNo": 1, "warehouseId": self.identity("warehouse"),
                                       "warehouseName": self.name("warehouse"), "virtualWarehouseId": self.identity("virtual_warehouse"),
                                       "virtualWarehouseName": self.name("virtual_warehouse"),
                                       "expressStrategyId": self.identity("express_strategy"), "expressStrategyName": self.name("express_strategy")}]}
            return {"stock_dispatch_strategy_name": self.name(alias), "is_enable": 1, "setting_json": json.dumps(setting, ensure_ascii=False)}
        if alias == "store":
            setting = {"stockStrategy": self.identity("dispatch_strategy"), "stockStrategyName": self.name("dispatch_strategy"), "dispatchMode": "ANY"}
            return {"store_code": self.code(alias), "store_name": store_name, "nickname": self.code(alias),
                    "is_enable": 1, "setting_json": json.dumps(setting, ensure_ascii=False)}
        if alias == "stock":
            return {"sku_id": self.identity("sku", index), "sku_code": self.code("sku", index),
                    "warehouse_id": self.identity("warehouse"), "warehouse_name": self.name("warehouse"),
                    "virtual_warehouse_id": self.identity("virtual_warehouse"), "virtual_warehouse_name": self.name("virtual_warehouse"),
                    "quantity": req.stock_quantity, "transit_quantity": 0}
        if alias == "order":
            total = req.prices()[index % req.sku_count] * req.line_quantity
            result = {"sales_order_code": self.code(alias, index), "trade_id": self.code(alias, index),
                      "store_id": self.identity("store"), "store_name": store_name, "quantity": req.line_quantity,
                      "merge_flag": hashlib.md5(f"{self.batch}:{index}".encode()).hexdigest(),
                      "selling_amount": total, "actual_amount": total, "settlement_amount": total,
                      "discount_amount": 0, "cod_amount": 0, "distribution_amount": 0}
            if req.address:
                result.update(req.address.model_dump(exclude_none=True))
            return result
        if alias == "order_sub":
            return {"member_name": self.name("member")}
        if alias == "order_detail":
            sku = index % req.sku_count
            price = req.prices()[sku]
            # 明细价格字段保存单价，主单和支付保存单价乘数量后的总额。
            return {"sales_order_id": self.identity("order", index), "sku_id": self.identity("sku", sku),
                    "sku_code": self.code("sku", sku), "sku_name": self.name("sku", sku),
                    "product_id": self.identity("product"), "product_code": self.code("product"), "product_name": self.name("product"),
                    "quantity": req.line_quantity, "selling_amount": price, "actual_amount": price, "settlement_amount": price,
                    "distribution_amount": 0, "discount_amount": 0, "is_manual_add": 1}
        if alias == "payment":
            return {"sales_order_id": self.identity("order", index), "actual_amount": req.prices()[index % req.sku_count] * req.line_quantity}
        raise DataBuilderError(f"未实现模板对象 {alias}")

    def finalize(self, obj: dict, index: int, explicit: dict) -> dict:
        alias, table, pk = obj["alias"], obj["table"], obj["primary_key"]
        schema = self.schemas[table]
        initial = {**obj.get("initial_defaults", {}), **{k: v for k, v in self.samples.get(alias, {}).items() if v is not None}}
        overrides = self.request.initial_values.get(alias, {})
        protected = set(explicit) | {pk}
        if set(overrides) & protected:
            raise DataBuilderError(f"{alias} 不能覆盖 ID、关联或模板计算字段", details=sorted(set(overrides) & protected))
        row = {**initial, **overrides, **explicit, pk: self.identity(alias, index)}
        for col in schema.columns.values():
            if col.name in row or not col.required:
                continue
            if col.name in {"created_time", "modified_time"}:
                row[col.name] = NOW
            elif col.name.startswith("is_") and ("tinyint(1)" == col.sql_type or col.sql_type.startswith("bit")):
                row[col.name] = 0
            elif col.name.endswith(("_amount", "_price")) or col.name == "logistics_insurance":
                row[col.name] = 0
            else:
                raise DataBuilderError(f"请提供新增必填初始值 {alias}.{col.name}")
        checked = {}
        for field, value in row.items():
            if field not in schema.columns:
                raise DataBuilderError(f"目标表缺少字段 {table}.{field}")
            col = schema.columns[field]
            if "GENERATED" in col.extra.upper() and "DEFAULT_GENERATED" not in col.extra.upper():
                raise DataBuilderError(f"不能为生成列 {table}.{field} 赋值")
            checked[field] = checked_value(col, value)
            if field.endswith("_json") and isinstance(value, str):
                try:
                    json.loads(value)
                except ValueError as exc:
                    raise DataBuilderError(f"{table}.{field} 不是合法 JSON") from exc
        return checked

    def build(self):
        for obj in self.plan["objects"]:
            alias, table, pk = obj["alias"], obj["table"], obj["primary_key"]
            self.allocate(obj)
            if obj["mode"] == "reuse":
                if self.request.initial_values.get(alias):
                    raise DataBuilderError("复用资源不能指定新建初始字段")
                self.resources.append({"alias": alias + ".1", "object": alias, "table": table, "primary_key": pk,
                                       "id": str(self.identity(alias)), "mode": "reuse", "code": self.express["express_code"]})
                continue
            rows = [self.finalize(obj, i, self.fields(alias, i)) for i in range(obj["count"])]
            self.by_alias[alias] = rows
            self.by_table[table].extend(rows)
            for i, row in enumerate(rows):
                resource = {"alias": f"{alias}.{i + 1}", "object": alias, "table": table, "primary_key": pk,
                            "id": str(row[pk]), "mode": "new"}
                if obj.get("code_field"):
                    resource["code"] = row[obj["code_field"]]
                self.resources.append(resource)
        for table, rows in self.by_table.items():
            for index in self.schemas[table].indexes:
                if str(index["NON_UNIQUE"]) != "0":
                    continue
                fields = index["indexed_columns"].split(",")
                seen = set()
                for row in rows:
                    values = tuple(row.get(f) for f in fields)
                    if any(v is None for v in values):
                        continue
                    if values in seen:
                        raise DataBuilderError(f"本批数据违反 {table}.{index['INDEX_NAME']} 唯一约束")
                    seen.add(values)
        return self
