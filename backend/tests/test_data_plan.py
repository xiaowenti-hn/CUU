import json

import pytest

from qa_platform.runner.data_plan import (
    HARVEST_VALUE,
    PAGE_BLOCK,
    SQL_BLOCK,
    assess_items,
    case_value_flags,
    compile_select,
    ensure_assessed,
    ensure_proposed_data_plan,
)
from qa_platform.runner.db import propose_sql
from qa_platform.runner.main import main
from qa_platform.runner.planner import validate_plan
from qa_platform.runner.sql_grammar import assert_read_only
from qa_platform.store import ApprovalError, find_approval, review_digest, write_json

PATH = "BillController.java"
REQUIREMENT = "交易号可以查询"
DB = "bfrs_uat"


def shell() -> dict:
    return {
        "ui": {"seed_object_count": 0, "pages": []},
        "open": [],
        "source": {
            "model": "m",
            "request_id": "1",
            "requirement_id": "R1",
            "commits": [],
            "files": [PATH],
        },
    }


def click(name: str = "查询") -> dict:
    return {
        "phase": "test",
        "action": "click",
        "role": "button",
        "name": name,
        "locator_status": "ready",
    }


def typed(name: str = "交易号") -> dict:
    return {
        "phase": "test",
        "action": "type",
        "role": "textbox",
        "name": name,
        "locator_status": "ready",
        "value": "使用库里已有数据",
    }


def page_plan() -> dict:
    doc = shell()
    doc["data_plan"] = {
        "acceptances": [{"id": "A1", "expect": "页面能按条件查出结果"}],
        "items": [{
            "id": "D1",
            "acceptance_id": "A1",
            "evidence": "page",
            "purpose": "require",
            "prepare": "none",
            "needs": [],
            "blockers": [],
        }],
    }
    doc["cases"] = [{
        "id": "C1",
        "acceptance_id": "A1",
        "data_plan_id": "D1",
        "title": "打开查询",
        "goal": "页面上能看到查询结果",
        "start": "",
        "expect_text": ["查询结果"],
        "steps": [click()],
    }]
    doc["checks"] = []
    return doc


def check(check_id: str = "K1") -> dict:
    return {
        "id": check_id,
        "kind": "table",
        "table": "bills",
        "pk": ["id"],
        "state_field": "status",
        "source": f"{PATH}:12",
    }


def where(column: str = "trade_id", op: str = "eq", value: str = "T1", source: str | None = None) -> dict:
    clause = {
        "column": column,
        "op": op,
        "source": source or "requirement:交易号可以查询",
    }
    if op != "is_null":
        clause["value"] = value
    return clause


def table_item(item_id: str = "D2", **overrides) -> dict:
    item = {
        "id": item_id,
        "acceptance_id": "A1",
        "evidence": "table",
        "purpose": "require",
        "prepare": "reuse",
        "needs": [],
        "blockers": [],
        "table": "bills",
        "check_id": "K1",
        "where": [where()],
    }
    item.update(overrides)
    return item


def case(case_id: str, plan_id: str, steps: list, check_id: str | None = None) -> dict:
    body = {
        "id": case_id,
        "acceptance_id": "A1",
        "data_plan_id": plan_id,
        "title": case_id,
        "goal": "页面上能看到查询结果",
        "start": "",
        "expect_text": ["查询结果"],
        "steps": steps,
    }
    if check_id:
        body["check_id"] = check_id
        body["pk_columns"] = ["id"]
    return body


def mixed_plan(**item_overrides) -> dict:
    doc = shell()
    doc["data_plan"] = {
        "acceptances": [{"id": "A1", "expect": "交易号可以查询"}],
        "items": [
            {
                "id": "D1",
                "acceptance_id": "A1",
                "evidence": "page",
                "purpose": "require",
                "prepare": "none",
                "needs": [],
                "blockers": [],
            },
            table_item(**item_overrides),
        ],
    }
    doc["cases"] = [
        case("C1", "D1", [click()]),
        case("C2", "D2", [typed()], "K1"),
    ]
    doc["checks"] = [check()]
    return doc


def checked(doc: dict, **kwargs) -> list[str]:
    return validate_plan(
        doc,
        allowed_commits=set(),
        material_files={PATH},
        allowed_databases=[DB],
        requirement=REQUIREMENT,
        table_columns={"bills": ["trade_id", "id", "status"]},
        **kwargs,
    )


