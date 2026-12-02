"""整份造数计划。批准一次后按顺序执行；门闸没过时不发出任何写操作。"""

import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

from qa_platform.runner.preflight import note, record
from qa_platform.store import find_approval, read_state, write_json

KIND = "data_prep"
TTL_S = 30 * 60
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DATABASE_RE = re.compile(r"^[A-Za-z0-9_]+$")
RUN_ID = re.compile(r"run-[a-f0-9]{12}\Z")
INTENT_RE = re.compile(r"^[a-z0-9_]{1,40}$")
SECRET_KEYS = {"token", "password", "api_key", "authorization"}
UNAPPROVED = "造数计划还没有批准"
CHANGED = "造数计划已变化，需要重新批准"
EXPIRED = "造数计划的批准已过期"
WHITELIST = "目标库不在写入白名单"
HOST_CHANGED = "目标环境已经变化"
HTTPS = "目标主机要使用 https"
PASTED = "不能带上现成的 SQL"
SECRET = "不能把令牌写入造数计划"
MONEY = "这一步会动资金，不能放进造数计划"
START_ONLY = "SQL 只能准备起始状态"


class PrepError(ValueError):
    """计划不能生成，或这一步不能发出。"""


def writable_databases(state: dict) -> list[str]:
    """显式写入白名单。缺省是空的，空的就不能写库。"""
    found = []
    raw = state.get("writable_databases") if isinstance(state, dict) else None
    if not isinstance(raw, list):
        return []
    allowed = {
        item for item in (state.get("allowed_databases") or [])
        if isinstance(item, str) and DATABASE_RE.fullmatch(item)
    }
    for item in raw:
        if isinstance(item, str) and DATABASE_RE.fullmatch(item) and item in allowed and item not in found:
            found.append(item)
    return found


def render_sql(template: dict, params: dict) -> dict:
    """用登记过的结构拼语句。调用方不能传入现成的 SQL。"""
    if not isinstance(template, dict) or not isinstance(params, dict):
        raise PrepError(PASTED)
    if "statement" in template or "sql" in template or "statement" in params or "sql" in params:
        raise PrepError(PASTED)
    if template.get("purpose") != "起始状态":
        raise PrepError(START_ONLY)
    name = template.get("name")
    op = template.get("op")
    table = template.get("table")
    if not isinstance(name, str) or not name or IDENT.fullmatch(table or "") is None:
        raise PrepError("SQL 模板不完整")
    if op not in {"insert", "update"}:
        raise PrepError("SQL 模板不完整")
    database = params.get("database")
    if not isinstance(database, str) or DATABASE_RE.fullmatch(database) is None:
        raise PrepError("要填写目标库")
    expected = template.get("expected_rows")
    if isinstance(expected, bool) or not isinstance(expected, int) or not 1 <= expected <= 20:
        raise PrepError("预计影响行数要是 1 到 20 的整数")
    rollback = template.get("rollback")
    if not isinstance(rollback, str) or not rollback.strip():
        raise PrepError("SQL 模板要写回滚或隔离方式")
    columns = _template_columns(template, op)
    assignments, bound, where = _assignments(columns, params, op)
    if op == "insert":
        names = ", ".join(f"`{column}`" for column, _expr in assignments)
        values = ", ".join(expr for _column, expr in assignments)
        statement = f"INSERT INTO `{table}` ({names}) VALUES ({values})"
    else:
        if not where:
            raise PrepError("更新要写条件")
        sets = ", ".join(f"`{column}` = {expr}" for column, expr in assignments)
        filters = " AND ".join(f"`{column}` = {expr}" for column, expr in where)
        statement = f"UPDATE `{table}` SET {sets} WHERE {filters}"
    if ";" in statement or not statement.startswith(("INSERT ", "UPDATE ")):
        raise PrepError(PASTED)
    verify_where = where or assignments
    filters = " AND ".join(f"`{column}` = {expr}" for column, expr in verify_where)
    verify_sql = f"SELECT `{verify_where[0][0]}` FROM `{table}` WHERE {filters} LIMIT 1"
    return {
        "effect": "sql",
        "template_name": name,
        "template": template,
        "database": database,
        "table": table,
        "statement": statement,
        "verify_sql": verify_sql,
        "parameters": bound,
        "expected_rows": expected,
        "rollback": rollback.strip(),
        "purpose": "起始状态",
        "compensation": str(template.get("compensation") or rollback).strip(),
        "side_effect": "只准备被测链路的起始数据，不代替正在验收的业务动作",
        "verify": "写完后用另一条只读查询核对，不用写入结果代替",
    }


