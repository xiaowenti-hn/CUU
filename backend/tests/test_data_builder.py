import base64
import json
import re
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from qa_platform.data_builder.db_reader import SitReader, parse_tsv
from qa_platform.data_builder.errors import DataBuilderError
from qa_platform.data_builder.models import Column, GenerateRequest
from qa_platform.data_builder.planner import plan
from qa_platform.data_builder.semantic import SemanticCatalog
from qa_platform.data_builder.service import generate, regenerate
from qa_platform.data_builder.sql_values import checked_value, literal
from qa_platform.runner.sql_grammar import assert_read_only
from tests.conftest import auth

FIXTURE = Path(__file__).parent / "fixtures/data_builder_schema.json"


def tsv(rows, columns=None):
    columns = columns or list(rows[0])

    def escape(value):
        if value is None:
            return "NULL"
        return str(value).replace("\\", "\\\\").replace("\t", r"\t").replace("\n", r"\n").replace("\r", r"\r")

    return "\t".join(columns) + "\n" + "".join("\t".join(escape(row.get(c)) for c in columns) + "\n" for row in rows)


class FakeDatabase:
    def __init__(self):
        self.tables = json.loads(FIXTURE.read_text())["tables"]
        self.calls = []
        self.maxima = {t: 9_007_199_254_740_997 + i * 10_000 for i, t in enumerate(sorted(self.tables))}
        self.conflict_table = None
        self.verification_counts = {}
        self.express_name = "测试快递"
        self.mall_apps = [{"mall_app_id": "00000000000000001001", "mall_app_name": "淘宝网站", "mall_type": "1001"}]
        self.samples = {
            "oms_product": {"product_sync_status": "1"},
            "oms_sales_order": {"pay_status": "3", "refund_status": "1", "delivery_status": "1", "dispatch_status": "1", "mall_sales_order_status": "20"},
            "oms_sales_order_detail": {"sales_order_detail_refund_status": "1", "mall_sales_order_detail_status": "30"},
            "oms_sales_order_payment": {"pay_type": "16"},
        }

    def reader(self, database, *, tables):
        return SitReader(database, tables=tables, executor=self.execute)

    def execute(self, argv):
        assert argv[1:3] == ["oms3_sit_biz", "-e"]
        assert "--apply-once" not in argv
        wrapped = argv[3]
        prefix = "START TRANSACTION READ ONLY; SET SESSION MAX_EXECUTION_TIME=15000; "
        assert wrapped.startswith(prefix) and wrapped.endswith("; ROLLBACK;")
        sql = wrapped[len(prefix):-len("; ROLLBACK;")]
        assert_read_only(sql)
        assert not re.search(r"\b(INSERT|UPDATE|DELETE|CREATE|DROP|CALL|EXECUTE)\b", sql)
        self.calls.append(sql)
        selected_tables = re.search(r"TABLE_NAME IN \(([^)]+)\)", sql)
        scope = set(re.findall(r"'([^']+)'", selected_tables[1])) if selected_tables else self.tables.keys()
        if "AS database_name" in sql:
            result = tsv([{"database_name": "oms3_sit_biz", "mysql_version": "8.0.36", "sql_mode": "NO_ENGINE_SUBSTITUTION", "time_zone": "SYSTEM"}])
        elif "information_schema.TABLES" in sql:
            result = tsv([{"TABLE_NAME": t, "ENGINE": s["engine"]} for t, s in self.tables.items() if t in scope])
        elif "information_schema.COLUMNS" in sql:
            rows = []
            for t, s in self.tables.items():
                if t not in scope:
                    continue
                for name, typ, nullable, default, key, extra in s["columns"]:
                    rows.append(dict(zip(["TABLE_NAME", "COLUMN_NAME", "COLUMN_TYPE", "IS_NULLABLE", "COLUMN_DEFAULT", "COLUMN_KEY", "EXTRA"], [t, name, typ, "YES" if nullable else "NO", default, key, extra])))
            result = tsv(rows)
        elif "information_schema.STATISTICS" in sql:
            result = tsv([r for t, s in self.tables.items() if t in scope for r in s["indexes"]])
        elif "AS max_id" in sql:
            names = re.findall(r"SELECT '([^']+)' AS table_name", sql)
            result = tsv([{"table_name": t, "max_id": self.maxima[t]} for t in names])
        elif "AS conflict_count" in sql:
            names = re.findall(r"SELECT '([^']+)' AS table_name", sql)
            result = tsv([{"table_name": t, "conflict_count": int(t == self.conflict_table)} for t in names])
        elif "AS matched_rows" in sql:
            table = re.search(r"FROM `oms3_sit_biz`\.`([^\x60]+)`", sql)[1]
            found, matched = self.verification_counts.get(table, (0, 0))
            result = tsv([{"found_rows": found, "matched_rows": matched}])
        elif "ORDER BY express_id DESC LIMIT 1" in sql:
            result = tsv([{"express_id": "9007199254700001", "express_code": "TEST_EXPRESS", "express_name": self.express_name}])
        elif "FROM `oms3_sit_admin`.`admin_mall_app`" in sql:
            assert "mall_type=1001 AND is_enable=1" in sql
            result = tsv(self.mall_apps, ["mall_app_id", "mall_app_name", "mall_type"])
        elif ") sample WHERE" in sql:
            table = re.search(r"FROM `oms3_sit_biz`.`([^`]+)`", sql)[1]
            fields = [x.strip("`") for x in sql[7:sql.index(" FROM ")].split(",")]
            values = self.samples.get(table)
            result = tsv([{f: values[f] for f in fields}] if values else [], fields)
        else:
            raise AssertionError(f"Unexpected query: {sql}")
        return subprocess.CompletedProcess(argv, 0, result, "")