def approved_run(tmp, plan: dict, allowed: list[str] | None = None):
    run = tmp / "run"
    run.mkdir()
    write_json(run / "plan.json", plan)
    write_json(run / "state.json", {
        "id": "run",
        "stage": "plan",
        "exit_code": 4,
        "review": None,
        "allowed_databases": [DB] if allowed is None else allowed,
        "base_url": "https://bill.example",
        "events": [],
        "stop_reason": "",
        "approvals": [{
            "id": "p" * 32,
            "kind": "plan",
            "digest": review_digest("plan", plan),
            "payload": plan,
        }],
    })
    return run


class Result:
    def __init__(self, stdout: str, returncode: int = 0, stderr: str = ""):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def live_columns(database: str, table: str):
    assert database == DB
    if table != "bills":
        return None
    return {"table": "bills", "columns": ["trade_id", "id", "status"]}


def old_plan() -> dict:
    doc = shell()
    doc["ui"]["seed_object_count"] = 1
    doc["cases"] = [{
        "id": "C1",
        "title": "确认退款",
        "goal": "页面上能看到这一笔已经退款",
        "start": "",
        "expect_text": ["已退款"],
        "check_id": "K1",
        "pk_columns": ["detail_id"],
        "steps": [click("提交退款确认")],
    }]
    doc["checks"] = [{
        "id": "K1",
        "kind": "table",
        "table": "refunds",
        "pk": ["detail_id"],
        "state_field": "status",
        "source": f"{PATH}:4",
    }]
    return doc


def test_live_column_spelling_is_kept():
    doc = mixed_plan()
    doc["checks"][0]["pk"] = ["ID"]
    doc["checks"][0]["state_field"] = "Status"
    doc["cases"][1]["pk_columns"] = ["id"]
    doc["data_plan"]["items"][1]["where"] = [where("Trade_Id")]
    assert checked(doc) == []
    assert doc["checks"][0]["pk"] == ["id"]
    assert doc["checks"][0]["state_field"] == "status"
    assert doc["cases"][1]["pk_columns"] == ["id"]
    assert doc["data_plan"]["items"][1]["where"][0]["column"] == "trade_id"


def test_page_plan_has_no_table_check():
    doc = page_plan()
    assert checked(doc) == []
    assert doc["checks"] == []
    assert "check_id" not in doc["cases"][0]


def test_page_case_with_check_id_is_rejected():
    doc = page_plan()
    doc["cases"][0]["check_id"] = "K1"
    errors = checked(doc)
    assert any("不要写 check_id" in item for item in errors)


def test_missing_checks_are_rebuilt_from_the_page_index():
    doc = mixed_plan()
    doc["ui"]["pages"] = [{"title_text": "账单", "path": ""}]
    doc["ui"]["surfaces"] = ["已有页签"]
    doc["cases"] = [doc["cases"][1]]
    doc["cases"][0]["start"] = "账单 - 已有页签"
    doc["cases"][0]["check_id"] = "K9"
    doc["cases"][0]["pk_columns"] = ["trade_id"]
    doc["data_plan"]["items"][1]["check_id"] = "K9"
    doc["data_plan"]["items"][1]["where"] = [{
        "column": "not_a_column", "op": "eq", "value": "", "source": "",
    }]
    del doc["checks"]
    pages = [{
        "tab": "已有页签", "route": "/bill", "mapping": "/a", "class_name": "Bill",
        "table": "bills", "source": f"{PATH}:12", "filters": [],
    }]
    errors = validate_plan(
        doc,
        allowed_commits=set(),
        material_files={PATH},
        allowed_databases=[DB],
        requirement=REQUIREMENT,
        has_images=True,
        page_index=pages,
        table_columns={"bills": ["trade_id", "id", "status"]},
    )
    assert errors == []
    assert doc["checks"][0]["id"] == "K9"
    assert doc["checks"][0]["table"] == "bills"
    assert doc["checks"][0]["pk"] == ["trade_id"]
    assert doc["checks"][0]["source"] == f"{PATH}:12"
    assert doc["cases"][0]["pk_columns"] == ["trade_id"]
    assert doc["data_plan"]["items"][1]["where"][0]["column"] == "trade_id"
    assert doc["data_plan"]["items"][1]["where"][0]["source"] == f"{PATH}:12"


