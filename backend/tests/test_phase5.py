import hashlib
import json
import re
from base64 import b64decode

from qa_platform.runner.execute import _run_case, _think_and_act
from qa_platform.runner.main import finish_observed
from qa_platform.runner.prep import continue_prep, settle
from qa_platform.runner.report import render_report
from qa_platform.store import write_json

PNG = b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
BASE = "https://omstest.example"
APP = "local.qa.platform.browser"
JS = f"let app = await cua.getApp('{APP}'); await app.getAXState();"
RELATION = "复制出来的订单能按详情对上"
COMPENSATION = "没有安全的取消接口。写过之后保留并隔离复制结果"


def state(run):
    write_json(run / "state.json", {
        "id": run.name,
        "stage": "execute",
        "exit_code": 0,
        "stop_reason": "",
        "branch": "hotfix/insta360",
        "commit": "abc123def",
        "base_url": BASE,
        "environment_host": "shop.example",
        "requirement": {"id": "WXLC-2731", "title": "部分退款", "source": "api"},
        "review": None,
        "events": [],
        "approvals": [],
        "allowed_databases": [],
    })


def passed_case(run):
    folder = run / "cases" / "C1"
    folder.mkdir(parents=True)
    (folder / "shot.png").write_bytes(PNG)
    digest = hashlib.sha256(PNG).hexdigest()
    write_json(folder / "case.json", {
        "id": "C1",
        "case_id": "C1",
        "title": "确认退款",
        "status": "passed",
        "sealed": True,
        "check_id": "K1",
        "state_before": "待发货",
        "state_after": "已申请",
        "steps": [],
        "evidence": [{
            "id": "w1",
            "step_index": 0,
            "kind": "window",
            "file": "cases/C1/shot.png",
            "sha256": digest,
            "seen_text": "页面上看到订单 21",
        }],
    })


def prep_document(*, status="ready", produced=None, evidence=None):
    if produced is None:
        produced = [{"object_type": "sales_order", "business_id": "21", "step": "copy"}]
    if evidence is None:
        evidence = [
            {"step": "copy", "effect": "write", "ok": True},
            {"step": "detail", "effect": "read", "ok": True},
        ]
    return {
        "plan": {
            "kind": "data_prep",
            "steps": [
                {
                    "id": "copy",
                    "title": "复制订单",
                    "effect": "write",
                    "compensation": COMPENSATION,
                },
                {"id": "detail", "title": "核对订单", "effect": "read", "compensation": "只读，无需补偿"},
            ],
            "relations": [{"text": RELATION, "step": "detail", "field": "salesOrderId"}],
        },
        "status": status,
        "completed": {},
        "produced": produced,
        "evidence": evidence,
        "reason": "",
    }


def plan_with_source(run):
    write_json(run / "plan.json", {
        "checks": [{"id": "K1", "source": "RefundService.java:4"}],
        "cases": [],
    })


def test_report_separates_prep_from_cases_and_names_the_disposition(tmp_path):
    run = tmp_path / "run"
    state(run)
    passed_case(run)
    plan_with_source(run)
    write_json(run / "prep.json", prep_document())
    assert finish_observed(run, 0) == 0
    text = (run / "report.md").read_text(encoding="utf-8")
    assert text.index("## C1") < text.index("## 数据")
    assert "需求编号：WXLC-2731" in text
    assert "commit：abc123def" in text
    assert "造数不计入用例" in text
    assert "上面各节才是验收覆盖" in text
    assert "造数 2 步，验收 1 条" in text
    assert "sales_order 21" in text
    assert RELATION in text
    assert "执行前：" in text
    assert "复制订单：已核对" in text
    assert "执行后：" in text
    assert "操作前 待发货，操作后 已申请" in text
    assert "处置：" in text
    assert "不会删除" in text
    assert "RefundService.java:4" in text
    assert "cases/C1/shot.png" in text
    assert "DELETE" not in text
    assert re.search(r"^## copy\b", text, re.M) is None
    assert json.loads((run / "prep.json").read_text(encoding="utf-8"))["status"] == "ready"

    bare = tmp_path / "bare"
    state(bare)
    passed_case(bare)
    plan_with_source(bare)
    assert render_report(bare) == bare / "report.md"
    plain = (bare / "report.md").read_text(encoding="utf-8")
    assert plain.startswith("# 验收报告\n")
    assert "需求编号：WXLC-2731" in plain
    assert "commit：abc123def" in plain
    assert "## 数据" not in plain
    assert not (bare / "disposition.json").exists()


def test_unchecked_relation_stays_unchecked_until_prep_is_ready(tmp_path):
    run = tmp_path / "run"
    state(run)
    passed_case(run)
    plan_with_source(run)
    write_json(run / "prep.json", prep_document(status="pending", evidence=[]))
    assert render_report(run) == run / "report.md"
    text = (run / "report.md").read_text(encoding="utf-8")
    assert f"{RELATION}：未核验" in text
    assert "复制订单：未完成" in text