@pytest.fixture
def database():
    return FakeDatabase()


@pytest.fixture
def app(app):
    app.state.data_builder_catalog_factory = SemanticCatalog
    return app


def generate_with(database, tmp_path, **params):
    request = GenerateRequest(batch_key="aabbccdd", **params)
    state = generate(request, tmp_path / "generations", reader_factory=database.reader, catalog_factory=SemanticCatalog)
    directory = tmp_path / "generations" / state["id"]
    snapshot = json.loads((directory / "snapshot.json").read_text())
    return state, directory, snapshot


def test_generate_live_schema_contract_and_shared_ids_without_writes(database, tmp_path):
    state, directory, snapshot = generate_with(database, tmp_path)
    assert state["status"] == "generated"
    assert state["verification_status"] == "generated_not_executed"
    assert sum(state["row_counts"].values()) == 32
    assert len(snapshot["resources"]) == 33
    data = snapshot["rows"]
    assert data["oms_store"][0]["mall_type"] == 1001
    assert data["oms_store"][0]["mall_app_id"] == "1001"
    assert "淘宝网站 | 淘宝网站 | 1001" in (directory / "expected-data.md").read_text()
    for t, rows in data.items():
        pk = next(c[0] for c in database.tables[t]["columns"] if c[4] == "PRI")
        if t == "oms_sales_order_sub":
            assert [r[pk] for r in rows] == [r[pk] for r in data["oms_sales_order"]]
        else:
            assert [int(r[pk]) for r in rows] == list(range(database.maxima[t] + 1000, database.maxima[t] + 1000 + len(rows)))
    assert data["oms_sales_order"][0]["status"] == 1
    assert data["oms_sales_order_sub"][0]["create_type"] == 3
    assert "oms_stock_occupancy" not in data
    assert "oms_sales_order_discount" not in data
    assert all(r["quantity"] == 100 for r in data["oms_stock"])
    store_json = json.loads(data["oms_store"][0]["setting_json"])
    assert str(store_json["stockStrategy"]) == data["oms_stock_dispatch_strategy"][0]["stock_dispatch_strategy_id"]
    warehouse = json.loads(data["oms_stock_dispatch_strategy"][0]["setting_json"])["warehouses"][0]
    assert str(warehouse["warehouseId"]) == data["oms_warehouse"][0]["warehouse_id"]
    assert str(warehouse["virtualWarehouseId"]) == data["oms_virtual_warehouse"][0]["virtual_warehouse_id"]
    assert str(warehouse["expressStrategyId"]) == data["oms_express_strategy"][0]["express_strategy_id"]
    assert all("address" not in r and "mobile" not in r for r in data["oms_sales_order"])
    assert all(r["member_name"] == "ATD 测试会员 · aabbccdd" for r in data["oms_sales_order_sub"])
    assert len(database.calls) == state["query_count"]
    assert all("--apply-once" not in c for c in database.calls)
    sql = (directory / "generation.sql").read_text()
    assert "PREPARE qa_data_finish_stmt" in sql
    assert "IF(@qa_data_ok=1,'COMMIT','ROLLBACK')" in sql
    assert sql.count("INSERT INTO ") == 32
    assert sql.count("SET @qa_data_ok = IF(ROW_COUNT()=1,@qa_data_ok,0);") == 32
    assert directory.joinpath("generation.sql").stat().st_mode & 0o777 == 0o600
    header = next(s for s in sql.splitlines() if s.startswith("-- qa-data-snapshot-v1:"))
    embedded = json.loads(base64.urlsafe_b64decode(header.partition(":")[2]))
    assert embedded == snapshot
    assert embedded["verification_status"] == "generated_not_executed"