def test_shared_data_plan_is_split_per_check():
    doc = mixed_plan()
    doc["data_plan"]["items"] = [table_item("D1", check_id="K1")]
    doc["cases"] = []
    doc["checks"] = []
    tables = (
        ("bills", "trade_id"),
        ("other_bills", "shop_bill_id"),
        ("third_bills", "third_id"),
    )
    for index, (table, column) in enumerate(tables, start=1):
        check_id = f"K{index}"
        doc["checks"].append({
            "id": check_id,
            "kind": "table",
            "table": table,
            "pk": [column],
            "state_field": column,
            "source": f"{PATH}:{index}",
        })
        body = case(f"C{index}", "D1", [click()], check_id)
        body["pk_columns"] = [column]
        if index == 3:
            del body["data_plan_id"]
        doc["cases"].append(body)
    columns = {
        "bills": ["trade_id", "id", "status"],
        "other_bills": ["shop_bill_id", "status"],
        "third_bills": ["third_id"],
    }

    def run():
        return validate_plan(
            doc,
            allowed_commits=set(),
            material_files={PATH},
            allowed_databases=[DB],
            requirement=REQUIREMENT,
            table_columns=columns,
        )

    assert run() == []
    linked = {row["id"]: row["data_plan_id"] for row in doc["cases"]}
    assert linked["C1"] == "D1"
    assert linked["C2"] != "D1"
    assert linked["C3"] not in {"", "D1", linked["C2"]}
    saved = {row["id"]: row for row in doc["data_plan"]["items"]}
    assert saved[linked["C2"]]["check_id"] == "K2"
    assert saved[linked["C2"]]["table"] == "other_bills"
    assert saved[linked["C2"]]["where"][0]["column"] == "shop_bill_id"
    assert saved[linked["C2"]]["where"][0]["value"] == HARVEST_VALUE
    assert saved[linked["C3"]]["check_id"] == "K3"
    count = len(doc["data_plan"]["items"])
    assert run() == []
    assert len(doc["data_plan"]["items"]) == count


def test_missing_checks_without_an_index_still_fails():
    doc = old_plan()
    del doc["checks"]
    assert any("缺少 checks" in item for item in checked(doc))


def test_old_plan_still_requires_a_check():
    doc = old_plan()
    assert checked(doc) == []
    doc["checks"] = []
    assert any("checks 至少一条" in item for item in checked(doc))


def test_old_approval_does_not_cover_a_changed_plan():
    original = old_plan()
    changed = old_plan()
    changed["data_plan"] = page_plan()["data_plan"]
    assert review_digest("plan", original) != review_digest("plan", changed)
    state = {"approvals": [{
        "kind": "plan",
        "digest": review_digest("plan", original),
        "payload": original,
    }]}
    assert find_approval(state, "plan", original) is not None
    assert find_approval(state, "plan", changed) is None


def test_missing_source_and_unknown_column_are_specific():
    doc = mixed_plan()
    doc["data_plan"]["items"][1]["where"] = [{"column": "trade_id", "op": "eq", "value": "T1"}]
    errors = checked(doc)
    assert any("trade_id" in item and "没有来源" in item for item in errors)

    doc = mixed_plan()
    doc["data_plan"]["items"][1]["where"] = [where("shop_id")]
    errors = checked(doc)
    assert any("shop_id" in item and "不在表 bills" in item for item in errors)


def test_blocker_cannot_be_an_executable_case():
    doc = page_plan()
    doc["data_plan"]["items"][0]["blockers"] = ["不知道前置条件"]
    errors = checked(doc)
    assert any("不能写成可执行用例" in item for item in errors)
    doc["cases"][0]["steps"] = []
    assert checked(doc) == []


def test_compile_select_is_read_only_and_quotes_values():
    item = table_item(where=[
        where("trade_id", "eq", "O'Hare"),
        {"column": "status", "op": "is_null", "source": f"{PATH}:12"},
    ])
    sql = compile_select(
        item,
        check(),
        table="bills",
        columns=["trade_id", "id", "status"],
    )
    assert sql.startswith("SELECT ")
    assert "O''Hare" in sql
    assert "IS NULL" in sql
    assert "LIMIT 50" in sql
    assert "INSERT" not in sql.upper()
    assert "UPDATE" not in sql.upper()
    assert_read_only(sql)


def test_page_plan_skips_the_database(tmp_path):
    run = approved_run(tmp_path, page_plan(), allowed=[])

    def executor(argv):
        raise AssertionError(argv)

    assert ensure_assessed(run, executor=executor) == 0
    saved = json.loads((run / "baseline.json").read_text(encoding="utf-8"))
    assert saved["strategy"] == "data_plan"
    assert saved["select_sql"] == {}
    assert saved["items"]["D1"]["status"] == "ready"
    assert not (run / "cases" / "C1" / "case.json").exists()


