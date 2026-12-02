"""OMS3 交易链路已登记的能力。路径来自 oms-web 的控制器，不在这里发明接口。"""

ADAPTER_VERSION = "oms3-trade-1"

SALES_CONTROLLER = "oms-web/src/main/java/com/greatonce/oms/web/controller/trade/SalesOrderController.java"
DETAIL_CONTROLLER = "oms-web/src/main/java/com/greatonce/oms/web/controller/trade/SalesOrderDetailController.java"
PAYMENT_CONTROLLER = "oms-web/src/main/java/com/greatonce/oms/web/controller/trade/SalesOrderPaymentController.java"
REFUND_CONTROLLER = "oms-web/src/main/java/com/greatonce/oms/web/controller/trade/RefundApplyOrderController.java"
SALES_VIEW = "oms3-web/src/views/trade/sales"
REFUND_VIEW = "oms3-web/src/views/trade/aftersale/apply"

READ = "read"
WRITE = "write"


BASE_PRECONDITIONS = ("目标环境、认证、租户和店铺都已给出", "店铺在本次允许范围内")
ORDER_PRECONDITIONS = BASE_PRECONDITIONS + ("订单已核验属于本次店铺",)
LINE_PRECONDITIONS = ORDER_PRECONDITIONS + ("明细已核验属于这张订单",)


def _read(
    name, title, method, path, source, outputs, *,
    inputs=(), view=SALES_VIEW, body=False, preconditions=BASE_PRECONDITIONS, verify=None,
):
    return {
        "name": name,
        "title": title,
        "effect": READ,
        "method": method,
        "path": path,
        "body": body,
        "source": source,
        "view": view,
        "inputs": inputs,
        "outputs": outputs,
        "environment": "OMS3 测试环境",
        "permission": "能查看该店铺的订单",
        "preconditions": list(preconditions),
        "side_effect": "不改订单、不改库存、不发生资金动作",
        "risk": "低",
        "idempotent": True,
        "timeout_s": 20,
        "retries": 0,
        "verify": verify or "响应字段和映射一致，并且店铺仍在允许范围内",
        "compensation": "只读，无需补偿",
    }


def _write(name, title, method, path, source, risk, side_effect, compensation, inputs, *, money=False):
    item = _read(name, title, method, path, source, (), inputs=inputs)
    item.update({
        "effect": WRITE,
        "side_effect": side_effect,
        "risk": risk,
        "money": money,
        "idempotent": False,
        "permission": "能修改该店铺的订单",
        "verify": "执行后要用另一条只读能力复核，不能用这次写操作的返回值代替",
        "compensation": compensation,
    })
    return item


CAPABILITIES = {
    item["name"]: item
    for item in (
        _read(
            "candidate_orders", "候选订单", "GET", "/trade/sales", f"{SALES_CONTROLLER}:465",
            ("salesOrderId", "salesOrderCode", "storeId", "status", "tradeId", "payStatus"),
            inputs=("store_id", "page_size", "status"),
        ),
        _read(
            "order_detail", "订单详情", "GET", "/trade/sales/{sales_order_id}", f"{SALES_CONTROLLER}:268",
            ("salesOrderId", "salesOrderCode", "storeId", "status", "tradeId", "payStatus"),
            inputs=("store_id", "sales_order_id"),
        ),
        _read(
            "order_lines", "订单明细", "GET", "/trade/sales/{sales_order_id}/detail", f"{DETAIL_CONTROLLER}:78",
            ("salesOrderDetailId", "quantity", "status"),
            inputs=("store_id", "sales_order_id"),
            preconditions=ORDER_PRECONDITIONS,
            verify="先核验订单属于本次店铺，再核对响应字段",
        ),
        _read(
            "payments", "支付明细", "GET", "/trade/sales/{sales_order_id}/payment", f"{PAYMENT_CONTROLLER}:32",
            ("salesOrderPaymentId", "salesOrderId", "payType", "actualAmount"),
            inputs=("store_id", "sales_order_id"),
            preconditions=ORDER_PRECONDITIONS,
            verify="先核验订单属于本次店铺，再核对响应字段",
        ),
        _read(
            "refundable_quantity", "售后额度", "POST", "/trade/refund/apply/checkApplySkusQuantity",
            f"{REFUND_CONTROLLER}:150",
            ("skuCode", "applyQuantity", "remainingAvailableQuantity", "exceed"),
            inputs=("store_id", "sales_order_id", "sales_order_detail_id", "apply_quantity", "sku_code"),
            view=REFUND_VIEW, body=True,
            preconditions=LINE_PRECONDITIONS,
            verify="先核验订单和明细属于本次店铺，再核对额度与申请一致",
        ),
        _read(
            "refund_apply_verify", "退款申请核验", "GET",
            "/trade/refund/apply/listRefundApplyBySalesOrderId/{sales_order_id}",
            f"{REFUND_CONTROLLER}:403",
            ("refundApplyOrderId", "storeId", "status"),
            inputs=("store_id", "sales_order_id"),
            view=REFUND_VIEW,
            preconditions=ORDER_PRECONDITIONS,
            verify="先核验订单属于本次店铺，再核对响应字段",
        ),
        _write(
            "create_order", "手工创建订单", "POST", "/trade/sales/manualCreate", f"{SALES_CONTROLLER}:349",
            "中", "会新建一张订单", "没有安全的取消接口。写过之后若后续失败，保留并隔离新建订单",
            ("store_id",),
        ),
        _write(
            "copy_order", "复制订单", "POST", "/trade/sales/copySalesOrder/{sales_order_id}",
            f"{SALES_CONTROLLER}:1114",
            "中", "会按原订单复制出一张新订单", "没有安全的取消接口。写过之后若后续失败，保留并隔离复制结果",
            ("store_id", "sales_order_id"),
        ),
        _write(
            "audit_order", "审核订单", "PUT", "/trade/sales/{sales_order_id}/audit", f"{SALES_CONTROLLER}:587",
            "中", "会改变订单审核状态", "失败时停住，不继续配货。已经审核的订单保留并隔离",
            ("store_id", "sales_order_id", "version"),
        ),
        _write(
            "dispatch_order", "配货", "POST", "/trade/sales/{sales_order_id}/manualDispatch",
            f"{SALES_CONTROLLER}:862",
            "高", "会占用库存并生成配货", "不能安全取消配货。已经配货的订单保留并隔离",
            ("store_id", "sales_order_id", "warehouse_id"),
        ),
        _write(
            "ship_order", "线下发货", "POST", "/trade/sales/{sales_order_id}/offlineDelivery",
            f"{SALES_CONTROLLER}:966",
            "高", "会把订单推进到发货，不产生退款资金", "不能隐式取消发货。已经发货的订单保留并隔离",
            ("store_id", "sales_order_id", "version"),
        ),
    )
}