def test_missing_enabled_mall_app_blocks_generation(database, tmp_path):
    database.mall_apps.clear()
    with pytest.raises(DataBuilderError, match="对应的启用商城应用"):
        generate_with(database, tmp_path)
    assert not list(tmp_path.glob("generations/*/generation.sql"))


def test_decimal_quantities_addresses_and_sql_mode_independent_escaping(database, tmp_path):
    database.express_name = "快递'\\分部\n"
    state, directory, snapshot = generate_with(database, tmp_path, sku_count=2, order_count=3, line_quantity=3,
                                              sku_prices=["0.1001", "12.3456"], address={"contact": "QA'\\用户", "address": "测试路\n一号"})
    rows = snapshot["rows"]
    assert [Decimal(x["actual_amount"]) for x in rows["oms_sales_order"]] == [Decimal("0.3003"), Decimal("37.0368"), Decimal("0.3003")]
    assert [Decimal(x["actual_amount"]) for x in rows["oms_sales_order_payment"]] == [Decimal("0.3003"), Decimal("37.0368"), Decimal("0.3003")]
    assert rows["oms_sales_order_detail"][0]["actual_amount"] == "0.1001"
    assert all(Decimal(x["discount_amount"]) == 0 for x in rows["oms_sales_order"])
    sql = (directory / "generation.sql").read_text()
    assert literal("QA'\\用户") in sql
    assert literal("测试路\n一号") in sql
    assert "0.300300000000000" not in sql
    assert "CONVERT(X'" in sql
    expected = (directory / "expected-data.md").read_text()
    for order, detail in zip(rows["oms_sales_order"], rows["oms_sales_order_detail"]):
        assert (f"| {order['sales_order_code']} | {order['sales_order_id']} | {order['store_name']} | "
                f"{detail['sku_code']} | {detail['quantity']} | {detail['selling_amount']} | "
                f"{order['actual_amount']} | 新建 |") in expected
    assert "测试路" not in expected


def test_new_required_field_needs_explicit_initial_value(database, tmp_path):
    database.tables["oms_product"]["columns"].append(["customer_required", "varchar(12)", False, None, "", ""])
    with pytest.raises(DataBuilderError, match="product.customer_required"):
        generate_with(database, tmp_path)
    failed = next((tmp_path / "generations").iterdir())
    assert json.loads((failed / "state.json").read_text())["status"] == "failed"
    assert not (failed / "generation.sql").exists()
    state, _, snapshot = generate_with(database, tmp_path, initial_values={"product": {"customer_required": "TEST"}})
    assert snapshot["rows"]["oms_product"][0]["customer_required"] == "TEST"


def test_existing_batch_conflict_never_leaves_writable_artifact(database, tmp_path):
    database.conflict_table = "oms_product_sku"
    with pytest.raises(DataBuilderError, match="已存在") as error:
        generate_with(database, tmp_path)
    assert error.value.status_code == 409
    assert not list((tmp_path / "generations").glob("*/generation.sql"))


def test_initial_overrides_cannot_break_ids_or_amounts(database, tmp_path):
    with pytest.raises(DataBuilderError, match="不能覆盖"):
        generate_with(database, tmp_path, initial_values={"order": {"actual_amount": "0"}})