def test_missing_table_row_blocks_only_that_case(tmp_path):
    plan = mixed_plan()
    run = approved_run(tmp_path, plan)
    calls = []

    def query(database, sql):
        calls.append(sql)
        return []

    document = assess_items(plan, allowed=[DB], columns_for=live_columns, query=query)
    assert document["strategy"] == "data_plan"
    assert document["items"]["D1"]["status"] == "ready"
    assert document["items"]["D2"]["status"] == "blocked"
    assert "没有查到行" in document["items"]["D2"]["reason"]
    assert "trade_id" in document["items"]["D2"]["reason"]
    assert calls and calls[0].startswith("SELECT ")
    assert "INSERT" not in calls[0].upper()
    write_json(run / "baseline.json", document)
    assert ensure_assessed(run, executor=lambda argv: (_ for _ in ()).throw(AssertionError(argv))) == 0
    blocked = json.loads((run / "cases" / "C2" / "case.json").read_text(encoding="utf-8"))
    assert blocked["status"] == "blocked"
    assert "没有查到行" in blocked["blocked_reason"]
    assert not (run / "cases" / "C1" / "case.json").exists()


def test_existing_rows_are_reused_read_only():
    plan = mixed_plan()
    seen = []

    def query(database, sql):
        seen.append((database, sql))
        assert_read_only(sql)
        return [{"trade_id": "T-9", "id": "15", "status": "ok"}]

    document = assess_items(plan, allowed=[DB], columns_for=live_columns, query=query)
    assert document["items"]["D2"]["status"] == "ready"
    assert document["test_values"]["D2"] == ["T-9"]
    assert document["test_values"]["K1"] == ["T-9"]
    assert seen[0][0] == DB
    assert "UPDATE" not in seen[0][1].upper()
    assert "INSERT" not in seen[0][1].upper()


def test_expected_absence_is_ready_and_existing_rows_block_that_case():
    plan = mixed_plan(purpose="expect_absent")

    def query(database, sql):
        return []

    ready = assess_items(plan, allowed=[DB], columns_for=live_columns, query=query)
    assert ready["items"]["D2"]["status"] == "ready"
    assert ready["test_values"]["D2"] == []
    assert "缺数据" not in ready["items"]["D2"]["reason"]
    values, empty, unqueried = case_value_flags(ready, {"data_plan_id": "D2", "check_id": "K1"})
    assert values == []
    assert empty is False
    assert unqueried is False

    def found(database, sql):
        return [{"trade_id": "T1", "id": "1", "status": "ok"}]

    blocked = assess_items(plan, allowed=[DB], columns_for=live_columns, query=found)
    assert blocked["items"]["D2"]["status"] == "blocked"
    assert "预期没有匹配行" in blocked["items"]["D2"]["reason"]
    assert "D2" not in blocked["test_values"]


def test_runtime_unknown_column_or_table_blocks_without_a_data_query():
    plan = mixed_plan()
    plan["data_plan"]["items"][1]["where"] = [where("shop_id")]
    calls = []

    def columns(database, table):
        return {"table": "bills", "columns": ["trade_id", "id", "status"]}

    def query(database, sql):
        calls.append(sql)
        return []

    document = assess_items(plan, allowed=[DB], columns_for=columns, query=query)
    assert document["items"]["D2"]["status"] == "blocked"
    assert "shop_id" in document["items"]["D2"]["reason"]
    assert "不在表 bills" in document["items"]["D2"]["reason"]
    assert calls == []

    def missing(database, table):
        return None

    gone = assess_items(plan, allowed=[DB], columns_for=missing, query=query)
    assert "不存在" in gone["items"]["D2"]["reason"]
    assert calls == []


def test_page_and_sql_prepare_are_still_refused():
    plan = shell()
    plan["data_plan"] = {
        "acceptances": [{"id": "A1", "expect": "交易号可以查询"}],
        "items": [
            table_item("D1", prepare="page", where=[]),
            table_item("D2", prepare="sql", check_id="K2", where=[]),
        ],
    }
    plan["cases"] = [
        case("C1", "D1", [click()], "K1"),
        case("C2", "D2", [click("保存")], "K2"),
    ]
    plan["checks"] = [check("K1"), check("K2")]
    plan["checks"][1]["id"] = "K2"
    calls = []
    document = assess_items(
        plan, allowed=[DB], columns_for=live_columns,
        query=lambda database, sql: calls.append(sql),
    )
    assert document["items"]["D1"]["reason"] == PAGE_BLOCK
    assert document["items"]["D2"]["reason"] == SQL_BLOCK
    assert calls == []
    assert "INSERT" not in json.dumps(document)
    with pytest.raises(ApprovalError) as caught:
        propose_sql(plan, {"sql": "UPDATE bills SET status = 'x'"})
    assert caught.value.status == 409
    assert str(caught.value) == "数据库只能查询，不能改数"


