"""把已检查的行编译为文件；本模块没有数据库执行能力。"""

import base64
import json
from decimal import Decimal

from .expected_data import EXPECTED_DATA_FILE, render_expected_data
from .rows import RowBuilder
from .snapshot import SNAPSHOT_MARKER
from .sql_values import CurrentTimestamp, identifier, literal


def json_value(value):
    if isinstance(value, CurrentTimestamp):
        return {"expression": "CURRENT_TIMESTAMP"}
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, list):
        return [json_value(v) for v in value]
    if isinstance(value, dict):
        return {k: str(v) if k.endswith("_id") and isinstance(v, int) else json_value(v) for k, v in value.items()}
    return value


def compile_package(builder: RowBuilder, generation_id: str, generated_at: str, environment: dict,
                    *, reused_from: dict | None = None, store_mall_app: dict | None = None) -> dict:
    request, plan, schemas = builder.request, builder.plan, builder.schemas

    def table_name(table):
        return identifier(request.database) + "." + identifier(table)

    guards = [f"DATABASE()={literal(request.database)}"]
    verification = []
    for table, rows in builder.by_table.items():
        pk = schemas[table].primary_key
        ids = ",".join(literal(r[pk]) for r in rows)
        terms = [f"{identifier(pk)} IN ({ids})"]
        spec = next(o for o in plan["objects"] if o["table"] == table)
        code = spec.get("code_field")
        if code:
            terms.append(f"{identifier(code)} IN ({','.join(literal(r[code]) for r in rows)})")
        guards.append(f"NOT EXISTS (SELECT 1 FROM {table_name(table)} WHERE " + " OR ".join(terms) + ")")
        # 核验逐行的值与关联，保留相同金额名称的不同存储粒度。
        expected = []
        for row in rows:
            values = [f"{identifier(k)} <=> {literal(v)}" for k, v in row.items() if not isinstance(v, CurrentTimestamp)]
            expected.append("(" + " AND ".join(values) + ")")
        verification.append(
            f"SELECT {literal(table)} AS table_name, {len(rows)} AS expected_rows, COUNT(*) AS matched_rows "
            f"FROM {table_name(table)} WHERE " + " OR ".join(expected) + ";"
        )
    guards.append(f"EXISTS (SELECT 1 FROM {table_name('oms_express')} WHERE express_id={builder.identity('express')} AND is_enable=1)")
    manifest = {
        "generation_id": generation_id, "batch_key": builder.batch, "database": request.database,
        "status": "generated_not_executed", "generated_at": generated_at,
        "template_id": plan["template_id"], "template_version": plan["template_version"],
        "semantic_version": plan["semantic_version"], "semantic_space_id": plan["semantic_space_id"],
        "resources": builder.resources,
        "row_counts": {t: len(r) for t, r in builder.by_table.items()},
        "id_allocations": {o["alias"]: {"table": o["table"], "ids": list(map(str, builder.ids[o["alias"]])),
                                            "observed_max": str(builder.maximums[o["table"]]) if o["table"] in builder.maximums else None,
                                            "shared_with": o.get("shared_identity")}
                           for o in plan["objects"] if o["mode"] == "new"},
    }
    snapshot = {
        "format": "qa-data-snapshot", "format_version": 1, "generation_id": generation_id,
        "request": request.model_dump(mode="json"), "batch_key": builder.batch,
        "template_version": plan["template_version"], "semantic_sha256": plan["semantic_sha256"],
        "schema_fingerprint": environment["schema_fingerprint"],
        "objects": [{k: o.get(k) for k in ("alias", "ontology", "table", "primary_key", "mode", "requires", "shared_identity")} for o in plan["objects"]],
        "resources": builder.resources, "rows": json_value(dict(builder.by_table)),
        "verification_status": "generated_not_executed",
    }
    if store_mall_app is not None:
        snapshot["store_mall_app"] = store_mall_app
    if reused_from:
        manifest["reused_from"] = reused_from
        snapshot["reused_from"] = reused_from
    encoded = base64.urlsafe_b64encode(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode()).decode()
    sql = [
        "-- SIT 基础数据；仅生成，未经写入执行。使用者在同一 MySQL 连接中执行完整文件。",
        SNAPSHOT_MARKER + encoded,
        f"-- 批次 {builder.batch}；ID 从各表 MAX+1000 起分配，复用时跳过来源 ID。",
        f"-- 参数：SKU={request.sku_count}，订单={request.order_count}，每行数量={request.line_quantity}，库存余额={request.stock_quantity}。",
        "-- 售价：" + ",".join(format(p, "f") for p in request.prices()) + "。参数集中保存在 request.json；修改后请重新生成。",
        f"USE {identifier(request.database)};",
        "SET @qa_data_ok = 0;",
        "START TRANSACTION;",
        "SET @qa_data_ok = IF(" + " AND ".join("(" + x + ")" for x in guards) + ",1,0);",
        "SELECT @qa_data_ok AS preflight_ok;",
    ]
    for alias, rows in builder.by_alias.items():
        table = builder.specs[alias]["table"]
        sql.append(f"-- {alias}: {len(rows)}")
        for row in rows:
            fields = ",".join(identifier(f) for f in row)
            values = ",".join(literal(v) for v in row.values())
            sql.append(f"INSERT INTO {table_name(table)} ({fields}) SELECT {values} WHERE @qa_data_ok=1;")
            sql.append("SET @qa_data_ok = IF(ROW_COUNT()=1,@qa_data_ok,0);")
    # 客户端若选择遇错继续，任何写入失败仍会使整批回滚；遇错停止时未提交事务由客户端回滚。
    sql.extend([
        "SET @qa_data_finish = IF(@qa_data_ok=1,'COMMIT','ROLLBACK');",
        "PREPARE qa_data_finish_stmt FROM @qa_data_finish;",
        "EXECUTE qa_data_finish_stmt;",
        "DEALLOCATE PREPARE qa_data_finish_stmt;",
        "SELECT IF(@qa_data_ok=1,'COMMITTED','ROLLED_BACK') AS batch_result;",
    ])
    result_queries = []
    for table, rows in builder.by_table.items():
        pk = schemas[table].primary_key
        spec = next(o for o in plan["objects"] if o["table"] == table)
        fields = [pk] + ([spec["code_field"]] if spec.get("code_field") else [])
        fields += [f for f in ("quantity", "actual_amount", "selling_price") if f in rows[0] and f not in fields]
        result_queries.append(f"SELECT {','.join(identifier(f) for f in fields)} FROM {table_name(table)} WHERE {identifier(pk)} IN ({','.join(literal(r[pk]) for r in rows)});")
    sql.extend(result_queries)
    instructions = (
        "状态：已生成、未执行。Agent 只查询数据库，没有执行写入。\n"
        "请查阅 expected-data.md 中的预期店铺、仓库、策略、商品、库存和订单。\n"
        "请确认连接 oms3_sit_biz，在同一 MySQL 会话中执行完整 generation.sql，避免客户端拆分连接执行。\n"
        "preflight_ok=0 时不会插入；结果为 ROLLED_BACK 时请重新生成，不要单独重放某段 INSERT。\n"
        "结果 COMMITTED 后可执行 verify.sql，matched_rows 应等于 expected_rows。\n"
        "主键、订单副表共享ID、策略JSON引用均已按本批分配。ID和编码冲突将拒绝本批。\n"
        "订单明细的价格字段取 SKU 单价，订单头及支付金额取单价乘数量；优惠、运费、税费为零。\n"
        "仅准备订单新建及库存余额，不执行审核、配货、占用、库存流水或外部流程。\n"
        "可将本文件用于生成下一批测试数据，原参数可沿用或覆盖。\n"
    )
    return {"generation.sql": "\n".join(sql) + "\n", EXPECTED_DATA_FILE: render_expected_data(snapshot),
            "verify.sql": "\n".join(verification + result_queries) + "\n",
            "manifest.json": manifest, "snapshot.json": snapshot, "instructions.txt": instructions,
            "environment": environment}