def test_missing_schema_binding_or_semantic_path_stops_before_database():
    catalog = SemanticCatalog()
    catalog.relations.pop(("base_stock_dispatch_rule", "oms_virtual_warehouse"))
    with pytest.raises(DataBuilderError, match="语义依赖路径"):
        plan(GenerateRequest(), catalog)


def test_semantic_order_is_topological_and_includes_required_suite():
    planned = plan(GenerateRequest(), SemanticCatalog())
    order = [x["alias"] for x in planned["objects"]]
    assert len(order) == 13
    for obj in planned["objects"]:
        assert all(order.index(parent) < order.index(obj["alias"]) for parent in obj["requires"])
    assert planned["dependencies"]
    assert {d["object"] for d in planned["dependencies"]} >= {"store", "dispatch_strategy", "order_detail"}


@pytest.mark.parametrize("sql", [
    "INSERT INTO oms_store(store_id) VALUES(1)", "SELECT 1; DELETE FROM oms_store",
    "SELECT SLEEP(1)", "SELECT 1 INTO OUTFILE '/tmp/x'", "SELECT GET_LOCK('x',1)",
    "SELECT 1 /*!50000 INTO OUTFILE '/tmp/x' */", "SELECT * FROM oms3_onlinepublish_biz.oms_store",
    "SELECT * FROM oms_store", "EXPLAIN DELETE FROM oms_store", "SELECT 1 FOR UPDATE",
    "SELECT * FROM oms3_sit_biz.oms_store FOR SHARE",
])
def test_query_reader_rejects_writes_functions_and_scope_escapes(sql):
    def forbidden(_argv):
        pytest.fail("rejected SQL reached the database adapter")
    reader = SitReader(tables={"oms_store"}, executor=forbidden)
    with pytest.raises(DataBuilderError):
        reader._select(sql)


def test_reader_does_not_use_default_database_or_expose_script_errors():
    with pytest.raises(DataBuilderError):
        SitReader("oms3_onlinepublish_biz", tables={"oms_store"})
    reader = SitReader(tables=set(), executor=lambda argv: subprocess.CompletedProcess(argv, 1, "", "password=never-show-me"))
    with pytest.raises(DataBuilderError) as error:
        reader.environment()
    assert "never-show-me" not in str(error.value)


def test_tsv_preserves_null_chinese_json_and_control_characters():
    text = tsv([{"id": "9007199254741997", "json": '{"name":"中文\\路径"}', "empty": None, "text": '一\t二\n三"四'}])
    assert parse_tsv(text) == [{"id": "9007199254741997", "json": '{"name":"中文\\路径"}', "empty": None, "text": '一\t二\n三"四'}]


@pytest.mark.parametrize("params", [{"database": "oms3_onlinepublish_biz"}, {"sku_count": True}, {"selling_price": "NaN"}, {"selling_price": "1.00001"}, {"prefix": "x';DROP"}, {"sku_count": 2, "sku_prices": ["10"]}])
def test_request_rejects_invalid_scope_counts_prices_and_identifiers(params):
    with pytest.raises(ValidationError):
        GenerateRequest(**params)