def test_expect_absent_does_not_skip_as_empty(tmp_path, monkeypatch):
    from qa_platform.runner.execute import _run_case

    captured = {}

    def fake(*args, **kwargs):
        captured["empty"] = kwargs["empty_data"]
        captured["unqueried"] = kwargs["unqueried"]
        return 0

    monkeypatch.setattr("qa_platform.runner.execute._think_and_act", fake)
    run = tmp_path / "run"
    run.mkdir()
    write_json(run / "state.json", {"events": [], "base_url": "https://bill.example"})
    write_json(run / "baseline.json", {
        "strategy": "data_plan",
        "items": {"D1": {"purpose": "expect_absent", "status": "ready"}},
        "test_values": {"D1": [], "K1": []},
    })

    class Hand:
        def query(self, *args, **kwargs):
            return ""

        def click(self, *args, **kwargs):
            return None

        def set_value(self, *args, **kwargs):
            return None

    case_body = {
        "id": "C1",
        "status": "waiting",
        "data_plan_id": "D1",
        "check_id": "K1",
        "steps": [typed()],
    }
    assert _run_case(
        run, {"events": []}, case_body, [], {}, "https://bill.example", Hand(), lambda prompt: {}, None,
    ) == 0
    assert captured == {"empty": False, "unqueried": False}


def test_old_flags_still_treat_an_empty_list_as_missing():
    values, empty, unqueried = case_value_flags({"test_values": {"K1": []}}, {"check_id": "K1"})
    assert values == []
    assert empty is True
    assert unqueried is False
    values, empty, unqueried = case_value_flags({"test_values": {"K2": ["A-1"]}}, {"check_id": "K1"})
    assert values is None
    assert empty is False
    assert unqueried is True


def test_page_plan_does_not_enter_the_old_baseline(tmp_path, monkeypatch):
    run = approved_run(tmp_path, page_plan(), allowed=[])
    called = {"baseline": 0, "execute": 0}

    def baseline(*args, **kwargs):
        called["baseline"] += 1
        raise AssertionError("old baseline")

    monkeypatch.setattr("qa_platform.runner.main.continue_baseline", baseline)
    monkeypatch.setattr("qa_platform.runner.main.read_secrets", lambda: ("k", "y"))
    monkeypatch.setattr("qa_platform.runner.main.finish_observed", lambda run_dir, code: code)

    class Product:
        def close(self):
            return None

    monkeypatch.setattr("qa_platform.runner.ocu.ProductSession", lambda: Product())

    def execute(run_dir, **kwargs):
        called["execute"] += 1
        assert kwargs["session"] is not None
        assert kwargs["model"] is not None
        return 0

    monkeypatch.setattr("qa_platform.runner.execute.execute_data_plan", execute)
    assert main(["--out", str(run)]) == 0
    assert called == {"baseline": 0, "execute": 1}
    saved = json.loads((run / "baseline.json").read_text(encoding="utf-8"))
    assert saved["strategy"] == "data_plan"


def test_old_plan_still_enters_baseline(tmp_path, monkeypatch):
    run = approved_run(tmp_path, old_plan())
    called = {"baseline": 0}

    def baseline(*args, **kwargs):
        called["baseline"] += 1
        return 2

    monkeypatch.setattr("qa_platform.runner.main.continue_baseline", baseline)
    monkeypatch.setattr(
        "qa_platform.runner.ocu.ProductSession",
        lambda: (_ for _ in ()).throw(AssertionError("session")),
    )
    assert main(["--out", str(run)]) == 2
    assert called["baseline"] == 1
    assert not (run / "baseline.json").exists()


def _select(item: dict) -> str:
    return compile_select(item, check(), table="bills", columns=["trade_id", "id", "status"])


