"""调用已登记的 OMS3 能力。未批准的写操作只生成预览；适配器不能自行批准。"""

import json
import re
from hashlib import sha256
from urllib.parse import urlsplit

from qa_platform.adapters.oms3.catalog import ADAPTER_VERSION, CAPABILITIES, READ, WRITE
from qa_platform.validate import BASE_URL_RE, HOST_RE

ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")
STATUS_RE = re.compile(r"^[A-Za-z0-9_]{1,40}$")
REVIEW = "接口字段和映射不一致，请维护者复核"
PERMISSION = "权限不足"
OUT_OF_SCOPE = "店铺不在允许范围"
WRITE_BLOCK = "写操作要整份计划批准后才能发出"
UNAVAILABLE = "接口不可用，要走页面"
APPROVE_BLOCK = "适配器不能自行批准"
NOT_OWNED = "订单归属没有核验"
NOT_THIS_STORE = "订单不属于这张店铺"
NOT_THIS_LINE = "明细不属于这张订单"
QUANTITY_MISMATCH = "额度结果和请求不一致"
# OMS3 TenantFilter 只从请求头 X-OMS-ORGAN 读取租户。
TENANT_HEADER = "X-OMS-ORGAN"
OWNED_BY_ORDER = {"order_lines", "payments", "refund_apply_verify", "refundable_quantity"}


class AdapterError(ValueError):
    """调用方传了没有登记的能力，或参数不能发到 OMS3。"""


def list_capabilities() -> list[dict]:
    """给模型和审批页看的目录。没有地址、认证和参数值。"""
    listed = []
    for item in CAPABILITIES.values():
        listed.append({
            "name": item["name"],
            "title": item["title"],
            "effect": item["effect"],
            "method": item["method"],
            "path": item["path"],
            "risk": item["risk"],
            "source": item["source"],
            "inputs": list(item["inputs"]),
            "outputs": list(item["outputs"]),
            "version": ADAPTER_VERSION,
        })
    return listed


def inspect(env: dict, transport) -> dict:
    """启动时核对环境。权限不够就停，不再换接口或换认证。"""
    problems = _env_problems(env)
    report = {
        "version": ADAPTER_VERSION,
        "ready": False,
        "verified": False,
        "problems": problems,
        "review": "",
        "fallback": None,
    }
    if problems or transport is None:
        if transport is None and not problems:
            report["problems"] = ["还没有连接 OMS3"]
        return report
    store_id = str(env["store_ids"][0])
    result = execute(
        "candidate_orders",
        {"store_id": store_id, "page_size": 1},
        env,
        transport,
    )
    report["problems"] = [result["reason"]] if result.get("reason") else []
    report["review"] = result.get("review") or ""
    report["fallback"] = result.get("fallback")
    report["ready"] = result["status"] == "ready" and not report["review"]
    report["verified"] = result["verified"] and report["ready"]
    return report


def execute(name: str, params: dict, env: dict, transport, *, _owned: bool = False) -> dict:
    """执行一条已登记的只读能力。写操作在发出请求前返回。"""
    capability = _capability(name)
    problems = _env_problems(env)
    if problems:
        return _stopped("blocked", "；".join(problems))
    if capability["effect"] != READ:
        return _stopped("blocked", WRITE_BLOCK)
    params = params or {}
    try:
        method, path, query, body = _request(capability, params, env)
        if name in OWNED_BY_ORDER and not _owned:
            blocked = _require_order(params, env, transport)
            if blocked is not None:
                return blocked
        if name == "refundable_quantity":
            blocked = _require_line(params, env, transport)
            if blocked is not None:
                return blocked
    except AdapterError as exc:
        return _stopped("blocked", str(exc))
    if transport is None:
        return _stopped("blocked", "还没有连接 OMS3", fallback=_fallback(capability))
    try:
        status, payload = transport.request(
            method,
            _url(env["base_url"], path),
            headers=_headers(env),
            query=query,
            body=body,
        )
    except OSError:
        return _stopped("blocked", UNAVAILABLE, fallback=_fallback(capability))
    if status in {401, 403} or _permission_code(payload):
        return _stopped("blocked", PERMISSION)
    if status == 404:
        return _stopped("blocked", UNAVAILABLE, fallback=_fallback(capability))
    if status != 200:
        return _stopped("blocked", UNAVAILABLE, fallback=_fallback(capability))
    rows, review = _take_rows(payload, capability, env)
    if review == OUT_OF_SCOPE:
        return _stopped("blocked", OUT_OF_SCOPE)
    if review:
        return _stopped("blocked", REVIEW, review=review)
    if name == "refundable_quantity":
        return _quantity_result(rows, params)
    if name in {"order_detail", "order_lines", "payments", "refund_apply_verify"} and not rows:
        return _stopped("blocked", "没有查到可核验的数据")
    return {
        "status": "ready",
        "reason": "",
        "verified": True,
        "review": "",
        "fallback": None,
        "capability": name,
        "version": ADAPTER_VERSION,
        "row_count": len(rows),
        "rows": rows,
    }


