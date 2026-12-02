import json
from datetime import timedelta

import pytest

from qa_platform.adapters.oms3.adapter import (
    APPROVE_BLOCK,
    WRITE_BLOCK,
    AdapterError,
    approve,
    commit_step,
    execute,
)
from qa_platform.adapters.oms3.catalog import CAPABILITIES
from qa_platform.adapters.oms3.prepare import UrllibTransport, build_partial_refund, perform
from qa_platform.runner.db import propose_sql
from qa_platform.runner.prep import (
    CHANGED,
    EXPIRED,
    PASTED,
    UNAPPROVED,
    WHITELIST,
    PrepError,
    compile_plan,
    continue_prep,
)
from qa_platform.store import ApprovalError, approve_review, read_state, write_json
from tests.conftest import auth, complete_body, git_repo

RUN = "run-abc123abc123"
TOKEN = "tenant-secret-token"
STORE = "9"
NEW_ORDER = "21"
PRIVATE = ("13800000000", "某路", "张三", "mobile", "address", "contact")
ENV = {
    "base_url": "https://oms-test.example",
    "token": TOKEN,
    "tenant": "oms3-test",
    "store_ids": [STORE],
    "allowed_hosts": ["oms-test.example"],
}


class RouteTransport:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def request(self, method, url, *, headers, query, body):
        self.calls.append({
            "method": method,
            "url": url,
            "headers": headers,
            "query": query,
            "body": body,
        })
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


def chain_routes(*, audit_status=200):
    order = {
        "salesOrderId": int(NEW_ORDER),
        "salesOrderCode": "SO21",
        "storeId": int(STORE),
        "status": "DELIVERED",
        "tradeId": "T-21",
        "payStatus": "PAID",
        "version": 4,
        "mobile": "13800000000",
        "address": "某路 1 号",
        "contact": "张三",
    }
    return {
        "/trade/sales/copySalesOrder/15": {
            "salesOrderId": int(NEW_ORDER),
            "storeId": int(STORE),
            "version": 1,
            "mobile": "13800000000",
            "address": "某路 1 号",
            "contact": "张三",
        },
        "/trade/sales/21/detail": {"data": [{
            "salesOrderDetailId": 101,
            "quantity": 2,
            "status": "DELIVERED",
        }]},
        "/trade/sales/21/payment": {"data": [{
            "salesOrderPaymentId": 7,
            "salesOrderId": int(NEW_ORDER),
            "payType": "ONLINE",
            "actualAmount": 10,
        }]},
        "/trade/sales/21/audit": (audit_status, {}),
        "/trade/sales/21/manualDispatch": {},
        "/trade/sales/21/offlineDelivery": {},
        "/trade/refund/apply/checkApplySkusQuantity": [{
            "skuCode": "SKU-1",
            "applyQuantity": 1,
            "remainingAvailableQuantity": 2,
            "exceed": False,
        }],
        "/trade/sales/21": order,
    }


def run_state(*, writable=None, allowed=None):
    return {
        "id": RUN,
        "project_id": "prj-111111111111",
        "base_url": "https://oms-test.example",
        "allowed_hosts": ["oms-test.example"],
        "allowed_databases": ["oms3_onlinepublish_biz"] if allowed is None else allowed,
        "writable_databases": [] if writable is None else writable,
        "review": None,
        "approvals": [],
        "events": [],
        "exit_code": None,
    }


def make_run(tmp_path, **state_kwargs):
    run = tmp_path / "runs" / RUN
    run.mkdir(parents=True)
    write_json(run / "state.json", run_state(**state_kwargs))
    return run


def make_plan(run, *, include_start_sql=False, database=""):
    plan = build_partial_refund(
        run_id=RUN,
        state=read_state(run),
        tenant="oms3-test",
        store_id=STORE,
        template_order_id="15",
        warehouse_id="3",
        sku_code="SKU-1",
        apply_quantity=1,
        include_start_sql=include_start_sql,
        database=database,
    )
    return plan


def approve_plan(run, plan):
    from qa_platform.runner.prep import propose

    propose(run, plan)
    review = read_state(run)["review"]
    approve_review(run, {"review_id": review["id"]})
    return plan


def business_writes(calls):
    found = []
    for call in calls:
        url = call["url"]
        if (
            "copySalesOrder" in url
            or url.endswith("/audit")
            or "manualDispatch" in url
            or "offlineDelivery" in url
        ):
            found.append((call["method"], url, call["body"]))
    return found