def test_reuse_without_a_concrete_value_harvests_existing_rows():
    columns_source = "requirement:交易号可以查询"
    for value in (HARVEST_VALUE, "", None):
        doc = mixed_plan()
        clause = {"column": "trade_id", "op": "eq", "source": columns_source}
        if value is not None:
            clause["value"] = value
        doc["data_plan"]["items"][1]["where"] = [clause]
        assert checked(doc) == []
        sql = _select(doc["data_plan"]["items"][1])
        assert "IS NOT NULL" in sql
        assert "<> ''" in sql
        assert HARVEST_VALUE not in sql
        assert_read_only(sql)

    doc = mixed_plan()
    doc["data_plan"]["items"][1]["prepare"] = "none"
    doc["data_plan"]["items"][1]["where"] = [{
        "column": "trade_id", "op": "eq", "value": "", "source": columns_source,
    }]
    assert checked(doc) == []

    for value in ([], [HARVEST_VALUE], ""):
        doc = mixed_plan()
        doc["data_plan"]["items"][1]["where"] = [{
            "column": "trade_id", "op": "in", "value": value, "source": columns_source,
        }]
        assert checked(doc) == []
        sql = _select(doc["data_plan"]["items"][1])
        assert "IS NOT NULL" in sql
        assert "IN (" not in sql
        assert HARVEST_VALUE not in sql
        assert_read_only(sql)

    doc = mixed_plan(purpose="expect_absent")
    doc["data_plan"]["items"][1]["where"] = [where("trade_id", "eq", "")]
    assert any("要有字符串值" in item for item in checked(doc))

    doc = mixed_plan(purpose="expect_absent")
    doc["data_plan"]["items"][1]["where"] = [{
        "column": "trade_id", "op": "in", "value": [], "source": columns_source,
    }]
    assert any("要有字符串值" in item for item in checked(doc))

    doc = mixed_plan()
    doc["data_plan"]["items"][1]["prepare"] = "page"
    doc["data_plan"]["items"][1]["where"] = [where("trade_id", "eq", "")]
    assert any("要有字符串值" in item for item in checked(doc))

    doc = mixed_plan()
    doc["data_plan"]["items"][1]["where"] = [{"column": "trade_id", "op": "eq", "value": ""}]
    errors = checked(doc)
    assert any("没有来源" in item for item in errors)
    assert not any("要有字符串值" in item for item in errors)


def test_requirement_quote_falls_back_to_the_check_line():
    doc = mixed_plan()
    doc["data_plan"]["items"][1]["where"] = [{
        "column": "trade_id", "op": "eq", "value": "T1",
        "source": "requirement:按交易号查询",
    }]
    doc["data_plan"]["items"][1]["needs"] = [{
        "text": "要有一笔账单",
        "source": "requirement:按交易号查询",
    }]
    assert checked(doc) == []
    assert doc["data_plan"]["items"][1]["where"][0]["source"] == f"{PATH}:12"
    assert doc["data_plan"]["items"][1]["needs"][0]["source"] == f"{PATH}:12"

    doc = mixed_plan()
    doc["data_plan"]["items"][1]["where"] = [where(source="requirement:交易号")]
    assert checked(doc) == []
    assert doc["data_plan"]["items"][1]["where"][0]["source"] == "requirement:交易号"

    doc = mixed_plan()
    doc["checks"][0]["source"] = "missing.java:1"
    doc["data_plan"]["items"][1]["where"] = [{
        "column": "trade_id", "op": "eq", "value": "T1",
        "source": "requirement:按交易号查询",
    }]
    errors = checked(doc)
    assert any("不在需求正文里" in item for item in errors)
    assert doc["data_plan"]["items"][1]["where"][0]["source"] == "requirement:按交易号查询"

    doc = page_plan()
    doc["data_plan"]["items"][0]["needs"] = [{
        "text": "要能打开页面",
        "source": "requirement:按交易号查询",
    }]
    assert any("不在需求正文里" in item for item in checked(doc))

    doc = mixed_plan()
    doc["data_plan"]["items"][1]["where"] = [{
        "column": "trade_id", "op": "eq", "value": "T1",
        "source": "Controller.java:42",
    }]
    assert checked(doc) == []
    assert doc["data_plan"]["items"][1]["where"][0]["source"] == f"{PATH}:12"

    doc = mixed_plan()
    doc["data_plan"]["items"][1]["where"] = [{
        "column": "trade_id", "op": "eq", "value": "T1",
        "source": "Other.java:3",
    }]
    errors = validate_plan(
        doc,
        allowed_commits=set(),
        material_files={PATH, "Other.java"},
        allowed_databases=[DB],
        requirement=REQUIREMENT,
        table_columns={"bills": ["trade_id", "id", "status"]},
    )
    assert errors == []
    assert doc["data_plan"]["items"][1]["where"][0]["source"] == "Other.java:3"


