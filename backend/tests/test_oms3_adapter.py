import json

import pytest

from qa_platform.adapters.oms3 import (
    ADAPTER_VERSION,
    CAPABILITIES,
    approve,
    execute,
    inspect,
    list_capabilities,
    preview,
)
from qa_platform.adapters.oms3.adapter import APPROVE_BLOCK, OUT_OF_SCOPE, PERMISSION, REVIEW, WRITE_BLOCK, AdapterError

TOKEN = "tenant-secret-token"
STORE = "9"
ENV = {
    "base_url": "https://oms-test.example",
    "token": TOKEN,
    "tenant": "oms3-test",
    "store_ids": [STORE],
    "allowed_hosts": ["oms-test.example"],
}


class Transport:
    def __init__(self, status=200, body=None, error=None):
        self.status = status
        self.body = {} if body is None else body
        self.error = error
        self.calls = []

    def request(self, method, url, *, headers, query, body):
        self.calls.append({
            "method": method,
            "url": url,
            "headers": headers,
            "query": query,
            "body": body,
        })
        if self.error is not None:
            raise self.error
        return self.status, self.body


class RouteTransport:
    """按 URL 后缀返回不同响应。更长的后缀优先。"""

    def __init__(self, routes, *, error_suffix=None, error=None):
        self.routes = routes
        self.error_suffix = error_suffix
        self.error = error
        self.calls = []

    def request(self, method, url, *, headers, query, body):
        self.calls.append({
            "method": method,
            "url": url,
            "headers": headers,
            "query": query,
            "body": body,
        })
        if self.error is not None and (self.error_suffix is None or url.endswith(self.error_suffix)):
            raise self.error
        match = None
        for suffix, payload in self.routes.items():
            if url.endswith(suffix) and (match is None or len(suffix) > len(match[0])):
                match = (suffix, payload)
        if match is None:
            raise AssertionError(url)
        payload = match[1]
        if isinstance(payload, tuple):
            return payload
        return 200, payload


def order(**extra):
    row = {
        "salesOrderId": 15,
        "salesOrderCode": "SO15",
        "storeId": int(STORE),
        "status": "DELIVERED",
        "tradeId": "T-15",
        "payStatus": "PAID",
        "mobile": "13800000000",
        "address": "某路 1 号",
        "contact": "张三",
    }
    row.update(extra)
    return row


def test_catalog_registers_reads_and_keeps_writes_out_of_execution():
    names = {item["name"] for item in list_capabilities()}
    assert names == {
        "candidate_orders", "order_detail", "order_lines", "payments",
        "refundable_quantity", "refund_apply_verify",
        "create_order", "copy_order", "audit_order", "dispatch_order", "ship_order",
    }
    reads = {name for name, item in CAPABILITIES.items() if item["effect"] == "read"}
    writes = {name for name, item in CAPABILITIES.items() if item["effect"] == "write"}
    assert reads == {
        "candidate_orders", "order_detail", "order_lines", "payments",
        "refundable_quantity", "refund_apply_verify",
    }
    assert writes == {"create_order", "copy_order", "audit_order", "dispatch_order", "ship_order"}
    assert all(item["retries"] == 0 for item in CAPABILITIES.values())
    listed = {item["name"]: item for item in list_capabilities()}
    assert all(item["version"] == ADAPTER_VERSION for item in listed.values())
    assert "sales_order_id" in listed["refundable_quantity"]["inputs"]
    assert "storeId" in listed["order_detail"]["outputs"]
    assert "storeId" not in listed["order_lines"]["outputs"]


def test_inspect_stops_before_the_network_when_the_environment_is_incomplete():
    transport = Transport()
    report = inspect({"base_url": "https://oms-test.example/orders", "token": "", "tenant": "", "store_ids": []}, transport)
    assert report["ready"] is False
    assert report["verified"] is False
    assert transport.calls == []
    assert any("base_url" in item for item in report["problems"])
    assert any("认证" in item for item in report["problems"])


def test_permission_failure_is_not_retried_or_switched_to_a_page():
    transport = Transport(status=403, body={"code": 403})
    report = inspect(ENV, transport)
    assert report["ready"] is False
    assert report["problems"] == [PERMISSION]
    assert report["fallback"] is None
    assert len(transport.calls) == 1
    assert transport.calls[0]["url"] == "https://oms-test.example/trade/sales"
    assert transport.calls[0]["headers"]["Authorization"] == f"BEARER:{TOKEN}"
    assert transport.calls[0]["headers"]["X-OMS-ORGAN"] == "oms3-test"
    assert TOKEN not in json.dumps({key: value for key, value in report.items()})