def test_partial_refund_plan_copies_then_stops_before_money(tmp_path):
    run = make_run(tmp_path)
    plan = make_plan(run)
    assert plan["title"] == "部分退款起始订单"
    assert plan["run_id"] == RUN
    assert [step["id"] for step in plan["steps"]] == [
        "copy", "lines_for_dispatch", "audit", "dispatch", "ship",
        "detail", "lines", "payments", "refundable",
    ]
    assert [step["capability"] for step in plan["steps"]] == [
        "copy_order", "order_lines", "audit_order", "dispatch_order", "ship_order",
        "order_detail", "order_lines", "payments", "refundable_quantity",
    ]
    assert all(step["idempotency_key"] == f"{RUN}:{step['id']}" for step in plan["steps"])
    assert "create_order" not in {step["capability"] for step in plan["steps"]}
    writes = [step for step in plan["steps"] if step["effect"] == "write"]
    assert [step["capability"] for step in writes] == [
        "copy_order", "audit_order", "dispatch_order", "ship_order",
    ]
    assert all("refund" not in step["path"] for step in writes)
    dumped = json.dumps(plan, ensure_ascii=False)
    assert TOKEN not in dumped
    assert "token" not in plan


def test_start_sql_is_rendered_and_pasted_sql_is_refused(tmp_path):
    run = make_run(tmp_path)
    plan = make_plan(run, include_start_sql=True, database="oms3_onlinepublish_biz")
    sql_step = plan["steps"][0]
    assert sql_step["id"] == "start"
    assert sql_step["effect"] == "sql"
    assert sql_step["table"] == "qa_platform_start"
    assert sql_step["statement"] == (
        "INSERT INTO `qa_platform_start` (`run_key`, `ready`) "
        f"VALUES ('{RUN}', 1)"
    )
    assert sql_step["expected_rows"] == 1
    assert sql_step["rollback"] == "isolate"
    assert sql_step["purpose"] == "起始状态"
    assert sql_step["parameters"] == {"run_key": RUN}
    with pytest.raises(PrepError, match=PASTED):
        compile_plan(
            run_id=RUN,
            intent="partial_refund",
            adapter="oms3-trade-1",
            scope=plan["scope"],
            steps=[{"id": "start", "effect": "sql", "statement": "INSERT INTO t VALUES (1)"}],
            relations=[],
            catalog=CAPABILITIES,
        )
    with pytest.raises(PrepError, match=PASTED):
        compile_plan(
            run_id=RUN,
            intent="partial_refund",
            adapter="oms3-trade-1",
            scope=plan["scope"],
            steps=[{"id": "copy", "capability": "copy_order", "sql": "SELECT 1", "params": {}}],
            relations=[],
            catalog=CAPABILITIES,
        )