def test_harvest_query_stores_returned_values():
    plan = mixed_plan()
    plan["data_plan"]["items"][1]["where"] = [{
        "column": "trade_id",
        "op": "eq",
        "value": HARVEST_VALUE,
        "source": "requirement:交易号可以查询",
    }]
    seen = []

    def query(database, sql):
        seen.append(sql)
        return [{"trade_id": "T-9", "id": "15", "status": "ok"}]

    document = assess_items(plan, allowed=[DB], columns_for=live_columns, query=query)
    assert "IS NOT NULL" in seen[0]
    assert "<> ''" in seen[0]
    assert HARVEST_VALUE not in seen[0]
    assert_read_only(seen[0])
    assert document["items"]["D2"]["status"] == "ready"
    assert document["test_values"]["D2"] == ["T-9"]
    assert document["test_values"]["K1"] == ["T-9"]

    blocked = assess_items(plan, allowed=[DB], columns_for=live_columns, query=lambda database, sql: [])
    assert blocked["items"]["D2"]["status"] == "blocked"
    assert "trade_id 有值" in blocked["items"]["D2"]["reason"]
    assert HARVEST_VALUE not in blocked["items"]["D2"]["reason"]


def test_missing_same_route_tab_is_added_from_the_index():
    doc = mixed_plan()
    doc["ui"]["pages"] = [{"title_text": "账单", "path": ""}]
    doc["ui"]["surfaces"] = ["已有页签"]
    doc["cases"] = [doc["cases"][1]]
    doc["cases"][0]["start"] = "账单 - 已有页签"
    doc["cases"][0]["steps"] = [click("已有页签"), typed()]
    doc["open"] = [
        {"id": "o1", "question": "漏掉的页签这次测不测？", "decision": ""},
        {"id": "o2", "question": "别的页面不在这一页。", "decision": ""},
    ]
    pages = [
        {
            "tab": "已有页签", "route": "/bill", "mapping": "/a", "class_name": "Bill",
            "table": "bills", "source": f"{PATH}:12", "filters": [],
        },
        {
            "tab": "漏掉的页签", "route": "/bill", "mapping": "/b", "class_name": "Other",
            "table": "other_bills", "source": "Other.java:3", "filters": [],
        },
        {
            "tab": "别的页面", "route": "/other", "mapping": "/c", "class_name": "Foreign",
            "table": "foreign_bills", "source": "Foreign.java:1", "filters": [],
        },
    ]
    columns = {
        "bills": ["trade_id", "id", "status"],
        "other_bills": ["shop_bill_id", "status"],
    }

    def run():
        return validate_plan(
            doc,
            allowed_commits=set(),
            material_files={PATH, "Other.java"},
            allowed_databases=[DB],
            requirement=REQUIREMENT,
            has_images=True,
            page_index=pages,
            table_columns=columns,
        )

    assert run() == []
    added = [case for case in doc["cases"] if case.get("start") == "账单 - 漏掉的页签"]
    assert len(added) == 1
    assert added[0]["steps"][0]["name"] == "漏掉的页签"
    assert added[0]["pk_columns"] == ["shop_bill_id"]
    assert not any("别的页面" in str(case.get("start") or "") for case in doc["cases"])
    item = next(row for row in doc["data_plan"]["items"] if row.get("id") == added[0]["data_plan_id"])
    assert item["table"] == "other_bills"
    assert item["check_id"] == added[0]["check_id"]
    assert item["where"] == [{
        "column": "shop_bill_id",
        "op": "eq",
        "value": HARVEST_VALUE,
        "source": "Other.java:3",
    }]
    assert [row.get("id") for row in doc["open"]] == ["o2"]
    count = len(doc["cases"])
    assert run() == []
    assert len(doc["cases"]) == count


def test_prepare_strategies_name_the_missing_capability():
    assert PAGE_BLOCK == "这一阶段还不能做页面铺垫"
    assert SQL_BLOCK == "测试库 SQL 要等整份计划审批和写入白名单，现在只查询"