def test_api_generate_and_download_without_git_browser_or_execution(client, app, database):
    app.state.data_builder_reader_factory = database.reader
    assert client.get("/api/data-templates").status_code == 403
    listed = client.get("/api/data-templates", headers=auth(app))
    assert listed.status_code == 200
    assert listed.json()["templates"][0]["database"] == "oms3_sit_biz"
    created = client.post("/api/data-generations", json={"batch_key": "aabbccdd"}, headers=auth(app))
    assert created.status_code == 201, created.text
    generation_id = created.json()["id"]
    before = len(database.calls)
    result = client.get(f"/api/data-generations/{generation_id}", headers=auth(app))
    assert result.json()["status"] == "generated"
    sql = client.get(f"/api/data-generations/{generation_id}/artifacts/generation.sql", headers=auth(app))
    assert sql.status_code == 200 and "INSERT INTO " in sql.text
    assert "attachment" in sql.headers["content-disposition"]
    assert created.json()["artifacts"][:2] == ["generation.sql", "expected-data.md"]
    expected = client.get(f"/api/data-generations/{generation_id}/artifacts/expected-data.md", headers=auth(app))
    assert expected.status_code == 200
    assert expected.headers["content-type"].startswith("text/markdown")
    assert "待人工执行" in expected.text
    assert "| ATD 测试店铺 · aabbccdd | ATDaabbccddT001 |" in expected.text
    assert "| ATDaabbccddS003 | ATD 测试虚拟仓 · aabbccdd |" in expected.text
    assert "| 测试快递 | TEST_EXPRESS |" in expected.text
    assert len(database.calls) == before
    assert client.post(f"/api/data-generations/{generation_id}/execute", json={}, headers=auth(app)).status_code in {404, 405}
    assert len(database.calls) == before
    assert client.get(f"/api/data-generations/{generation_id}/artifacts/nope.sql", headers=auth(app)).status_code == 404
    assert client.get("/api/data-generations/dg-invalid", headers=auth(app)).status_code == 404


def test_api_rejects_other_environment_without_queries(client, app, database):
    app.state.data_builder_reader_factory = database.reader
    response = client.post("/api/data-generations", json={"database": "oms3_onlinepublish_biz"}, headers=auth(app))
    assert response.status_code == 422
    assert database.calls == []


def test_generation_reloads_the_remote_graph_and_stops_on_removed_relationship(client, app, database, monkeypatch):
    app.state.data_builder_reader_factory = database.reader
    model = SemanticCatalog().model
    graph = {
        "spaceId": 24, "spaceName": "OMS3 SIT 测试数据生成",
        "nodes": [{**node, "tableName": node.get("candidate_table")} for node in model["nodes"]],
        "edges": model["relations"].copy(),
    }
    monkeypatch.setattr("qa_platform.data_builder.semantic.read_space_graph", lambda: graph)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    remote_order = [obj["alias"] for obj in plan(GenerateRequest(), SemanticCatalog(graph=graph))["objects"]]
    def complete(key, payload):
        assert key == "test-key"
        metadata = json.loads(payload["messages"][1]["content"])
        assert metadata["semacore"]["space_id"] == 24
        assert metadata["sit"]["database"] == "oms3_sit_biz"
        assert metadata["sit"]["objects"][0]["required_columns"]
        content = json.dumps({"object_order": remote_order, "rationale": "按已核对的依赖顺序准备"})
        return {"choices": [{"message": {"content": content}}]}

    monkeypatch.setattr("qa_platform.data_builder.model_plan.deepseek_complete", complete)
    app.state.data_builder_catalog_factory = SemanticCatalog.remote
    headers = auth(app)
    created = client.post("/api/data-generations", json={}, headers=headers)
    assert created.status_code == 201, created.text
    state = created.json()
    assert state["semantic_space_id"] == 24
    assert state["semantic_version"].startswith("semacore:24:")
    persisted = client.get(f"/api/data-generations/{state['id']}/artifacts/plan.json", headers=headers).json()
    assert persisted["model_plan"]["object_order"] == remote_order
    before = len(database.calls)
    graph["edges"].pop(0)
    blocked = client.post("/api/data-generations", json={}, headers=headers)
    assert blocked.status_code == 400 and "语义依赖路径缺失" in blocked.json()["error"]
    assert len(database.calls) == before