def compile_plan(
    *,
    run_id: str,
    intent: str,
    adapter: str,
    scope: dict,
    steps: list,
    relations: list,
    catalog: dict,
) -> dict:
    """把能力名和参数收成一份计划。模型写来的 SQL 直接拒绝。"""
    if not isinstance(run_id, str) or RUN_ID.fullmatch(run_id) is None:
        raise PrepError("造数计划要有这次运行的编号")
    if not isinstance(intent, str) or INTENT_RE.fullmatch(intent) is None:
        raise PrepError("还没有这条造数链路")
    if not isinstance(adapter, str) or not adapter or len(adapter) > 40:
        raise PrepError("没有这个适配器")
    if not isinstance(scope, dict):
        raise PrepError("目标环境不完整")
    _reject_secrets(scope)
    compiled = []
    if not isinstance(steps, list) or not steps:
        raise PrepError("造数计划至少要有一步")
    for index, spec in enumerate(steps, start=1):
        if not isinstance(spec, dict):
            raise PrepError("造数计划的每一步都要写能力名和参数")
        _reject_secrets(spec)
        if "statement" in spec or "sql" in spec:
            raise PrepError(PASTED)
        step_id = spec.get("id")
        if not isinstance(step_id, str) or not step_id or IDENT.fullmatch(step_id) is None:
            raise PrepError("造数步骤编号无效")
        if spec.get("effect") == "sql":
            rendered = render_sql(spec.get("template"), spec.get("params") if isinstance(spec.get("params"), dict) else {})
            compiled.append({
                **rendered,
                "id": step_id,
                "order": index,
                "title": spec.get("title") if isinstance(spec.get("title"), str) and spec.get("title") else "起始数据",
                "idempotency_key": f"{run_id}:{step_id}",
                "preconditions": ["目标库在写入白名单里", "语句由程序按模板拼出"],
                "risk": "中",
            })
            continue
        name = spec.get("capability")
        capability = catalog.get(name) if isinstance(catalog, dict) else None
        if not isinstance(capability, dict):
            raise PrepError("没有登记这个能力")
        if capability.get("money") or _write_refund(capability):
            raise PrepError(MONEY)
        params = spec.get("params") if isinstance(spec.get("params"), dict) else {}
        binds = spec.get("binds") if isinstance(spec.get("binds"), dict) else {}
        body_fields = spec.get("body_fields") if isinstance(spec.get("body_fields"), list) else []
        if any(not isinstance(item, str) for item in body_fields):
            raise PrepError("请求字段和批准的计划不一致")
        compiled.append({
            "id": step_id,
            "order": index,
            "capability": capability["name"],
            "title": capability.get("title") or capability["name"],
            "effect": capability.get("effect") or "read",
            "method": capability.get("method") or "",
            "path": capability.get("path") or "",
            "params": params,
            "binds": binds,
            "body_fields": body_fields,
            "idempotency_key": f"{run_id}:{step_id}",
            "preconditions": list(capability.get("preconditions") or []),
            "side_effect": capability.get("side_effect") or "",
            "risk": capability.get("risk") or "",
            "verify": capability.get("verify") or "",
            "compensation": capability.get("compensation") or "",
        })
    if not isinstance(relations, list):
        raise PrepError("造数计划要写关联核对")
    plan = {
        "kind": KIND,
        "run_id": run_id,
        "intent": intent,
        "adapter": adapter,
        "scope": {
            "system": _text(scope.get("system")) or "local",
            "tenant": _text(scope.get("tenant")),
            "store_id": _text(scope.get("store_id")),
            "base_url": _text(scope.get("base_url")),
        },
        "title": _text(scope.get("title")) or intent,
        "steps": compiled,
        "relations": [item for item in relations if isinstance(item, dict)],
    }
    _reject_secrets(plan)
    return plan


