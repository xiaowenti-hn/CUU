"""识别缺少快照注释的基础模板导出，只提取可重建的参数。"""

import json
import re
from collections import defaultdict

from .errors import DataBuilderError
from .models import Address, SIT_DATABASE

INSERT = re.compile(
    r"INSERT INTO `oms3_sit_biz`\.`([a-z_]+)` \(([^)]+)\) SELECT (.+) WHERE @qa_data_ok=1;"
)
FIELD = re.compile(r"`([a-zA-Z_][a-zA-Z_0-9]*)`")
VALUE = re.compile(r"'([^'\\]*)'|CONVERT\(X'([0-9a-f]*)' USING utf8mb4\)|(-?[0-9]+(?:\.[0-9]+)?)|(NULL|CURRENT_TIMESTAMP)")
STORE_CODE = re.compile(r"([A-Za-z][A-Za-z0-9_]{0,9})([a-f0-9]{8})T001")


def _values(text):
    values = []
    pos = 0
    while match := VALUE.match(text, pos):
        quoted, hex_value, number, _ = match.groups()
        if hex_value is not None:
            values.append(bytes.fromhex(hex_value).decode("utf-8"))
        elif number is not None:
            values.append(number if "." in number else int(number))
        else:
            values.append(quoted)
        pos = match.end()
        if pos == len(text):
            return values
        if text[pos] != ",":
            break
        pos += 1
    raise ValueError("unsupported SQL literal")


def _same(values):
    first, *rest = values
    if any(value != first for value in rest):
        raise ValueError("inconsistent values")
    return first


def restore_legacy(raw: bytes, template: dict) -> dict:
    failure = "缺少快照，无法恢复此 SQL。请提供平台原始导出的 SQL 文件或基础模板的完整 INSERT 语句。"
    objects = template["objects"]
    allowed = {spec["table"] for spec in objects.values() if spec["mode"] == "new"}
    rows = defaultdict(list)
    try:
        for line in raw.decode("utf-8-sig").splitlines():
            statement = line.strip()
            if not statement.upper().startswith("INSERT"):
                continue
            match = INSERT.fullmatch(statement)
            if match is None or match[1] not in allowed or len(rows[match[1]]) >= 100:
                raise ValueError("unsupported INSERT")
            fields = [FIELD.fullmatch(field)[1] for field in match[2].split(",")]
            values = _values(match[3])
            if len(fields) != len(values) or len(set(fields)) != len(fields):
                raise ValueError("invalid columns")
            rows[match[1]].append(dict(zip(fields, values)))
        if set(rows) != allowed:
            raise ValueError("missing tables")
        prefix, batch = STORE_CODE.fullmatch(rows["oms_store"][0]["store_code"]).groups()
        skus = rows["oms_product_sku"]
        orders = rows["oms_sales_order"]
        quantity = _same([order["quantity"] for order in orders])
        address = _same([{key: row[key] for key in Address.model_fields if row.get(key) is not None} for row in orders])
        for key in address.keys() & {"country_id", "province_id", "city_id", "district_id"}:
            address[key] = str(address[key])
        express, = json.loads(rows["oms_express_strategy"][0]["setting_json"])["expresses"]
        resources = []
        for alias, spec in objects.items():
            if alias == "express":
                identifiers = [express["expressId"]]
            else:
                identifiers = [row[spec["primary_key"]] for row in rows[spec["table"]]]
            resources.extend({"object": alias, "table": spec["table"], "mode": spec["mode"],
                              "primary_key": spec["primary_key"], "id": str(identifier)} for identifier in identifiers)
        return {
            "batch_key": batch, "resources": resources,
            "request": {
                "database": SIT_DATABASE, "template_id": template["id"], "prefix": prefix,
                "sku_count": len(skus), "order_count": len(orders), "line_quantity": quantity,
                "stock_quantity": _same([row["quantity"] for row in rows["oms_stock"]]),
                "sku_prices": [row["selling_price"] for row in skus], "address": address or None,
            },
        }
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError) as exc:
        raise DataBuilderError(failure) from exc