def test_candidate_query_keeps_only_the_allowed_store_and_drops_private_fields():
    transport = Transport(body={"page": 1, "pageSize": 20, "total": 2, "data": [
        order(),
        order(salesOrderId=16, salesOrderCode="SO16", storeId=88, tradeId="T-OTHER"),
    ]})
    result = execute("candidate_orders", {"store_id": STORE}, ENV, transport)
    assert result["status"] == "ready"
    assert result["verified"] is True
    assert result["row_count"] == 1
    assert result["rows"] == [{
        "salesOrderId": 15,
        "salesOrderCode": "SO15",
        "storeId": 9,
        "status": "DELIVERED",
        "tradeId": "T-15",
        "payStatus": "PAID",
    }]
    dumped = json.dumps(result, ensure_ascii=False)
    assert "13800000000" not in dumped
    assert "某路" not in dumped
    assert "张三" not in dumped
    assert "T-OTHER" not in dumped
    assert transport.calls[0]["query"]["storeId"] == STORE


def test_orders_from_another_store_are_not_used():
    transport = Transport(body={"data": [order(storeId=88, tradeId="T-OTHER")], "total": 1})
    result = execute("candidate_orders", {"store_id": STORE}, ENV, transport)
    assert result["status"] == "blocked"
    assert result["reason"] == OUT_OF_SCOPE
    assert result["verified"] is False
    assert result["rows"] == []
    assert "T-OTHER" not in json.dumps(result)


def test_field_mismatch_asks_the_maintainer_to_review():
    transport = Transport(body={"data": [{
        "salesOrderCode": "SO15",
        "storeId": int(STORE),
        "status": "DELIVERED",
        "tradeId": "T-15",
        "payStatus": "PAID",
    }], "total": 1})
    result = execute("candidate_orders", {"store_id": STORE}, ENV, transport)
    assert result["verified"] is False
    assert result["review"] == REVIEW
    assert result["rows"] == []

    report = inspect(ENV, transport)
    assert report["ready"] is False
    assert report["review"] == REVIEW


def test_detail_lines_payments_and_refund_apply_can_be_verified():
    detail = Transport(body=order())
    found = execute("order_detail", {"store_id": STORE, "sales_order_id": "15"}, ENV, detail)
    assert found["verified"] is True
    assert detail.calls[0]["url"].endswith("/trade/sales/15")
    assert detail.calls[0]["headers"]["X-OMS-ORGAN"] == "oms3-test"
    assert "mobile" not in found["rows"][0]

    lines = RouteTransport({
        "/trade/sales/15/detail": {"data": [{
            "salesOrderDetailId": 101,
            "quantity": 2,
            "status": "DELIVERED",
            "mobile": "13800000000",
        }], "total": 1},
        "/trade/sales/15": order(),
    })
    listed = execute("order_lines", {"store_id": STORE, "sales_order_id": "15"}, ENV, lines)
    assert listed["rows"] == [{"salesOrderDetailId": 101, "quantity": 2, "status": "DELIVERED"}]
    assert [call["url"].split(".example")[-1] for call in lines.calls] == [
        "/trade/sales/15",
        "/trade/sales/15/detail",
    ]

    payments = RouteTransport({
        "/trade/sales/15/payment": [{
            "salesOrderPaymentId": 7,
            "salesOrderId": 15,
            "payType": "ONLINE",
            "actualAmount": 12.5,
            "mallPayNo": "PAY-SECRET",
        }],
        "/trade/sales/15": order(),
    })
    paid = execute("payments", {"store_id": STORE, "sales_order_id": "15"}, ENV, payments)
    assert paid["verified"] is True
    assert paid["rows"][0]["actualAmount"] == 12.5
    assert "PAY-SECRET" not in json.dumps(paid)

    applies = RouteTransport({
        "/listRefundApplyBySalesOrderId/15": [{
            "refundApplyOrderId": 3,
            "storeId": int(STORE),
            "status": "CREATED",
            "mobile": "13800000000",
        }],
        "/trade/sales/15": order(),
    })
    checked = execute("refund_apply_verify", {"store_id": STORE, "sales_order_id": "15"}, ENV, applies)
    assert checked["verified"] is True
    assert checked["rows"] == [{"refundApplyOrderId": 3, "storeId": 9, "status": "CREATED"}]
    assert len(applies.calls) == 2


def _quantity_routes(body):
    return {
        "/trade/refund/apply/checkApplySkusQuantity": body,
        "/trade/sales/15/detail": {"data": [{
            "salesOrderDetailId": 101,
            "quantity": 2,
            "status": "DELIVERED",
        }], "total": 1},
        "/trade/sales/15": order(),
    }


