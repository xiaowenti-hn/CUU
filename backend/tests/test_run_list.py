import json
from pathlib import Path

from tests.conftest import auth


SUMMARY_KEYS = {
    "id",
    "project_id",
    "status",
    "stage",
    "stop_reason",
    "branch",
    "updated_at",
    "requirement",
    "case_total",
    "case_counts",
}


def write_run(var_dir: Path, run_id: str, state: dict, cases: list[dict] | None = None) -> None:
    folder = var_dir / "runs" / run_id
    folder.mkdir(parents=True)
    (folder / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    for case in cases or []:
        case_dir = folder / "cases" / case["case_id"]
        case_dir.mkdir(parents=True)
        (case_dir / "case.json").write_text(json.dumps(case, ensure_ascii=False), encoding="utf-8")


def test_run_list_is_a_summary_sorted_by_latest_event(client, app, var_dir, tmp_path):
    assert client.get("/api/runs").status_code == 403
    project_id = "prj-abc123abc123"
    write_run(
        var_dir,
        "run-aaaaaaaaaaaa",
        {
            "id": "run-aaaaaaaaaaaa",
            "project_id": project_id,
            "stage": "plan",
            "stop_reason": "",
            "branch": "feature/old",
            "exit_code": 2,
            "events": [
                {"time": "2026-11-30T10:00:00+08:00", "status": "阻塞", "step": "方案", "basis": "旧"},
            ],
            "requirement": {"id": "REQ-1", "title": "较早的需求", "source": "整段正文不该出现在总览"},
            "approvals": [{"token": "secret"}],
        },
        [{"case_id": "C1", "status": "blocked", "title": "一条"}],
    )
    write_run(
        var_dir,
        "run-bbbbbbbbbbbb",
        {
            "id": "run-bbbbbbbbbbbb",
            "project_id": project_id,
            "stage": "execute",
            "stop_reason": "",
            "branch": "feature/new",
            "events": [
                {"time": "2026-11-30T12:00:00+08:00", "status": "进行中", "step": "执行", "basis": "新"},
            ],
            "requirement": {"id": "REQ-2", "title": "较新的需求", "source": "也不带正文"},
        },
        [
            {"case_id": "C1", "status": "passed", "title": "过"},
            {"case_id": "C2", "status": "failed", "title": "败"},
        ],
    )
    (var_dir / "runs" / "notes").mkdir()
    outside = tmp_path / "outside-run"
    outside.mkdir()
    (var_dir / "runs" / "run-cccccccccccc").symlink_to(outside, target_is_directory=True)

    listed = client.get("/api/runs", headers=auth(app))
    assert listed.status_code == 200
    runs = listed.json()["runs"]
    assert [item["id"] for item in runs] == ["run-bbbbbbbbbbbb", "run-aaaaaaaaaaaa"]
    newest, older = runs
    assert set(newest) == SUMMARY_KEYS
    assert newest["status"] == "interrupted"
    assert newest["stage"] == "execute"
    assert newest["branch"] == "feature/new"
    assert newest["requirement"] == {"id": "REQ-2", "title": "较新的需求"}
    assert newest["case_total"] == 2
    assert newest["case_counts"]["passed"] == 1
    assert newest["case_counts"]["failed"] == 1
    assert newest["case_counts"]["waiting"] == 0
    assert "events" not in newest
    assert "approvals" not in newest
    assert "source" not in newest["requirement"]
    assert older["status"] == "blocked"
    assert older["case_counts"]["blocked"] == 1
    assert "secret" not in listed.text


def test_running_executor_shows_on_the_summary(client, app, var_dir):
    write_run(
        var_dir,
        "run-dddddddddddd",
        {
            "id": "run-dddddddddddd",
            "project_id": "prj-abc123abc123",
            "stage": "execute",
            "exit_code": 2,
            "events": [{"time": "2026-11-30T09:00:00+08:00", "status": "阻塞", "step": "执行", "basis": "停过"}],
        },
    )

    class Alive:
        def poll(self):
            return None

    app.state.executor.process = Alive()
    app.state.executor.run_id = "run-dddddddddddd"
    listed = client.get("/api/runs", headers=auth(app)).json()["runs"]
    assert listed[0]["status"] == "running"