def propose(run_dir: Path, plan: dict) -> int:
    """只写下计划并打开一次确认。这里不执行。"""
    from qa_platform.runner.baseline import _open_review

    _reject_secrets(plan)
    write_json(run_dir / "prep.json", {
        "plan": plan,
        "status": "pending",
        "completed": {},
        "produced": [],
        "evidence": [],
        "reason": "",
    })
    return _open_review(
        run_dir,
        kind=KIND,
        title="确认造数计划",
        step="造数",
        payload=plan,
        basis="造数计划已生成，等待一次批准",
    )


def gate(state: dict, plan: dict, *, now=None) -> str:
    """返回空字符串才可以开始写。任一条件不够就整份停住。"""
    if not isinstance(plan, dict) or plan.get("kind") != KIND:
        return UNAPPROVED
    try:
        _reject_secrets(plan)
    except PrepError as exc:
        return str(exc)
    if plan.get("run_id") != (state.get("id") or ""):
        return CHANGED
    for step in plan.get("steps") or []:
        if isinstance(step, dict) and step.get("effect") == "sql":
            database = step.get("database")
            if database not in writable_databases(state):
                return WHITELIST
    approvals = state.get("approvals") if isinstance(state.get("approvals"), list) else []
    matched = find_approval(state, KIND, plan)
    if matched is None:
        seen = any(isinstance(item, dict) and item.get("kind") == KIND for item in approvals)
        return CHANGED if seen else UNAPPROVED
    if _expired(matched.get("approved_at"), now):
        return EXPIRED
    return _host_problem(state, plan)


def execute(
    run_dir: Path,
    *,
    env: dict,
    transport,
    catalog: dict,
    resolve,
    commit,
    read,
    sql_commit,
    query,
    now=None,
) -> dict:
    """按批准的顺序执行。写之前再查一遍门闸。"""
    document = _load(run_dir) or {"plan": {}, "completed": {}, "produced": [], "evidence": [], "reason": ""}
    plan = document.get("plan") if isinstance(document.get("plan"), dict) else {}
    reason = gate(read_state(run_dir), plan, now=now)
    if not reason:
        reason = _catalog_problem(plan, catalog)
    if reason:
        return _finish(run_dir, document, "blocked", reason, produced=_produced(document), evidence=[])
    note(run_dir, step="造数", basis="正在按批准的造数计划准备数据")
    completed = dict(document.get("completed") or {}) if isinstance(document.get("completed"), dict) else {}
    produced = _produced(document)
    evidence = []
    outputs: dict[str, dict] = {}
    for step in plan.get("steps") or []:
        if not isinstance(step, dict):
            return _finish(run_dir, document, "blocked", "造数计划不完整", produced=produced, evidence=evidence)
        key = step.get("idempotency_key")
        if step.get("effect") == "write" and isinstance(key, str) and key in completed:
            previous = completed[key]
            outputs[step["id"]] = previous if isinstance(previous, dict) else {}
            if not isinstance(previous, dict) or not previous.get("verified"):
                return _finish(
                    run_dir, document, _status(produced), "上一次写出的结果不能继续用",
                    produced=produced, evidence=evidence, completed=completed,
                )
            continue
        try:
            params = _bind(step.get("params") or {}, step.get("binds") or {}, outputs)
            params = resolve(step, params, outputs, env, transport)
            if step.get("effect") == "sql":
                outcome = _run_sql(step, sql_commit, query)
            elif step.get("effect") == "write":
                outcome = commit(
                    step.get("capability"),
                    params,
                    env,
                    transport,
                    body_fields=step.get("body_fields"),
                )
            else:
                outcome = read(step.get("capability"), params, env, transport)
        except PrepError as exc:
            return _finish(
                run_dir, document, _status(produced), str(exc) or "造数没有完成",
                produced=produced, evidence=evidence, completed=completed,
            )
        if not isinstance(outcome, dict):
            outcome = {"verified": False, "reason": "造数没有完成", "sent": False, "rows": []}
        outputs[step["id"]] = outcome
        if step.get("effect") == "write" and outcome.get("sent") and isinstance(key, str):
            completed[key] = _slim(outcome)
        _remember(produced, step, outcome)
        evidence.append({
            "step": step.get("id"),
            "effect": step.get("effect"),
            "ok": bool(outcome.get("verified")),
            "idempotency_key": key,
        })
        _write_document(run_dir, document, "pending", "", produced, evidence, completed)
        if not outcome.get("verified"):
            reason = str(outcome.get("reason") or "造数没有完成")
            return _finish(
                run_dir, document, _status(produced), reason,
                produced=produced, evidence=evidence, completed=completed,
            )
    relation = _relations(plan.get("relations") or [], outputs, plan.get("scope") or {})
    if relation:
        return _finish(
            run_dir, document, _status(produced), relation,
            produced=produced, evidence=evidence, completed=completed,
        )
    return _finish(
        run_dir, document, "ready", "",
        produced=produced, evidence=evidence, completed=completed,
    )