def test_refundable_quantity_verifies_the_remaining_amount():
    params = {
        "store_id": STORE,
        "sales_order_id": "15",
        "sales_order_detail_id": "101",
        "apply_quantity": 1,
        "sku_code": "SKU-1",
    }
    enough = RouteTransport(_quantity_routes([{
        "skuCode": "SKU-1",
        "applyQuantity": 1,
        "remainingAvailableQuantity": 2,
        "exceed": False,
    }]))
    passed = execute("refundable_quantity", params, ENV, enough)
    assert passed["verified"] is True
    assert passed["rows"][0]["remainingAvailableQuantity"] == 2
    assert [call["url"].split(".example")[-1] for call in enough.calls] == [
        "/trade/sales/15",
        "/trade/sales/15/detail",
        "/trade/refund/apply/checkApplySkusQuantity",
    ]
    assert enough.calls[-1]["method"] == "POST"
    assert enough.calls[-1]["body"] == [{
        "salesOrderDetailId": 101,
        "applyQuantity": 1,
        "inSkuCode": "SKU-1",
    }]
    assert enough.calls[-1]["headers"]["X-OMS-ORGAN"] == "oms3-test"

    short = RouteTransport(_quantity_routes([{
        "skuCode": "SKU-1",
        "applyQuantity": 3,
        "remainingAvailableQuantity": 0,
        "exceed": True,
    }]))
    blocked = execute("refundable_quantity", {**params, "apply_quantity": 3}, ENV, short)
    assert blocked["verified"] is False
    assert "剩余可退数量不足" in blocked["reason"]


def test_missing_interface_names_the_page_and_does_not_try_another_request():
    transport = Transport(status=404, body={})
    result = execute("order_detail", {"store_id": STORE, "sales_order_id": "15"}, ENV, transport)
    assert result["verified"] is False
    assert result["fallback"]["view"] == "oms3-web/src/views/trade/sales"
    assert len(transport.calls) == 1

    down = RouteTransport(
        {"/trade/sales/15": order()},
        error_suffix="/listRefundApplyBySalesOrderId/15",
        error=OSError("offline"),
    )
    missed = execute("refund_apply_verify", {"store_id": STORE, "sales_order_id": "15"}, ENV, down)
    assert missed["fallback"]["view"] == "oms3-web/src/views/trade/aftersale/apply"
    assert len(down.calls) == 2
    assert down.calls[1]["url"].endswith("/listRefundApplyBySalesOrderId/15")


def test_writes_are_previewed_and_never_sent_or_approved():
    transport = Transport(error=AssertionError("write must not be sent"))
    for name in ("create_order", "copy_order", "audit_order", "dispatch_order", "ship_order"):
        params = {"store_id": STORE}
        if name != "create_order":
            params["sales_order_id"] = "15"
        result = execute(name, params, ENV, transport)
        assert result["status"] == "blocked"
        assert result["reason"] == WRITE_BLOCK
        assert result["verified"] is False
    assert transport.calls == []

    shown = preview([
        {"capability": "copy_order", "params": {"store_id": STORE, "sales_order_id": "15"}},
        {"capability": "audit_order", "params": {"store_id": STORE, "sales_order_id": "15"}},
        {"capability": "dispatch_order", "params": {"store_id": STORE, "sales_order_id": "15"}},
        {"capability": "ship_order", "params": {"store_id": STORE, "sales_order_id": "15"}},
    ], ENV)
    assert shown["approved"] is False
    assert shown["version"] == ADAPTER_VERSION
    assert shown["steps"][0]["tenant_header"] == "X-OMS-ORGAN"
    assert [step["path"] for step in shown["steps"]] == [
        "/trade/sales/copySalesOrder/15",
        "/trade/sales/15/audit",
        "/trade/sales/15/manualDispatch",
        "/trade/sales/15/offlineDelivery",
    ]
    assert all(step["effect"] == "write" for step in shown["steps"])
    dumped = json.dumps(shown, ensure_ascii=False)
    assert TOKEN not in dumped
    assert shown["digest"]
    with pytest.raises(AdapterError) as caught:
        approve(shown)
    assert str(caught.value) == APPROVE_BLOCK