def test_settle_retains_produced_rows_and_leaves_prep_ready(tmp_path, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("should not run")

    monkeypatch.setattr("qa_platform.adapters.oms3.prepare.UrllibTransport.request", refuse)
    monkeypatch.setattr("qa_platform.runner.db._execute", refuse)
    run = tmp_path / "run"
    state(run)
    write_json(run / "prep.json", prep_document())
    before = (run / "prep.json").read_bytes()
    first = settle(run)
    assert first["status"] == "isolated"
    assert first["action"] == "retain"
    assert first["objects"] == [{"object_type": "sales_order", "business_id": "21", "step": "copy"}]
    assert COMPENSATION in first["reason"]
    assert "不会删除" in first["reason"]
    assert "DELETE" not in json.dumps(first)
    saved = (run / "disposition.json").read_text(encoding="utf-8")
    assert settle(run) == first
    assert (run / "disposition.json").read_text(encoding="utf-8") == saved
    assert (run / "prep.json").read_bytes() == before
    assert continue_prep(run) is None

    empty = tmp_path / "empty"
    state(empty)
    write_json(empty / "prep.json", prep_document(produced=[]))
    none = settle(empty)
    assert none == {"status": "none", "reason": "这次没有写出需要处置的数据"}
    assert none["status"] != "isolated"
    assert json.loads((empty / "prep.json").read_text(encoding="utf-8"))["status"] == "ready"
    assert continue_prep(empty) is None
    assert settle(tmp_path / "missing") is None
    assert not (tmp_path / "missing" / "disposition.json").exists()


class Page:
    def __init__(self, tree, *, hit=""):
        self.tree = tree
        self.hit = hit
        self.clicks = []
        self.asked = []

    def get_app_state(self, app):
        return {"content": [{"type": "text", "text": self.tree}]}

    def query(self, app, text, role=""):
        self.asked.append(text)
        if self.hit and text == self.hit:
            return {"text": f"订单 {self.hit}"}
        return {"content": [{"type": "text", "text": json.dumps({"matches": []})}]}

    def click(self, app, index):
        self.clicks.append(index)
        raise AssertionError("clicked")

    def set_value(self, app, index, value):
        raise AssertionError("typed")


def act(tmp_path, tree, *, hit=""):
    run = tmp_path / "run"
    state(run)
    write_json(run / "prep.json", prep_document())
    write_json(run / "plan.json", {"checks": [], "cases": []})
    loaded = json.loads((run / "state.json").read_text(encoding="utf-8"))
    case = {
        "id": "C1",
        "title": "提交申请",
        "status": "running",
        "check_id": "K1",
        "steps": [{
            "phase": "test",
            "action": "click",
            "role": "button",
            "name": "提交",
            "effect": "commit",
        }],
    }
    page = Page(tree, hit=hit)

    def model(_prompt):
        return {"think": "提交这一单", "action": "click", "text": "提交", "role": "button"}

    code = _think_and_act(
        run, loaded, case, {"checks": []}, page, model, "test", "Microsoft Edge", "",
        ask=lambda _run: "stop",
    )
    events = json.loads((run / "state.json").read_text(encoding="utf-8"))["events"]
    return code, page, events


def test_write_waits_until_the_page_shows_the_prepared_id(tmp_path):
    chrome = "\n".join(["地址栏", "标签栏", "搜索标签页", "内存使用率"])
    _code, page, events = act(tmp_path / "chrome", chrome)
    assert page.clicks == []
    assert any("当前页面还不是这次的测试页" in item["basis"] for item in events)

    product = f"URL: {BASE}/refund\nAXButton 名称「查询」"
    _code, page, events = act(tmp_path / "missing", product)
    assert page.clicks == []
    assert any("看不到这次的目标数据" in item["basis"] for item in events)
    assert not any("核对过了" in item["basis"] for item in events)

    _code, page, events = act(tmp_path / "matched", product, hit="21")
    assert page.clicks == []
    assert "21" in page.asked
    assert any("核对过了" in item["basis"] for item in events)


def test_js_commit_uses_the_page_guard_only_after_a_snapshot(tmp_path):
    run = tmp_path / "run"
    state(run)
    write_json(run / "baseline.json", {"strategy": "reuse"})
    write_json(run / "plan.json", {"checks": []})
    loaded = json.loads((run / "state.json").read_text(encoding="utf-8"))

    class Quiet:
        def reset(self):
            return None

        def run(self, code, app=None):
            raise AssertionError("ran")

    def model(_prompt):
        return {"js": JS, "effect": "commit"}

    empty = {"id": "C1", "status": "running", "seen": "", "steps": [], "rounds": []}
    assert _run_case(run, loaded, empty, [], {}, BASE, Quiet(), model, None, app=APP) == 2
    saved = json.loads((run / "cases" / "C1" / "case.json").read_text(encoding="utf-8"))
    assert saved["blocked_reason"] == "数据库只能查询"
    basis = json.loads((run / "state.json").read_text(encoding="utf-8"))["events"][-1]["basis"]
    assert basis == "数据库只能查询，未提交"

    seen = {
        "id": "C1",
        "status": "running",
        "seen": "地址栏\n标签栏",
        "steps": [],
        "rounds": [],
    }
    assert _run_case(run, loaded, seen, [], {}, BASE, Quiet(), model, None, app=APP) == 2
    saved = json.loads((run / "cases" / "C1" / "case.json").read_text(encoding="utf-8"))
    assert saved["blocked_reason"] == "当前页面还不是这次的测试页，未做写操作"

    write_json(run / "prep.json", prep_document())
    matched = {
        "id": "C1",
        "status": "running",
        "seen": f"URL: {BASE}/trade/sales/21\n当前能填：\n- 名称「交易号」",
        "steps": [],
        "rounds": [],
    }
    assert _run_case(run, loaded, matched, [], {}, BASE, Quiet(), model, None, app=APP) == 2
    saved = json.loads((run / "cases" / "C1" / "case.json").read_text(encoding="utf-8"))
    assert saved["blocked_reason"] == "数据库只能查询"
    basis = json.loads((run / "state.json").read_text(encoding="utf-8"))["events"][-1]["basis"]
    assert basis == "数据库只能查询，未提交"
