"""恢复生成参数。上传的 SQL 只作为文本读取。"""

import base64
import binascii
import hashlib
import json
import re
from dataclasses import dataclass

from pydantic import ValidationError

from .errors import DataBuilderError
from .models import GenerateRequest

SNAPSHOT_MARKER = "-- qa-data-snapshot-v1:"
MAX_IMPORT_BYTES = 8 * 1024 * 1024
BATCH_KEY = re.compile(r"[0-9a-f]{8}")
FINGERPRINT = re.compile(r"[0-9a-f]{64}")
OVERRIDABLE = GenerateRequest.model_fields.keys() - {"database", "template_id", "batch_key"}


@dataclass(frozen=True)
class ReuseSource:
    request: GenerateRequest
    batch_key: str
    previous_ids: dict[str, set[int]]
    metadata: dict
    samples: dict


def _payload(raw: bytes) -> dict | None:
    try:
        sql = raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise DataBuilderError("SQL 文件需要使用 UTF-8 编码") from exc
    lines = [line for line in sql.splitlines() if line.startswith("-- qa-data-snapshot-")]
    if not lines:
        return None
    if len(lines) != 1 or not lines[0].startswith(SNAPSHOT_MARKER):
        raise DataBuilderError("SQL 的快照版本不受支持或包含多份快照")
    try:
        content = base64.b64decode(lines[0][len(SNAPSHOT_MARKER):], altchars=b"-_", validate=True)
        data = json.loads(content)
    except (binascii.Error, UnicodeError, ValueError, RecursionError) as exc:
        raise DataBuilderError("SQL 中的快照无法读取") from exc
    if (not isinstance(data, dict) or data.get("format") != "qa-data-snapshot"
            or type(data.get("format_version")) is not int or data["format_version"] != 1):
        raise DataBuilderError("SQL 的快照格式或版本不受支持")
    return data


def _snapshot_ids(data: dict, objects: dict, request: GenerateRequest) -> dict[str, set[int]]:
    identity = {}
    resources = data.get("resources")
    if not isinstance(resources, list) or len(resources) > 500:
        raise DataBuilderError("快照缺少可核对的资源清单")
    for resource in resources:
        if not isinstance(resource, dict) or not isinstance(resource.get("object"), str):
            raise DataBuilderError("快照资源格式无效")
        alias, resource_id = resource["object"], resource.get("id")
        spec = objects.get(alias)
        if (spec is None or resource.get("table") != spec["table"] or resource.get("mode") != spec["mode"]
                or resource.get("primary_key") != spec["primary_key"] or not isinstance(resource_id, str)
                or not re.fullmatch(r"[0-9]{1,20}", resource_id) or not 0 < int(resource_id) < 2**64):
            raise DataBuilderError("快照资源与基础模板不匹配")
        ids = identity.setdefault(alias, set())
        if int(resource_id) in ids:
            raise DataBuilderError("快照资源包含重复 ID")
        ids.add(int(resource_id))
    for alias, spec in objects.items():
        count = 1 if spec["count"] == "one" else getattr(request, spec["count"])
        if len(identity.get(alias, ())) != count:
            raise DataBuilderError(f"快照中的 {alias} 资源数量与参数不匹配")
        if spec.get("shared_identity") and identity[alias] != identity[spec["shared_identity"]]:
            raise DataBuilderError("快照订单副表与订单 ID 不匹配")
    return identity


def _initial_samples(data: dict, objects: dict, original: GenerateRequest) -> dict:
    rows = data.get("rows")
    if not isinstance(rows, dict):
        return {}
    samples = {}
    for alias, spec in objects.items():
        saved = rows.get(spec["table"])
        if not spec.get("sample") or not isinstance(saved, list) or not saved:
            continue
        row = saved[0]
        fields = spec["sample"]["fields"]
        if not isinstance(row, dict) or set(fields) & original.initial_values.get(alias, {}).keys():
            continue
        if all(type(row.get(field)) is int and 0 <= row[field] <= 255 for field in fields):
            samples[alias] = {field: row[field] for field in fields}
    return samples


def restore_source(raw: bytes, overrides: dict, template: dict) -> ReuseSource:
    if len(raw) > MAX_IMPORT_BYTES:
        raise DataBuilderError("SQL 文件超过 8 MiB", status_code=413)
    if not isinstance(overrides, dict) or overrides.keys() - OVERRIDABLE:
        raise DataBuilderError("覆盖参数无效，环境、模板和批次由复用流程确定")
    data = _payload(raw)
    if data is None:
        from .legacy_sql import restore_legacy
        data = restore_legacy(raw, template)
    request = data.get("request")
    try:
        if not isinstance(request, dict) or not {"database", "template_id"} <= request.keys():
            raise DataBuilderError("快照缺少数据库和模板")
        original = GenerateRequest.model_validate(request)
    except ValidationError as exc:
        raise DataBuilderError("快照的生成参数无效", details=exc.errors(include_input=False, include_context=False)) from exc
    batch = data.get("batch_key")
    if (not isinstance(batch, str) or not BATCH_KEY.fullmatch(batch)
            or (original.batch_key is not None and batch != original.batch_key)):
        raise DataBuilderError("SQL 中的来源批次无效")

    ids = _snapshot_ids(data, template["objects"], original)
    express_id = str(next(iter(ids["express"])))
    if original.express_id is not None and int(original.express_id) != int(express_id):
        raise DataBuilderError("快照的快递参数与资源不匹配")
    values = original.model_dump(mode="json")
    values.update(batch_key=None, express_id=express_id)
    if "selling_price" in overrides and "sku_prices" not in overrides:
        values["sku_prices"] = None
    values.update(overrides)
    try:
        request = GenerateRequest.model_validate(values)
    except ValidationError as exc:
        raise DataBuilderError("覆盖后的生成参数无效", details=exc.errors(include_input=False, include_context=False)) from exc

    metadata = {
        "format": "snapshot_v1" if data.get("format_version") == 1 else "generated_sql",
        "sql_sha256": hashlib.sha256(raw).hexdigest(),
        "batch_key": batch,
    }
    for field in ("schema_fingerprint", "semantic_sha256"):
        value = data.get(field)
        if isinstance(value, str) and FINGERPRINT.fullmatch(value):
            metadata[field] = value
    if data.get("template_version") == template["version"]:
        metadata["template_version"] = template["version"]
    generation_id = data.get("generation_id")
    if isinstance(generation_id, str) and re.fullmatch(r"dg-[0-9a-f]{24}", generation_id):
        metadata["generation_id"] = generation_id
    samples = _initial_samples(data, template["objects"], original)
    previous_ids = {alias: values for alias, values in ids.items() if template["objects"][alias]["mode"] == "new"}
    return ReuseSource(request, batch, previous_ids, metadata, samples)