def test_unregistered_capability_and_injected_id_are_rejected():
    transport = Transport()
    with pytest.raises(AdapterError):
        execute("drop_table", {"store_id": STORE}, ENV, transport)
    result = execute("order_detail", {"store_id": STORE, "sales_order_id": "15/audit"}, ENV, transport)
    assert result["verified"] is False
    assert "单号只能是数字" in result["reason"]
    assert transport.calls == []
    with pytest.raises(AdapterError):
        preview([{"capability": "candidate_orders", "params": {"store_id": "8"}}], ENV)


def test_token_stays_on_the_registered_https_host():
    transport = Transport()
    insecure = {**ENV, "base_url": "http://oms-test.example"}
    http_result = execute("candidate_orders", {"store_id": STORE}, insecure, transport)
    assert http_result["verified"] is False
    assert "https" in http_result["reason"]

    foreign = {**ENV, "base_url": "https://evil.example"}
    foreign_result = execute(
        "order_detail", {"store_id": STORE, "sales_order_id": "15"}, foreign, transport,
    )
    assert "允许名单" in foreign_result["reason"]

    missing = {key: value for key, value in ENV.items() if key != "allowed_hosts"}
    missing_result = execute("candidate_orders", {"store_id": STORE}, missing, transport)
    assert "允许的主机" in missing_result["reason"]
    assert transport.calls == []

    mixed = {**ENV, "base_url": "https://OMS-TEST.EXAMPLE:8443"}
    allowed = Transport(body={"total": 0})
    result = execute("candidate_orders", {"store_id": STORE}, mixed, allowed)
    assert result["verified"] is True
    assert result["row_count"] == 0
    assert allowed.calls[0]["url"] == "https://OMS-TEST.EXAMPLE:8443/trade/sales"


def test_subresource_stops_when_the_order_is_not_in_the_store():
    denied = Transport(status=403, body={"code": 403})
    blocked = execute("payments", {"store_id": STORE, "sales_order_id": "15"}, ENV, denied)
    assert blocked["reason"] == PERMISSION
    assert blocked["fallback"] is None
    assert len(denied.calls) == 1
    assert denied.calls[0]["url"].endswith("/trade/sales/15")

    other = RouteTransport({"/trade/sales/15": order(storeId=88, tradeId="T-OTHER")})
    outside = execute("order_lines", {"store_id": STORE, "sales_order_id": "15"}, ENV, other)
    assert outside["reason"] == OUT_OF_SCOPE
    assert outside["rows"] == []
    assert len(other.calls) == 1
    assert "T-OTHER" not in json.dumps(outside)

    shared = {**ENV, "store_ids": ["9", "10"]}
    neighbor = RouteTransport({"/trade/sales/15": order(storeId=10)})
    mismatched = execute("payments", {"store_id": STORE, "sales_order_id": "15"}, shared, neighbor)
    assert mismatched["reason"] == "订单不属于这张店铺"
    assert len(neighbor.calls) == 1

    wrong_order = RouteTransport({"/trade/sales/15": order(salesOrderId=99)})
    unowned = execute("order_lines", {"store_id": STORE, "sales_order_id": "15"}, ENV, wrong_order)
    assert unowned["reason"] == "订单归属没有核验"
    assert len(wrong_order.calls) == 1


def test_refundable_quantity_stops_when_the_line_or_the_answer_does_not_match():
    missing_line = RouteTransport({
        "/trade/sales/15/detail": {"data": [{
            "salesOrderDetailId": 999,
            "quantity": 1,
            "status": "DELIVERED",
        }], "total": 1},
        "/trade/sales/15": order(),
    })
    params = {
        "store_id": STORE,
        "sales_order_id": "15",
        "sales_order_detail_id": "101",
        "apply_quantity": 1,
        "sku_code": "SKU-1",
    }
    blocked = execute("refundable_quantity", params, ENV, missing_line)
    assert blocked["reason"] == "明细不属于这张订单"
    assert blocked["verified"] is False
    assert len(missing_line.calls) == 2
    assert all("checkApplySkusQuantity" not in call["url"] for call in missing_line.calls)

    mismatched = RouteTransport(_quantity_routes([{
        "skuCode": "SKU-OTHER",
        "applyQuantity": 1,
        "remainingAvailableQuantity": 2,
        "exceed": False,
    }]))
    rejected = execute("refundable_quantity", params, ENV, mismatched)
    assert rejected["verified"] is False
    assert rejected["reason"] == "额度结果和请求不一致"
    assert rejected["rows"] == []

    absent = Transport()
    skipped = execute("refundable_quantity", {
        "store_id": STORE,
        "sales_order_detail_id": "101",
        "apply_quantity": 1,
        "sku_code": "SKU-1",
    }, ENV, absent)
    assert "要填写订单" in skipped["reason"]
    assert absent.calls == []
