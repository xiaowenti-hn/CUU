import hashlib
import json
import secrets
from datetime import datetime, timezone
from pathlib import Path

from .compiler import compile_package
from .db_reader import SitReader
from .errors import DataBuilderError
from .expected_data import EXPECTED_DATA_FILE
from .model_plan import plan_with_model
from .models import GenerateRequest
from .planner import plan
from .rows import RowBuilder
from .semantic import SemanticCatalog
from .snapshot import ReuseSource, restore_source
from .sql_values import checked_value
from .store import GenerationStore


def regenerate(raw: bytes, overrides: dict, output_root: Path, *, reader_factory=SitReader,
               catalog_factory=SemanticCatalog.remote) -> dict:
    catalog = catalog_factory()
    source = restore_source(raw, overrides, catalog.template)
    return generate(source.request, output_root, reader_factory=reader_factory, catalog=catalog, source=source)


def generate(request: GenerateRequest, output_root: Path, *, reader_factory=SitReader,
             catalog: SemanticCatalog | None = None, source: ReuseSource | None = None,
             catalog_factory=SemanticCatalog.remote) -> dict:
    catalog = catalog if catalog is not None else catalog_factory()
    prepared = plan(request, catalog)
    store = GenerationStore(output_root)
    generation_id = store.create()
    created_at = datetime.now(timezone.utc).isoformat()
    batch = request.batch_key or secrets.token_hex(4)
    if source and batch == source.batch_key:
        batch = f"{int(batch, 16) ^ 1:08x}"
    state = {"id": generation_id, "status": "generating", "database": request.database,
             "batch_key": batch, "created_at": created_at, "write_execution": "user_only"}
    if source:
        state["reused_from"] = source.metadata
    store.write(generation_id, "state.json", state)
    store.write(generation_id, "request.json", request.model_dump(mode="json"))
    store.write(generation_id, "plan.json", prepared)
    reader = None
    try:
        reader = reader_factory(request.database, tables={o["table"] for o in prepared["objects"]})
        environment = reader.environment()
        schemas = reader.schema()
        for obj in prepared["objects"]:
            if schemas[obj["table"]].primary_key != obj["primary_key"]:
                raise DataBuilderError(f"{obj['table']} 的主键与模板不同")
        if prepared["semantic_space_id"] is not None:
            prepared = plan_with_model(request, catalog, prepared, schemas)
            store.write(generation_id, "plan.json", prepared)
        schema_doc = {k: v.model_dump(mode="json") for k, v in sorted(schemas.items())}
        fingerprint = hashlib.sha256(json.dumps(schema_doc, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        environment = {**environment, "schema_fingerprint": fingerprint}
        tables = [o["table"] for o in prepared["objects"] if o["mode"] == "new" and not o.get("shared_identity")]
        maximums = reader.maximums(schemas, tables)
        samples = {}
        sample_origins = {}
        use_snapshot_samples = source and (
            source.metadata.get("schema_fingerprint") == fingerprint
            and source.metadata.get("semantic_sha256") == prepared["semantic_sha256"]
            and source.metadata.get("template_version") == prepared["template_version"]
        )
        for obj in prepared["objects"]:
            if obj.get("sample"):
                alias = obj["alias"]
                spec = obj["sample"]
                if use_snapshot_samples and alias in source.samples:
                    samples[alias] = source.samples[alias]
                    sample_origins[alias] = "snapshot"
                else:
                    samples[alias] = reader.sample(obj["table"], spec["fields"], spec["filters"], schemas[obj["table"]])
                    sample_origins[alias] = "live_query"
        express = reader.express(request.express_id)
        rows = RowBuilder(request, prepared, schemas, maximums, samples, express, batch,
                          previous_ids=source.previous_ids if source else None).build()
        shop = rows.by_alias["store"][0]
        mall_type, mall_app_id = shop.get("mall_type"), shop.get("mall_app_id")
        if mall_type is None:
            raise DataBuilderError("店铺的平台类型不能为空")
        mall_app = None
        # 与店铺编辑页一致，OTHER 可以没有商城应用。
        if mall_type != 0 or mall_app_id is not None:
            mall_app = reader.store_mall_app(mall_type, mall_app_id)
            shop["mall_app_id"] = checked_value(schemas["oms_store"].columns["mall_app_id"], mall_app["mall_app_id"])
        code_fields = {o["table"]: o["code_field"] for o in prepared["objects"] if o.get("code_field")}
        conflicts = reader.conflicts(rows.by_table, schemas, code_fields)
        evidence = {"environment": environment, "schemas": schema_doc,
                    "maximums": {k: str(v) for k, v in maximums.items()}, "initial_samples": samples,
                    "sample_origins": sample_origins, "initial_value_provenance": catalog.template["initial_values_provenance"],
                    "reused_from": source.metadata if source else None, "store_mall_app": mall_app,
                    "conflict_check": conflicts, "queries": reader.evidence,
                    "snapshot_note": "查询使用独立只读事务，不是跨查询的全局一致性快照"}
        store.write(generation_id, "evidence.json", evidence)
        package = compile_package(rows, generation_id, created_at, environment,
                                  reused_from=source.metadata if source else None, store_mall_app=mall_app)
        for name, value in package.items():
            if name != "environment":
                store.write(generation_id, name, value)
        names = [name for name in package if name != "environment"] + ["request.json", "plan.json", "evidence.json"]
        state.update({"status": "generated", "verification_status": "generated_not_executed",
                      "template_id": request.template_id, "semantic_version": prepared["semantic_version"],
                      "semantic_space_id": prepared["semantic_space_id"],
                      "row_counts": package["manifest.json"]["row_counts"],
                      "resource_count": len(rows.resources), "query_count": len(reader.evidence),
                      "artifacts": names})
        if "model_plan" in prepared:
            state["planning_model"] = prepared["model_plan"]["model"]
        store.write(generation_id, "state.json", state)
        return state
    except Exception as exc:
        error = exc if isinstance(exc, DataBuilderError) else DataBuilderError("生成失败，未执行写入", status_code=500)
        state.update({"status": "failed", "error": str(error), "details": error.details})
        store.write(generation_id, "state.json", state)
        if reader is not None:
            store.write(generation_id, "evidence.json", {"queries": reader.evidence, "write_execution": False})
        # 不留下可下载的半成品写入脚本。
        folder = store.directory(generation_id)
        for name in ("generation.sql", EXPECTED_DATA_FILE, "verify.sql", "manifest.json", "snapshot.json", "instructions.txt"):
            (folder / name).unlink(missing_ok=True)
        raise DataBuilderError(str(error), status_code=error.status_code,
                               details={"generation_id": generation_id, "cause": error.details}) from exc
