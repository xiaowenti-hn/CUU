"""通过快照中的记录标识和预期值核验 SIT。"""

from datetime import datetime, timezone

from .db_reader import SitReader
from .errors import DataBuilderError
from .models import SIT_DATABASE
from .semantic import SemanticCatalog
from .sql_values import checked_value
from .store import GenerationStore


def verify_generation(store: GenerationStore, generation_id: str, *, reader_factory=SitReader) -> dict:
    state = store.read(generation_id)
    if state["status"] != "generated":
        raise DataBuilderError("只有成功生成的批次可以核验", status_code=409)
    snapshot = store.read_json(generation_id, "snapshot.json")
    if (snapshot.get("generation_id") != generation_id
            or snapshot["request"].get("database") != SIT_DATABASE or state["database"] != SIT_DATABASE):
        raise DataBuilderError("快照与当前 SIT 批次不匹配", status_code=409)
    template = SemanticCatalog().get(snapshot["request"]["template_id"])
    tables = {obj["table"]: obj["primary_key"] for obj in template["objects"].values() if obj["mode"] == "new"}
    rows = snapshot["rows"]
    if set(rows) != set(tables) or any(not entries for entries in rows.values()):
        raise DataBuilderError("快照缺少当前模板需要核验的记录", status_code=409)
    reader = reader_factory(SIT_DATABASE, tables=set(tables))
    reader.environment()
    schema = reader.schema()
    results = []
    for table, entries in rows.items():
        primary_key = tables[table]
        if schema[table].primary_key != primary_key:
            raise DataBuilderError(f"{table} 的主键已变更，无法核验", status_code=409)
        expected = []
        for row in entries:
            if not row.keys() <= schema[table].columns.keys():
                raise DataBuilderError(f"{table} 的字段已变更，无法核验", status_code=409)
            expected.append({
                field: checked_value(schema[table].columns[field], value)
                for field, value in row.items() if value != {"expression": "CURRENT_TIMESTAMP"}
            })
        present, matched = reader.verify_rows(table, primary_key, expected)
        results.append({"table": table, "expected_rows": len(expected), "found_rows": present,
                        "matched_rows": matched, "missing_rows": len(expected) - present,
                        "different_rows": present - matched})
    if all(row["matched_rows"] == row["expected_rows"] for row in results):
        status = "matched"
    elif all(row["found_rows"] == 0 for row in results):
        status = "not_found"
    else:
        status = "mismatch"
    report = {"status": status, "verified_at": datetime.now(timezone.utc).isoformat(), "tables": results}
    store.write(generation_id, "verification.json", report)
    return report