def preview(steps: list, env: dict) -> dict:
    """把一整份准备动作排出来。这里不访问 OMS3，也不写成已批准。"""
    if not isinstance(steps, list) or not steps:
        raise AdapterError("预览至少要有一步")
    problems = _env_problems(env)
    if problems:
        raise AdapterError("；".join(problems))
    shown = []
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            raise AdapterError("预览的每一步都要写能力名和参数")
        capability = _capability(str(step.get("capability") or ""))
        params = step.get("params") if isinstance(step.get("params"), dict) else {}
        method, path, _query, _body = _request(capability, params, env)
        shown.append({
            "order": index,
            "capability": capability["name"],
            "title": capability["title"],
            "effect": capability["effect"],
            "method": method,
            "path": path,
            "source": capability["source"],
            "tenant": env["tenant"],
            "tenant_header": TENANT_HEADER,
            "store_ids": [str(item) for item in env["store_ids"]],
            "base_url": env["base_url"].rstrip("/"),
            "preconditions": list(capability["preconditions"]),
            "side_effect": capability["side_effect"],
            "risk": capability["risk"],
            "idempotent": capability["idempotent"],
            "timeout_s": capability["timeout_s"],
            "retries": capability["retries"],
            "verify": capability["verify"],
            "compensation": capability["compensation"],
            "view": capability["view"],
        })
    body = {
        "kind": "data_prep_preview",
        "version": ADAPTER_VERSION,
        "approved": False,
        "steps": shown,
    }
    body["digest"] = sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return body


def approve(_preview: dict) -> None:
    """适配器不能把预览变成批准。"""
    raise AdapterError(APPROVE_BLOCK)


def scope_problems(env: dict) -> list[str]:
    """生成计划时核对环境。令牌留到执行，不写进计划。"""
    if not isinstance(env, dict):
        return _env_problems(env)
    problems = _env_problems({**env, "token": env.get("token") or "placeholder"})
    return [item for item in problems if item != "要填写认证"]


def commit_step(name: str, params: dict, env: dict, transport, *, body_fields=None) -> dict:
    """发出批准过的一步。字段和计划不一致、或会动资金时，不发请求。"""
    capability = _capability(name)
    problems = _env_problems(env)
    if problems:
        return _unsent("；".join(problems))
    if capability.get("money") or _money_path(capability):
        return _unsent("这一步会动资金，不能发出")
    if capability["effect"] != WRITE:
        return execute(name, params, env, transport)
    if name == "create_order":
        return _unsent("手工创建的请求体还不能由程序拼齐")
    if body_fields is None:
        return _unsent("写操作要带上批准过的字段")
    if transport is None:
        return _unsent("还没有连接 OMS3")
    try:
        method, path, query, body = _write_request(capability, params or {}, env)
        _reject_private(body)
    except AdapterError as exc:
        return _unsent(str(exc))
    keys = list(body) if isinstance(body, dict) else []
    if keys != list(body_fields):
        return _unsent("请求字段和批准的计划不一致")
    try:
        status, payload = transport.request(
            method,
            _url(env["base_url"], path),
            headers=_headers(env),
            query=query,
            body=body,
        )
    except OSError:
        return _sent_stop(UNAVAILABLE)
    if status in {401, 403} or _permission_code(payload):
        return _sent_stop(PERMISSION)
    if status != 200:
        return _sent_stop(UNAVAILABLE)
    if name == "copy_order":
        try:
            store_id = _store_id(params or {}, env)
        except AdapterError as exc:
            return _sent_stop(str(exc))
        return _copy_result(payload, store_id)
    return _sent_ok(name, params or {})


def _money_path(capability: dict) -> bool:
    return capability.get("effect") == WRITE and "refund" in str(capability.get("path") or "")