def test_workbench_history_preview_and_readonly_verification(client, app, var_dir, database):
    app.state.data_builder_reader_factory = database.reader
    headers = auth(app)
    assert client.get("/api/data-generations").status_code == 403
    created = client.post("/api/data-generations", json={
        "batch_key": "aabbccdd", "address": {"address": "测试地址 # -- @ 中文"},
    }, headers=headers)
    assert created.status_code == 201, created.text
    task = created.json()
    endpoint = f"/api/data-generations/{task['id']}"
    before = len(database.calls)
    history = client.get("/api/data-generations?limit=1", headers=headers).json()
    assert history["generations"][0]["id"] == task["id"] and history["next_offset"] is None
    preview = client.get(endpoint + "/expected", headers=headers)
    assert preview.status_code == 200
    assert preview.json()["groups"][0]["tables"][0]["rows"][0][0] == "ATD 测试店铺 · aabbccdd"
    assert "测试地址" not in preview.text
    assert len(database.calls) == before

    verify = lambda: client.post(endpoint + "/verify", headers=headers)
    missing = verify()
    assert missing.status_code == 200, missing.text
    assert missing.json()["status"] == "not_found"
    assert any("CAST(CONVERT(`address` USING utf8mb4) AS BINARY)" in sql for sql in database.calls)
    database.verification_counts["oms_sales_order"] = (5, 4)
    different = verify().json()
    assert different["status"] == "mismatch"
    order = next(row for row in different["tables"] if row["table"] == "oms_sales_order")
    assert order["different_rows"] == 1 and order["missing_rows"] == 0
    database.verification_counts = {table: (count, count) for table, count in task["row_counts"].items()}
    assert verify().json()["status"] == "matched"
    assert client.get(endpoint, headers=headers).json()["verification_status"] == "matched"
    assert client.get("/api/data-generations", headers=headers).json()["generations"][0]["verification_status"] == "matched"
    assert client.get(endpoint + "/artifacts/verification.json", headers=headers).status_code == 200
    state = json.loads((var_dir / "data-generations" / task["id"] / "state.json").read_text())
    assert state["verification_status"] == "generated_not_executed"


def test_reuse_export_round_trip_refreshes_refs_and_preserves_parameters(database, tmp_path):
    old, directory, original = generate_with(
        database, tmp_path, sku_count=2, sku_prices=["12.3456", "8.0000"], line_quantity=2,
        stock_quantity=39, address={"address": "测试地址"},
    )
    database.calls.clear()
    raw = (directory / "generation.sql").read_bytes()
    state = regenerate(raw, {"order_count": 3}, tmp_path / "generations",
                       reader_factory=database.reader, catalog_factory=SemanticCatalog)
    current_dir = directory.parent / state["id"]
    current = json.loads((current_dir / "snapshot.json").read_text())
    rows = current["rows"]
    assert state["batch_key"] != old["batch_key"]
    assert state["reused_from"]["generation_id"] == old["id"]
    assert state["verification_status"] == "generated_not_executed"
    assert len(database.calls) < old["query_count"]
    assert any("AS max_id" in q for q in database.calls)
    assert any("AND express_id=9007199254700001" in q for q in database.calls)
    assert current["request"]["sku_prices"] == original["request"]["sku_prices"]
    assert {row["quantity"] for row in rows["oms_stock"]} == {39}
    assert {row["address"] for row in rows["oms_sales_order"]} == {"测试地址"}
    assert [row["actual_amount"] for row in rows["oms_sales_order"]] == ["24.6912", "16.0000", "24.6912"]
    assert {row["sales_order_id"] for row in rows["oms_sales_order_sub"]} == {
        row["sales_order_id"] for row in rows["oms_sales_order"]
    }
    old_ids = {(row["table"], row["id"]) for row in original["resources"] if row["mode"] == "new"}
    new_ids = {(row["table"], row["id"]) for row in current["resources"] if row["mode"] == "new"}
    assert old_ids.isdisjoint(new_ids)
    rule = json.loads(rows["oms_stock_dispatch_strategy"][0]["setting_json"])["warehouses"][0]
    assert str(rule["virtualWarehouseId"]) == rows["oms_virtual_warehouse"][0]["virtual_warehouse_id"]
    assert state["batch_key"] in (current_dir / "expected-data.md").read_text()
    assert (directory / "generation.sql").read_bytes() == raw


def test_reuse_refreshes_initial_samples_on_schema_change(database, tmp_path):
    _, directory, _ = generate_with(database, tmp_path)
    database.tables["oms_product"]["columns"].append(["profile_note", "varchar(12)", True, None, "", ""])
    database.samples["oms_product"]["product_sync_status"] = "2"
    database.calls.clear()
    state = regenerate((directory / "generation.sql").read_bytes(), {}, directory.parent,
                       reader_factory=database.reader, catalog_factory=SemanticCatalog)
    evidence = json.loads((directory.parent / state["id"] / "evidence.json").read_text())
    assert evidence["initial_samples"]["product"]["product_sync_status"] == "2"
    assert set(evidence["sample_origins"].values()) == {"live_query"}


