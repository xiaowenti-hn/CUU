import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone

from qa_platform.runner.data_plan import assess_items, assign_leases, ensure_assessed, recheck_before_submit
from qa_platform.runner.lease import claim, release, release_run, root_for
from qa_platform.store import write_json

DB = "bfrs_uat"
PATH = "BillController.java"


def plan() -> dict:
    return {
        "data_plan": {
            "acceptances": [{"id": "A1", "expect": "交易号可以查询"}],
            "items": [{
                "id": "D2",
                "acceptance_id": "A1",
                "evidence": "table",
                "purpose": "require",
                "prepare": "reuse",
                "needs": [],
                "blockers": [],
                "table": "bills",
                "check_id": "K1",
                "where": [{
                    "column": "trade_id",
                    "op": "eq",
                    "value": "使用库里已有数据",
                    "source": "requirement:交易号可以查询",
                }],
            }],
        },
        "checks": [{
            "id": "K1",
            "kind": "table",
            "table": "bills",
            "pk": ["id"],
            "state_field": "status",
            "source": f"{PATH}:12",
        }],
        "cases": [{
            "id": "C1",
            "acceptance_id": "A1",
            "data_plan_id": "D2",
            "title": "C1",
            "goal": "页面上能看到查询结果",
            "start": "",
            "expect_text": ["查询结果"],
            "check_id": "K1",
            "pk_columns": ["id"],
            "steps": [{
                "phase": "test",
                "action": "click",
                "role": "button",
                "name": "查询",
                "locator_status": "ready",
            }],
        }],
    }


def columns_for(_database, _table):
    return {"table": "bills", "columns": ["trade_id", "id", "status"]}


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def query(self, _database, sql):
        if "status" in sql:
            for row in self.rows:
                if row["trade_id"] in sql:
                    return [row]
            return []
        return [{"trade_id": row["trade_id"]} for row in self.rows]


def make_run(tmp, name):
    run = tmp / "runs" / name
    run.mkdir(parents=True)
    write_json(run / "plan.json", plan())
    write_json(run / "state.json", {
        "id": name,
        "project_id": "prj-aaaabbbbcccc",
        "tenant": "oms-test",
        "store_id": "9",
        "allowed_databases": [DB],
        "events": [],
        "stop_reason": "",
        "review": None,
    })
    return run


def assessed(rows):
    return assess_items(plan(), allowed=[DB], columns_for=columns_for, query=Rows(rows).query)


def test_one_object_cannot_be_held_by_two_runs(tmp_path):
    first = make_run(tmp_path, "run-a")
    second = make_run(tmp_path, "run-b")
    rows = Rows([{"trade_id": "T-9", "status": "ok"}])
    left = assessed([{"trade_id": "T-9", "status": "ok"}])
    assign_leases(first, plan(), left, rows.query, columns_for)
    assert left["test_values"]["D2"] == ["T-9"]
    hold = left["leases"][0]
    assert hold["status"] == "held"
    assert hold["system"] == "prj-aaaabbbbcccc"
    assert hold["tenant"] == "oms-test"
    assert hold["store_id"] == "9"
    assert hold["object_type"] == "bills"
    assert hold["business_id"] == "T-9"
    assert hold["run_id"] == "run-a"
    assert hold["pre_state"]["status"] == "ok"
    assert hold["expires_at"]

    other = assessed([{"trade_id": "T-9", "status": "ok"}, {"trade_id": "T-8", "status": "ok"}])
    wider = Rows([
        {"trade_id": "T-9", "status": "ok"},
        {"trade_id": "T-8", "status": "ok"},
    ])
    assign_leases(second, plan(), other, wider.query, columns_for)
    assert other["items"]["D2"]["status"] == "ready"
    assert other["test_values"]["D2"] == ["T-8"]
    assert other["leases"][0]["run_id"] == "run-b"
    assert root_for(first) == root_for(second)


def test_a_live_lease_blocks_another_process(tmp_path):
    root = tmp_path / "leases"
    claim(
        root, system="local", tenant="", store_id="", object_type="bills",
        business_id="T-9", run_id="run-a", pre_state={"trade_id": "T-9"},
    )
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from qa_platform.runner.lease import claim\n"
        "record = claim(Path(sys.argv[1]), system='local', tenant='', store_id='', "
        "object_type='bills', business_id='T-9', run_id='run-b', pre_state={'trade_id': 'T-9'})\n"
        "print(record['run_id'])\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(root)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "run-a"