def _write_request(capability: dict, params: dict, env: dict) -> tuple[str, str, dict, object]:
    method, path, query, _body = _request(capability, params, env)
    name = capability["name"]
    if name == "copy_order":
        return method, path, query, None
    order_id = _optional_id(params, "sales_order_id")
    if order_id is None:
        raise AdapterError("要填写订单")
    if name == "audit_order":
        return method, path, {}, {"salesOrderId": int(order_id), "version": _version(params)}
    if name == "ship_order":
        return method, path, {}, {
            "salesOrderId": int(order_id),
            "version": _version(params),
            "giftFlag": False,
        }
    if name == "dispatch_order":
        warehouse = _optional_id(params, "warehouse_id")
        if warehouse is None:
            raise AdapterError("要填写仓库")
        details = _dispatch_details(params.get("details"), order_id, warehouse)
        return method, path, {}, {
            "salesOrderId": int(order_id),
            "warehouseId": int(warehouse),
            "details": details,
        }
    raise AdapterError("这一步还不能发出")


def _version(params: dict) -> int:
    value = params.get("version")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise AdapterError("要填写版本号")
    return value


def _dispatch_details(details, order_id: str, warehouse: str) -> list[dict]:
    if not isinstance(details, list) or not details:
        raise AdapterError("配货前没有订单明细")
    rendered = []
    for item in details:
        if not isinstance(item, dict):
            raise AdapterError("配货明细不完整")
        detail_id = item.get("salesOrderDetailId", item.get("sales_order_detail_id"))
        if isinstance(detail_id, int) and not isinstance(detail_id, bool):
            detail_id = str(detail_id)
        if not isinstance(detail_id, str) or ID_RE.fullmatch(detail_id) is None:
            raise AdapterError("配货明细不完整")
        quantity = item.get("quantity")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            raise AdapterError("配货数量要是正整数")
        rendered.append({
            "salesOrderId": int(order_id),
            "salesOrderDetailId": int(detail_id),
            "quantity": quantity,
            "warehouseId": int(warehouse),
        })
    return rendered


def _reject_private(body) -> None:
    if isinstance(body, dict):
        if {"mobile", "address", "contact", "telephone", "mallPayNo"} & set(body):
            raise AdapterError("请求里不能带联系方式")
        for value in body.values():
            _reject_private(value)
    elif isinstance(body, list):
        for item in body:
            _reject_private(item)


def _copy_result(payload, store_id: str) -> dict:
    row = _one_object(payload)
    if row is None:
        return _sent_stop(REVIEW, review=REVIEW)
    order_id = row.get("salesOrderId")
    found_store = row.get("storeId")
    if isinstance(order_id, int) and not isinstance(order_id, bool):
        order_id = str(order_id)
    if isinstance(found_store, int) and not isinstance(found_store, bool):
        found_store = str(found_store)
    if not isinstance(order_id, str) or ID_RE.fullmatch(order_id) is None:
        return _sent_stop(REVIEW, review=REVIEW)
    if found_store != store_id:
        stopped = _sent_stop(NOT_THIS_STORE)
        stopped["business_id"] = order_id
        stopped["object_type"] = "sales_order"
        return stopped
    kept = {"salesOrderId": order_id, "storeId": found_store}
    version = row.get("version")
    if isinstance(version, int) and not isinstance(version, bool) and version >= 0:
        kept["version"] = version
    result = _sent_ok("copy_order", {"sales_order_id": order_id})
    result["rows"] = [kept]
    result["row_count"] = 1
    result["business_id"] = order_id
    return result


def _one_object(payload) -> dict | None:
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]
    if isinstance(payload, dict) and "salesOrderId" in payload:
        return payload
    return None


def _unsent(reason: str) -> dict:
    result = _stopped("blocked", reason)
    result["sent"] = False
    return result


def _sent_stop(reason: str, *, review: str = "") -> dict:
    result = _stopped("blocked", reason, review=review)
    result["sent"] = True
    return result


def _sent_ok(name: str, params: dict) -> dict:
    order_id = _optional_id(params, "sales_order_id") or ""
    return {
        "status": "ready",
        "reason": "",
        "verified": True,
        "review": "",
        "fallback": None,
        "capability": name,
        "version": ADAPTER_VERSION,
        "row_count": 0,
        "rows": [],
        "sent": True,
        "business_id": order_id,
        "object_type": "sales_order",
    }