def settle(run_dir: Path) -> dict | None:
    """运行结束时记下数据处置。没有安全的取消就保留并隔离，不删除，也不改准备状态。"""
    document = _load(run_dir)
    if document is None:
        return None
    plan = document.get("plan") if isinstance(document.get("plan"), dict) else {}
    objects = []
    for item in _produced(document):
        raw = item.get("business_id")
        if isinstance(raw, bool) or raw is None:
            continue
        business_id = str(raw).strip()
        if not business_id:
            continue
        objects.append({
            "object_type": str(item.get("object_type") or ""),
            "business_id": business_id,
            "step": str(item.get("step") or ""),
        })
    if not objects:
        body = {"status": "none", "reason": "这次没有写出需要处置的数据"}
    else:
        parts: list[str] = []
        for step in plan.get("steps") or []:
            if not isinstance(step, dict) or step.get("effect") != "write":
                continue
            text = str(step.get("compensation") or "").strip()
            if text and text not in parts:
                parts.append(text)
        reason = "。".join(parts)
        if "不会删除" not in reason:
            reason = f"{reason}。不会删除" if reason else "不会删除"
        body = {"status": "isolated", "action": "retain", "objects": objects, "reason": reason}
    write_json(run_dir / "disposition.json", body)
    return body


def continue_prep(run_dir: Path) -> int | None:
    """有未完成的造数计划就执行它，然后停住。没有计划，或已经准备好，则交给后面的测试。"""
    document = _load(run_dir)
    if document is None or document.get("status") == "ready":
        return None
    plan = document.get("plan")
    if not isinstance(plan, dict):
        record(run_dir, exit_code=2, event_status="阻塞", basis="造数计划不完整", step="造数")
        return 2
    from qa_platform.adapters import perform_prep

    outcome = perform_prep(run_dir, plan)
    if outcome.get("status") == "ready":
        record(run_dir, exit_code=0, event_status="完成", basis="造数计划已执行，关联数据核对过了", step="造数")
        return 0
    reason = str(outcome.get("reason") or "造数没有完成")
    if outcome.get("status") == "isolated":
        ids = "、".join(
            str(item.get("business_id") or "")
            for item in (outcome.get("produced") or [])
            if isinstance(item, dict) and item.get("business_id")
        )
        reason = f"{reason}。已隔离{' ' + ids if ids else ''}，不会删除这些数据。"
    record(run_dir, exit_code=2, event_status="阻塞", basis=reason, step="造数")
    return 2


def commit_sql(run_dir: Path, database: str, statement: str, expected_rows: int, *, executor=None) -> None:
    """执行程序渲染过的一条语句。调用方必须已经通过写入白名单。"""
    from qa_platform.runner.db import _execute, apply_argv

    if not isinstance(statement, str) or ";" in statement or not statement.startswith(("INSERT ", "UPDATE ")):
        raise PrepError(PASTED)
    path = run_dir / "prep.sql"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, statement.encode("utf-8"))
    finally:
        os.close(fd)
    argv = apply_argv(database, expected_rows, path)
    run = executor or _execute
    result = run(argv)
    if getattr(result, "returncode", 1) != 0:
        raise PrepError("起始数据没有写上")


def _run_sql(step: dict, sql_commit, query) -> dict:
    template = step.get("template")
    params = dict(step.get("parameters") or {})
    params["database"] = step.get("database")
    rendered = render_sql(template, params)
    if rendered["statement"] != step.get("statement") or rendered["verify_sql"] != step.get("verify_sql"):
        raise PrepError(PASTED)
    if sql_commit is None or query is None:
        raise PrepError("还不能写库")
    sql_commit(step["database"], rendered["statement"], int(step["expected_rows"]))
    rows = query(step["database"], rendered["verify_sql"])
    if not isinstance(rows, list) or not rows:
        raise PrepError("起始数据写完后没有核对到")
    return {
        "verified": True,
        "reason": "",
        "sent": True,
        "rows": rows,
        "business_id": str((step.get("parameters") or {}).get("run_key") or ""),
        "object_type": step.get("table") or "",
    }


