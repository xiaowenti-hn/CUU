"""部分退款的起始订单。复制测试模板并推进到发货，不申请退款，也不动资金。"""

import json
import os
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from qa_platform.adapters.oms3.adapter import (
    ADAPTER_VERSION,
    ID_RE,
    _headers,
    _url,
    commit_step,
    execute,
    scope_problems,
)
from qa_platform.adapters.oms3.catalog import CAPABILITIES
from qa_platform.adapters.oms3.sql_templates import START_ROW
from qa_platform.runner.prep import PrepError, compile_plan, execute as run_plan
from qa_platform.store import read_state

INTENT = "partial_refund"
SKU_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def build_partial_refund(
    *,
    run_id: str,
    state: dict,
    tenant: str,
    store_id: str,
    template_order_id: str,
    warehouse_id: str,
    sku_code: str,
    apply_quantity: int,
    include_start_sql: bool = False,
    database: str = "",
) -> dict:
    if not isinstance(apply_quantity, int) or isinstance(apply_quantity, bool) or not 1 <= apply_quantity <= 20:
        raise PrepError("申请数量要是 1 到 20 的整数")
    if not isinstance(sku_code, str) or SKU_RE.fullmatch(sku_code) is None:
        raise PrepError("要填写商品编码")
    for label, value in (
        ("店铺", store_id),
        ("模板订单", template_order_id),
        ("仓库", warehouse_id),
    ):
        if not isinstance(value, str) or ID_RE.fullmatch(value) is None:
            raise PrepError(f"要填写{label}")
    env = {
        "base_url": state.get("base_url") if isinstance(state, dict) else "",
        "tenant": tenant,
        "store_ids": [store_id],
        "allowed_hosts": list(state.get("allowed_hosts") or []) if isinstance(state, dict) else [],
    }
    problems = scope_problems(env)
    if problems:
        raise PrepError("；".join(problems))
    scope = {
        "system": _system(state),
        "tenant": tenant.strip(),
        "store_id": store_id,
        "base_url": str(env["base_url"]).rstrip("/"),
        "title": "部分退款起始订单",
    }
    steps = []
    if include_start_sql:
        if not isinstance(database, str) or not database:
            raise PrepError("要填写目标库")
        steps.append({
            "id": "start",
            "effect": "sql",
            "title": "起始数据",
            "template": START_ROW,
            "params": {"database": database, "run_key": run_id},
        })
    steps.extend(_business_steps(store_id, template_order_id, warehouse_id, sku_code, apply_quantity))
    return compile_plan(
        run_id=run_id,
        intent=INTENT,
        adapter=ADAPTER_VERSION,
        scope=scope,
        steps=steps,
        relations=_relations(store_id, apply_quantity),
        catalog=CAPABILITIES,
    )


def perform(run_dir, plan, *, transport=None, sql_commit=None, query=None, now=None) -> dict:
    """执行已批准的计划。环境或门闸不够时不建立连接。"""
    from qa_platform.adapters.oms3.adapter import _env_problems
    from qa_platform.runner.db import read_only_query
    from qa_platform.runner.prep import commit_sql, gate

    state = read_state(run_dir)
    reason = gate(state, plan, now=now)
    if reason:
        return _stopped(run_dir, plan, reason)
    env = _env(state, plan)
    problems = _env_problems(env)
    if problems:
        return _stopped(run_dir, plan, "；".join(problems))
    if transport is None:
        transport = UrllibTransport()
    if sql_commit is None:
        sql_commit = lambda database, statement, expected: commit_sql(
            run_dir, database, statement, expected,
        )
    allowed = [item for item in state.get("allowed_databases") or [] if isinstance(item, str)]
    if query is None:
        query = lambda database, sql: read_only_query(
            database, sql, allowed=allowed, run_dir=run_dir,
        )
    return run_plan(
        run_dir,
        env=env,
        transport=transport,
        catalog=CAPABILITIES,
        resolve=resolve,
        commit=commit_step,
        read=execute,
        sql_commit=sql_commit,
        query=query,
        now=now,
    )