def test_compilable_needs_enter_the_query_and_text_needs_stay_unchecked():
    plan = mixed_plan()
    item = plan["data_plan"]["items"][1]
    original_where = json.loads(json.dumps(item["where"]))
    item["needs"] = [
        {
            "text": "店铺是 S1",
            "source": "requirement:交易号可以查询",
            "column": "status",
            "op": "eq",
            "value": "ok",
        },
        {"text": "要有一笔账单", "source": f"{PATH}:12"},
        {
            "text": "库里没有这一列",
            "source": f"{PATH}:12",
            "column": "missing_col",
            "op": "eq",
            "value": "x",
        },
    ]
    item["relations"] = ["payments", {"name": "refund_lines", "source": f"{PATH}:12"}]
    seen = []

    def query(database, sql):
        seen.append(sql)
        return [{"trade_id": "T-9", "id": "15", "status": "paid", "shop_amount": "88.00"}]

    document = assess_items(plan, allowed=[DB], columns_for=live_columns, query=query)
    assert item["where"] == original_where
    assert len(seen) == 1
    assert "`status` = 'ok'" in seen[0]
    assert "payments" not in seen[0]
    assert "refund_lines" not in seen[0]
    assert "missing_col" not in seen[0]
    assert "`id`" not in seen[0]
    assert "88.00" not in seen[0]
    saved = document["items"]["D2"]
    assert saved["status"] == "ready"
    assert saved["row_count"] == 1
    assert saved["values"] == ["T-9"]
    assert document["test_values"]["D2"] == ["T-9"]
    assert "15" not in json.dumps(document["test_values"])
    assert "paid" not in json.dumps(saved["values"])
    assert saved["sources"] == ["requirement:交易号可以查询", f"{PATH}:12"]
    assert saved["needs_checked"] == [{
        "text": "店铺是 S1",
        "source": "requirement:交易号可以查询",
        "reason": "已核验",
        "column": "status",
        "op": "eq",
    }]
    assert saved["needs_unchecked"] == [
        {"text": "要有一笔账单", "source": f"{PATH}:12", "reason": "未核验"},
        {"text": "库里没有这一列", "source": f"{PATH}:12", "reason": "未核验"},
    ]
    assert all(row["reason"] != "已核验" for row in saved["needs_unchecked"])
    assert saved["relations"] == [
        {"name": "payments", "status": "未核验"},
        {"name": "refund_lines", "status": "未核验"},
    ]
    assert "queried_at" in saved
    page = document["items"]["D1"]
    assert page["status"] == "ready"
    assert page["needs_checked"] == []
    assert "queried_at" not in page
    assert "已核验" not in json.dumps(page)


def test_unchecked_needs_are_not_marked_verified_when_the_query_finds_nothing():
    plan = mixed_plan()
    plan["data_plan"]["items"][1]["needs"] = [{
        "text": "店铺是 S1",
        "source": f"{PATH}:12",
        "column": "status",
        "op": "eq",
        "value": "ok",
    }]
    document = assess_items(
        plan, allowed=[DB], columns_for=live_columns, query=lambda database, sql: [],
    )
    saved = document["items"]["D2"]
    assert saved["status"] == "blocked"
    assert saved["needs_checked"] == []
    assert saved["needs_unchecked"][0]["reason"] == "未核验"
    assert "已核验" not in json.dumps(saved["needs_unchecked"])


def test_old_plan_validation_does_not_invent_a_data_plan():
    doc = old_plan()
    assert checked(doc) == []
    assert "data_plan" not in doc

    broken = old_plan()
    broken["data_plan"] = []
    ensure_proposed_data_plan(broken, allowed_databases=[DB])
    assert broken["data_plan"] == []


def test_proposed_plan_gets_a_reuse_data_plan_from_checks():
    doc = old_plan()
    ensure_proposed_data_plan(doc, allowed_databases=[DB])
    assert checked(doc) == []
    assert doc["cases"][0]["acceptance_id"] == "A1"
    assert doc["cases"][0]["data_plan_id"] == "D1"
    item = doc["data_plan"]["items"][0]
    assert item["purpose"] == "require"
    assert item["prepare"] == "reuse"
    assert item["database"] == DB
    assert item["where"] == [{
        "column": "detail_id",
        "op": "eq",
        "value": HARVEST_VALUE,
        "source": f"{PATH}:4",
    }]
    ensure_proposed_data_plan(doc, allowed_databases=[DB])
    assert len(doc["data_plan"]["items"]) == 1

    page = old_plan()
    page["cases"].append({
        "id": "C2",
        "title": "只看页面",
        "goal": "页面上能看到查询结果",
        "start": "",
        "expect_text": ["查询结果"],
        "steps": [click()],
    })
    ensure_proposed_data_plan(page, allowed_databases=[DB])
    assert page["cases"][1]["data_plan_id"] == "D2"
    assert page["data_plan"]["items"][1]["evidence"] == "page"
    assert page["data_plan"]["items"][1]["prepare"] == "none"