def _catalog_problem(plan: dict, catalog: dict) -> str:
    if not isinstance(catalog, dict):
        return "没有这个适配器"
    for step in plan.get("steps") or []:
        if not isinstance(step, dict):
            return "造数计划不完整"
        if step.get("idempotency_key") != f"{plan.get('run_id')}:{step.get('id')}":
            return CHANGED
        if step.get("effect") == "sql":
            continue
        capability = catalog.get(step.get("capability"))
        if not isinstance(capability, dict):
            return "没有登记这个能力"
        if capability.get("path") != step.get("path") or capability.get("method") != step.get("method"):
            return CHANGED
        if capability.get("money") or _write_refund(capability):
            return MONEY
    return ""


def _host_problem(state: dict, plan: dict) -> str:
    from urllib.parse import urlsplit

    from qa_platform.validate import HOST_RE

    scope = plan.get("scope") if isinstance(plan.get("scope"), dict) else {}
    base_url = scope.get("base_url")
    if not isinstance(base_url, str) or not base_url:
        return HOST_CHANGED
    parts = urlsplit(base_url)
    if parts.scheme != "https":
        return HTTPS
    host = parts.hostname or ""
    allowed = [
        item for item in (state.get("allowed_hosts") or [])
        if isinstance(item, str) and HOST_RE.fullmatch(item)
    ]
    if not host or all(item.casefold() != host.casefold() for item in allowed):
        return HOST_CHANGED
    return ""


def _expired(approved_at, now) -> bool:
    if not isinstance(approved_at, str):
        return True
    try:
        moment = datetime.fromisoformat(approved_at)
    except ValueError:
        return True
    if moment.tzinfo is None:
        moment = moment.astimezone()
    current = now() if now is not None else datetime.now().astimezone()
    if current.tzinfo is None:
        current = current.astimezone()
    return current > moment + timedelta(seconds=TTL_S)


def _bind(params: dict, binds: dict, outputs: dict) -> dict:
    resolved = dict(params)
    for key, source in binds.items():
        if not isinstance(source, dict):
            raise PrepError("上一步没有带回需要的单号")
        result = outputs.get(source.get("step"))
        rows = result.get("rows") if isinstance(result, dict) else None
        index = source.get("row", 0)
        if not isinstance(rows, list) or isinstance(index, bool) or not isinstance(index, int):
            raise PrepError("上一步没有带回需要的单号")
        if index < 0 or index >= len(rows) or not isinstance(rows[index], dict):
            raise PrepError("上一步没有带回需要的单号")
        field = source.get("field")
        if field not in rows[index]:
            raise PrepError("上一步没有带回需要的单号")
        value = rows[index][field]
        if isinstance(value, int) and not isinstance(value, bool):
            value = str(value)
        resolved[key] = value
    return resolved


def _relations(relations, outputs: dict, scope: dict) -> str:
    for item in relations:
        if not isinstance(item, dict):
            return "关联数据不完整"
        result = outputs.get(item.get("step"))
        rows = result.get("rows") if isinstance(result, dict) else None
        if not isinstance(rows, list):
            return "关联数据不完整"
        minimum = item.get("min_rows")
        if isinstance(minimum, int) and not isinstance(minimum, bool):
            if len(rows) < minimum:
                return str(item.get("text") or "关联数据不完整")
            continue
        if not rows or not isinstance(rows[0], dict):
            return "关联数据不完整"
        field = item.get("field")
        if field not in rows[0]:
            return "关联数据不完整"
        left = rows[0][field]
        if "equals" in item:
            right = item.get("equals")
        elif item.get("equals_scope"):
            right = scope.get(item.get("equals_scope"))
        else:
            other = outputs.get(item.get("equals_step"))
            other_rows = other.get("rows") if isinstance(other, dict) else None
            if not isinstance(other_rows, list) or not other_rows or not isinstance(other_rows[0], dict):
                return "关联数据不完整"
            right = other_rows[0].get(item.get("equals_field"))
        if isinstance(left, bool) or isinstance(right, bool):
            if left is not right:
                return str(item.get("text") or "关联数据不完整")
            continue
        if str(left) != str(right):
            return str(item.get("text") or "关联数据不完整")
    return ""