def resolve(step, params, outputs, env, transport):
    name = step.get("capability")
    if name in {"audit_order", "ship_order"}:
        params = dict(params)
        params["version"] = _version(env, transport, str(params.get("sales_order_id") or ""), name)
    if name == "dispatch_order":
        params = dict(params)
        params["details"] = _details(outputs.get("lines_for_dispatch"), params)
    return params


class UrllibTransport:
    """批准通过且环境完整时才用。测试注入自己的 transport，不走到这里。"""

    def request(self, method, url, *, headers, query, body):
        target = url
        if query:
            target = url + ("&" if "?" in url else "?") + urlencode(query)
        data = None if body is None else json.dumps(body).encode("utf-8")
        sent = dict(headers)
        if data is not None:
            sent["Content-Type"] = "application/json"
        request = Request(target, data=data, headers=sent, method=method)
        try:
            with urlopen(request, timeout=20) as response:
                raw = response.read()
                status = response.status
        except OSError as exc:
            status = getattr(exc, "code", None)
            raw = getattr(exc, "read", lambda: b"")()
            if status is None:
                raise
        if not raw:
            return status, {}
        try:
            return status, json.loads(raw.decode("utf-8"))
        except ValueError:
            return status, {}


def _business_steps(store_id, template_order_id, warehouse_id, sku_code, apply_quantity) -> list[dict]:
    store = {"store_id": store_id}
    return [
        {
            "id": "copy",
            "capability": "copy_order",
            "params": {**store, "sales_order_id": template_order_id},
            "body_fields": [],
        },
        {
            "id": "lines_for_dispatch",
            "capability": "order_lines",
            "params": dict(store),
            "binds": {"sales_order_id": {"step": "copy", "field": "salesOrderId"}},
            "body_fields": [],
        },
        {
            "id": "audit",
            "capability": "audit_order",
            "params": dict(store),
            "binds": {"sales_order_id": {"step": "copy", "field": "salesOrderId"}},
            "body_fields": ["salesOrderId", "version"],
        },
        {
            "id": "dispatch",
            "capability": "dispatch_order",
            "params": {**store, "warehouse_id": warehouse_id},
            "binds": {"sales_order_id": {"step": "copy", "field": "salesOrderId"}},
            "body_fields": ["salesOrderId", "warehouseId", "details"],
        },
        {
            "id": "ship",
            "capability": "ship_order",
            "params": dict(store),
            "binds": {"sales_order_id": {"step": "copy", "field": "salesOrderId"}},
            "body_fields": ["salesOrderId", "version", "giftFlag"],
        },
        {
            "id": "detail",
            "capability": "order_detail",
            "params": dict(store),
            "binds": {"sales_order_id": {"step": "copy", "field": "salesOrderId"}},
            "body_fields": [],
        },
        {
            "id": "lines",
            "capability": "order_lines",
            "params": dict(store),
            "binds": {"sales_order_id": {"step": "copy", "field": "salesOrderId"}},
            "body_fields": [],
        },
        {
            "id": "payments",
            "capability": "payments",
            "params": dict(store),
            "binds": {"sales_order_id": {"step": "copy", "field": "salesOrderId"}},
            "body_fields": [],
        },
        {
            "id": "refundable",
            "capability": "refundable_quantity",
            "params": {**store, "apply_quantity": apply_quantity, "sku_code": sku_code},
            "binds": {
                "sales_order_id": {"step": "copy", "field": "salesOrderId"},
                "sales_order_detail_id": {"step": "lines_for_dispatch", "field": "salesOrderDetailId"},
            },
            "body_fields": [],
        },
    ]