def _capability(name: str) -> dict:
    item = CAPABILITIES.get(name)
    if item is None:
        raise AdapterError("没有登记这个能力")
    return item


def _env_problems(env: dict) -> list[str]:
    if not isinstance(env, dict):
        return ["目标环境不完整"]
    problems = []
    base_url = env.get("base_url")
    host = None
    if not isinstance(base_url, str) or BASE_URL_RE.fullmatch(base_url.rstrip("/")) is None:
        problems.append("base_url 只能是 http(s) 的主机，可带端口，不能有路径、查询或片段")
    else:
        parts = urlsplit(base_url.rstrip("/"))
        host = parts.hostname
        if parts.scheme != "https":
            problems.append("目标主机要使用 https")
    hosts = env.get("allowed_hosts")
    if (
        not isinstance(hosts, list) or not hosts
        or any(not isinstance(item, str) or HOST_RE.fullmatch(item) is None for item in hosts)
    ):
        problems.append("要填写允许的主机")
    elif host and all(item.casefold() != host.casefold() for item in hosts):
        problems.append("目标主机不在允许名单里")
    token = env.get("token")
    if not isinstance(token, str) or not token.strip():
        problems.append("要填写认证")
    tenant = env.get("tenant")
    if not isinstance(tenant, str) or not tenant.strip() or any(char in tenant for char in " \t\r\n/\\?#"):
        problems.append("要填写租户")
    elif len(tenant) > 80:
        problems.append("要填写租户")
    stores = env.get("store_ids")
    if not isinstance(stores, list) or not stores or any(not isinstance(item, str) or ID_RE.fullmatch(item) is None for item in stores):
        problems.append("要填写店铺范围")
    return problems


def _request(capability: dict, params: dict, env: dict) -> tuple[str, str, dict, object]:
    store_id = _store_id(params, env)
    order_id = _optional_id(params, "sales_order_id")
    path = capability["path"]
    if "{sales_order_id}" in path:
        if order_id is None:
            raise AdapterError("要填写订单")
        path = path.replace("{sales_order_id}", order_id)
    query: dict = {}
    body = None
    if capability["name"] == "candidate_orders":
        page_size = params.get("page_size", 20)
        if isinstance(page_size, bool) or not isinstance(page_size, int) or not 1 <= page_size <= 20:
            raise AdapterError("候选查询每次最多 20 条")
        query = {"page": 1, "pageSize": page_size, "storeId": store_id}
        status = params.get("status")
        if status not in (None, ""):
            if not isinstance(status, str) or STATUS_RE.fullmatch(status) is None:
                raise AdapterError("订单状态只能是枚举名")
            query["status"] = status
    elif capability["name"] == "order_lines":
        query = {"page": 1, "pageSize": 50}
    elif capability["name"] == "refundable_quantity":
        if order_id is None:
            raise AdapterError("要填写订单")
        detail_id = _optional_id(params, "sales_order_detail_id")
        quantity = params.get("apply_quantity")
        sku = params.get("sku_code")
        if detail_id is None or isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            raise AdapterError("售后额度要写明细和申请数量")
        if not isinstance(sku, str) or not sku.strip() or any(char in sku for char in " \t\r\n/\\"):
            raise AdapterError("售后额度要写商品编码")
        body = [{
            "salesOrderDetailId": int(detail_id),
            "applyQuantity": quantity,
            "inSkuCode": sku.strip(),
        }]
    return capability["method"], path, query, body


def _store_id(params: dict, env: dict) -> str:
    raw = params.get("store_id")
    if raw in (None, "") and len(env["store_ids"]) == 1:
        raw = env["store_ids"][0]
    if not isinstance(raw, str) or ID_RE.fullmatch(raw) is None or raw not in env["store_ids"]:
        raise AdapterError(OUT_OF_SCOPE)
    return raw


def _optional_id(params: dict, key: str) -> str | None:
    raw = params.get(key)
    if raw in (None, ""):
        return None
    if not isinstance(raw, str) or ID_RE.fullmatch(raw) is None:
        raise AdapterError("单号只能是数字")
    return raw


def _headers(env: dict) -> dict:
    return {
        "Authorization": f"BEARER:{env['token']}",
        TENANT_HEADER: env["tenant"],
        "Accept": "application/json",
    }