def test_expired_and_dead_leases_can_be_taken(tmp_path):
    root = tmp_path / "leases"
    moment = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
    claim(
        root, system="local", tenant="", store_id="", object_type="bills",
        business_id="T-9", run_id="run-a", pre_state={"trade_id": "T-9", "status": "ok"},
        now=lambda: moment, ttl_s=60,
    )
    later = claim(
        root, system="local", tenant="", store_id="", object_type="bills",
        business_id="T-9", run_id="run-b", pre_state={"trade_id": "T-9", "status": "ok"},
        now=lambda: moment + timedelta(seconds=61),
    )
    assert later["run_id"] == "run-b"
    assert later["status"] == "held"

    claim(
        root, system="local", tenant="", store_id="", object_type="bills",
        business_id="T-1", run_id="run-a", pre_state={"trade_id": "T-1"},
    )
    recovered = claim(
        root, system="local", tenant="", store_id="", object_type="bills",
        business_id="T-1", run_id="run-c", pre_state={"trade_id": "T-1"},
        alive=lambda _pid: False,
    )
    assert recovered["run_id"] == "run-c"


def test_changed_object_is_released_and_searched_again(tmp_path):
    run = make_run(tmp_path, "run-a")
    source = Rows([{"trade_id": "T-9", "status": "ok"}])
    document = assessed([{"trade_id": "T-9", "status": "ok"}])
    assign_leases(run, plan(), document, source.query, columns_for)
    write_json(run / "baseline.json", document)
    source.rows = [{"trade_id": "T-8", "status": "ok"}]
    reason = recheck_before_submit(
        run, {"id": "C1", "data_plan_id": "D2", "check_id": "K1"}, source.query, columns_for=columns_for,
    )
    assert "已经变化" in reason
    saved = json.loads((run / "baseline.json").read_text(encoding="utf-8"))
    assert saved["test_values"]["D2"] == ["T-8"]
    assert saved["leases"][0]["business_id"] == "T-8"
    assert saved["leases"][0]["pre_state"]["status"] == "ok"
    stale = claim(
        root_for(run), system="prj-aaaabbbbcccc", tenant="oms-test", store_id="9",
        object_type="bills", business_id="T-9", run_id="run-b", pre_state={"trade_id": "T-9"},
    )
    assert stale["run_id"] == "run-b"


def test_release_lets_the_next_run_take_the_object(tmp_path):
    run = make_run(tmp_path, "run-a")
    document = assessed([{"trade_id": "T-9", "status": "ok"}])
    rows = Rows([{"trade_id": "T-9", "status": "ok"}])
    assign_leases(run, plan(), document, rows.query, columns_for)
    write_json(run / "baseline.json", document)
    release_run(run)
    saved = json.loads((run / "baseline.json").read_text(encoding="utf-8"))
    assert saved["leases"][0]["status"] == "released"
    taken = claim(
        root_for(run), system="prj-aaaabbbbcccc", tenant="oms-test", store_id="9",
        object_type="bills", business_id="T-9", run_id="run-b", pre_state={"trade_id": "T-9"},
    )
    assert taken["run_id"] == "run-b"
    assert release(
        root_for(run), system="prj-aaaabbbbcccc", tenant="oms-test", store_id="9",
        object_type="bills", business_id="T-9", run_id="run-a",
    ) is False


class Result:
    def __init__(self, stdout):
        self.stdout = stdout
        self.stderr = ""
        self.returncode = 0


def test_assessed_run_records_the_lease_and_blocks_a_second_run(tmp_path):
    body = plan()
    from qa_platform.store import review_digest

    run = make_run(tmp_path, "run-a")
    write_json(run / "state.json", {
        **json.loads((run / "state.json").read_text(encoding="utf-8")),
        "approvals": [{
            "id": "p" * 32,
            "kind": "plan",
            "digest": review_digest("plan", body),
            "payload": body,
        }],
    })

    def executor(argv):
        sql = argv[-1]
        if "information_schema.TABLES" in sql:
            return Result("TABLE_NAME\nbills\n")
        if "information_schema.COLUMNS" in sql:
            return Result("COLUMN_NAME\tCOLUMN_COMMENT\tCOLUMN_KEY\ntrade_id\t\t\nid\t\t\nstatus\t\t\n")
        if "status" in sql:
            return Result("trade_id\tstatus\nT-9\tok\n")
        return Result("trade_id\nT-9\n")

    assert ensure_assessed(run, executor=executor) == 0
    saved = json.loads((run / "baseline.json").read_text(encoding="utf-8"))
    assert saved["leases"][0]["business_id"] == "T-9"
    assert saved["leases"][0]["run_id"] == "run-a"

    other = make_run(tmp_path, "run-b")
    write_json(other / "state.json", {
        **json.loads((other / "state.json").read_text(encoding="utf-8")),
        "approvals": [{
            "id": "p" * 32,
            "kind": "plan",
            "digest": review_digest("plan", body),
            "payload": body,
        }],
    })
    assert ensure_assessed(other, executor=executor) == 2
    blocked = json.loads((other / "baseline.json").read_text(encoding="utf-8"))
    assert "占用" in blocked["items"]["D2"]["reason"]