def test_reuse_recovers_basic_parameters_from_export_without_snapshot(database, tmp_path):
    _, directory, _ = generate_with(database, tmp_path, sku_count=2, sku_prices=["7.5000", "19.0000"],
                                   address={"country_id": "23", "address": "测试'地址"}, stock_quantity=27)
    legacy = "\n".join(line for line in (directory / "generation.sql").read_text().splitlines()
                       if not line.startswith("-- qa-data-snapshot-v1:"))
    state = regenerate(legacy.encode(), {"order_count": 2}, directory.parent,
                       reader_factory=database.reader, catalog_factory=SemanticCatalog)
    fresh = json.loads((directory.parent / state["id"] / "snapshot.json").read_text())
    assert state["reused_from"]["format"] == "generated_sql"
    assert fresh["request"]["sku_prices"] == ["7.5000", "19.0000"]
    assert fresh["request"]["stock_quantity"] == 27
    assert fresh["rows"]["oms_sales_order"][0]["address"] == "测试'地址"
    assert fresh["rows"]["oms_sales_order"][0]["country_id"] == "23"


def test_reuse_api_uses_parameters_only_and_rejects_bad_imports(client, app, database, tmp_path):
    _, directory, _ = generate_with(database, tmp_path, sku_prices=["1", "2", "3"])
    app.state.data_builder_reader_factory = database.reader
    sql = (directory / "generation.sql").read_text()
    database.calls.clear()
    for payload in (
        {"sql": "-- qa-data-snapshot-v1:?"}, {"sql": sql, "overrides": {"database": "other"}},
        {"sql": "SELECT 1;"}, {"sql": sql, "overrides": {"sku_count": 2}},
    ):
        response = client.post("/api/data-generations/reuse", json=payload, headers=auth(app))
        assert response.status_code == 400
    assert not database.calls
    raw = client.post("/api/data-generations/reuse", content=sql, headers=auth(app, **{"Content-Type": "application/sql"}))
    assert raw.status_code == 201, raw.text
    response = client.post(
        "/api/data-generations/reuse", headers=auth(app),
        json={"sql": sql + "\nTRUNCATE TABLE oms_store;\n", "overrides": {"sku_count": 2, "selling_price": "5"}},
    )
    assert response.status_code == 201, response.text
    path = app.state.var_dir / "data-generations" / response.json()["id"]
    assert "TRUNCATE" not in (path / "generation.sql").read_text()
    params = json.loads((path / "request.json").read_text())
    assert params["sku_prices"] is None and params["selling_price"] == "5" and params["sku_count"] == 2


def test_zero_maximum_starts_at_1000_and_oversized_total_is_rejected(database, tmp_path):
    database.maxima = {t: 0 for t in database.maxima}
    _, _, snapshot = generate_with(database, tmp_path)
    assert snapshot["rows"]["oms_sales_order"][0]["sales_order_id"] == "1000"
    with pytest.raises(DataBuilderError, match="精度"):
        generate_with(database, tmp_path, selling_price="99999999999.9999", line_quantity=2)


def test_required_date_and_large_decimal_overrides_are_checked_before_export():
    date_col = Column(name="created_time", sql_type="datetime", nullable=False)
    with pytest.raises(DataBuilderError, match="日期时间"):
        checked_value(date_col, "CURRENT_TIMESTAMP; DELETE")
    assert checked_value(date_col, "2026-12-10T12:30:00") == "2026-12-10 12:30:00"
    money_col = Column(name="actual_amount", sql_type="decimal(15,4)", nullable=False)
    with pytest.raises(DataBuilderError, match="精度"):
        checked_value(money_col, "1e1000")


@pytest.mark.parametrize("change", ["missing_table", "nontransactional"])
def test_live_schema_incompatibility_does_not_export_sql(database, tmp_path, change):
    if change == "missing_table":
        database.tables.pop("oms_product_sku")
    else:
        database.tables["oms_product_sku"]["engine"] = "MyISAM"
    with pytest.raises(DataBuilderError):
        generate_with(database, tmp_path)
    assert not list((tmp_path / "generations").glob("*/generation.sql"))