def _order_scope(params: dict, env: dict) -> tuple[str, str]:
    order_id = _optional_id(params, "sales_order_id")
    if order_id is None:
        raise AdapterError("要填写订单")
    return _store_id(params, env), order_id


def _require_order(params: dict, env: dict, transport) -> dict | None:
    """按订单详情确认这张订单属于本次店铺。确认不了就不再查子资源。"""
    store_id, order_id = _order_scope(params, env)
    owner = execute(
        "order_detail",
        {"store_id": store_id, "sales_order_id": order_id},
        env,
        transport,
        _owned=True,
    )
    if not owner["verified"]:
        return owner
    rows = owner["rows"]
    if len(rows) != 1 or str(rows[0].get("salesOrderId")) != order_id:
        return _stopped("blocked", NOT_OWNED)
    if str(rows[0].get("storeId")) != store_id:
        return _stopped("blocked", NOT_THIS_STORE)
    return None


def _require_line(params: dict, env: dict, transport) -> dict | None:
    """额度查询还要确认明细属于刚才核验过的订单。"""
    store_id, order_id = _order_scope(params, env)
    detail_id = _optional_id(params, "sales_order_detail_id")
    if detail_id is None:
        raise AdapterError("售后额度要写明细和申请数量")
    lines = execute(
        "order_lines",
        {"store_id": store_id, "sales_order_id": order_id},
        env,
        transport,
        _owned=True,
    )
    if not lines["verified"]:
        return lines
    if not any(str(row.get("salesOrderDetailId")) == detail_id for row in lines["rows"]):
        return _stopped("blocked", NOT_THIS_LINE)
    return None


def _url(base_url: str, path: str) -> str:
    return base_url.rstrip("/") + path


def _permission_code(payload) -> bool:
    if not isinstance(payload, dict):
        return False
    return payload.get("code") in {401, 403}


def _take_rows(payload, capability: dict, env: dict) -> tuple[list[dict], str]:
    outputs = capability["outputs"]
    raw_rows = _unwrap(payload, outputs)
    if raw_rows is None:
        return [], REVIEW
    kept = []
    allowed = set(env["store_ids"])
    outside = False
    for row in raw_rows:
        if not isinstance(row, dict):
            return [], REVIEW
        if "storeId" in outputs:
            store_id = row.get("storeId")
            if store_id in (None, ""):
                return [], REVIEW
            if str(store_id) not in allowed:
                outside = True
                continue
        projected = {}
        for field in outputs:
            value = row.get(field)
            if field == "exceed":
                if not isinstance(value, bool):
                    return [], REVIEW
                projected[field] = value
                continue
            if value in (None, "") or isinstance(value, (dict, list, bool)):
                return [], REVIEW
            if not isinstance(value, (int, float, str)):
                return [], REVIEW
            projected[field] = value
        kept.append(projected)
    if not kept and outside:
        return [], OUT_OF_SCOPE
    return kept, ""


def _unwrap(payload, outputs: tuple[str, ...]) -> list | None:
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if isinstance(data, list):
        return data
    if any(field in payload for field in outputs):
        return [payload]
    if payload.get("total") == 0:
        return []
    return None


def _quantity_result(rows: list[dict], params: dict) -> dict:
    if len(rows) != 1:
        return _stopped("blocked", REVIEW, review=REVIEW)
    row = rows[0]
    sku = str(params.get("sku_code") or "").strip()
    if row.get("skuCode") != sku or row.get("applyQuantity") != params.get("apply_quantity"):
        return _stopped("blocked", QUANTITY_MISMATCH)
    if row.get("exceed") is True:
        result = _stopped("blocked", "剩余可退数量不足")
        result["rows"] = [row]
        result["row_count"] = 1
        return result
    result = {
        "status": "ready",
        "reason": "",
        "verified": True,
        "review": "",
        "fallback": None,
        "capability": "refundable_quantity",
        "version": ADAPTER_VERSION,
        "row_count": 1,
        "rows": [row],
    }
    return result


def _fallback(capability: dict) -> dict:
    return {"mode": "page", "view": capability["view"], "when": "接口不可用"}


def _stopped(status: str, reason: str, *, review: str = "", fallback=None) -> dict:
    return {
        "status": status,
        "reason": reason,
        "verified": False,
        "review": review,
        "fallback": fallback,
        "version": ADAPTER_VERSION,
        "row_count": 0,
        "rows": [],
    }