def _assignments(columns: list, params: dict, op: str):
    assignments = []
    where = []
    bound = {}
    for column in columns:
        name = column.get("name")
        if IDENT.fullmatch(name or "") is None:
            raise PrepError("SQL 模板不完整")
        expr, shown = _expr(column, params)
        if isinstance(column.get("param"), str):
            bound[column["param"]] = shown
        clause = column.get("clause")
        if op == "insert":
            assignments.append((name, expr))
            continue
        if clause == "where":
            where.append((name, expr))
        elif clause == "set":
            assignments.append((name, expr))
        else:
            raise PrepError("SQL 模板不完整")
    if op == "insert" and not assignments:
        raise PrepError("SQL 模板不完整")
    if op == "update" and (not assignments or not where):
        raise PrepError("更新要写条件")
    return assignments, bound, where


def _template_columns(template: dict, op: str) -> list:
    columns = template.get("columns")
    if not isinstance(columns, list) or not columns or any(not isinstance(item, dict) for item in columns):
        raise PrepError("SQL 模板不完整")
    if op == "update":
        for item in columns:
            if item.get("clause") not in {"set", "where"}:
                raise PrepError("SQL 模板不完整")
    return columns


def _expr(column: dict, params: dict):
    if "literal" in column and "param" in column:
        raise PrepError("SQL 模板不完整")
    if "param" in column:
        key = column.get("param")
        if not isinstance(key, str) or key not in params:
            raise PrepError("SQL 参数不完整")
        return _literal(params[key])
    if "literal" in column:
        return _literal(column.get("literal"))
    raise PrepError("SQL 模板不完整")


def _literal(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise PrepError("SQL 参数不完整")
    if isinstance(value, int):
        return str(value), value
    if not value or len(value) > 80 or any(char in value for char in "'\\\n\r\x00;"):
        raise PrepError("SQL 参数不完整")
    return "'" + value.replace("'", "''") + "'", value


def _write_refund(capability: dict) -> bool:
    return capability.get("effect") == "write" and "refund" in str(capability.get("path") or "")


def _reject_secrets(value) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in SECRET_KEYS:
                raise PrepError(SECRET)
            _reject_secrets(item)
    elif isinstance(value, list):
        for item in value:
            _reject_secrets(item)


def _text(value) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def _load(run_dir: Path) -> dict | None:
    path = run_dir / "prep.json"
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _produced(document: dict) -> list:
    found = document.get("produced") if isinstance(document, dict) else None
    return [item for item in found if isinstance(item, dict)] if isinstance(found, list) else []


def _remember(produced: list, step: dict, outcome: dict) -> None:
    business_id = outcome.get("business_id")
    if not outcome.get("sent") or not business_id:
        return
    if any(item.get("business_id") == business_id and item.get("object_type") == outcome.get("object_type") for item in produced):
        return
    produced.append({
        "object_type": str(outcome.get("object_type") or ""),
        "business_id": str(business_id),
        "step": step.get("id"),
    })


def _slim(outcome: dict) -> dict:
    return {
        "verified": bool(outcome.get("verified")),
        "reason": outcome.get("reason") or "",
        "sent": True,
        "rows": outcome.get("rows") if isinstance(outcome.get("rows"), list) else [],
        "business_id": outcome.get("business_id") or "",
        "object_type": outcome.get("object_type") or "",
    }


def _status(produced: list) -> str:
    return "isolated" if produced else "blocked"


def _finish(run_dir, document, status: str, reason: str, *, produced, evidence, completed=None) -> dict:
    _write_document(run_dir, document, status, reason, produced, evidence, completed)
    return {
        "status": status,
        "reason": reason,
        "verified": status == "ready",
        "produced": produced,
        "evidence": evidence,
    }


def _write_document(run_dir, document, status: str, reason: str, produced, evidence, completed=None) -> None:
    plan = document.get("plan") if isinstance(document, dict) else {}
    write_json(run_dir / "prep.json", {
        "plan": plan if isinstance(plan, dict) else {},
        "status": status,
        "completed": completed if isinstance(completed, dict) else (document.get("completed") if isinstance(document, dict) else {}) or {},
        "produced": produced,
        "evidence": evidence,
        "reason": reason,
    })