def test_gates_block_every_write(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_OMS_TOKEN", TOKEN)
    run = make_run(tmp_path)
    plan = make_plan(run)
    transport = RouteTransport(chain_routes())
    sql_calls = []

    def sql_commit(*args):
        sql_calls.append(args)
        raise AssertionError("sql")

    blocked = perform(
        run, plan, transport=transport, sql_commit=sql_commit, query=lambda *_args: [{"x": 1}],
    )
    assert blocked["status"] == "blocked"
    assert blocked["reason"] == UNAPPROVED
    assert transport.calls == []
    assert sql_calls == []

    approve_plan(run, plan)
    saved = read_state(run)
    stamp = saved["approvals"][-1]["approved_at"]
    from datetime import datetime
    later = datetime.fromisoformat(stamp) + timedelta(minutes=31)
    expired = perform(
        run, plan, transport=transport, sql_commit=sql_commit,
        query=lambda *_args: [{"x": 1}], now=lambda: later,
    )
    assert expired["reason"] == EXPIRED
    assert transport.calls == []

    changed = json.loads(json.dumps(plan))
    for step in changed["steps"]:
        if step["id"] == "dispatch":
            step["params"]["warehouse_id"] = "8"
    write_json(run / "prep.json", {**json.loads((run / "prep.json").read_text(encoding="utf-8")), "plan": changed})
    mismatched = perform(
        run, changed, transport=transport, sql_commit=sql_commit, query=lambda *_args: [{"x": 1}],
    )
    assert mismatched["reason"] == CHANGED
    assert transport.calls == []

    sql_run = make_run(tmp_path / "sql-run", writable=[])
    sql_plan = make_plan(sql_run, include_start_sql=True, database="oms3_onlinepublish_biz")
    approve_plan(sql_run, sql_plan)
    sql_transport = RouteTransport(chain_routes())
    refused = perform(
        sql_run, sql_plan, transport=sql_transport, sql_commit=sql_commit,
        query=lambda *_args: [{"x": 1}],
    )
    assert refused["reason"] == WHITELIST
    assert sql_transport.calls == []
    assert sql_calls == []


def test_approved_chain_verifies_relations_and_drops_private_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_OMS_TOKEN", TOKEN)
    run = make_run(tmp_path, writable=["oms3_onlinepublish_biz"])
    plan = make_plan(run)
    approve_plan(run, plan)
    transport = RouteTransport(chain_routes())
    outcome = perform(run, plan, transport=transport, sql_commit=lambda *_args: None, query=lambda *_args: [])
    assert outcome["status"] == "ready"
    assert outcome["verified"] is True
    assert outcome["produced"] == [{
        "object_type": "sales_order",
        "business_id": NEW_ORDER,
        "step": "copy",
    }]
    writes = business_writes(transport.calls)
    assert [item[0] for item in writes] == ["POST", "PUT", "POST", "POST"]
    copy, audit, dispatch, ship = writes
    assert copy[1].endswith("/trade/sales/copySalesOrder/15")
    assert copy[2] is None
    assert audit[1].endswith("/trade/sales/21/audit")
    assert list(audit[2]) == ["salesOrderId", "version"]
    assert audit[2] == {"salesOrderId": 21, "version": 4}
    assert dispatch[1].endswith("/manualDispatch")
    assert list(dispatch[2]) == ["salesOrderId", "warehouseId", "details"]
    assert dispatch[2]["details"] == [{
        "salesOrderId": 21,
        "salesOrderDetailId": 101,
        "quantity": 2,
        "warehouseId": 3,
    }]
    assert ship[1].endswith("/offlineDelivery")
    assert list(ship[2]) == ["salesOrderId", "version", "giftFlag"]
    assert ship[2]["giftFlag"] is False
    for call in transport.calls:
        blob = json.dumps(call["body"], ensure_ascii=False) if call["body"] is not None else ""
        for word in PRIVATE:
            assert word not in blob
    stored = (run / "prep.json").read_text(encoding="utf-8")
    for word in ("13800000000", "某路", "张三", TOKEN):
        assert word not in stored
    assert "refund" not in "".join(
        step["path"] for step in plan["steps"] if step["effect"] == "write"
    )


def test_start_sql_runs_before_http_only_on_the_whitelist(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_OMS_TOKEN", TOKEN)
    run = make_run(tmp_path, writable=["oms3_onlinepublish_biz"])
    plan = make_plan(run, include_start_sql=True, database="oms3_onlinepublish_biz")
    approve_plan(run, plan)
    seen = []
    transport = RouteTransport(chain_routes())
    original = transport.request

    def request(method, url, *, headers, query, body):
        seen.append("http")
        return original(method, url, headers=headers, query=query, body=body)

    transport.request = request

    def sql_commit(database, statement, expected):
        seen.append("sql")
        assert database == "oms3_onlinepublish_biz"
        assert statement.startswith("INSERT INTO `qa_platform_start`")
        assert expected == 1

    def query(database, sql):
        seen.append("verify")
        assert database == "oms3_onlinepublish_biz"
        assert sql.startswith("SELECT `run_key` FROM `qa_platform_start`")
        return [{"run_key": RUN}]

    outcome = perform(run, plan, transport=transport, sql_commit=sql_commit, query=query)
    assert outcome["status"] == "ready"
    assert seen[0] == "sql"
    assert seen[1] == "verify"
    assert "http" in seen[2:]


def test_failed_audit_isolates_the_copied_order(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_OMS_TOKEN", TOKEN)
    run = make_run(tmp_path)
    plan = make_plan(run)
    approve_plan(run, plan)
    transport = RouteTransport(chain_routes(audit_status=500))
    outcome = perform(run, plan, transport=transport, sql_commit=lambda *_args: None, query=lambda *_args: [])
    assert outcome["status"] == "isolated"
    assert outcome["produced"][0]["business_id"] == NEW_ORDER
    assert not any("manualDispatch" in call["url"] for call in transport.calls)
    assert not any("offlineDelivery" in call["url"] for call in transport.calls)
    stored = json.loads((run / "prep.json").read_text(encoding="utf-8"))
    assert stored["status"] == "isolated"
    assert stored["produced"][0]["business_id"] == NEW_ORDER
    assert "DELETE" not in json.dumps(stored)


def test_second_execute_does_not_resend_writes(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_OMS_TOKEN", TOKEN)
    run = make_run(tmp_path)
    plan = make_plan(run)
    approve_plan(run, plan)
    transport = RouteTransport(chain_routes())
    first = perform(run, plan, transport=transport, sql_commit=lambda *_args: None, query=lambda *_args: [])
    assert first["status"] == "ready"
    sent = business_writes(transport.calls)
    second = perform(run, plan, transport=transport, sql_commit=lambda *_args: None, query=lambda *_args: [])
    assert second["status"] == "ready"
    assert business_writes(transport.calls) == sent


def test_create_and_unapproved_writes_still_do_not_send(tmp_path):
    transport = RouteTransport(chain_routes())
    created = commit_step(
        "create_order", {"store_id": STORE}, ENV, transport, body_fields=["salesOrderId"],
    )
    assert created["sent"] is False
    assert "手工创建" in created["reason"]
    for name in ("create_order", "copy_order", "audit_order", "dispatch_order", "ship_order"):
        params = {"store_id": STORE}
        if name != "create_order":
            params["sales_order_id"] = "15"
        result = execute(name, params, ENV, transport)
        assert result["reason"] == WRITE_BLOCK
        assert result["verified"] is False
    assert transport.calls == []
    with pytest.raises(AdapterError, match=APPROVE_BLOCK):
        approve({"approved": False})
    with pytest.raises(ApprovalError) as caught:
        propose_sql(tmp_path, {"sql": "UPDATE bills SET status = 'x'"})
    assert caught.value.status == 409
    assert str(caught.value) == "数据库只能查询，不能改数"


def test_continue_prep_without_token_does_not_connect(tmp_path, monkeypatch):
    monkeypatch.delenv("QA_OMS_TOKEN", raising=False)
    called = {"n": 0}

    def request(self, *args, **kwargs):
        called["n"] += 1
        raise AssertionError("should not connect")

    monkeypatch.setattr(UrllibTransport, "request", request)
    run = make_run(tmp_path)
    plan = make_plan(run)
    approve_plan(run, plan)
    code = continue_prep(run)
    assert code == 2
    assert called["n"] == 0
    stored = json.loads((run / "prep.json").read_text(encoding="utf-8"))
    assert "认证" in stored["reason"]
    assert any("认证" in event.get("basis", "") for event in read_state(run)["events"])


def test_ready_prep_returns_to_the_test_pipeline(tmp_path):
    run = make_run(tmp_path)
    assert continue_prep(run) is None
    write_json(run / "prep.json", {
        "plan": {"kind": "data_prep"},
        "status": "ready",
        "completed": {},
        "produced": [],
        "evidence": [],
        "reason": "",
    })
    assert continue_prep(run) is None


def test_api_opens_one_approval_and_refuses_pasted_sql(client, app, var_dir, monkeypatch, tmp_path):
    launched = []

    def fake_launch(*args, **kwargs):
        launched.append((args, kwargs))

    monkeypatch.setattr("qa_platform.api.launch", fake_launch)
    run = var_dir / "runs" / RUN
    run.mkdir(parents=True)
    write_json(run / "state.json", run_state())
    headers = auth(app)
    pasted = client.post(
        f"/api/runs/{RUN}/data-prep",
        headers=headers,
        json={"sql": "INSERT INTO t VALUES (1)"},
    )
    assert pasted.status_code == 400
    assert pasted.json()["error"] == "不能带上现成的 SQL"
    secret = client.post(
        f"/api/runs/{RUN}/data-prep",
        headers=headers,
        json={"token": TOKEN},
    )
    assert secret.status_code == 400
    assert secret.json()["error"] == "不能把令牌写入造数计划"
    created = client.post(
        f"/api/runs/{RUN}/data-prep",
        headers=headers,
        json={
            "adapter": "oms3",
            "intent": "partial_refund",
            "tenant": "oms3-test",
            "store_id": STORE,
            "template_order_id": "15",
            "warehouse_id": "3",
            "sku_code": "SKU-1",
            "apply_quantity": 1,
        },
    )
    assert created.status_code == 200
    assert created.json()["review"]["kind"] == "data_prep"
    assert launched == []
    review_id = created.json()["review"]["id"]
    extra = client.post(
        f"/api/runs/{RUN}/approvals",
        headers=headers,
        json={"review_id": review_id, "note": "多了"},
    )
    assert extra.status_code == 400
    approved = client.post(
        f"/api/runs/{RUN}/approvals",
        headers=headers,
        json={"review_id": review_id},
    )
    assert approved.status_code == 200
    assert approved.json()["review"] is None
    assert len(launched) == 1

    repo = git_repo(tmp_path / "repo")
    body = complete_body(repo)
    body["writable_databases"] = ["not_in_list"]
    project = client.post("/api/projects", headers=headers, json=body)
    assert project.status_code == 201
    checked = client.post(f"/api/projects/{project.json()['id']}/validate", headers=headers)
    assert checked.status_code == 200
    assert any(item["code"] == "writable_databases" for item in checked.json()["errors"])
    assert any("库名单" in item["message"] for item in checked.json()["errors"])
