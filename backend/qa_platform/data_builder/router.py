import json

from fastapi import APIRouter, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from qa_platform.auth import respond

from .db_reader import SitReader
from .errors import DataBuilderError
from .expected_data import expected_data_tables
from .fixtures import automation_fixtures
from .models import GenerateRequest
from .semantic import SemanticCatalog
from .service import generate, regenerate
from .snapshot import MAX_IMPORT_BYTES
from .store import GenerationStore
from .verification import verify_generation

ARTIFACT_MEDIA_TYPES = {".json": "application/json", ".md": "text/markdown; charset=utf-8"}


def create_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/data-templates")
    def templates(request: Request):
        try:
            catalog = request.app.state.data_builder_catalog_factory()
        except DataBuilderError as exc:
            return respond(exc.status_code, {"error": str(exc), "details": exc.details})
        template = catalog.template
        return {"templates": [{"id": template["id"], "name": template["name"], "version": template["version"],
                                "database": template["database"], "semantic_version": catalog.model["version"],
                                "semantic_space_id": catalog.model.get("space_id"),
                                "defaults": GenerateRequest().model_dump(mode="json"), "write_execution": "user_only"}]}

    @router.post("/api/data-generations", status_code=201)
    def create_generation(body: GenerateRequest, request: Request):
        try:
            state = generate(body, request.app.state.var_dir / "data-generations",
                             reader_factory=request.app.state.data_builder_reader_factory,
                             catalog_factory=request.app.state.data_builder_catalog_factory)
        except DataBuilderError as exc:
            return respond(exc.status_code, {"error": str(exc), "details": exc.details})
        return state

    @router.post("/api/data-generations/reuse", status_code=201)
    async def reuse_generation(request: Request):
        try:
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_IMPORT_BYTES:
                    raise DataBuilderError("导入请求超过 8 MiB", status_code=413)
                raw.extend(chunk)
            overrides = {}
            content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
            if content_type == "application/json":
                try:
                    payload = json.loads(raw)
                except (ValueError, RecursionError) as exc:
                    raise DataBuilderError("导入请求 JSON 无效") from exc
                if (not isinstance(payload, dict) or payload.keys() - {"sql", "overrides"}
                        or not isinstance(payload.get("sql"), str)):
                    raise DataBuilderError("JSON 导入请求需要 sql 文本，可附带 overrides")
                try:
                    raw = payload["sql"].encode("utf-8")
                except UnicodeError as exc:
                    raise DataBuilderError("SQL 文本编码无效") from exc
                overrides = payload.get("overrides", {})
            elif content_type not in {"application/sql", "text/plain", "application/octet-stream", ""}:
                raise DataBuilderError("请提交 SQL 文本或包含 sql 字段的 JSON", status_code=415)
            return await run_in_threadpool(
                regenerate, bytes(raw), overrides, request.app.state.var_dir / "data-generations",
                reader_factory=request.app.state.data_builder_reader_factory,
                catalog_factory=request.app.state.data_builder_catalog_factory,
            )
        except DataBuilderError as exc:
            return respond(exc.status_code, {"error": str(exc), "details": exc.details})

    @router.get("/api/data-generations/{generation_id}")
    def generation(generation_id: str, request: Request):
        try:
            return GenerationStore(request.app.state.var_dir / "data-generations").read(generation_id)
        except DataBuilderError as exc:
            return respond(exc.status_code, {"error": str(exc)})

    @router.get("/api/data-generations")
    def history(request: Request, limit: int = Query(default=20, ge=1, le=50),
                offset: int = Query(default=0, ge=0)):
        records, has_more = GenerationStore(request.app.state.var_dir / "data-generations").list_recent(limit, offset)
        return {"generations": records, "next_offset": offset + limit if has_more else None}

    @router.post("/api/data-generations/{generation_id}/verify")
    def verify(generation_id: str, request: Request):
        try:
            return verify_generation(GenerationStore(request.app.state.var_dir / "data-generations"), generation_id,
                                     reader_factory=request.app.state.data_builder_reader_factory)
        except DataBuilderError as exc:
            return respond(exc.status_code, {"error": str(exc), "details": exc.details})

    @router.get("/api/data-generations/{generation_id}/expected")
    def expected(generation_id: str, request: Request):
        store = GenerationStore(request.app.state.var_dir / "data-generations")
        try:
            if store.read(generation_id)["status"] != "generated":
                return respond(409, {"error": "任务尚未成功生成"})
            snapshot = store.read_json(generation_id, "snapshot.json")
            return {"groups": expected_data_tables(snapshot)}
        except DataBuilderError as exc:
            return respond(exc.status_code, {"error": str(exc)})

    @router.get("/api/data-generations/{generation_id}/fixtures")
    def fixtures(generation_id: str, request: Request):
        store = GenerationStore(request.app.state.var_dir / "data-generations")
        try:
            return automation_fixtures(store, generation_id)
        except DataBuilderError as exc:
            return respond(exc.status_code, {"error": str(exc), "details": exc.details})

    @router.get("/api/data-generations/{generation_id}/artifacts/{name}")
    def artifact(generation_id: str, name: str, request: Request):
        store = GenerationStore(request.app.state.var_dir / "data-generations")
        try:
            state = store.read(generation_id)
            if state["status"] != "generated" and name not in {"state.json", "request.json", "plan.json", "evidence.json"}:
                return respond(409, {"error": "任务尚未成功生成"})
            path = store.artifact(generation_id, name)
        except DataBuilderError as exc:
            return respond(exc.status_code, {"error": str(exc)})
        media = ARTIFACT_MEDIA_TYPES.get(path.suffix, "text/plain; charset=utf-8")
        return Response(path.read_bytes(), media_type=media,
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    return router


def install(app):
    app.state.data_builder_reader_factory = SitReader
    app.state.data_builder_catalog_factory = SemanticCatalog.remote
    app.include_router(create_router())