def _relations(store_id: str, apply_quantity: int) -> list[dict]:
    return [
        {
            "text": "复制出来的订单能按详情对上",
            "step": "detail",
            "field": "salesOrderId",
            "equals_step": "copy",
            "equals_field": "salesOrderId",
        },
        {
            "text": "订单属于本次店铺",
            "step": "detail",
            "field": "storeId",
            "equals": store_id,
        },
        {
            "text": "订单下有明细",
            "step": "lines",
            "min_rows": 1,
        },
        {
            "text": "支付明细还在",
            "step": "payments",
            "min_rows": 1,
        },
        {
            "text": "剩余可退数量够这次申请",
            "step": "refundable",
            "field": "exceed",
            "equals": False,
        },
        {
            "text": "额度核对的申请数量和计划一致",
            "step": "refundable",
            "field": "applyQuantity",
            "equals": apply_quantity,
        },
    ]


def _system(state: dict) -> str:
    if not isinstance(state, dict):
        return "local"
    for key in ("system", "project_id"):
        value = state.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:80]
    return "local"


def _env(state: dict, plan: dict) -> dict:
    scope = plan.get("scope") if isinstance(plan.get("scope"), dict) else {}
    store_id = scope.get("store_id") if isinstance(scope.get("store_id"), str) else ""
    return {
        "base_url": scope.get("base_url") if isinstance(scope.get("base_url"), str) else "",
        "token": os.environ.get("QA_OMS_TOKEN", ""),
        "tenant": scope.get("tenant") if isinstance(scope.get("tenant"), str) else "",
        "store_ids": [store_id] if store_id else [],
        "allowed_hosts": [
            item for item in (state.get("allowed_hosts") or []) if isinstance(item, str)
        ],
    }


def _version(env: dict, transport, order_id: str, capability: str) -> int:
    label = "发货" if capability == "ship_order" else "审核"
    if ID_RE.fullmatch(order_id or "") is None:
        raise PrepError(f"{label}还缺版本号")
    try:
        status, payload = transport.request(
            "GET",
            _url(env["base_url"], f"/trade/sales/{order_id}"),
            headers=_headers(env),
            query={},
            body=None,
        )
    except OSError as exc:
        raise PrepError(f"{label}还缺版本号") from exc
    row = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload
    if status != 200 or not isinstance(row, dict):
        raise PrepError(f"{label}还缺版本号")
    version = row.get("version")
    store_id = row.get("storeId")
    if isinstance(store_id, int) and not isinstance(store_id, bool):
        store_id = str(store_id)
    if store_id != env["store_ids"][0]:
        raise PrepError("订单不属于这张店铺")
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        raise PrepError(f"{label}还缺版本号")
    return version


def _details(result, params: dict) -> list[dict]:
    rows = result.get("rows") if isinstance(result, dict) else None
    if not isinstance(rows, list) or not rows:
        raise PrepError("配货前没有订单明细")
    order_id = str(params.get("sales_order_id") or "")
    warehouse = str(params.get("warehouse_id") or "")
    if ID_RE.fullmatch(order_id) is None or ID_RE.fullmatch(warehouse) is None:
        raise PrepError("配货前没有订单明细")
    details = []
    for row in rows:
        if not isinstance(row, dict):
            raise PrepError("配货明细不完整")
        detail_id = row.get("salesOrderDetailId")
        if isinstance(detail_id, int) and not isinstance(detail_id, bool):
            detail_id = str(detail_id)
        quantity = row.get("quantity")
        if isinstance(quantity, str) and quantity.isdigit():
            quantity = int(quantity)
        if not isinstance(detail_id, str) or ID_RE.fullmatch(detail_id) is None:
            raise PrepError("配货明细不完整")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            raise PrepError("配货数量要是正整数")
        details.append({
            "salesOrderId": int(order_id),
            "salesOrderDetailId": int(detail_id),
            "quantity": quantity,
            "warehouseId": int(warehouse),
        })
    return details


def _stopped(run_dir, plan, reason: str) -> dict:
    from qa_platform.runner.prep import _load, _write_document

    document = _load(run_dir) or {"plan": plan, "completed": {}, "produced": [], "evidence": []}
    produced = document.get("produced") if isinstance(document.get("produced"), list) else []
    _write_document(run_dir, document, "blocked", reason, produced, document.get("evidence") or [])
    return {"status": "blocked", "reason": reason, "verified": False, "produced": produced, "evidence": []}
